# Cómo usa los clientes de Sabueso el agente de mensajes

Sabueso guarda los prospectos de **cada cliente** en su propia base SQLite:
`clientes/<slug>/data/sabueso.db` (los tuyos: `clientes/matias/data/sabueso.db`).
El agente de mensajes la lee directamente. Si los dos corren en el mismo servidor, alcanza con que
apunten a la misma carpeta (en Docker: el mismo volumen `./clientes`). La lista de clientes son las
carpetas de `clientes/` que tienen `cliente.yaml`; ahí también está el nombre del cliente.

## Qué leer

La vista **`clientes_listos`** tiene los negocios calificados que **todavía nadie contactó**, ordenados
del mejor al peor puntaje:

```sql
SELECT * FROM clientes_listos LIMIT 20;
```

| Columna | Qué es |
|---|---|
| `id` | Identificador del lead (para escribir el resultado) |
| `nombre`, `rubro`, `zona`, `direccion` | El negocio |
| `producto` | Qué ofrecerle: un `id` del `catalogo.yaml` de ese cliente (en Obelisco: `nexa`, `mesalq`, `nido`, `chasqui`…) |
| `puntaje` | 0 a 100: qué tan buen cliente parece. Suma de `puntaje_detalle` (JSON): `encaje` (0-40), `necesidad` (0-30), `tamano` (0-15), `contacto` (0-15), y `evidencias`: lista de pruebas concretas del problema (ej. una reseña que se queja de demoras). Útiles para el primer mensaje |
| `canal` | Canal sugerido para el primer contacto: `whatsapp`, `email`, `instagram` o `llamada` (teléfono para llamar, en `telefono`) |
| `email` | Email (si se encontró) |
| `whatsapp` | Celular en formato internacional sin `+` (ej. `5491100000000`) |
| `instagram` | Usuario de Instagram, sin `@` |
| `telefono`, `web`, `maps_url`, `rating`, `resenas` | Datos de Google Maps |
| `motivo` | Por qué encaja con el producto |
| `observacion` | Un dato concreto del negocio para abrir la conversación (ej. "toman los turnos por WhatsApp desde la bio") |
| `senales` | JSON con las señales detectadas (ej. `["sin_web", "turnos_por_whatsapp"]`) |
| `ig` | JSON con el perfil de Instagram: `bio`, `seguidores`, `publicaciones`, `link_bio`, etc. |

Ojo con el `whatsapp`: algunos números se dedujeron de celulares cargados sin el 9 en Google Maps.
Si WhatsApp dice que el número no existe, marcalo con `resultado = 'numero_invalido'`.

## Qué escribir

El agente de mensajes escribe **solo** estas columnas de la tabla `leads` (no toca el resto, que es de Sabueso).
Ojo: el usuario también puede escribirlas desde el panel ("Ya lo contacté", notas), así que no las pises
sin leerlas antes:

| Columna | Cuándo |
|---|---|
| `contactado` | Fecha y hora del primer mensaje (ISO, ej. `2026-11-24T10:30:00-03:00`). Con esto el lead sale de `clientes_listos`. |
| `resultado` | Lo que pasó: `enviado`, `respondio`, `interesado`, `reunion`, `cliente`, `no_interesado`, `baja`, `numero_invalido`… |
| `notas` | Texto libre (lo que respondió, etc.) |

```sql
UPDATE leads SET contactado = '2026-11-24T10:30:00-03:00', resultado = 'enviado' WHERE id = 42;
```

Si alguien pide la baja, marcá `resultado = 'baja'`: Sabueso nunca vuelve a crear el mismo negocio
(usa el identificador de Google Maps), así que no reaparece en `clientes_listos`.

## Ejemplo en Python

```python
import sqlite3
from datetime import datetime

con = sqlite3.connect("/ruta/a/sabueso/clientes/matias/data/sabueso.db", timeout=30)
con.row_factory = sqlite3.Row
for c in con.execute("SELECT * FROM clientes_listos WHERE canal = 'whatsapp' LIMIT 10"):
    print(c["nombre"], c["whatsapp"], c["producto"], c["observacion"])
    # ... enviar el mensaje ...
    con.execute("UPDATE leads SET contactado = ?, resultado = 'enviado' WHERE id = ?",
                (datetime.now().astimezone().isoformat(timespec="seconds"), c["id"]))
    con.commit()
```

La base está en modo WAL: el agente de mensajes puede leer mientras Sabueso está escribiendo.

## Lo que marca el usuario en el panel

- `feedback` = `bueno` o `malo` (+ `feedback_motivo`): "Buen cliente" / "No me sirve". Los marcados como malos
  pasan a `estado = 'descartado'` y salen de `clientes_listos`. Sabueso usa estas marcas para calibrar a la IA.
- `puntaje_detalle` (JSON): `encaje`, `necesidad`, `tamano`, `contacto`, `evidencias`. `senales` puede incluir
  `usa_sistema:<nombre>` si el negocio ya usa un sistema parecido (Tokko Broker, Meitre, Fudo…).
