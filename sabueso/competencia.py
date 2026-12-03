"""Detecta si un negocio ya usa un sistema parecido al que se le quiere vender (Tokko Broker, Meitre, Fudo…).

Que ya tenga uno no lo descarta (puede querer cambiar), pero baja la "necesidad": convencerlo es más difícil.
Se buscan nombres y dominios de esos sistemas en su web, su Instagram y su ficha de Google Maps.
"""
from __future__ import annotations

import json
import re

SISTEMAS: dict[str, tuple[str, ...]] = {
    # inmobiliarias
    "Tokko Broker": ("tokkobroker", "tokko broker", "tokko"),
    "Xintel": ("xintel",),
    "Kiteprop": ("kiteprop",),
    "Mapaprop": ("mapaprop",),
    # gastronomía
    "Meitre": ("meitre",),
    "Fudo": ("fu.do", "fudo"),
    "Maxirest": ("maxirest",),
    "Woki": ("woki.app", "woki"),
    "Bistrosoft": ("bistrosoft",),
    "Restaurant.pe": ("restaurant.pe",),
    "ZonaResto": ("zonaresto",),
    "MenuConQR": ("menuconqr",),
    "Mi Local": ("milocal.app",),
    "Pedix": ("pedix.app",),
    # turnos y reservas
    "AgendaPro": ("agendapro",),
    "Booksy": ("booksy",),
    "Fresha": ("fresha",),
    "Turnito": ("turnito",),
    "Calendly": ("calendly",),
    "Doctoralia": ("doctoralia",),
    "Reservo": ("reservo.cl", "reservo"),
    # CRM y gestión
    "HubSpot": ("hubspot",),
    "Pipedrive": ("pipedrive",),
    "Salesforce": ("salesforce",),
    "Zoho": ("zoho",),
    "Bitrix24": ("bitrix24",),
    "Tango Gestión": ("tango gestion", "tango gestión", "axoft"),
    # bots de WhatsApp
    "Botmaker": ("botmaker",),
    "ManyChat": ("manychat",),
    "Tidio": ("tidio",),
}


def _texto(lead: dict) -> str:
    partes = [lead.get("web") or "", lead.get("texto_web") or ""]
    for campo in ("ig", "maps_info", "redes"):
        if lead.get(campo):
            partes.append(json.dumps(lead[campo], ensure_ascii=False))
    return " ".join(partes).lower()


def detectar(lead: dict) -> list[str]:
    """Nombres de los sistemas que aparecen en los datos del negocio."""
    texto = _texto(lead)
    return [nombre for nombre, claves in SISTEMAS.items()
            if any(re.search(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", texto) for c in claves)]


def senales(lead: dict) -> list[str]:
    return [f"usa_sistema:{s}" for s in detectar(lead)]
