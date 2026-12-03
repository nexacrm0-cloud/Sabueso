"""Base de datos SQLite de Sabueso. Es también la entrega al agente que manda los mensajes.

Contrato con el agente de mensajes (ver docs/INTEGRACION.md):
- Lee la vista `clientes_listos` (calificados y todavía no contactados, ordenados por puntaje).
- Escribe SOLO las columnas `contactado`, `resultado` y `notas`. No toca el resto.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .settings import db_path

ESTADOS = (
    "nuevo",         # recién encontrado en Google Maps
    "investigado",   # web e Instagram revisados, tiene algún canal de contacto
    "sin_contacto",  # no se encontró email, celular ni Instagram
    "calificado",    # la IA dice que encaja: listo para el agente de mensajes
    "descartado",    # no encaja con ningún producto
    "error",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    place_id TEXT UNIQUE,
    nombre TEXT NOT NULL,
    rubro TEXT,
    zona TEXT,
    direccion TEXT,
    telefono TEXT,
    web TEXT,
    maps_url TEXT,
    rating REAL,
    resenas INTEGER,
    tipos TEXT,
    -- contacto
    email TEXT,
    emails TEXT,          -- JSON list
    whatsapp TEXT,        -- celular apto WhatsApp: solo dígitos, con 549
    instagram TEXT,       -- usuario de Instagram
    redes TEXT,           -- JSON dict
    ig TEXT,              -- JSON: perfil de Instagram (bio, seguidores...)
    maps_info TEXT,       -- JSON: datos de Google Maps (horarios, servicios, reseñas…)
    senales TEXT,         -- JSON list: señales de oportunidad
    texto_web TEXT,
    -- calificación (IA)
    puntaje INTEGER,
    producto TEXT,        -- id del catálogo (nexa, mesalq, nido, chasqui, cotorra, topo, sabueso)
    canal TEXT,           -- canal sugerido para el primer contacto: email | whatsapp | instagram
    motivo TEXT,          -- por qué encaja
    observacion TEXT,     -- dato concreto del negocio para abrir la conversación
    puntaje_detalle TEXT, -- JSON: {encaje, necesidad, tamano, contacto, evidencias: [...]}
    calificado_en TEXT,   -- cuándo lo calificó la IA (para el límite mensual del plan)
    estado TEXT NOT NULL DEFAULT 'nuevo',
    error TEXT,
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL,
    -- columnas que escribe el agente de mensajes
    contactado TEXT,      -- fecha del primer contacto
    resultado TEXT,       -- ej.: enviado, respondio, interesado, no_interesado, baja
    notas TEXT,
    -- lo que marca el cliente en el panel (se usa para calibrar a la IA)
    feedback TEXT,        -- bueno | malo
    feedback_motivo TEXT,
    feedback_fecha TEXT
);
CREATE INDEX IF NOT EXISTS idx_leads_estado ON leads(estado);
CREATE TABLE IF NOT EXISTS uso (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha TEXT NOT NULL,
    tipo TEXT NOT NULL,       -- maps | instagram | ia
    cantidad INTEGER NOT NULL,
    costo_usd REAL NOT NULL DEFAULT 0,
    detalle TEXT
);
CREATE TABLE IF NOT EXISTS busquedas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rubro TEXT NOT NULL,
    zona TEXT NOT NULL,
    cantidad INTEGER NOT NULL,
    estado TEXT NOT NULL,     -- corriendo | listo | error | interrumpida
    etapa TEXT,               -- buscando | investigando | instagram | calificando | listo
    encontrados INTEGER DEFAULT 0,
    investigados INTEGER DEFAULT 0,
    calificados INTEGER DEFAULT 0,
    descartados INTEGER DEFAULT 0,
    mensaje TEXT,
    inicio TEXT NOT NULL,
    fin TEXT
);
CREATE TABLE IF NOT EXISTS barrios_buscados (
    rubro TEXT NOT NULL,      -- en minúsculas
    barrio TEXT NOT NULL,
    fecha TEXT NOT NULL,
    resultados INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (rubro, barrio)
);
CREATE TABLE IF NOT EXISTS visitas (
    usuario TEXT PRIMARY KEY,
    ultima TEXT NOT NULL,     -- último movimiento en el panel
    anterior TEXT             -- cuándo terminó la visita anterior: "nuevos desde tu última visita"
);
CREATE VIEW IF NOT EXISTS clientes_listos AS
    SELECT id, nombre, rubro, zona, direccion, producto, puntaje, canal, email, whatsapp, instagram,
           telefono, web, maps_url, rating, resenas, motivo, observacion, senales, ig, actualizado
    FROM leads
    WHERE estado = 'calificado' AND contactado IS NULL
    ORDER BY puntaje DESC, id;
"""

JSON_FIELDS = {"emails", "redes", "senales", "ig", "maps_info", "puntaje_detalle"}
VERSION = 8  # subir cuando cambie el esquema: la migración corre una sola vez por versión

# Columnas de versiones anteriores (cuando Sabueso también redactaba y enviaba).
OBSOLETAS = ("asunto", "cuerpo", "demo_url", "wa_obs", "mensaje_id", "seguimientos", "ultimo_contacto",
             "respondio", "enviado", "respuesta")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path | str | None = None):
        if path is None:
            path = db_path()
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        if self.conn.execute("PRAGMA user_version").fetchone()[0] < VERSION:
            self.conn.execute("PRAGMA journal_mode=WAL")  # el agente de mensajes lee mientras Sabueso escribe
            self._migrar_antes()
            self.conn.executescript(SCHEMA)
            self.conn.execute(f"PRAGMA user_version = {VERSION}")
            self.conn.commit()

    def _migrar_antes(self) -> None:
        """Adapta bases creadas por versiones anteriores, conservando los datos."""
        existentes = {r[1] for r in self.conn.execute("PRAGMA table_info(leads)")}
        if not existentes:
            return
        modelo = sqlite3.connect(":memory:")
        modelo.executescript(SCHEMA)
        for _, col, tipo, _, _, _ in modelo.execute("PRAGMA table_info(leads)"):
            if col not in existentes:
                self.conn.execute(f"ALTER TABLE leads ADD COLUMN {col} {tipo}")
        modelo.close()
        if "enviado" in existentes:
            self.conn.execute("UPDATE leads SET contactado = COALESCE(contactado, enviado) WHERE enviado IS NOT NULL")
        if "respuesta" in existentes:
            self.conn.execute("UPDATE leads SET resultado = COALESCE(resultado, respuesta)")
        self.conn.execute("UPDATE leads SET estado = 'calificado' "
                          "WHERE estado IN ('borrador', 'enviado', 'respondio')")
        self.conn.execute("UPDATE leads SET calificado_en = actualizado "
                          "WHERE estado = 'calificado' AND calificado_en IS NULL")
        self.conn.execute("DROP VIEW IF EXISTS clientes_listos")
        for col in OBSOLETAS:
            if col in existentes:
                self.conn.execute(f"ALTER TABLE leads DROP COLUMN {col}")
        self.conn.commit()

    # --- leads -------------------------------------------------------------
    def _columnas(self, tabla: str) -> set[str]:
        """Columnas reales de una tabla (cacheadas). Usado para no interpolar en el SQL ningún
        nombre de columna que no exista: los nombres van por f-string, así que una clave de más
        (si alguna vez llegara input del usuario a estos **campos) sería inyección."""
        if tabla not in ("leads", "busquedas"):
            raise ValueError(f"tabla no permitida: {tabla}")
        cache = self.__dict__.setdefault("_cols_cache", {})
        if tabla not in cache:
            cache[tabla] = {fila[1] for fila in self.conn.execute(f"PRAGMA table_info({tabla})")}
        return cache[tabla]

    def _validar_columnas(self, campos: dict, tabla: str = "leads") -> None:
        desconocidas = set(campos) - self._columnas(tabla)
        if desconocidas:
            raise ValueError(f"columnas desconocidas para {tabla}: {sorted(desconocidas)}")

    def insertar_lead(self, **campos: Any) -> bool:
        """Inserta un lead nuevo. Devuelve False si ya existía (mismo place_id)."""
        campos = _encode(campos)
        campos.setdefault("estado", "nuevo")
        campos["creado"] = campos["actualizado"] = now()
        self._validar_columnas(campos)
        cols = ", ".join(campos)
        marks = ", ".join("?" for _ in campos)
        cur = self.conn.execute(
            f"INSERT OR IGNORE INTO leads ({cols}) VALUES ({marks})", tuple(campos.values())
        )
        self.conn.commit()
        return cur.rowcount == 1

    def actualizar(self, lead_id: int, **campos: Any) -> None:
        campos = _encode(campos)
        campos["actualizado"] = now()
        self._validar_columnas(campos)
        sets = ", ".join(f"{k} = ?" for k in campos)
        self.conn.execute(f"UPDATE leads SET {sets} WHERE id = ?", (*campos.values(), lead_id))
        self.conn.commit()

    def lead(self, lead_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return _decode(row) if row else None

    def leads(self, estados: Iterable[str] | None = None, limite: int | None = None,
              orden: str = "id") -> list[dict]:
        sql, args = "SELECT * FROM leads", []
        if estados:
            estados = list(estados)
            sql += f" WHERE estado IN ({', '.join('?' for _ in estados)})"
            args += estados
        sql += f" ORDER BY {orden}"
        if limite:
            sql += " LIMIT ?"
            args.append(limite)
        return [_decode(r) for r in self.conn.execute(sql, args)]

    def listos(self, limite: int | None = None) -> list[dict]:
        """Lo que ve el agente de mensajes: calificados y sin contactar."""
        sql = "SELECT * FROM clientes_listos" + (" LIMIT ?" if limite else "")
        return [_decode(r) for r in self.conn.execute(sql, (limite,) if limite else ())]

    # --- uso y límites -------------------------------------------------------
    def registrar_uso(self, tipo: str, cantidad: int, costo_usd: float = 0.0, detalle: str = "") -> None:
        if cantidad <= 0:
            return
        self.conn.execute("INSERT INTO uso (fecha, tipo, cantidad, costo_usd, detalle) VALUES (?, ?, ?, ?, ?)",
                          (now(), tipo, cantidad, round(costo_usd, 5), detalle))
        self.conn.commit()

    def uso_mes(self, mes: str | None = None) -> dict[str, dict]:
        """{tipo: {cantidad, costo_usd}} del mes (AAAA-MM, por defecto el actual)."""
        mes = mes or now()[:7]
        filas = self.conn.execute("SELECT tipo, sum(cantidad), sum(costo_usd) FROM uso WHERE fecha LIKE ? "
                                  "GROUP BY tipo", (f"{mes}%",))
        return {t: {"cantidad": c, "costo_usd": round(u or 0, 4)} for t, c, u in filas}

    def registrar_visita(self, usuario: str, pausa_min: int = 30) -> str | None:
        """Anota que el usuario entró al panel y devuelve desde cuándo contar "nuevos" (None la primera vez).
        Si vuelve dentro de `pausa_min` minutos es la misma visita: no se reinicia el "desde"."""
        from datetime import datetime, timedelta
        ahora = now()
        fila = self.conn.execute("SELECT ultima, anterior FROM visitas WHERE usuario = ?", (usuario,)).fetchone()
        if fila is None:
            self.conn.execute("INSERT INTO visitas (usuario, ultima, anterior) VALUES (?, ?, NULL)", (usuario, ahora))
            self.conn.commit()
            return None
        ultima, anterior = fila
        corte = (datetime.fromisoformat(ahora) - timedelta(minutes=pausa_min)).isoformat(timespec="seconds")
        if ultima < corte:  # visita nueva: lo nuevo se cuenta desde el final de la anterior
            anterior = ultima
        self.conn.execute("UPDATE visitas SET ultima = ?, anterior = ? WHERE usuario = ?", (ahora, anterior, usuario))
        self.conn.commit()
        return anterior

    def marcar_barrio(self, rubro: str, barrio: str, resultados: int) -> None:
        self.conn.execute("INSERT INTO barrios_buscados (rubro, barrio, fecha, resultados) VALUES (?, ?, ?, ?) "
                          "ON CONFLICT(rubro, barrio) DO UPDATE SET fecha = excluded.fecha, resultados = excluded.resultados",
                          (rubro.lower().strip(), barrio, now(), resultados))
        self.conn.commit()

    def barrios_buscados(self, rubro: str) -> dict[str, str]:
        """{barrio: última fecha en que se buscó este rubro}."""
        return dict(self.conn.execute("SELECT barrio, fecha FROM barrios_buscados WHERE rubro = ?",
                                      (rubro.lower().strip(),)))

    def calificados_mes(self, mes: str | None = None) -> int:
        mes = mes or now()[:7]
        return self.conn.execute("SELECT count(*) FROM leads WHERE estado = 'calificado' AND calificado_en LIKE ?",
                                 (f"{mes}%",)).fetchone()[0]

    def conteo_por_estado(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT estado, COUNT(*) FROM leads GROUP BY estado")
        return {e: n for e, n in rows}


def _encode(campos: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS and v is not None else v)
        for k, v in campos.items()
    }


def _decode(row: sqlite3.Row) -> dict:
    d = dict(row)
    for k in JSON_FIELDS:
        if d.get(k):
            d[k] = json.loads(d[k])
    return d
