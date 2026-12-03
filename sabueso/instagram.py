"""Perfiles de Instagram con Apify (actor "Instagram Profile Scraper", apify/instagram-profile-scraper).

Para los leads que ya tienen usuario de Instagram (sacado de Google Maps o de su web) trae bio,
seguidores, publicaciones y el link de la bio. De ahí salen datos para personalizar el mensaje
y, muchas veces, el WhatsApp del negocio. Costo aproximado: USD 0,0026 por perfil (plan gratis).
"""
from __future__ import annotations

import re

import httpx

from . import canales
from .places import PlacesError
from .settings import env

API = "https://api.apify.com/v2"
ACTOR = "apify~instagram-profile-scraper"

TURNOS_RE = re.compile(r"turno|reserv|agend|cita", re.I)
WSP_RE = re.compile(r"whats|wsp|wpp|wa\.me", re.I)
DM_RE = re.compile(r"\bdm\b|md|mensaje directo|privado|inbox", re.I)
NUMERO_RE = re.compile(r"(?:\+?54\s*9?\s*)?(?:\(?0?11\)?[\s-]*(?:15[\s-]*)?)?\d[\d\s-]{6,12}\d")


def perfiles(usuarios: list[str], client: httpx.Client | None = None) -> dict[str, dict]:
    """Trae varios perfiles en una sola corrida. Devuelve {usuario_en_minúsculas: perfil}."""
    token = env("APIFY_TOKEN")
    if not token:
        raise PlacesError("Falta APIFY_TOKEN en .env")
    if not usuarios:
        return {}
    own = client is None
    client = client or httpx.Client(timeout=600)
    try:
        r = client.post(f"{API}/acts/{ACTOR}/run-sync-get-dataset-items", params={"clean": "true"},
                        json={"usernames": usuarios}, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as e:
        raise PlacesError(f"No se pudo conectar con Apify: {e}") from e
    finally:
        if own:
            client.close()
    if r.status_code == 401:
        raise PlacesError("APIFY_TOKEN inválido")
    if r.status_code == 402:
        raise PlacesError("Apify: sin crédito disponible en tu cuenta")
    if r.status_code >= 300:
        raise PlacesError(f"Apify respondió {r.status_code}: {r.text[:300]}")
    return {(p.get("username") or "").lower(): p for p in r.json() if p.get("username")}


def whatsapp_del_perfil(p: dict) -> str | None:
    """WhatsApp desde el link de la bio (wa.me/549...) o un celular escrito en la bio."""
    links = [p.get("externalUrl") or ""] + [u.get("url", "") for u in p.get("externalUrls") or []
                                            if isinstance(u, dict)]
    for link in links:
        if m := re.search(r"wa\.me/(\+?\d{10,15})|phone=(\+?\d{10,15})", link):
            if n := canales.whatsapp_de_link(m.group(1) or m.group(2)):
                return n
    for crudo in NUMERO_RE.findall(p.get("biography") or ""):
        d = canales.digitos(crudo)
        if d.startswith("54"):
            candidato = "+" + d
        elif d.startswith("011"):
            candidato = "+54" + d[1:]
        elif len(d) == 10 and d.startswith("11"):
            candidato = "+54" + d
        else:
            candidato = crudo  # formatos locales con 15
        if n := canales.whatsapp_probable(candidato):
            return n
    return None


def resumen(p: dict) -> dict:
    """Lo que le pasamos a la IA y guardamos en el lead."""
    return {
        "usuario": p.get("username"),
        "nombre": p.get("fullName"),
        "bio": p.get("biography"),
        "seguidores": p.get("followersCount"),
        "publicaciones": p.get("postsCount"),
        "cuenta_empresa": p.get("isBusinessAccount"),
        "categoria": p.get("businessCategoryName"),
        "link_bio": p.get("externalUrl"),
        "privada": p.get("private"),
    }


def senales(p: dict) -> list[str]:
    bio = p.get("biography") or ""
    link = p.get("externalUrl") or ""
    out = []
    if TURNOS_RE.search(bio):
        if WSP_RE.search(bio + " " + link):
            out.append("turnos_por_whatsapp")
        elif DM_RE.search(bio):
            out.append("turnos_por_dm")
        else:
            out.append("toma_turnos_manual")
    if (p.get("followersCount") or 0) >= 2000:
        out.append("instagram_con_buena_audiencia")
    if p.get("private"):
        out.append("instagram_privado")
    return out
