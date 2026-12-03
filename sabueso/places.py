"""Búsqueda de negocios con Google Places API (New) - Text Search."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator

import httpx

from .settings import Punto, env

URL = "https://places.googleapis.com/v1/places:searchText"
FIELDS = ",".join([
    "places.id",
    "places.displayName",
    "places.formattedAddress",
    "places.nationalPhoneNumber",
    "places.internationalPhoneNumber",
    "places.websiteUri",
    "places.googleMapsUri",
    "places.rating",
    "places.userRatingCount",
    "places.types",
    "places.businessStatus",
    "nextPageToken",
])


class PlacesError(RuntimeError):
    pass


@dataclass
class Negocio:
    place_id: str
    nombre: str
    direccion: str | None
    telefono: str | None
    web: str | None
    maps_url: str | None
    rating: float | None
    resenas: int | None
    tipos: str
    extra: dict = field(default_factory=dict)  # datos de Google Maps para la IA (horarios, reseñas…)


def parse_place(p: dict) -> Negocio:
    return Negocio(
        place_id=p["id"],
        nombre=(p.get("displayName") or {}).get("text", "(sin nombre)"),
        direccion=p.get("formattedAddress"),
        telefono=p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber"),
        web=p.get("websiteUri"),
        maps_url=p.get("googleMapsUri"),
        rating=p.get("rating"),
        resenas=p.get("userRatingCount"),
        tipos=",".join(p.get("types", [])),
    )


def buscar(rubro: str, punto: Punto, max_resultados: int = 60,
           client: httpx.Client | None = None) -> Iterator[Negocio]:
    """Busca '<rubro> en <barrio>' alrededor del punto. Pagina hasta max_resultados (Google da hasta 60)."""
    key = env("GOOGLE_PLACES_API_KEY")
    if not key:
        raise PlacesError("Falta GOOGLE_PLACES_API_KEY en .env")
    own = client is None
    client = client or httpx.Client(timeout=30)
    body: dict = {
        "textQuery": f"{rubro} en {punto.nombre}",
        "languageCode": "es",
        "regionCode": "AR",
        "pageSize": 20,
        "locationBias": {
            "circle": {
                "center": {"latitude": punto.lat, "longitude": punto.lng},
                "radius": float(punto.radio),
            }
        },
    }
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELDS}
    vistos = 0
    try:
        while vistos < max_resultados:
            r = client.post(URL, json=body, headers=headers)
            if r.status_code != 200:
                raise PlacesError(f"Google Places respondió {r.status_code}: {r.text[:300]}")
            data = r.json()
            for p in data.get("places", []):
                if p.get("businessStatus") not in (None, "OPERATIONAL"):
                    continue
                yield parse_place(p)
                vistos += 1
                if vistos >= max_resultados:
                    return
            token = data.get("nextPageToken")
            if not token:
                return
            body["pageToken"] = token
    finally:
        if own:
            client.close()
