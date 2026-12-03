"""Modo automático: la corrida diaria de Sabueso (`sabueso auto`, programada con cron en el servidor).

1. Corre las campañas del día del cliente (clientes/<slug>/campanas.yaml): busca negocios en Google Maps.
2. Investiga su web y su Instagram.
3. La IA los califica. Los que encajan quedan en la vista `clientes_listos` para el agente de mensajes.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo

from . import ai, apify, pipeline
from .db import DB
from .places import PlacesError
from .settings import campanas, cliente, env

Log = Callable[[str], None]
TZ = ZoneInfo("America/Argentina/Buenos_Aires")
DIAS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]


@dataclass
class Resultado:
    cliente: str = ""
    campanas: list[str] = field(default_factory=list)
    nuevos: int = 0
    investigados: int = 0
    perfiles_instagram: int = 0
    calificados: int = 0
    listos: int = 0
    errores: list[str] = field(default_factory=list)


def config() -> dict:
    """campanas.yaml del cliente activo."""
    return campanas()


def campanas_de(dia: str, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or config()
    return [c for c in cfg.get("campanas", []) if str(c.get("dia", "")).lower() in (dia, "todos")]


def hoy() -> str:
    return DIAS[datetime.now(TZ).weekday()]


def correr(db: DB | None = None, dia: str | None = None, log: Log = print) -> Resultado:
    db = db or DB()
    cfg = config()
    res = Resultado(cliente=cliente())
    dia = dia or hoy()
    tope = int((cfg.get("limites") or {}).get("max_leads_por_dia", 40))

    # 1. campañas del día
    for c in campanas_de(dia, cfg):
        etiqueta = f"{c['rubro']} en {c.get('zona', 'sur')}"
        res.campanas.append(etiqueta)
        log(f"Campaña: {etiqueta}")
        try:
            res.nuevos += pipeline.buscar(db, c["rubro"], c.get("zona", "sur"), int(c.get("max", 10)),
                                          lambda m: log(f"  {m}"),
                                          int(c.get("max_barrios", (cfg.get("limites") or {}).get("max_barrios_por_campana", 6))))
        except (PlacesError, ValueError) as e:
            res.errores.append(f"Búsqueda {etiqueta}: {e}")

    # 2. investigar (web) + perfiles de Instagram
    nuevos = db.leads(["nuevo"], limite=tope)
    with ThreadPoolExecutor(max_workers=4) as ex:
        for estado in ex.map(lambda l: _seguro(lambda: pipeline.investigar_lead(DB(db.path), l), res), nuevos):
            res.investigados += estado is not None
    if apify.configurado() and int(env("INSTAGRAM_MAX_PERFILES", "30")) > 0:
        try:
            res.perfiles_instagram = pipeline.enriquecer_instagram(db, int(env("INSTAGRAM_MAX_PERFILES", "30")),
                                                                   lambda m: log(f"  {m}"))
        except PlacesError as e:
            res.errores.append(f"Instagram: {e}")

    # 3. calificar
    cupo = pipeline.cupo_mes(db)
    if cupo == 0:
        res.errores.append("Se alcanzó el límite de prospectos del mes del plan: no se califica hasta el mes próximo.")
    pendientes = db.leads(["investigado"], limite=tope if cupo is None else min(tope, cupo))
    with ThreadPoolExecutor(max_workers=4) as ex:
        for ev in ex.map(lambda l: _seguro(lambda: pipeline.calificar_lead(DB(db.path), l), res), pendientes):
            if ev is not None:
                res.calificados += 1
    res.listos = len(db.listos())
    log(resumen(res, dia))
    return res


def _seguro(fn, res: Resultado):
    """Un negocio con problemas no frena la corrida: se anota el error y se sigue."""
    try:
        return fn()
    except ai.IAError as e:
        res.errores.append(f"IA: {e}")
    except Exception as e:  # noqa: BLE001
        res.errores.append(str(e)[:200])
    return None


def resumen(res: Resultado, dia: str) -> str:
    lineas = [
        f"Sabueso · {res.cliente} · {dia} · {datetime.now(TZ):%d/%m %H:%M}",
        f"Campañas: {', '.join(res.campanas) or 'ninguna hoy'}",
        f"Negocios nuevos: {res.nuevos} · investigados: {res.investigados} · "
        f"perfiles de Instagram: {res.perfiles_instagram} · calificados: {res.calificados}",
        f"Clientes listos para contactar (total): {res.listos}",
    ]
    if res.errores:
        lineas += ["Errores:"] + [f"- {e}" for e in res.errores[:20]]
    return "\n".join(lineas)
