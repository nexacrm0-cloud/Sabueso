"""Línea de comandos de Sabueso: encuentra y califica clientes. No envía mensajes."""
from __future__ import annotations

import csv
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from . import ai, apify, canales, pipeline
from .db import DB, ESTADOS
from .places import PlacesError
from .settings import ClienteError, cliente, clientes, config_cliente, env, usar_cliente, zonas

app = typer.Typer(help="Sabueso: encuentra negocios, los investiga y califica para qué producto sirven.",
                  no_args_is_help=True, add_completion=False)
app_cliente = typer.Typer(help="Clientes de Sabueso: alta, lista, uso y clave del panel.", no_args_is_help=True)
app.add_typer(app_cliente, name="cliente")
console = Console()


@app.callback()
def principal(cliente_: Optional[str] = typer.Option(
        None, "--cliente", "-c", help="Cuenta para la que trabaja (por defecto SABUESO_CLIENTE del .env)")):
    """Sabueso: encuentra negocios, los investiga y califica para qué producto sirven."""
    if cliente_:
        try:
            usar_cliente(cliente_)
        except ClienteError as e:
            console.print(f"[red]{e}[/]")
            raise typer.Exit(1)


def _db() -> DB:
    return DB()


# --------------------------------------------------------------------------- búsqueda

@app.command("zonas")
def cmd_zonas():
    """Muestra las zonas y barrios configurados (config/zonas.yaml)."""
    for key, z in zonas().items():
        barrios = ", ".join(p.nombre for p in z["puntos"])
        console.print(f"[bold]{key}[/] ({z['nombre']}): {barrios}")
    console.print("\nUsá --zona con la clave (sur, capital, oeste, norte), 'todas' o el nombre de un barrio.")


@app.command("buscar")
def cmd_buscar(
    rubro: str = typer.Argument(..., help='Ej: "restaurante", "inmobiliaria", "centro de estética"'),
    zona: str = typer.Option("sur", "--zona", "-z", help="sur, capital, oeste, norte, todas, un partido o un barrio"),
    max_por_barrio: int = typer.Option(20, "--max", "-m", help="Máximo de resultados por barrio"),
    max_barrios: int = typer.Option(0, "--max-barrios", help="Recorrer como mucho N barrios, rotando (0 = todos)"),
):
    """Busca negocios en Google Maps y los guarda como leads nuevos."""
    try:
        n = pipeline.buscar(_db(), rubro, zona, max_por_barrio, lambda m: console.print(f"  {m}"), max_barrios)
    except (PlacesError, ValueError) as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    console.print(f"[green]{n} leads nuevos[/] para '{rubro}' en {zona}.")


@app.command("investigar")
def cmd_investigar(limite: int = typer.Option(50, "--limite", "-l"),
                   hilos: int = typer.Option(4, "--hilos", help="Webs en paralelo")):
    """Revisa la web de los leads nuevos (email, Instagram, WhatsApp, señales) y trae su perfil de Instagram."""
    db = _db()
    leads = db.leads(["nuevo"], limite=limite)
    if not leads:
        console.print("No hay leads nuevos para investigar.")
    conteo: dict[str, int] = {}

    def trabajo(lead: dict) -> str:
        return pipeline.investigar_lead(DB(db.path), lead)  # una conexión SQLite por hilo

    with ThreadPoolExecutor(max_workers=hilos) as ex:
        futs = {ex.submit(trabajo, lead): lead for lead in leads}
        for f in as_completed(futs):
            lead = futs[f]
            try:
                estado = f.result()
            except Exception as e:  # noqa: BLE001
                db.actualizar(lead["id"], estado="error", error=str(e)[:300])
                estado = "error"
            conteo[estado] = conteo.get(estado, 0) + 1
            color = {"investigado": "green", "sin_contacto": "yellow"}.get(estado, "red")
            canales_ok = ", ".join(canales.disponibles(db.lead(lead["id"]) or {})) or "-"
            console.print(f"  [{color}]{estado:13}[/] {lead['nombre']}  [dim]({canales_ok})[/]")
    if conteo:
        console.print(f"Listo: {conteo}")
    limite_ig = int(env("INSTAGRAM_MAX_PERFILES", "30"))
    if apify.configurado() and limite_ig > 0:
        cmd_instagram(limite_ig)


@app.command("instagram")
def cmd_instagram(limite: int = typer.Option(30, "--limite", "-l", help="Máximo de perfiles a consultar")):
    """Trae el perfil de Instagram (bio, seguidores, WhatsApp) de los leads que tienen cuenta."""
    try:
        n = pipeline.enriquecer_instagram(_db(), limite, lambda m: console.print(f"  {m}"))
    except PlacesError as e:
        console.print(f"[yellow]Instagram: {e}[/]")
        return
    if n:
        console.print(f"  [green]{n} perfiles de Instagram agregados.[/]")


@app.command("calificar")
def cmd_calificar(limite: int = typer.Option(20, "--limite", "-l"),
                  hilos: int = typer.Option(4, "--hilos", help="Leads evaluados en paralelo")):
    """La IA califica cada lead investigado: puntaje, producto, canal sugerido y motivo."""
    db = _db()
    cupo = pipeline.cupo_mes(db)
    if cupo == 0:
        console.print("[yellow]Este cliente ya usó todos los prospectos del mes de su plan.[/]")
        return
    leads = db.leads(["investigado"], limite=limite if cupo is None else min(limite, cupo))
    if not leads:
        console.print("No hay leads investigados pendientes de calificar.")
        return
    console.print(f"Calificando {len(leads)} leads (puede tardar ~1 minuto por lead)...")

    def trabajo(lead: dict) -> ai.Evaluacion:
        return pipeline.calificar_lead(DB(db.path), lead)

    with ThreadPoolExecutor(max_workers=hilos) as ex:
        futs = {ex.submit(trabajo, lead): lead for lead in leads}
        for f in as_completed(futs):
            lead = futs[f]
            try:
                ev = f.result()
            except ai.IAError as e:
                console.print(f"  [red]error[/] {lead['nombre']}: {e}")
                if "API_KEY" in str(e) or "Límite" in str(e):
                    for otro in futs:
                        otro.cancel()
                    raise typer.Exit(1)
                continue
            tag = "[green]calificado[/]" if ev.encaja else "[dim]descartado[/]"
            console.print(f"  {tag} {ev.puntaje:3d} {lead['nombre']} -> {ev.producto} por {ev.canal}")
    console.print("Mirá los clientes listos con [bold]sabueso listos[/].")


@app.command("correr")
def cmd_correr(
    rubro: str = typer.Argument(...),
    zona: str = typer.Option("sur", "--zona", "-z"),
    max_por_barrio: int = typer.Option(20, "--max", "-m"),
    limite: int = typer.Option(30, "--limite", "-l", help="Máximo de leads a investigar y calificar"),
    max_barrios: int = typer.Option(0, "--max-barrios", help="Recorrer como mucho N barrios, rotando (0 = todos)"),
):
    """Buscar + investigar + calificar, todo junto."""
    cmd_buscar(rubro, zona, max_por_barrio, max_barrios)
    cmd_investigar(limite, 4)
    cmd_calificar(limite, 4)


@app.command("auto")
def cmd_auto(dia: Optional[str] = typer.Option(None, "--dia", help="Correr las campañas de otro día (ej. lunes)"),
             todos: bool = typer.Option(False, "--todos", help="Correr para todos los clientes, uno por uno")):
    """Corrida diaria automática con las campañas del cliente (campanas.yaml). Para cron."""
    from . import auto
    if dia and dia not in auto.DIAS:
        console.print(f"[red]Día inválido. Opciones: {', '.join(auto.DIAS)}[/]")
        raise typer.Exit(1)
    from . import cuentas
    for slug in (clientes() if todos else [cliente()]):
        usar_cliente(slug)
        if todos:
            console.rule(f"[bold]{slug}")
        estado = cuentas.estado(slug)
        if not estado.activo:
            console.print(f"[yellow]{slug}: cuenta {estado.texto()}. No se busca para este cliente.[/]")
            continue
        try:
            auto.correr(dia=dia, log=console.print)
        except Exception as e:  # noqa: BLE001 - un cliente con problemas no frena a los demás
            console.print(f"[red]{slug}: {e}[/]")


# --------------------------------------------------------------------------- clientes

@app_cliente.command("nuevo")
def cmd_cliente_nuevo(
    slug: str = typer.Argument(..., help="Identificador en minúsculas, ej. distribuidora-perez"),
    nombre: str = typer.Option(..., "--nombre", "-n", help="Nombre del negocio del cliente"),
    web: Optional[str] = typer.Option(None, "--web", help="Su web: la IA arma el catálogo leyéndola"),
    descripcion: Optional[str] = typer.Option(None, "--descripcion", "-d", help="Qué vende y a quién, en sus palabras"),
    plan: str = typer.Option("demo", "--plan", help="demo (20/mes), basico (300), pro (1000), completo (3000)"),
    zona: str = typer.Option("sur", "--zona", "-z", help="Zona por defecto de sus campañas"),
    meses: int = typer.Option(0, "--meses", help="Meses de abono pagados desde hoy (0 = sin vencimiento)"),
):
    """Da de alta un cliente. Con --web o --descripcion la IA arma su catálogo y sus campañas."""
    from . import onboarding
    cat = None
    try:
        if web or descripcion:
            texto = ""
            if web:
                console.print(f"Leyendo {web}...")
                texto = onboarding.info_de_la_web(web)
            console.print("La IA está armando el catálogo (puede tardar 1 minuto)...")
            cat = onboarding.generar_catalogo(nombre, texto, descripcion or "")
        onboarding.crear_cliente(slug, nombre, plan, zona, cat)
        if meses > 0:
            from . import cuentas
            hasta = cuentas.registrar_pago(slug, meses)
            console.print(f"Abono pagado hasta el {hasta:%d/%m/%Y}.")
    except (ClienteError, ai.IAError) as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    console.print(f"[green]Cliente '{slug}' creado[/] en clientes/{slug}/")
    if cat:
        for p in cat.productos:
            console.print(f"  • [bold]{p.nombre}[/] ({p.id}): {', '.join(p.ideal_para[:4])}")
        console.print(f"  Campañas: {', '.join(cat.rubros_a_buscar)} en {zona}")
    console.print(f"Revisá clientes/{slug}/catalogo.yaml y campanas.yaml, y poné la clave del panel con:\n"
                  f"  sabueso cliente clave {slug}")


@app_cliente.command("lista")
def cmd_cliente_lista():
    """Clientes, plan y uso del mes."""
    from . import cuentas
    t = Table("Cliente", "Nombre", "Plan", "Cuenta", "Prospectos del mes", "Listos", "Costo del mes", "Panel")
    for slug in clientes():
        cfg = config_cliente(slug)
        est = cuentas.estado(slug)
        color = "red" if not est.activo else ("yellow" if est.por_vencer else "green")
        db = DB(_ruta(slug))
        limite = int((cfg.get("limites") or {}).get("prospectos_mes") or 0)
        costo = sum(u["costo_usd"] for u in db.uso_mes().values())
        t.add_row(slug, cfg.get("nombre", ""), cfg.get("plan", ""), f"[{color}]{est.texto()}[/]",
                  f"{db.calificados_mes()}/{limite or '∞'}", str(len(db.listos())), f"USD {costo:.2f}",
                  "✓" if (cfg.get("panel") or {}).get("clave_hash") else "sin clave")
    console.print(t)


@app_cliente.command("uso")
def cmd_cliente_uso(mes: Optional[str] = typer.Option(None, "--mes", help="AAAA-MM (por defecto el actual)")):
    """Detalle de uso y costo del mes del cliente activo (--cliente)."""
    db = _db()
    uso = db.uso_mes(mes)
    t = Table("Concepto", "Cantidad", "Costo USD")
    nombres = {"maps": "Negocios de Google Maps", "instagram": "Perfiles de Instagram", "ia": "Calificaciones con IA"}
    for tipo, d in uso.items():
        t.add_row(nombres.get(tipo, tipo), str(d["cantidad"]), f"{d['costo_usd']:.3f}")
    t.add_row("[bold]Total[/]", "", f"[bold]{sum(d['costo_usd'] for d in uso.values()):.3f}[/]")
    console.print(f"Cliente [bold]{cliente()}[/] · {mes or 'este mes'} · calificados: {db.calificados_mes(mes)}")
    console.print(t)


@app_cliente.command("clave")
def cmd_cliente_clave(slug: str = typer.Argument(...),
                      clave: str = typer.Option(..., prompt="Clave nueva del panel", hide_input=True,
                                                confirmation_prompt=True)):
    """Pone o cambia la clave con la que el cliente entra al panel."""
    from . import onboarding
    try:
        onboarding.poner_clave(slug, clave)
    except (ClienteError, FileNotFoundError) as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    usuario = (config_cliente(slug).get("panel") or {}).get("usuario", slug)
    console.print(f"[green]Listo.[/] El cliente entra al panel con usuario [bold]{usuario}[/] y esa clave.")


@app_cliente.command("suspender")
def cmd_cliente_suspender(slug: str = typer.Argument(...),
                          motivo: str = typer.Option("", "--motivo", "-m", help="Para vos, ej. 'falta de pago'")):
    """Suspende un cliente: Sabueso deja de buscar para él y no puede entrar al panel."""
    from . import cuentas
    _existe(slug)
    cuentas.suspender(slug, motivo)
    console.print(f"[yellow]{slug} suspendido.[/] Para reactivarlo: sabueso cliente reactivar {slug} "
                  f"(o registrá un pago: sabueso cliente pago {slug})")


@app_cliente.command("reactivar")
def cmd_cliente_reactivar(slug: str = typer.Argument(...)):
    """Reactiva un cliente suspendido (no cambia la fecha del abono)."""
    from . import cuentas
    _existe(slug)
    cuentas.reactivar(slug)
    est = cuentas.estado(slug)
    console.print(f"[green]{slug} reactivado.[/] Cuenta: {est.texto()}")
    if est.estado == "vencido":
        console.print(f"[yellow]Ojo: el abono sigue vencido. Registrá el pago con: sabueso cliente pago {slug}[/]")


@app_cliente.command("pago")
def cmd_cliente_pago(slug: str = typer.Argument(...),
                     meses: int = typer.Option(1, "--meses", help="Meses que pagó"),
                     hasta: Optional[str] = typer.Option(None, "--hasta", help="O una fecha exacta: AAAA-MM-DD")):
    """Registra un pago: extiende el abono (y reactiva al cliente si estaba suspendido o vencido)."""
    from datetime import date
    from . import cuentas
    _existe(slug)
    try:
        fecha = cuentas.registrar_pago(slug, meses, date.fromisoformat(hasta) if hasta else None)
    except (ValueError, ClienteError) as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    console.print(f"[green]Pago registrado.[/] {slug} tiene el abono hasta el {fecha:%d/%m/%Y}.")


def _existe(slug: str) -> None:
    if slug not in clientes():
        console.print(f"[red]No existe el cliente '{slug}'. Clientes: {', '.join(clientes())}[/]")
        raise typer.Exit(1)


def _ruta(slug: str):
    from .settings import db_path
    return db_path(slug)


# --------------------------------------------------------------------------- consulta y entrega

@app.command("listos")
def cmd_listos(limite: int = typer.Option(30, "--limite", "-l")):
    """Clientes calificados y todavía no contactados: lo que va a usar el agente de mensajes."""
    filas = _db().listos(limite)
    if not filas:
        console.print("No hay clientes listos todavía.")
        return
    for l in filas:
        contacto = " · ".join(x for x in (l.get("email"), l.get("whatsapp") and f"wa:{l['whatsapp']}",
                                          l.get("instagram") and f"@{l['instagram']}") if x)
        console.print(f"[bold]#{l['id']} {l['nombre']}[/] ({l.get('zona')}) · [green]{l['puntaje']}[/] · "
                      f"{l['producto']} por {l['canal']}\n  {contacto}\n  [dim]{l.get('observacion') or ''}[/]")


@app.command("exportar")
def cmd_exportar(archivo: Path = typer.Argument(Path("data/clientes_listos.csv"), help=".csv o .json"),
                 todos: bool = typer.Option(False, "--todos", help="Incluir también los ya contactados")):
    """Exporta los clientes listos a CSV o JSON."""
    db = _db()
    filas = db.leads(["calificado"], orden="puntaje DESC") if todos else db.listos()
    campos = ["id", "nombre", "rubro", "zona", "producto", "puntaje", "canal", "email", "whatsapp", "instagram",
              "telefono", "web", "maps_url", "rating", "resenas", "motivo", "observacion", "senales"]
    archivo.parent.mkdir(parents=True, exist_ok=True)
    if archivo.suffix.lower() == ".json":
        archivo.write_text(json.dumps([{k: f.get(k) for k in campos} for f in filas], ensure_ascii=False,
                                      indent=2), encoding="utf-8")
    else:
        with archivo.open("w", newline="", encoding="utf-8-sig") as fh:  # utf-8-sig: Excel lee bien los acentos
            w = csv.DictWriter(fh, fieldnames=campos)
            w.writeheader()
            for f in filas:
                w.writerow({k: (", ".join(f[k]) if isinstance(f.get(k), list) else f.get(k)) for k in campos})
    console.print(f"[green]{len(filas)} clientes exportados a {archivo}[/]")


@app.command("leads")
def cmd_leads(estado: Optional[str] = typer.Option(None, "--estado", "-e", help=", ".join(ESTADOS)),
              limite: int = typer.Option(50, "--limite", "-l")):
    """Lista los leads guardados."""
    db = _db()
    filas = db.leads([estado] if estado else None, limite=limite, orden="actualizado DESC")
    t = Table("#", "Nombre", "Zona", "Estado", "Pts", "Producto", "Canal", "Contacto")
    for l in filas:
        contacto = (l.get("email") or (l.get("whatsapp") and f"wa:{l['whatsapp']}")
                    or (l.get("instagram") and f"@{l['instagram']}") or l.get("telefono") or "")
        t.add_row(str(l["id"]), l["nombre"][:35], l.get("zona") or "", l["estado"],
                  str(l.get("puntaje") or ""), l.get("producto") or "", l.get("canal") or "", contacto)
    console.print(t)
    console.print(db.conteo_por_estado())


@app.command("panel")
def cmd_panel(host: str = typer.Option("127.0.0.1", "--host", help="0.0.0.0 para abrirlo desde otras compus"),
              puerto: int = typer.Option(8000, "--puerto", "-p")):
    """Panel web para ver y filtrar los clientes encontrados."""
    from . import demo, panel
    # el servidor de demos no tiene admin: ahí el panel solo deja entrar por /probar (ver demo.py)
    if host not in ("127.0.0.1", "localhost") and not env("PANEL_CLAVE") and not demo.habilitada():
        console.print("[red]Para abrir el panel fuera de esta compu poné PANEL_USUARIO y PANEL_CLAVE en .env.[/]")
        raise typer.Exit(1)
    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{puerto}"
    console.print(f"Panel de Sabueso en [bold]{url}[/]  (Ctrl+C para cerrar)")
    panel.servir(host, puerto)


@app.command("ia")
def cmd_ia():
    """Prueba la conexión con el modelo de IA configurado en .env."""
    try:
        prov = ai.proveedor()
        if prov is None:
            console.print(f"Proveedor: Claude (Anthropic), modelo {env('SABUESO_MODEL', ai.DEFAULT_MODEL)}")
            return
        console.print(f"Proveedor: {prov.nombre}  Modelo: {prov.modelo or '(falta)'}")
        texto, segundos = ai.probar(prov)
    except ai.IAError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    console.print(f"[green]Funciona[/] ({segundos:.1f} s): {texto[:80]!r}")


if __name__ == "__main__":
    app()
