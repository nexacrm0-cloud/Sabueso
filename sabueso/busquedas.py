"""Búsquedas a pedido desde el panel: el botón "Buscar clientes".

Cada búsqueda corre en un proceso aparte (`sabueso -c <cliente> correr ...`), así no se mezclan clientes
ni frena el panel, y va dejando el avance en la tabla `busquedas` de la base del cliente:
buscando en Google Maps -> revisando webs e Instagram -> calificando con IA -> listo.
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import threading

from .db import DB, now
from .settings import ROOT, db_path, env, puntos_de

CANTIDADES = (10, 20, 40)
MAX_BARRIOS = 6   # por búsqueda: en zonas grandes rota los barrios entre búsquedas
_corriendo: dict[str, int] = {}   # cliente -> id de la búsqueda en curso
_lock = threading.Lock()


class BusquedaError(RuntimeError):
    pass


def max_por_dia() -> int:
    return int(env("MAX_BUSQUEDAS_DIA", "5") or 5)


def en_curso(db: DB) -> dict | None:
    fila = db.conn.execute("SELECT * FROM busquedas WHERE estado = 'corriendo' ORDER BY id DESC LIMIT 1").fetchone()
    return dict(fila) if fila else None


def ultima(db: DB) -> dict | None:
    fila = db.conn.execute("SELECT * FROM busquedas ORDER BY id DESC LIMIT 1").fetchone()
    return dict(fila) if fila else None


def historial(db: DB, limite: int = 10) -> list[dict]:
    return [dict(f) for f in db.conn.execute("SELECT * FROM busquedas ORDER BY id DESC LIMIT ?", (limite,))]


def hechas_hoy(db: DB) -> int:
    return db.conn.execute("SELECT count(*) FROM busquedas WHERE inicio LIKE ?", (now()[:10] + "%",)).fetchone()[0]


def marcar_interrumpidas(db: DB) -> None:
    """Al arrancar el panel: las que quedaron 'corriendo' de un reinicio anterior ya no corren."""
    db.conn.execute("UPDATE busquedas SET estado = 'interrumpida', fin = ?, mensaje = 'Se interrumpió (el panel se "
                    "reinició). Volvé a buscar.' WHERE estado = 'corriendo'", (now(),))
    db.conn.commit()


def parametros(slug: str, zona: str, cantidad: int) -> tuple[int, int]:
    """(resultados por barrio, máximo a investigar y calificar) para conseguir ~`cantidad` clientes."""
    barrios = max(1, min(MAX_BARRIOS, len(puntos_de(zona, slug))))
    por_barrio = min(60, max(3, math.ceil(cantidad * 1.5 / barrios)))
    return por_barrio, cantidad * 2


def iniciar(slug: str, rubro: str, zona: str, cantidad: int, admin: bool = False) -> int:
    rubro = " ".join(rubro.split())[:60]
    if len(rubro) < 3:
        raise BusquedaError("Escribí qué tipo de negocio buscar (ej. cafetería, inmobiliaria).")
    if cantidad not in CANTIDADES:
        raise BusquedaError(f"La cantidad tiene que ser {', '.join(map(str, CANTIDADES))}.")
    try:
        por_barrio, limite = parametros(slug, zona, cantidad)
    except ValueError as e:
        raise BusquedaError(str(e))
    db = DB(db_path(slug))
    with _lock:
        if slug in _corriendo or en_curso(db):
            raise BusquedaError("Ya hay una búsqueda en curso. Esperá a que termine.")
        if not admin and hechas_hoy(db) >= max_por_dia():
            raise BusquedaError(f"Llegaste al máximo de {max_por_dia()} búsquedas por día. Seguí mañana.")
        from .pipeline import cupo_mes
        if cupo_mes(db, slug) == 0:
            raise BusquedaError("Ya usaste todos los prospectos de tu plan este mes.")
        cur = db.conn.execute("INSERT INTO busquedas (rubro, zona, cantidad, estado, etapa, mensaje, inicio) "
                              "VALUES (?, ?, ?, 'corriendo', 'buscando', 'Buscando negocios en Google Maps…', ?)",
                              (rubro, zona, cantidad, now()))
        db.conn.commit()
        bid = cur.lastrowid
        _corriendo[slug] = bid
    hilo = threading.Thread(target=_correr, args=(slug, bid, rubro, zona, por_barrio, limite), daemon=True)
    hilo.start()
    return bid


ETAPAS = [
    (re.compile(r"^\s*Esta vez: (\d+) de (\d+) barrios"), "buscando", None),
    (re.compile(r"leads nuevos para|No hay leads nuevos"), "investigando", "Revisando sus webs…"),
    (re.compile(r"Consultando \d+ perfiles de Instagram"), "instagram", "Revisando sus Instagram…"),
    (re.compile(r"Calificando \d+ leads"), "calificando", "La IA está calificando cada negocio…"),
]
RE_NUEVOS = re.compile(r"^\s*.+: (\d+) nuevos\s*$")
RE_INVESTIGADO = re.compile(r"^\s*(investigado|sin_contacto|error)\s{2,}")
RE_CALIFICADO = re.compile(r"^\s*(calificado|descartado)\s+\d+\s")


def _correr(slug: str, bid: int, rubro: str, zona: str, por_barrio: int, limite: int) -> None:
    db = DB(db_path(slug))
    c = {"encontrados": 0, "investigados": 0, "calificados": 0, "descartados": 0}
    ultimo_error = ""

    def guardar(**campos):
        db._validar_columnas(campos, "busquedas")  # nombres de columna van por f-string: solo los reales
        sets = ", ".join(f"{k} = ?" for k in campos)
        db.conn.execute(f"UPDATE busquedas SET {sets} WHERE id = ?", (*campos.values(), bid))
        db.conn.commit()

    # "--": lo que sigue es el rubro aunque empiece con "-" (si no, "-l9999" saltaría el cupo)
    cmd = [sys.executable, "-m", "sabueso.cli", "-c", slug, "correr", "-z", zona,
           "-m", str(por_barrio), "-l", str(limite), "--max-barrios", str(MAX_BARRIOS), "--", rubro]
    entorno = {**os.environ, "PYTHONIOENCODING": "utf-8", "COLUMNS": "300", "NO_COLOR": "1", "TERM": "dumb"}
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=entorno, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        for linea in proc.stdout:
            linea = linea.rstrip()
            if not linea:
                continue
            for rx, etapa, msg in ETAPAS:
                if m := rx.search(linea):
                    if msg is None:  # rotación: cuántos barrios recorre esta vez
                        msg = f"Buscando en {m.group(1)} de {m.group(2)} barrios (la próxima sigue con los demás)…"
                    guardar(etapa=etapa, mensaje=msg)
            if m := RE_NUEVOS.match(linea):
                c["encontrados"] += int(m.group(1))
            elif RE_INVESTIGADO.match(linea):
                c["investigados"] += 1
            elif m := RE_CALIFICADO.match(linea):
                c["calificados" if m.group(1) == "calificado" else "descartados"] += 1
            elif "error" in linea.lower() or "falta" in linea.lower() or "límite" in linea.lower():
                ultimo_error = linea.strip()[:300]
            guardar(**c)
        codigo = proc.wait()
        if codigo == 0:
            n = c["calificados"]
            msg = (f"Listo: {n} {'cliente nuevo calificado' if n == 1 else 'clientes nuevos calificados'}."
                   if n else "Listo, pero no apareció ningún negocio nuevo que encaje. Probá otro rubro o zona.")
            guardar(estado="listo", etapa="listo", mensaje=msg, fin=now())
        else:
            guardar(estado="error", etapa="listo", mensaje=ultimo_error or "La búsqueda falló.", fin=now())
    except Exception as e:  # noqa: BLE001 - lo que pase queda registrado en la búsqueda
        guardar(estado="error", etapa="listo", mensaje=f"La búsqueda falló: {e}"[:300], fin=now())
    finally:
        with _lock:
            _corriendo.pop(slug, None)
