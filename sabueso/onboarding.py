"""Alta de clientes nuevos: crea su carpeta y la IA arma su catálogo a partir de su web o una descripción."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import unicodedata

from pydantic import BaseModel

from . import ai, research
from .settings import CLIENTES_DIR, SLUG_RE, ClienteError, config_cliente, dir_cliente, guardar_yaml

DIAS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado"]

PLANES = {  # prospectos calificados por mes (propuesta de Fabrica de Contenido/precios/PRECIOS-AGENTES.md)
    "basico": 300,
    "pro": 1000,
    "completo": 3000,
    "demo": 20,
    "interno": 0,
}


# --------------------------------------------------------------------------- catálogo con IA

class ProductoGen(BaseModel):
    id: str
    nombre: str
    que_es: str
    ideal_para: list[str]
    dolores_que_resuelve: list[str]
    gancho: str


class VendedorGen(BaseModel):
    empresa: str
    presentacion: str
    criterio_eleccion: str


class CatalogoGen(BaseModel):
    vendedor: VendedorGen
    productos: list[ProductoGen]
    rubros_a_buscar: list[str]


SYSTEM_CATALOGO = """Sos un analista comercial. Te paso la información de una empresa argentina que quiere
conseguir clientes nuevos. Armá su catálogo para que otro sistema busque negocios en Google Maps y los
califique según si les sirve lo que vende esta empresa.

Reglas:
- `productos`: lo que vende la empresa, agrupado en 1 a 6 productos o líneas. No inventes productos ni
  características que no surjan de la información. `id` en minúsculas, sin espacios ni acentos (ej. "descartables").
- `ideal_para`: tipos de NEGOCIO que serían buenos clientes (los que se pueden encontrar en Google Maps),
  concretos: "cafeterías", "rotiserías", "estudios contables"; no "personas interesadas".
- `dolores_que_resuelve`: problemas concretos del día a día de esos clientes que el producto resuelve.
- `gancho`: la oferta de bajo compromiso para el primer contacto (muestra gratis, demo, presupuesto sin cargo…).
  Si la información no dice nada, proponé algo razonable y genérico.
- `vendedor.criterio_eleccion`: 1 o 2 frases sobre cómo elegir el producto para cada negocio.
- `rubros_a_buscar`: 4 a 8 búsquedas para Google Maps (lo que escribirías en el buscador, en singular:
  "cafetería", "restaurante", "estudio contable") donde están sus mejores clientes.
- Español rioplatense, claro, sin marketing exagerado.
"""

FORMATO_CATALOGO = """
# Formato de respuesta
Respondé SOLO con un objeto JSON válido, sin texto antes ni después, con esta forma:
{"vendedor": {"empresa": "...", "presentacion": "...", "criterio_eleccion": "..."},
 "productos": [{"id": "...", "nombre": "...", "que_es": "...", "ideal_para": ["..."],
                "dolores_que_resuelve": ["..."], "gancho": "..."}],
 "rubros_a_buscar": ["..."]}
"""


def info_de_la_web(url: str) -> str:
    inv = research.investigar(url, max_texto=12000)
    if inv.error and not inv.texto:
        raise ClienteError(f"No se pudo leer la web del cliente: {inv.error}")
    return inv.texto


def generar_catalogo(nombre: str, web_texto: str = "", descripcion: str = "") -> CatalogoGen:
    partes = [f"Empresa: {nombre}"]
    if descripcion:
        partes.append(f"Lo que cuenta el cliente:\n{descripcion}")
    if web_texto:
        partes.append(f"Texto de su web (puede estar incompleto):\n<web>\n{web_texto}\n</web>")
    cat = ai.pedir(CatalogoGen, SYSTEM_CATALOGO, "\n\n".join(partes), FORMATO_CATALOGO)
    vistos = set()
    for p in cat.productos:  # ids válidos y únicos
        base = slugify(p.id or p.nombre)[:30] or "producto"
        pid, n = base, 2
        while pid in vistos:
            pid, n = f"{base}-{n}", n + 1
        p.id = pid
        vistos.add(pid)
    return cat


# --------------------------------------------------------------------------- alta

def slugify(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


def crear_cliente(slug: str, nombre: str, plan: str = "demo", zona: str = "sur",
                  catalogo: CatalogoGen | None = None) -> None:
    if not SLUG_RE.match(slug):
        raise ClienteError("El identificador del cliente tiene que ser en minúsculas, con números o guiones "
                           "(ej. distribuidora-perez)")
    carpeta = CLIENTES_DIR / slug
    if carpeta.exists():
        raise ClienteError(f"Ya existe el cliente '{slug}'")
    if plan not in PLANES:
        raise ClienteError(f"Plan desconocido. Opciones: {', '.join(PLANES)}")
    (carpeta / "data").mkdir(parents=True)

    guardar_yaml(carpeta / "cliente.yaml", {
        "nombre": nombre,
        "plan": plan,
        "limites": {"prospectos_mes": PLANES[plan]},
        "estado": "activo",
        "pagado_hasta": None,
        "panel": {"usuario": slug, "clave_hash": None},
    }, f"# Cliente: {nombre}. La clave del panel se pone con: sabueso cliente clave {slug}\n")

    if catalogo:
        datos = {"vendedor": catalogo.vendedor.model_dump(),
                 "productos": [p.model_dump() for p in catalogo.productos]}
        rubros = catalogo.rubros_a_buscar
    else:
        datos = {"vendedor": {"empresa": nombre, "presentacion": "", "criterio_eleccion": ""},
                 "productos": [{"id": "producto", "nombre": "Nombre del producto", "que_es": "Qué es y qué hace",
                                "ideal_para": ["tipo de negocio"], "dolores_que_resuelve": ["problema"],
                                "gancho": "demo gratis"}]}
        rubros = []
    guardar_yaml(carpeta / "catalogo.yaml", datos,
                 f"# Qué vende {nombre}. La IA califica cada negocio según esto. Revisalo y corregilo.\n")

    campanas = [{"dia": DIAS[i % len(DIAS)], "rubro": r, "zona": zona, "max": 10} for i, r in enumerate(rubros)]
    guardar_yaml(carpeta / "campanas.yaml", {
        "campanas": campanas,
        "limites": {"max_leads_por_dia": 40, "max_barrios_por_campana": 6},
    }, "# Qué busca Sabueso cada día para este cliente (dia, rubro, zona, max por barrio).\n"
       "# Zonas: sur, capital, oeste, norte, todas o un barrio. Para zonas propias, copiá config/zonas.yaml acá.\n")


# --------------------------------------------------------------------------- clave del panel

def hash_clave(clave: str) -> str:
    sal = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", clave.encode(), sal, 200_000)
    return f"pbkdf2${base64.b64encode(sal).decode()}${base64.b64encode(dk).decode()}"


def verificar_clave(clave: str, guardado: str | None) -> bool:
    try:
        _, sal, dk = (guardado or "").split("$")
        calc = hashlib.pbkdf2_hmac("sha256", clave.encode(), base64.b64decode(sal), 200_000)
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except ValueError:
        return False


def poner_clave(slug: str, clave: str) -> None:
    if len(clave) < 8:
        raise ClienteError("La clave tiene que tener al menos 8 caracteres")
    cfg = dict(config_cliente(slug))
    cfg["panel"] = {**(cfg.get("panel") or {}), "clave_hash": hash_clave(clave)}
    cfg["panel"].setdefault("usuario", slug)
    guardar_yaml(dir_cliente(slug) / "cliente.yaml", cfg)
