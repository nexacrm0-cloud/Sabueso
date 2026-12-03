"""Configuración: variables de entorno, clientes y archivos YAML.

Sabueso trabaja para varios clientes. Cada uno tiene su carpeta en `clientes/<slug>/`:

    cliente.yaml     nombre, plan (límites) y acceso al panel
    catalogo.yaml    qué vende ESE cliente (la IA califica según esto)
    campanas.yaml    qué buscar cada día
    zonas.yaml       (opcional) sus zonas; si no está, se usa config/zonas.yaml
    data/sabueso.db  sus prospectos

El cliente activo se elige con `sabueso --cliente <slug>` o SABUESO_CLIENTE en .env.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv


def _raiz() -> Path:
    """Carpeta del proyecto (config/, clientes/, .env). En el servidor: SABUESO_HOME=/app."""
    if os.getenv("SABUESO_HOME"):
        return Path(os.environ["SABUESO_HOME"])
    if (Path.cwd() / "config").is_dir():
        return Path.cwd()
    return Path(__file__).resolve().parent.parent


ROOT = _raiz()
CONFIG_DIR = ROOT / "config"
CLIENTES_DIR = ROOT / "clientes"
PLANTILLAS_DIR = CONFIG_DIR / "plantillas"

load_dotenv(ROOT / ".env")

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


# --------------------------------------------------------------------------- clientes

class ClienteError(ValueError):
    pass


_cliente_actual: str | None = None


def cliente() -> str:
    """Slug del cliente activo: --cliente, SABUESO_CLIENTE o, si no, el primero de clientes/."""
    if _cliente_actual or env("SABUESO_CLIENTE"):
        return _cliente_actual or env("SABUESO_CLIENTE")
    todos = clientes()
    return todos[0] if todos else "sin-clientes"


def usar_cliente(slug: str) -> None:
    global _cliente_actual
    if not (CLIENTES_DIR / slug).is_dir():
        disponibles = ", ".join(clientes()) or "ninguno"
        raise ClienteError(f"No existe el cliente '{slug}'. Clientes: {disponibles}")
    _cliente_actual = slug


def clientes() -> list[str]:
    if not CLIENTES_DIR.is_dir():
        return []
    return sorted(p.name for p in CLIENTES_DIR.iterdir() if (p / "cliente.yaml").is_file())


def dir_cliente(slug: str | None = None) -> Path:
    return CLIENTES_DIR / (slug or cliente())


def data_dir(slug: str | None = None) -> Path:
    return dir_cliente(slug) / "data"


def db_path(slug: str | None = None) -> Path:
    return data_dir(slug) / "sabueso.db"


_cache: dict[Path, tuple[tuple[int, int], object]] = {}


def _yaml(path: Path):
    """Lee un YAML y lo cachea mientras el archivo no cambie (se puede editar con el panel prendido)."""
    st = path.stat()
    firma = (st.st_mtime_ns, st.st_size)
    hit = _cache.get(path)
    if hit and hit[0] == firma:
        return hit[1]
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    _cache[path] = (firma, data)
    return data


def archivo(nombre: str, slug: str | None = None) -> Path:
    """El archivo del cliente; si no lo tiene, el general de config/."""
    propio = dir_cliente(slug) / nombre
    return propio if propio.is_file() else CONFIG_DIR / nombre


def config_cliente(slug: str | None = None) -> dict:
    return _yaml(dir_cliente(slug) / "cliente.yaml")


def catalogo(slug: str | None = None) -> dict:
    path = dir_cliente(slug) / "catalogo.yaml"
    if not path.is_file():
        raise ClienteError(f"El cliente '{slug or cliente()}' no tiene catalogo.yaml")
    return _yaml(path)


def campanas(slug: str | None = None) -> dict:
    path = dir_cliente(slug) / "campanas.yaml"
    return _yaml(path) if path.is_file() else {}


def guardar_yaml(path: Path, data: dict, encabezado: str = "") -> None:
    texto = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=110)
    path.write_text(encabezado + texto, encoding="utf-8")
    _cache.pop(path, None)  # que la próxima lectura vea el cambio aunque el reloj no haya avanzado


# --------------------------------------------------------------------------- zonas

@dataclass(frozen=True)
class Punto:
    nombre: str
    lat: float
    lng: float
    radio: int
    partido: str = ""


def _normal(texto: str) -> str:
    """Para comparar nombres sin importar mayúsculas ni acentos ("lanus" = "Lanús")."""
    import unicodedata
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower().strip()


def zonas(slug: str | None = None) -> dict[str, dict]:
    data = _yaml(archivo("zonas.yaml", slug))
    radio = int(data.get("radio_por_defecto", 2500))
    out: dict[str, dict] = {}
    for key, z in data["zonas"].items():
        radio_zona = int(z.get("radio", radio))
        puntos = [
            Punto(p["nombre"], float(p["lat"]), float(p["lng"]), int(p.get("radio", radio_zona)), p.get("partido", ""))
            for p in z["puntos"]
        ]
        out[key] = {"nombre": z.get("nombre", key), "puntos": puntos}
    return out


def puntos_de(zona: str, slug: str | None = None) -> list[Punto]:
    """Puntos de una zona ('sur'), de todas ('todas'), de un partido ('Lanús'), de un barrio ('Valentín Alsina')
    o de varios separados por coma ('Gerli, Banfield')."""
    todas = zonas(slug)
    if "," in zona:
        vistos: dict[str, Punto] = {}
        for parte in zona.split(","):
            if parte.strip():
                for p in puntos_de(parte.strip(), slug):
                    vistos.setdefault(p.nombre, p)
        return list(vistos.values())
    if zona == "todas":
        return [p for z in todas.values() for p in z["puntos"]]
    if zona.startswith("barrio:"):  # un barrio puntual aunque se llame igual que su partido ("barrio:Avellaneda")
        nombre = _normal(zona[7:])
        exacto = [p for z in todas.values() for p in z["puntos"] if _normal(p.nombre) == nombre]
        if exacto:
            return exacto[:1]
        raise ValueError(f"Barrio '{zona[7:]}' no encontrado.")
    if zona in todas:
        return todas[zona]["puntos"]
    buscado = _normal(zona)
    puntos = [p for z in todas.values() for p in z["puntos"]]
    barrio = [p for p in puntos if _normal(p.nombre) == buscado]
    partido = [p for p in puntos if p.partido and _normal(p.partido) == buscado]
    # "Lanús" es partido (sus 6 barrios); un barrio con el mismo nombre que su partido queda incluido
    if partido:
        return partido
    if barrio:
        return barrio
    opciones = ", ".join(list(todas) + ["todas"])
    raise ValueError(f"Zona '{zona}' no encontrada. Opciones: {opciones}, un partido o el nombre de un barrio.")
