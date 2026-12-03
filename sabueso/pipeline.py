"""Pasos del proceso: buscar -> investigar -> Instagram -> calificar."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from . import ai, apify, canales, competencia, instagram, places, research, seguridad
from .db import DB, now
from .settings import Punto, catalogo, config_cliente, env, puntos_de

Log = Callable[[str], None]


def fuente() -> str:
    """De dónde salen los negocios: 'apify' o 'google' (SABUESO_FUENTE).
    Si está vacío se usa Apify, salvo que solo esté cargada la clave de Google Places."""
    f = env("SABUESO_FUENTE").lower()
    if f in ("apify", "google"):
        return f
    return "google" if env("GOOGLE_PLACES_API_KEY") and not apify.configurado() else "apify"


def costo(nombre: str, defecto: float) -> float:
    """Costo unitario en USD (se puede ajustar en .env si cambian los precios)."""
    try:
        return float(env(nombre, str(defecto)))
    except ValueError:
        return defecto


def elegir_puntos(db: DB, rubro: str, zona: str, max_barrios: int = 0) -> list[Punto]:
    """Los barrios a recorrer. Si la zona tiene más de `max_barrios`, rota: primero los que nunca se buscaron
    para este rubro (en el orden del archivo de zonas) y después los que se buscaron hace más tiempo."""
    puntos = puntos_de(zona)
    if not max_barrios or len(puntos) <= max_barrios:
        return puntos
    hechos = db.barrios_buscados(rubro)
    orden = sorted(range(len(puntos)), key=lambda i: (puntos[i].nombre in hechos, hechos.get(puntos[i].nombre, ""), i))
    return [puntos[i] for i in orden[:max_barrios]]


def buscar(db: DB, rubro: str, zona: str, max_por_punto: int, log: Log, max_barrios: int = 0) -> int:
    usa_apify = fuente() == "apify"
    buscador = apify.buscar if usa_apify else places.buscar
    puntos = elegir_puntos(db, rubro, zona, max_barrios)
    total = len(puntos_de(zona))
    if len(puntos) < total:
        log(f"Esta vez: {len(puntos)} de {total} barrios ({', '.join(p.nombre for p in puntos)}). "
            "La próxima búsqueda sigue con los demás.")
    if usa_apify:
        log("Buscando con Apify (2 barrios a la vez, unos 30 segundos cada uno)...")

    def traer(punto: Punto):
        return punto, list(buscador(rubro, punto, max_resultados=max_por_punto))

    nuevos = basura = 0
    with ThreadPoolExecutor(max_workers=2) as ex:  # el plan gratis de Apify permite 2 corridas a la vez
        for punto, resultados in ex.map(traer, puntos):
            n_punto = 0
            db.registrar_uso("maps", len(resultados),
                             len(resultados) * costo("COSTO_MAPS_USD", apify.costo_por_lugar() if usa_apify else 0.032),
                             f"{rubro} en {punto.nombre}")
            db.marcar_barrio(rubro, punto.nombre, len(resultados))
            for neg in resultados:
                motivo = es_basura(neg)
                ok = db.insertar_lead(
                    place_id=neg.place_id, nombre=neg.nombre, rubro=rubro, zona=punto.nombre,
                    direccion=neg.direccion, telefono=neg.telefono, web=neg.web, maps_url=neg.maps_url,
                    rating=neg.rating, resenas=neg.resenas, tipos=neg.tipos, maps_info=neg.extra or None,
                    **({"estado": "descartado", "error": motivo} if motivo else {}),
                )
                n_punto += ok and not motivo
                basura += ok and bool(motivo)
            nuevos += n_punto
            log(f"{punto.nombre}: {n_punto} nuevos")
    if basura:
        log(f"Descartados sin revisar (no son negocios o no tienen ningún dato): {basura}")
    return nuevos


CATEGORIAS_BASURA = ("complejo de apartamentos", "complejo de viviendas", "urbanización", "edificio de apartamentos",
                     "condominio", "barrio cerrado", "barrio privado", "residencia", "vivienda", "casa particular")
NOMBRES_BASURA = {"casa", "casa nueva", "mi casa", "local", "depto", "departamento", "oficina", "edificio", "lote"}


CADENAS = ("re/max", "remax", "century 21", "coldwell banker", "keller williams", "toribio achaval", "mcdonald",
           "burger king", "mostaza", "wendy", "kfc", "starbucks", "havanna", "cafe martinez", "café martínez",
           "grido", "freddo", "lucciano", "rapanui", "subway", "pizza hut", "domino's", "farmacity", "supermercado dia",
           "carrefour", "coto", "jumbo", "megatlon", "sportclub", "smart fit", "open 25", "le pain quotidien")


def es_cadena(nombre: str) -> bool:
    """Cadenas y franquicias grandes: deciden el software en la casa central, no sirven como prospecto.
    Se pueden sumar más en catalogo.yaml -> vendedor.excluir."""
    from .settings import _normal
    n = _normal(nombre or "")
    extra = tuple(_normal(x) for x in ((catalogo().get("vendedor") or {}).get("excluir") or []))
    return any(re.search(rf"(?<![a-z0-9]){re.escape(_normal(c))}(?![a-z0-9])", n) for c in CADENAS + extra)


def es_basura(neg) -> str | None:
    """Motivo para descartar un resultado sin gastar en revisarlo, o None si parece un negocio de verdad."""
    from .settings import _normal
    if es_cadena(neg.nombre):
        return "Cadena o franquicia (decide en la casa central)"
    categorias = _normal(neg.tipos or "")
    if any(c in categorias for c in (_normal(x) for x in CATEGORIAS_BASURA)):
        return f"No es un negocio ({neg.tipos})"
    nombre = _normal(neg.nombre or "")
    if len(nombre) < 3 or nombre in NOMBRES_BASURA:
        return "Nombre genérico: no parece un negocio"
    if not neg.telefono and not neg.web and not neg.resenas:
        return "Sin teléfono, web ni reseñas en Google"
    return None


def senales_maps(info: dict | None) -> list[str]:
    """Señales que salen de la ficha de Google Maps."""
    if not info:
        return []
    out = []
    if info.get("perfil_sin_reclamar"):
        out.append("perfil_google_sin_reclamar")
    horarios = info.get("horarios") or {}
    texto = " ".join(horarios.values()).lower()
    if any(x in texto for x in ("a.m.", "12 am", "24 horas", "open 24", "11 pm", "11:30 pm", "midnight")):
        out.append("horario_extendido")
    if any(d in horarios and "cerrado" not in horarios[d].lower() for d in ("sábado", "domingo")):
        out.append("abre_fines_de_semana")
    if (info.get("imagesCount") or 0) >= 100:
        out.append("perfil_google_activo")
    servicios = " ".join(info.get("servicios") or []).lower()
    if info.get("reserveTableUrl") or "sí acepta reserv" in servicios or "sí reserv" in servicios:
        out.append("acepta_reservas")
    if "sí entrega a domicilio" in servicios or "sí delivery" in servicios:
        out.append("hace_delivery")
    return out


def investigar_lead(db: DB, lead: dict) -> str:
    """Revisa la web (si tiene) y define por qué canales se lo puede contactar."""
    maps = senales_maps(lead.get("maps_info"))
    celular_google = canales.whatsapp_probable(lead.get("telefono"))
    web = lead.get("web") or ""
    red_como_web = canales.red_social(web)
    if red_como_web == "linktree":
        red_como_web = None  # su Linktree se puede leer: ahí suelen estar el WhatsApp y el Instagram
    if not web or red_como_web:
        # Muchos negocios ponen su Instagram o Facebook como "sitio web" en Google Maps.
        senales = maps + ["sin_web"] + ([f"usa_{red_como_web}_como_web"] if red_como_web else [])
        instagram = canales.usuario_instagram(web) if red_como_web == "instagram" else None
        redes = {red_como_web: web} if red_como_web else {}
        contactable = celular_google or instagram or canales.tiene_telefono(lead)
        estado = "investigado" if contactable else "sin_contacto"
        db.actualizar(lead["id"], estado=estado, senales=senales, whatsapp=celular_google, instagram=instagram,
                      redes=redes, error=None if contactable else "Sin web, teléfono ni Instagram")
        return estado
    inv = research.investigar(web)
    celular_web = next((c for t in inv.telefonos if (c := canales.celular_ar(t))), None)
    whatsapp = canales.whatsapp_de_link(inv.whatsapp) or celular_google or celular_web
    instagram = canales.usuario_instagram(inv.redes.get("instagram"))
    campos = dict(emails=inv.emails, email=inv.email, redes=inv.redes, whatsapp=whatsapp,
                  instagram=instagram, senales=maps + inv.senales, texto_web=inv.texto, error=inv.error)
    contactable = inv.email or whatsapp or instagram or canales.tiene_telefono(lead)
    estado = "investigado" if contactable else "sin_contacto"
    db.actualizar(lead["id"], estado=estado, **campos)
    return estado


def enriquecer_instagram(db: DB, limite: int, log: Log) -> int:
    """Trae el perfil de Instagram de los leads investigados que tienen usuario y todavía no se consultó.
    Devuelve cuántos perfiles se encontraron."""
    leads = [l for l in db.leads(["investigado"]) if l.get("instagram") and not l.get("ig")][:limite]
    if not leads:
        return 0
    log(f"Consultando {len(leads)} perfiles de Instagram en Apify...")
    datos = instagram.perfiles([l["instagram"] for l in leads])
    db.registrar_uso("instagram", len(leads), len(leads) * costo("COSTO_INSTAGRAM_USD", 0.0026))
    encontrados = 0
    for lead in leads:
        p = datos.get(lead["instagram"].lower())
        if not p:
            db.actualizar(lead["id"], ig={"no_encontrado": True})
            continue
        encontrados += 1
        senales = list(dict.fromkeys((lead.get("senales") or []) + instagram.senales(p)))
        whatsapp = lead.get("whatsapp") or instagram.whatsapp_del_perfil(p)
        email = lead.get("email") or (p.get("businessEmail") or p.get("publicEmail") or None)
        bio = p.get("externalUrl") or ""
        if research.es_agregador(bio) and not (whatsapp and email):
            sub = research.investigar(bio)  # su Linktree: WhatsApp y email que no están en la bio
            whatsapp = whatsapp or canales.whatsapp_de_link(sub.whatsapp)
            email = email or sub.email
        db.actualizar(lead["id"], ig=instagram.resumen(p), senales=senales, whatsapp=whatsapp, email=email,
                      emails=lead.get("emails") or ([email] if email else []))
    return encontrados


def calificar_lead(db: DB, lead: dict) -> ai.Evaluacion:
    """La IA califica el negocio. Si encaja queda 'calificado' (listo para el agente de mensajes)."""
    if es_cadena(lead["nombre"]):  # por si entró antes del filtro: no gastamos IA
        db.actualizar(lead["id"], estado="descartado", error="Cadena o franquicia (decide en la casa central)")
        return ai.Evaluacion(encaja=False, producto="ninguno", encaje=0, necesidad=0, tamano=0, canal="",
                             motivo="Cadena o franquicia", observacion="")
    disponibles = canales.disponibles(lead)
    if seguridad.hay_inyeccion([lead.get("texto_web"), lead.get("ig"), lead.get("maps_info")]) \
            and "texto_sospechoso" not in (lead.get("senales") or []):
        lead = {**lead, "senales": (lead.get("senales") or []) + ["texto_sospechoso"]}
        db.actualizar(lead["id"], senales=lead["senales"])
    usa = competencia.senales(lead)
    if usa:
        lead = {**lead, "senales": list(dict.fromkeys((lead.get("senales") or []) + usa))}
        db.actualizar(lead["id"], senales=lead["senales"])
    ev = ai.evaluar(lead, disponibles, preferencias(db))
    db.registrar_uso("ia", 1, costo("COSTO_IA_USD", 0.0))
    ids = {p["id"] for p in catalogo()["productos"]}
    producto = ev.producto if ev.producto in ids else None
    canal = ev.canal if ev.canal in disponibles else (disponibles[0] if disponibles else None)
    encaja = ev.encaja and producto is not None and canal is not None
    db.actualizar(
        lead["id"], puntaje=ev.puntaje, producto=producto, motivo=ev.motivo, canal=canal,
        puntaje_detalle={"encaje": ev.encaje, "necesidad": ev.necesidad, "tamano": ev.tamano, "contacto": ev.contacto,
                         "evidencias": ev.evidencias},
        observacion=(ev.observacion.strip() or None) if encaja else None,
        estado="calificado" if encaja else "descartado", error=None,
        calificado_en=now() if encaja else None,
    )
    return ev


def preferencias(db: DB, maximo: int = 12) -> str:
    """Resumen de lo que el cliente marcó como bueno o malo en el panel (lo más reciente primero)."""
    filas = db.conn.execute(
        "SELECT nombre, rubro, producto, feedback, feedback_motivo, observacion FROM leads "
        "WHERE feedback IS NOT NULL ORDER BY feedback_fecha DESC LIMIT ?", (maximo,)).fetchall()
    lineas = []
    for nombre, rubro, producto, fb, motivo, obs in filas:
        if fb == "malo":
            lineas.append(f"- NO le sirvió: {nombre} ({rubro}, producto {producto or '-'})"
                          + (f". Motivo: {motivo}" if motivo else ""))
        else:
            lineas.append(f"- Buen cliente: {nombre} ({rubro}, producto {producto or '-'})"
                          + (f". {motivo or obs}" if (motivo or obs) else ""))
    return "\n".join(lineas)


def cupo_mes(db: DB, slug: str | None = None) -> int | None:
    """Cuántos prospectos calificados le quedan este mes según el plan (None = sin límite)."""
    limite = int(((config_cliente(slug) or {}).get("limites") or {}).get("prospectos_mes") or 0)
    if limite <= 0:
        return None
    return max(0, limite - db.calificados_mes())
