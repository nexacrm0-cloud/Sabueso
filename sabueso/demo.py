"""Demo pública de Sabueso: el link fijo `/probar`.

Se prende con SABUESO_DEMO=1 (un panel aparte, solo para demos, sin claves de Apify ni de IA).
Cada visita a `/probar` crea un cliente nuevo `demo-<hex>` copiando `demo/plantilla/` (un negocio de
ejemplo, «Insumos Gastro Sur») con prospectos INVENTADOS de `demo/prospectos.json`, y entra directo,
sin usuario ni clave. La demo dura DIAS días y después se borra sola.

En la demo nada sale a internet ni gasta plata:
- «Buscar clientes» se simula: muestra las mismas etapas que una búsqueda real y agrega negocios de
  ejemplo del rubro y la zona que se eligieron.
- Los negocios no tienen WhatsApp, Instagram, mail ni web reales (son de ejemplo).
"""
from __future__ import annotations

import json
import random
import secrets
import shutil
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import settings
from .db import DB, now

DIAS = 7
DEMO_DIR = settings.ROOT / "demo"
PREFIJO = "demo-"
_lock = threading.Lock()


class DemoError(RuntimeError):
    pass


def habilitada() -> bool:
    return settings.env("SABUESO_DEMO", "0") == "1"


def limite_diario() -> int:
    return int(settings.env("DEMO_MAX_DIA", "40") or 40)


def es_demo(slug: str | None) -> bool:
    return bool(slug) and slug.startswith(PREFIJO) and bool(settings.config_cliente(slug).get("demo"))


def _dir_clientes() -> Path:
    return settings.CLIENTES_DIR  # leído en cada llamada (los tests lo cambian)


def demos() -> list[str]:
    return [s for s in settings.clientes() if s.startswith(PREFIJO)]


def creadas_hoy(ahora: datetime | None = None) -> int:
    ahora = ahora or datetime.now(timezone.utc)
    n = 0
    for s in demos():
        creado = (settings.config_cliente(s).get("demo") or {}).get("creado")
        try:
            if creado and ahora - datetime.fromisoformat(creado) < timedelta(hours=24):
                n += 1
        except ValueError:
            pass
    return n


def _etiqueta(origen: str) -> str:
    return origen.replace("-", " ").strip().capitalize() or "Web"


def crear(origen: str = "web", hoy: date | None = None) -> str:
    """Crea una demo nueva y devuelve su slug."""
    with _lock:
        if creadas_hoy() >= limite_diario():
            raise DemoError("Hoy se abrieron muchas demos. Escribinos y te la activamos al toque.")
        hoy = hoy or date.today()
        slug = PREFIJO + secrets.token_hex(4)
        destino = _dir_clientes() / slug
        shutil.copytree(DEMO_DIR / "plantilla", destino)
        settings.guardar_yaml(destino / "cliente.yaml", {
            "nombre": f"Prospecto · {_etiqueta(origen)}",
            "plan": "demo",
            "limites": {"prospectos_mes": 60},
            "pagado_hasta": (hoy + timedelta(days=DIAS)).isoformat(),
            "estado": "activo",
            "demo": {"creado": now(), "origen": origen, "vence": (hoy + timedelta(days=DIAS)).isoformat()},
        }, "# Demo pública de Sabueso: se borra sola al vencer (sabueso/demo.py).\n")
    settings.data_dir(slug).mkdir(parents=True, exist_ok=True)
    db = DB(settings.db_path(slug))
    for i, p in enumerate(json.loads((DEMO_DIR / "prospectos.json").read_text(encoding="utf-8"))):
        _insertar(db, f"demo-{i}", p)
    return slug


def _insertar(db: DB, place_id: str, p: dict) -> None:
    db.insertar_lead(place_id=place_id, nombre=p["nombre"], rubro=p["rubro"], zona=p["zona"],
                     direccion=f"{p['zona']} (dirección de ejemplo)", rating=p.get("rating"),
                     resenas=p.get("resenas"))
    lid = db.conn.execute("SELECT id FROM leads WHERE place_id = ?", (place_id,)).fetchone()[0]
    cambios = {"estado": p["estado"], "puntaje": p.get("puntaje"), "producto": p.get("producto"),
               "canal": p.get("canal"), "motivo": p.get("motivo"), "observacion": p.get("observacion"),
               "puntaje_detalle": p.get("detalle"), "senales": p.get("senales") or [],
               "calificado_en": now() if p["estado"] == "calificado" else None}
    if p.get("resenas_recientes"):
        cambios["maps_info"] = {"resenas_recientes": p["resenas_recientes"]}
    if p.get("contactado"):
        cambios.update(contactado=now(), resultado=p.get("resultado"))
    if p["estado"] == "descartado":
        cambios["error"] = p.get("motivo")
    db.actualizar(lid, **cambios)


def vencidas(hoy: date | None = None) -> list[str]:
    hoy = hoy or date.today()
    out = []
    for s in demos():
        vence = (settings.config_cliente(s).get("demo") or {}).get("vence")
        try:
            if vence and date.fromisoformat(str(vence)) <= hoy:
                out.append(s)
        except ValueError:
            pass
    return out


def limpiar(hoy: date | None = None) -> list[str]:
    """Borra las demos vencidas (solo carpetas `demo-*` marcadas como demo)."""
    borradas = []
    for s in vencidas(hoy):
        carpeta = _dir_clientes() / s
        if carpeta.is_dir() and carpeta.parent == _dir_clientes():
            shutil.rmtree(carpeta, ignore_errors=True)
            borradas.append(s)
    return borradas


def limpiar_cada_hora() -> None:
    def ciclo():
        while True:
            try:
                limpiar()
            except Exception:  # noqa: BLE001 - la limpieza nunca tiene que tirar el panel
                pass
            time.sleep(3600)
    threading.Thread(target=ciclo, daemon=True).start()


# --------------------------------------------------------------------------- búsqueda simulada

NOMBRES = ["Don Pepe", "La Esquina", "El Buen Sabor", "Los Amigos", "San Martín", "La Estación", "Del Barrio",
           "El Molino", "La Plaza", "Doña Rosa", "El Puente", "Central", "Las Flores", "Del Sur", "La Rueda"]
OBS = [
    "En las reseñas se quejan de que a la tarde ya no queda stock: ofrecerle la entrega en 24 hs sin mínimo.",
    "Toma los pedidos solo por WhatsApp y responde tarde según las reseñas: buen momento para escribirle.",
    "Abrió hace poco y todavía no tiene proveedor fijo (lo dice en su Instagram).",
    "Tiene mucho movimiento los fines de semana: abrir con la primera entrega sin cargo.",
    "Su Instagram muestra que compra en mayorista y carga el auto: ofrecer la entrega en el local.",
]
SENALES = [["hace_delivery", "sin_web"], ["usa_instagram_como_web", "abre_fines_de_semana"],
           ["horario_extendido", "perfil_google_activo"], ["turnos_por_whatsapp", "sin_whatsapp_en_web"]]
CANALES = ["whatsapp", "instagram", "whatsapp", "email"]
ETAPAS = [("buscando", "Buscando negocios en Google Maps…"), ("investigando", "Revisando sus webs…"),
          ("instagram", "Revisando sus Instagram…"), ("calificando", "La IA está calificando cada negocio…")]
PAUSA = 4.0  # segundos por etapa (los tests la bajan)


def simular_busqueda(slug: str, rubro: str, zona: str, cantidad: int, barrios: list[str]) -> int:
    """Igual que una búsqueda real para el panel (tabla `busquedas`), pero con negocios de ejemplo."""
    rubro = " ".join(rubro.split())[:60]
    if len(rubro) < 3:
        from .busquedas import BusquedaError
        raise BusquedaError("Escribí qué tipo de negocio buscar (ej. cafetería, inmobiliaria).")
    db = DB(settings.db_path(slug))
    if db.conn.execute("SELECT 1 FROM busquedas WHERE estado = 'corriendo'").fetchone():
        from .busquedas import BusquedaError
        raise BusquedaError("Ya hay una búsqueda en curso. Esperá a que termine.")
    from .busquedas import BusquedaError, hechas_hoy, max_por_dia
    if hechas_hoy(db) >= max_por_dia():
        raise BusquedaError(f"Llegaste al máximo de {max_por_dia()} búsquedas por día. Seguí mañana.")
    cur = db.conn.execute("INSERT INTO busquedas (rubro, zona, cantidad, estado, etapa, mensaje, inicio) "
                          "VALUES (?, ?, ?, 'corriendo', 'buscando', ?, ?)", (rubro, zona, cantidad, ETAPAS[0][1], now()))
    db.conn.commit()
    bid = cur.lastrowid
    threading.Thread(target=_correr_simulada, args=(slug, bid, rubro, cantidad, barrios or [zona]), daemon=True).start()
    return bid


def _correr_simulada(slug: str, bid: int, rubro: str, cantidad: int, barrios: list[str]) -> None:
    db = DB(settings.db_path(slug))
    rnd = random.Random(f"{slug}{bid}")
    n = max(3, min(8, cantidad // 4))
    encontrados = n * 3

    def guardar(**c):
        sets = ", ".join(f"{k} = ?" for k in c)
        db.conn.execute(f"UPDATE busquedas SET {sets} WHERE id = ?", (*c.values(), bid))
        db.conn.commit()

    try:
        for i, (etapa, msg) in enumerate(ETAPAS):
            guardar(etapa=etapa, mensaje=msg, encontrados=encontrados, investigados=encontrados * i // 3)
            time.sleep(PAUSA)
        titulo = rubro.capitalize()
        for k in range(n):
            nombre = f"{titulo} {rnd.choice(NOMBRES)}"
            pid = f"demo-b{bid}-{k}"
            _insertar(db, pid, {
                "nombre": nombre, "rubro": rubro, "zona": rnd.choice(barrios), "estado": "calificado",
                "puntaje": rnd.randint(62, 93), "producto": rnd.choice(["descartables", "limpieza", "cafe-maquina"]),
                "canal": rnd.choice(CANALES), "rating": round(rnd.uniform(3.9, 4.8), 1), "resenas": rnd.randint(40, 900),
                "senales": rnd.choice(SENALES), "observacion": rnd.choice(OBS),
                "motivo": f"Negocio de ejemplo del rubro «{rubro}»: en la cuenta real, acá va por qué encaja con lo que vendés.",
                "detalle": {"encaje": rnd.randint(28, 38), "necesidad": rnd.randint(12, 27), "tamano": rnd.randint(7, 15),
                            "contacto": rnd.randint(9, 14), "evidencias": ["Dato de ejemplo (en la cuenta real, sale de sus reseñas, su web o su Instagram)"]},
            })
            guardar(calificados=k + 1, investigados=encontrados)
        guardar(estado="listo", etapa="listo", fin=now(), descartados=encontrados - n,
                mensaje=f"Listo: {n} clientes nuevos calificados (son de ejemplo: en tu cuenta, Sabueso busca negocios reales).")
    except Exception as e:  # noqa: BLE001
        guardar(estado="error", etapa="listo", fin=now(), mensaje=f"La búsqueda falló: {e}"[:300])
