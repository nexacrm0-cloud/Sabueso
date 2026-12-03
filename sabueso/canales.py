"""Canales de contacto: detección de celulares argentinos, usuarios de Instagram y links de chat."""
from __future__ import annotations

import re
from urllib.parse import urlparse

CANALES = ("email", "whatsapp", "instagram", "llamada")
IG_RESERVADOS = {"p", "reel", "reels", "explore", "stories", "accounts", "tv", "direct", "share", "invites",
                 "about", "legal", "privacy", "developer", "web", "challenge", "s", "tags", "locations"}


def digitos(tel: str) -> str:
    return re.sub(r"\D", "", tel or "")


def celular_ar(tel: str | None) -> str | None:
    """Devuelve el número en formato WhatsApp (549 + área + número) si es un celular argentino.

    Google Maps suele dar '+54 9 11 2233-4455' (celular) o '+54 11 4208-1234' (fijo).
    También acepta formatos locales '011 15-2233-4455' o '11 15 2233 4455'.
    """
    d = digitos(tel or "")
    if not d:
        return None
    if d.startswith("549") and len(d) == 13:
        return d
    if d.startswith("5415") and len(d) == 12:
        return "54911" + d[4:]  # "+54 15 2680-8468": celular cargado sin código de área (en Google, casi siempre AMBA)
    if d.startswith("54"):
        return None  # internacional sin 9: es fijo
    if d.startswith("15") and len(d) == 10:
        return "54911" + d[2:]  # "15 2680-8468" sin código de área
    d = d.lstrip("0")
    # formato local con 15: área (2-4 dígitos) + 15 + número; total 12 dígitos
    for largo_area in (2, 3, 4):
        area, resto = d[:largo_area], d[largo_area:]
        if resto.startswith("15") and len(area) + len(resto) - 2 == 10:
            return "549" + area + resto[2:]
    return None


def whatsapp_probable(tel: str | None) -> str | None:
    """Como celular_ar, pero además acepta números de CABA/GBA cargados sin el 9 (+54 11 6271-1070).

    Muchos comercios registran su celular en Google sin el 9. En el área 11 los fijos empiezan
    casi siempre con 4; el resto lo tratamos como posible celular. Si no tiene WhatsApp,
    al abrir el chat WhatsApp lo avisa y lo podés saltear.
    """
    if c := celular_ar(tel):
        return c
    d = digitos(tel or "")
    if d.startswith("5411") and len(d) == 12 and d[4] != "4":
        return "549" + d[2:]
    return None


def red_social(url: str | None) -> str | None:
    """Si el 'sitio web' es en realidad una red social, devuelve cuál."""
    host = urlparse(url if (url or "").startswith("http") else f"https://{url}").netloc.lower()
    for red in ("instagram", "facebook", "tiktok"):
        if red in host:
            return red
    from .research import es_agregador
    return "linktree" if es_agregador(url) else None


def whatsapp_de_link(numero: str | None) -> str | None:
    """Normaliza un número sacado de un link wa.me de la web del negocio."""
    d = digitos(numero or "")
    if d.startswith("549") and len(d) == 13:
        return d
    if d.startswith("54") and len(d) == 12:  # a veces lo ponen sin el 9
        return "549" + d[2:]
    return celular_ar(d) if d else None


def usuario_instagram(url: str | None) -> str | None:
    if not url:
        return None
    if not url.startswith("http"):
        url = "https://" + url
    partes = [p for p in urlparse(url).path.split("/") if p]
    if not partes or partes[0].lower() in IG_RESERVADOS:
        return None
    user = partes[0].lstrip("@")
    return user if re.fullmatch(r"[A-Za-z0-9._]{1,30}", user) else None


def tiene_telefono(lead: dict) -> bool:
    return len(digitos(lead.get("telefono") or "")) >= 8


def disponibles(lead: dict) -> list[str]:
    """Canales por los que se puede contactar al negocio, del más directo al menos."""
    out = []
    if lead.get("whatsapp"):
        out.append("whatsapp")
    if lead.get("email"):
        out.append("email")
    if lead.get("instagram"):
        out.append("instagram")
    if tiene_telefono(lead):
        out.append("llamada")  # teléfono (fijo o celular) para llamar
    return out
