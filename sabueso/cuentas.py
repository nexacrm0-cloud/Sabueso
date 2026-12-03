"""Estado de la cuenta de cada cliente: activo, suspendido o vencido (abono sin pagar).

En cliente.yaml:
    estado: activo | suspendido     (lo cambiás con `sabueso cliente suspender / reactivar`)
    motivo_suspension: "..."        (opcional, solo lo ves vos)
    pagado_hasta: 2026-12-31        (`sabueso cliente pago <slug> --meses 1`; vacío = no vence, ej. tu cuenta)

Un cliente con `pagado_hasta` vencido (más DIAS_GRACIA días, 3 por defecto) se considera suspendido solo:
Sabueso deja de buscar para él y no puede entrar al panel hasta que registres el pago.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

from .settings import ClienteError, config_cliente, dir_cliente, env, guardar_yaml

AVISO_DIAS = 5  # el panel le avisa al cliente cuando le quedan estos días o menos


@dataclass
class EstadoCuenta:
    activo: bool
    estado: str                  # activo | suspendido | vencido
    pagado_hasta: date | None
    dias_restantes: int | None   # hasta pagado_hasta (negativo si ya pasó)
    motivo: str = ""

    @property
    def por_vencer(self) -> bool:
        return self.activo and self.dias_restantes is not None and self.dias_restantes <= AVISO_DIAS

    def texto(self) -> str:
        if self.estado == "suspendido":
            return "suspendido" + (f" ({self.motivo})" if self.motivo else "")
        if self.estado == "vencido":
            return f"vencido el {self.pagado_hasta:%d/%m/%Y}"
        if self.pagado_hasta is None:
            return "activo"
        if self.dias_restantes < 0:
            return f"activo · en gracia, venció el {self.pagado_hasta:%d/%m}"
        return f"activo · vence el {self.pagado_hasta:%d/%m/%Y} ({self.dias_restantes} días)"


def _fecha(valor) -> date | None:
    if not valor:
        return None
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor))
    except ValueError:
        raise ClienteError(f"Fecha inválida en pagado_hasta: {valor!r} (usá AAAA-MM-DD)")


def estado(slug: str, hoy: date | None = None) -> EstadoCuenta:
    cfg = config_cliente(slug)
    hoy = hoy or date.today()
    hasta = _fecha(cfg.get("pagado_hasta"))
    dias = (hasta - hoy).days if hasta else None
    if str(cfg.get("estado", "activo")).lower() == "suspendido":
        return EstadoCuenta(False, "suspendido", hasta, dias, cfg.get("motivo_suspension") or "")
    gracia = int(env("DIAS_GRACIA", "3") or 3)
    if hasta and dias < -gracia:
        return EstadoCuenta(False, "vencido", hasta, dias)
    return EstadoCuenta(True, "activo", hasta, dias)


def _guardar(slug: str, **cambios) -> dict:
    cfg = dict(config_cliente(slug))
    for k, v in cambios.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    guardar_yaml(dir_cliente(slug) / "cliente.yaml", cfg)
    return cfg


def suspender(slug: str, motivo: str = "") -> None:
    _guardar(slug, estado="suspendido", motivo_suspension=motivo or None)


def reactivar(slug: str) -> None:
    _guardar(slug, estado="activo", motivo_suspension=None)


def sumar_meses(d: date, meses: int) -> date:
    m = d.month - 1 + meses
    anio, mes = d.year + m // 12, m % 12 + 1
    return date(anio, mes, min(d.day, calendar.monthrange(anio, mes)[1]))


def registrar_pago(slug: str, meses: int = 1, hasta: date | None = None, hoy: date | None = None) -> date:
    """Extiende el abono. Si estaba vencido, cuenta desde hoy; si no, desde el vencimiento actual.
    Registrar un pago también reactiva al cliente."""
    hoy = hoy or date.today()
    if hasta is None:
        if meses < 1:
            raise ClienteError("Los meses tienen que ser 1 o más")
        actual = _fecha(config_cliente(slug).get("pagado_hasta"))
        base = actual if actual and actual >= hoy else hoy
        hasta = sumar_meses(base, meses)
    _guardar(slug, pagado_hasta=hasta.isoformat(), estado="activo", motivo_suspension=None)
    return hasta
