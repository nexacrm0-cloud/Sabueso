"""Búsqueda de negocios en Google Maps con Apify (actor "Google Maps Scraper", compass/crawler-google-places).

No necesita cuenta de Google Cloud: solo un token de Apify (plan gratis con crédito mensual).
Costo aproximado del actor: USD 0,004 por lugar en el plan gratis.
"""
from __future__ import annotations

import re

import time
from typing import Iterator

import httpx

from .places import Negocio, PlacesError
from .settings import Punto, env

API = "https://api.apify.com/v2"
ACTOR = "compass~crawler-google-places"


def configurado() -> bool:
    return bool(env("APIFY_TOKEN"))


def entrada(rubro: str, punto: Punto, max_resultados: int) -> dict:
    return {
        "searchStringsArray": [rubro],
        "customGeolocation": {
            "type": "Point",
            "coordinates": [punto.lng, punto.lat],  # GeoJSON: longitud primero
            "radiusKm": round(punto.radio / 1000, 2),
        },
        "maxCrawledPlacesPerSearch": max_resultados,
        "language": "es",
        "skipClosedPlaces": True,
        # La web de cada negocio la investiga Sabueso con Scrapling: no pagamos el extra de contactos de Apify.
        "scrapeContacts": False,
        # Página de detalle (reservas, servicios, etiquetas de reseñas) y reseñas: opcionales, cuestan extra.
        "scrapePlaceDetailPage": detalle(),
        "maxReviews": resenas_a_leer(),
        "reviewsSort": "newest",
        "maxImages": 0,
    }


def detalle() -> bool:
    """MAPS_DETALLE=1: abre la ficha de cada negocio (+USD 0,002 por negocio)."""
    return env("MAPS_DETALLE", "0").lower() in ("1", "si", "sí", "true")


def resenas_a_leer() -> int:
    """MAPS_RESENAS=N: lee las N reseñas más nuevas (+USD 0,0005 por reseña). Requiere MAPS_DETALLE=1."""
    try:
        return max(0, min(10, int(env("MAPS_RESENAS", "0") or 0))) if detalle() else 0
    except ValueError:
        return 0


def costo_por_lugar() -> float:
    return 0.004 + (0.002 if detalle() else 0) + 0.0005 * resenas_a_leer()


def parse_item(it: dict) -> Negocio | None:
    place_id = it.get("placeId") or it.get("cid") or it.get("url")
    if not place_id or it.get("permanentlyClosed") or it.get("temporarilyClosed"):
        return None
    categorias = it.get("categories") or ([it["categoryName"]] if it.get("categoryName") else [])
    return Negocio(
        place_id=str(place_id),
        nombre=it.get("title") or "(sin nombre)",
        direccion=it.get("address"),
        telefono=it.get("phoneUnformatted") or it.get("phone"),
        web=it.get("website"),
        maps_url=it.get("url"),
        rating=it.get("totalScore"),
        resenas=it.get("reviewsCount"),
        tipos=",".join(categorias),
        extra=datos_extra(it),
    )


def _corto(texto, n: int) -> str | None:
    if not texto:
        return None
    t = re.sub(r"<br\s*/?>", " · ", str(texto), flags=re.I)  # las reseñas traen saltos como <br>
    t = " ".join(t.split())
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def datos_extra(it: dict) -> dict:
    """Lo útil de Google Maps para calificar y para abrir la conversación. Sin datos vacíos."""
    info: dict = {}
    for k in ("categoryName", "description", "price", "imagesCount", "reserveTableUrl", "menu"):
        if it.get(k):
            info[k] = it[k] if not isinstance(it[k], str) else _corto(it[k], 300)
    if it.get("claimThisBusiness"):
        info["perfil_sin_reclamar"] = True  # el dueño nunca reclamó/gestionó su ficha de Google
    if it.get("openingHours"):
        info["horarios"] = {h.get("day", ""): h.get("hours", "") for h in it["openingHours"] if isinstance(h, dict)}
    servicios = []
    for grupo, items in (it.get("additionalInfo") or {}).items():
        for x in items or []:
            if isinstance(x, dict):
                servicios += [f"{grupo}: {'sí' if v else 'no'} {k}" for k, v in x.items()]
    if servicios:
        info["servicios"] = servicios[:25]
    if it.get("reviewsTags"):
        info["temas_de_resenas"] = [f"{t.get('title')} ({t.get('count')})" for t in it["reviewsTags"][:10] if isinstance(t, dict)]
    resenas = [r for r in it.get("reviews") or [] if isinstance(r, dict) and r.get("text")]
    if resenas:
        info["resenas_recientes"] = [f"{r.get('stars', '?')}★ {_corto(r['text'], 280)}" for r in resenas[:10]]
    return info


def buscar(rubro: str, punto: Punto, max_resultados: int = 20, client: httpx.Client | None = None,
           espera_max: int = 600, intervalo: float = 5) -> Iterator[Negocio]:
    token = env("APIFY_TOKEN")
    if not token:
        raise PlacesError("Falta APIFY_TOKEN en .env")
    own = client is None
    client = client or httpx.Client(timeout=60)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        r = client.post(f"{API}/acts/{ACTOR}/runs", json=entrada(rubro, punto, max_resultados), headers=headers)
        if r.status_code == 401:
            raise PlacesError("APIFY_TOKEN inválido")
        if r.status_code == 402:
            raise PlacesError("Apify: sin crédito disponible en tu cuenta")
        if r.status_code >= 300:
            raise PlacesError(f"Apify respondió {r.status_code}: {r.text[:300]}")
        run = r.json()["data"]

        inicio = time.time()
        while run["status"] in ("READY", "RUNNING"):
            if time.time() - inicio > espera_max:
                raise PlacesError(f"Apify tardó más de {espera_max} s en {punto.nombre}")
            time.sleep(intervalo)
            run = client.get(f"{API}/actor-runs/{run['id']}", headers=headers).json()["data"]
        if run["status"] != "SUCCEEDED":
            raise PlacesError(f"La búsqueda en Apify terminó en estado {run['status']} ({punto.nombre})")

        items = client.get(f"{API}/datasets/{run['defaultDatasetId']}/items",
                           params={"clean": "true", "format": "json"}, headers=headers).json()
        for it in items:
            if neg := parse_item(it):
                yield neg
    except httpx.HTTPError as e:
        raise PlacesError(f"No se pudo conectar con Apify: {e}") from e
    finally:
        if own:
            client.close()
