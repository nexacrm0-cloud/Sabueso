"""Panel web de Sabueso: ver, filtrar y descargar los prospectos de cada cliente.

`sabueso panel` levanta el servidor. Se entra por /login:
- Administrador (vos): PANEL_USUARIO / PANEL_CLAVE del .env. Ve todos los clientes, su estado y los costos.
- Cada cliente: su usuario y clave (`sabueso cliente clave <slug>`). Ve solo lo suyo y puede cambiar su clave.
  Si su cuenta está suspendida o el abono venció, no puede entrar (ver cuentas.py).
Sin PANEL_CLAVE se entra directo como administrador, pero solo en un acceso local sin proxy
delante (ver `_acceso_local`): expuesto por un proxy sin clave, el panel queda cerrado (401).
Es de solo lectura sobre los prospectos.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import ipaddress
import json
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

from . import busquedas, cuentas, demo, pipeline, seguridad
from .db import DB, ESTADOS, _decode, now
from .settings import CONFIG_DIR, campanas, catalogo, cliente, clientes, config_cliente, db_path, env, zonas

WEB = Path(__file__).parent / "web"
COOKIE = "sabueso_sesion"
DURACION_SESION = 30 * 24 * 3600
MAX_FALLOS, VENTANA_FALLOS = 8, 600  # intentos de login fallidos por IP cada 10 minutos
ORDENES = {
    "puntaje": "puntaje DESC NULLS LAST, id DESC",
    "recientes": "creado DESC, id DESC",
    "nombre": "nombre COLLATE NOCASE",
    "resenas": "resenas DESC NULLS LAST",
}
CAMPOS_LISTA = ("id", "nombre", "rubro", "zona", "estado", "puntaje", "producto", "canal", "email", "whatsapp",
                "instagram", "telefono", "rating", "resenas", "observacion", "contactado", "resultado", "creado",
                "feedback", "notas")
CAMPOS_CSV = ("id", "nombre", "rubro", "zona", "direccion", "estado", "puntaje", "producto", "canal", "email",
              "whatsapp", "instagram", "telefono", "web", "maps_url", "rating", "resenas", "motivo",
              "observacion", "senales", "contactado", "resultado", "notas", "creado")
MSG_SUSPENDIDA = "Tu cuenta está suspendida. Para reactivarla, contactá a Obelisco Software."
CABECERAS = {
    # la página no se puede meter en un iframe de otro sitio, ni cargar scripts de afuera
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                               "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                               "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",  # al abrir la web de un negocio no se filtra la URL del panel
}


def ip_cliente(request: Request) -> str:
    """IP real para limitar intentos de login. X-Forwarded-For solo vale detrás de un proxy propio
    (Caddy, con PANEL_PROXY=1): si no, cualquiera lo inventa y esquiva el límite. Caddy agrega la IP
    real al final de la lista, así que se toma la última."""
    # Detrás de Cloudflare (túnel) la IP real viene en un header propio (ej. PANEL_IP_HEADER=cf-connecting-ip):
    # el último X-Forwarded-For sería el del túnel, igual para todos.
    propio = env("PANEL_IP_HEADER").lower()
    if env("PANEL_PROXY", "0") == "1" and propio and request.headers.get(propio):
        return request.headers[propio].strip()[:64]
    if env("PANEL_PROXY", "0") == "1" and request.headers.get("x-forwarded-for"):
        return request.headers["x-forwarded-for"].split(",")[-1].strip()
    return request.client.host if request.client else "?"


def _acceso_local(request: Request) -> bool:
    """¿La petición es de un acceso genuinamente local (sin proxy delante)? Solo entonces vale el
    modo sin contraseña. Falla cerrado: con PANEL_PROXY=1, con cualquier header de proxy, o si la
    IP del cliente no es loopback, se considera expuesto y NO se entra sin credenciales."""
    if env("PANEL_PROXY", "0") == "1":
        return False
    if any(h in request.headers for h in ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded")):
        return False
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass
class Acceso:
    admin: bool
    cliente: str | None = None  # para un cliente: el suyo, siempre
    usuario: str = "admin"


# --------------------------------------------------------------------------- sesiones firmadas

def _secreto() -> bytes:
    """Clave para firmar las sesiones: PANEL_SECRETO o una aleatoria guardada en config/.panel_secreto."""
    if env("PANEL_SECRETO"):
        return env("PANEL_SECRETO").encode()
    archivo = CONFIG_DIR / ".panel_secreto"
    if not archivo.exists():
        archivo.write_text(secrets.token_hex(32), encoding="utf-8")
    return archivo.read_text(encoding="utf-8").strip().encode()


def _huella(clave_guardada: str) -> str:
    """Cambia cuando cambia la clave: así una clave nueva cierra las sesiones viejas."""
    return hashlib.sha256(clave_guardada.encode()).hexdigest()[:16]


def _huella_actual(a: Acceso) -> str:
    if a.admin:
        return _huella(env("PANEL_CLAVE"))
    return _huella(str((config_cliente(a.cliente).get("panel") or {}).get("clave_hash")))


def firmar(a: Acceso, ahora: float | None = None) -> str:
    datos = {"u": a.usuario, "a": a.admin, "c": a.cliente, "k": _huella_actual(a),
             "e": int((time.time() if ahora is None else ahora) + DURACION_SESION)}
    cuerpo = base64.urlsafe_b64encode(json.dumps(datos, separators=(",", ":")).encode()).decode()
    firma = hmac.new(_secreto(), cuerpo.encode(), hashlib.sha256).hexdigest()
    return f"{cuerpo}.{firma}"


def leer_sesion(token: str | None) -> Acceso | None:
    if not token or "." not in token:
        return None
    cuerpo, firma = token.rsplit(".", 1)
    if not hmac.compare_digest(firma, hmac.new(_secreto(), cuerpo.encode(), hashlib.sha256).hexdigest()):
        return None
    try:
        d = json.loads(base64.urlsafe_b64decode(cuerpo))
    except (ValueError, json.JSONDecodeError):
        return None
    if d.get("e", 0) < time.time():
        return None
    a = Acceso(admin=bool(d.get("a")), cliente=d.get("c"), usuario=d.get("u", ""))
    if not a.admin and a.cliente not in clientes():
        return None
    return a if hmac.compare_digest(d.get("k", ""), _huella_actual(a)) else None


def comprobar_credenciales(usuario: str, clave: str) -> Acceso | None:
    from .onboarding import verificar_clave
    clave_admin = env("PANEL_CLAVE")
    if clave_admin and secrets.compare_digest(usuario.encode(), env("PANEL_USUARIO", "obelisco").encode()) \
            and secrets.compare_digest(clave.encode(), clave_admin.encode()):
        return Acceso(admin=True, usuario=usuario)
    for slug in clientes():
        panel = config_cliente(slug).get("panel") or {}
        if panel.get("usuario") == usuario:
            return Acceso(admin=False, cliente=slug, usuario=usuario) \
                if verificar_clave(clave, panel.get("clave_hash")) else None
    from .onboarding import hash_clave
    hash_clave(clave)  # usuario inexistente: tarda lo mismo que uno real
    return None


class Login(BaseModel):
    usuario: str
    clave: str


class CambioClave(BaseModel):
    actual: str
    nueva: str


class Accion(BaseModel):
    accion: str          # no_sirve | sirve | contactado | nota | deshacer
    texto: str = ""
    cliente: str = ""


ACCIONES = ("no_sirve", "sirve", "contactado", "nota", "deshacer")


class NuevaBusqueda(BaseModel):
    rubro: str
    zona: str
    cantidad: int = 20
    cliente: str = ""


def crear_app(ruta_db: str | None = None) -> FastAPI:
    """ruta_db: solo para tests (usa esa base para cualquier cliente)."""
    app = FastAPI(title="Sabueso", docs_url=None, redoc_url=None, openapi_url=None)
    fallos: dict[str, deque] = defaultdict(deque)

    @app.middleware("http")
    async def proteger(request: Request, call_next):
        # CSRF: los cambios (POST) solo pueden venir de la propia página del panel
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origen = request.headers.get("origin") or request.headers.get("referer") or ""
            if origen:
                from urllib.parse import urlparse
                host = request.headers.get("x-forwarded-host") if env("PANEL_PROXY", "0") == "1" else None
                if urlparse(origen).netloc != (host or request.headers.get("host")):
                    return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
        resp = await call_next(request)
        for k, v in CABECERAS.items():
            resp.headers.setdefault(k, v)
        return resp
    for s_ in clientes():  # búsquedas que quedaron a medias si el panel se reinició
        busquedas.marcar_interrumpidas(DB(ruta_db or db_path(s_)))
    probadas: dict[str, deque] = defaultdict(deque)  # demos abiertas por IP en la última hora
    if demo.habilitada():
        demo.limpiar_cada_hora()

    def modo_local() -> bool:
        # `sabueso panel` no deja abrirlo afuera sin clave. En el servidor de demos nunca hay admin sin clave.
        return not env("PANEL_CLAVE") and not demo.habilitada()

    def sesion(request: Request) -> Acceso | None:
        # Sin PANEL_CLAVE se entra directo como admin, pero SOLO en un acceso realmente local:
        # sin un proxy delante. Un reverse proxy (Caddy) se conecta desde 127.0.0.1 igual que el
        # navegador local, así que la IP no alcanza para distinguirlos; lo delatan PANEL_PROXY=1 y
        # los headers X-Forwarded-*. Si el panel está expuesto por proxy y sin clave, mejor quedar
        # afuera (401) que darle admin a cualquiera.
        if modo_local() and _acceso_local(request):
            return Acceso(admin=True, usuario="admin")
        return leer_sesion(request.cookies.get(COOKIE))

    def acceso(request: Request) -> Acceso:
        a = sesion(request)
        if a is None:
            raise HTTPException(401, "Iniciá sesión")
        if not a.admin and not cuentas.estado(a.cliente).activo:
            raise HTTPException(403, MSG_SUSPENDIDA)
        return a

    def poner_cookie(resp, request: Request, a: Acceso) -> None:
        https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        # SameSite=Strict: una página de otro sitio no puede mandar la cookie en NINGÚN request
        # (ni GET), así que el CSRF queda cerrado aunque falten los headers Origin/Referer.
        resp.set_cookie(COOKIE, firmar(a), max_age=DURACION_SESION, httponly=True, samesite="strict", secure=https)

    def slug_de(a: Acceso, pedido: str) -> str:
        if not a.admin:
            return a.cliente  # un cliente nunca puede ver a otro
        slug = pedido or cliente()
        if slug not in clientes():
            raise HTTPException(404, "Cliente inexistente")
        return slug

    def db(slug: str) -> DB:
        return DB(ruta_db or db_path(slug))

    # ------------------------------------------------------------------ sesión

    @app.get("/login", include_in_schema=False)
    def pagina_login(request: Request):
        if sesion(request):
            return RedirectResponse("/", status_code=303)
        if demo.habilitada() and not env("PANEL_CLAVE"):  # servidor de demos: no hay a qué loguearse
            return RedirectResponse("/probar", status_code=303)
        return FileResponse(WEB / "login.html", headers={"Cache-Control": "no-store"})

    @app.post("/api/login")
    def login(datos: Login, request: Request):
        ahora = time.time()
        # límite por IP y también por usuario (contra muchos intentos repartidos entre IPs)
        claves = (f"ip:{ip_cliente(request)}", f"u:{datos.usuario.strip().lower()[:64]}")
        for k in claves:
            while fallos[k] and fallos[k][0] < ahora - VENTANA_FALLOS:
                fallos[k].popleft()
        if any(len(fallos[k]) >= MAX_FALLOS for k in claves):
            raise HTTPException(429, "Demasiados intentos. Probá de nuevo en unos minutos.")
        a = comprobar_credenciales(datos.usuario.strip()[:64], datos.clave[:256])
        if a is None:
            for k in claves:
                fallos[k].append(ahora)
            raise HTTPException(401, "Usuario o contraseña incorrectos")
        if not a.admin and not cuentas.estado(a.cliente).activo:
            raise HTTPException(403, MSG_SUSPENDIDA)
        for k in claves:
            fallos.pop(k, None)
        resp = JSONResponse({"ok": True})
        poner_cookie(resp, request, a)
        return resp

    @app.post("/api/logout")
    def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE)
        return resp

    @app.post("/api/clave")
    def cambiar_clave(datos: CambioClave, request: Request, a: Acceso = Depends(acceso)):
        from .onboarding import poner_clave, verificar_clave
        from .settings import ClienteError
        if a.admin:
            raise HTTPException(400, "La clave de administrador se cambia en el .env del servidor (PANEL_CLAVE)")
        if demo.es_demo(a.cliente):
            raise HTTPException(400, "En la demo no hay contraseña: entrás directo desde el link.")
        if not verificar_clave(datos.actual, (config_cliente(a.cliente).get("panel") or {}).get("clave_hash")):
            raise HTTPException(400, "La contraseña actual no es correcta")
        try:
            poner_clave(a.cliente, datos.nueva)
        except ClienteError as e:
            raise HTTPException(400, str(e))
        resp = JSONResponse({"ok": True})
        poner_cookie(resp, request, a)  # la sesión actual sigue; las demás se cierran
        return resp

    # ------------------------------------------------------------------ páginas y datos

    @app.get("/probar", include_in_schema=False)
    def probar(request: Request, origen: str = ""):
        """Link fijo de la demo pública: cada visita abre una demo nueva de 7 días y entra directo."""
        if not demo.habilitada():
            raise HTTPException(404, "No encontrado")
        origen = origen.strip().lower()
        if not (1 <= len(origen) <= 30 and all(ch.isalnum() or ch == "-" for ch in origen)):
            origen = "web"
        ahora, ip = time.time(), ip_cliente(request)
        cola = probadas[ip]
        while cola and cola[0] < ahora - 3600:
            cola.popleft()
        if len(cola) >= int(env("DEMO_MAX_IP_HORA", "3") or 3):
            raise HTTPException(429, "Ya abriste varias demos hace un rato. Probá de nuevo más tarde.")
        try:
            slug = demo.crear(origen)
        except demo.DemoError as e:
            raise HTTPException(429, str(e))
        cola.append(ahora)
        resp = RedirectResponse("/", status_code=303)
        poner_cookie(resp, request, Acceso(admin=False, cliente=slug, usuario=slug))
        return resp

    @app.get("/", include_in_schema=False)
    def inicio(request: Request):
        if sesion(request) is None:
            return RedirectResponse("/probar" if demo.habilitada() else "/login", status_code=303)
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/yo")
    def yo(a: Acceso = Depends(acceso)):
        def info(s: str) -> dict:
            e = cuentas.estado(s)
            return {"slug": s, "nombre": config_cliente(s).get("nombre", s), "estado": e.estado,
                    "estado_texto": e.texto(), "pagado_hasta": e.pagado_hasta.isoformat() if e.pagado_hasta else None,
                    "dias_restantes": e.dias_restantes, "por_vencer": e.por_vencer}
        lista = clientes() if a.admin else [a.cliente]
        info_demo = None
        if not a.admin and demo.es_demo(a.cliente):
            info_demo = {"vence": (config_cliente(a.cliente).get("demo") or {}).get("vence"),
                         "contacto": env("DEMO_CONTACTO", "https://ig.me/m/obelisco.software")}
        return {"admin": a.admin, "usuario": a.usuario, "local": modo_local(), "cliente": a.cliente or cliente(),
                "clientes": [info(s) for s in lista], "demo": info_demo}

    @app.get("/api/visita")
    def visita(cliente_: str = Query("", alias="cliente"), a: Acceso = Depends(acceso)):
        """Registra la visita de este usuario y devuelve desde cuándo contar los clientes nuevos.
        Se guarda en la cuenta (no en el navegador): es igual en el celular y en la compu."""
        slug = slug_de(a, cliente_)
        usuario = ("admin:" if a.admin else "") + (a.usuario or "admin")
        return {"desde": db(slug).registrar_visita(usuario)}

    @app.get("/api/resumen")
    def resumen(cliente_: str = Query("", alias="cliente"), a: Acceso = Depends(acceso)):
        slug = slug_de(a, cliente_)
        base = db(slug)
        c = base.conn
        cfg = config_cliente(slug)
        productos = {p["id"]: {"nombre": p["nombre"], "tipo": p.get("tipo", "")} for p in catalogo(slug)["productos"]}
        datos = {
            "cliente": {"slug": slug, "nombre": cfg.get("nombre", slug), "plan": cfg.get("plan", "")},
            "estados": base.conteo_por_estado(),
            "listos": c.execute("SELECT count(*) FROM clientes_listos").fetchone()[0],
            "nuevos_7_dias": c.execute("SELECT count(*) FROM leads WHERE estado='calificado' "
                                       "AND creado >= datetime('now', '-7 days')").fetchone()[0],
            "mes": {"calificados": base.calificados_mes(),
                    "limite": int((cfg.get("limites") or {}).get("prospectos_mes") or 0)},
            "rubros": [r[0] for r in c.execute("SELECT DISTINCT rubro FROM leads WHERE rubro IS NOT NULL ORDER BY 1")],
            "zonas": [r[0] for r in c.execute("SELECT DISTINCT zona FROM leads WHERE zona IS NOT NULL ORDER BY 1")],
            "productos": productos,
            "estados_posibles": list(ESTADOS),
        }
        if a.admin:
            uso = base.uso_mes()
            datos["uso_mes"] = {"detalle": uso, "costo_usd": round(sum(u["costo_usd"] for u in uso.values()), 3)}
        return datos

    @app.get("/api/leads")
    def listar(cliente_: str = Query("", alias="cliente"), estado: str = "listos", rubro: str = "", zona: str = "",
               producto: str = "", canal: str = "", minimo: int = 0, q: str = "", orden: str = "puntaje",
               limite: int = Query(100, ge=1, le=500), desde: int = Query(0, ge=0), creado_desde: str = "",
               a: Acceso = Depends(acceso)):
        sql, args = _filtros(estado, rubro, zona, producto, canal, minimo, q, creado_desde)
        c = db(slug_de(a, cliente_)).conn
        total = c.execute(f"SELECT count(*) FROM leads{sql}", args).fetchone()[0]
        filas = c.execute(f"SELECT {', '.join(CAMPOS_LISTA)} FROM leads{sql} "
                          f"ORDER BY {ORDENES.get(orden, ORDENES['puntaje'])} LIMIT ? OFFSET ?",
                          [*args, limite, desde]).fetchall()
        return {"total": total, "leads": [dict(f) for f in filas]}

    @app.get("/api/leads/{lead_id}")
    def ficha(lead_id: int, cliente_: str = Query("", alias="cliente"), a: Acceso = Depends(acceso)):
        lead = db(slug_de(a, cliente_)).lead(lead_id)
        if not lead:
            raise HTTPException(404, "No existe")
        lead.pop("texto_web", None)
        return lead

    @app.post("/api/leads/{lead_id}/accion")
    def accion(lead_id: int, datos: Accion, a: Acceso = Depends(acceso)):
        """Lo que hace el usuario sobre un prospecto. "No me sirve" y "Buen cliente" calibran a la IA."""
        if datos.accion not in ACCIONES:
            raise HTTPException(400, "Acción desconocida")
        base = db(slug_de(a, datos.cliente))
        lead = base.lead(lead_id)
        if not lead:
            raise HTTPException(404, "No existe")
        texto = " ".join(datos.texto.split())[:500]
        cambios: dict = {}
        if datos.accion == "no_sirve":
            cambios = {"feedback": "malo", "feedback_motivo": texto or None, "feedback_fecha": now(),
                       "estado": "descartado", "error": "Lo descartaste vos" + (f": {texto}" if texto else "")}
        elif datos.accion == "sirve":
            cambios = {"feedback": "bueno", "feedback_motivo": texto or None, "feedback_fecha": now()}
        elif datos.accion == "contactado":
            cambios = {"contactado": lead.get("contactado") or now(), "resultado": texto or "contactado a mano"}
        elif datos.accion == "nota":
            cambios = {"notas": texto or None}
        elif datos.accion == "deshacer":  # vuelve a "listo para contactar"
            cambios = {"feedback": None, "feedback_motivo": None, "feedback_fecha": None,
                       "contactado": None, "resultado": None}
            if lead["estado"] == "descartado" and lead.get("feedback") == "malo" and lead.get("puntaje") is not None:
                cambios.update(estado="calificado", error=None)
        base.actualizar(lead_id, **cambios)
        nuevo = base.lead(lead_id)
        nuevo.pop("texto_web", None)
        return nuevo

    @app.get("/exportar.csv")
    def exportar(cliente_: str = Query("", alias="cliente"), estado: str = "listos", rubro: str = "",
                 zona: str = "", producto: str = "", canal: str = "", minimo: int = 0, q: str = "",
                 orden: str = "puntaje", creado_desde: str = "", a: Acceso = Depends(acceso)):
        slug = slug_de(a, cliente_)
        sql, args = _filtros(estado, rubro, zona, producto, canal, minimo, q, creado_desde)
        filas = db(slug).conn.execute(f"SELECT * FROM leads{sql} ORDER BY {ORDENES.get(orden, ORDENES['puntaje'])}",
                                      args).fetchall()
        buf = io.StringIO()
        buf.write("﻿")  # para que Excel lea bien los acentos
        w = csv.DictWriter(buf, fieldnames=CAMPOS_CSV, extrasaction="ignore")
        w.writeheader()
        for f in filas:
            d = _decode(f)
            w.writerow({k: seguridad.celda_csv(", ".join(map(str, d[k])) if isinstance(d.get(k), list) else d.get(k))
                        for k in CAMPOS_CSV})
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="prospectos_{slug}.csv"'})

    # ------------------------------------------------------------------ buscar clientes (botón)

    @app.get("/api/busqueda/opciones")
    def opciones_busqueda(cliente_: str = Query("", alias="cliente"), a: Acceso = Depends(acceso)):
        slug = slug_de(a, cliente_)
        base = db(slug)
        rubros = [c.get("rubro") for c in (campanas(slug).get("campanas") or []) if c.get("rubro")]
        for p in catalogo(slug).get("productos", []):
            rubros += [r for r in p.get("ideal_para", []) if len(r) < 40]
        zs = []
        for k, z in zonas(slug).items():
            partidos: dict[str, list[str]] = {}
            for pt in z["puntos"]:
                partidos.setdefault(pt.partido, []).append(pt.nombre)
            zs.append({"clave": k, "nombre": z["nombre"], "total": len(z["puntos"]),
                       "partidos": [{"nombre": n, "barrios": b} for n, b in partidos.items()]})
        return {"rubros": list(dict.fromkeys(rubros)), "zonas": zs, "cantidades": list(busquedas.CANTIDADES),
                "max_barrios": busquedas.MAX_BARRIOS,
                "cupo_mes": pipeline.cupo_mes(base, slug), "hoy": busquedas.hechas_hoy(base),
                "max_por_dia": None if a.admin else busquedas.max_por_dia()}

    @app.post("/api/busqueda", status_code=202)
    def nueva_busqueda(datos: NuevaBusqueda, a: Acceso = Depends(acceso)):
        slug = slug_de(a, datos.cliente)
        if demo.es_demo(slug):  # la demo nunca sale a internet ni gasta: búsqueda de ejemplo
            if datos.cantidad not in busquedas.CANTIDADES:
                raise HTTPException(409, "Cantidad inválida.")
            try:
                barrios = [p.nombre for p in busquedas.puntos_de(datos.zona, slug)][:busquedas.MAX_BARRIOS]
                return {"id": demo.simular_busqueda(slug, datos.rubro, datos.zona, datos.cantidad, barrios)}
            except (busquedas.BusquedaError, ValueError) as e:
                raise HTTPException(409, str(e))
        if demo.habilitada():  # en el servidor de demos no se hacen búsquedas reales
            raise HTTPException(409, "Las búsquedas reales están apagadas en este servidor.")
        try:
            bid = busquedas.iniciar(slug, datos.rubro, datos.zona, datos.cantidad, admin=a.admin)
        except busquedas.BusquedaError as e:
            raise HTTPException(409, str(e))
        return {"id": bid}

    @app.get("/api/busqueda/estado")
    def estado_busqueda(cliente_: str = Query("", alias="cliente"), a: Acceso = Depends(acceso)):
        base = db(slug_de(a, cliente_))
        return {"actual": busquedas.ultima(base), "historial": busquedas.historial(base, 8)}

    return app


def _filtros(estado: str, rubro: str, zona: str, producto: str, canal: str, minimo: int,
             q: str, creado_desde: str = "") -> tuple[str, list]:
    cond, args = [], []
    if creado_desde:
        cond.append("creado > ?")
        args.append(_utc(creado_desde))
    if estado == "listos":
        cond.append("estado = 'calificado' AND contactado IS NULL")
    elif estado == "contactados":
        cond.append("contactado IS NOT NULL")
    elif estado in ESTADOS:
        cond.append("estado = ?")
        args.append(estado)
    for col, valor in (("rubro", rubro), ("zona", zona), ("producto", producto), ("canal", canal)):
        if valor:
            cond.append(f"{col} = ?")
            args.append(valor)
    if minimo:
        cond.append("puntaje >= ?")
        args.append(minimo)
    if q.strip():
        cond.append("(nombre LIKE ? OR direccion LIKE ? OR instagram LIKE ? OR email LIKE ? OR observacion LIKE ?)")
        args += [f"%{q.strip()}%"] * 5
    return (" WHERE " + " AND ".join(cond)) if cond else "", args


def _utc(fecha: str) -> str:
    """Fecha del navegador (ISO con Z) al formato en que se guarda `creado` (UTC, +00:00)."""
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(fecha.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return fecha


def servir(host: str = "127.0.0.1", puerto: int = 8000) -> None:
    import uvicorn
    uvicorn.run(crear_app(), host=host, port=puerto, log_level="warning")
