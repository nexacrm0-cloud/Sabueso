"""Investigación de la web de cada negocio con Scrapling: contacto, redes y señales de oportunidad."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import unquote, urljoin, urlparse

from scrapling.parser import Selector

from . import seguridad

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
EMAIL_BASURA = re.compile(
    r"\.(png|jpe?g|gif|webp|svg|css|js)$|@(sentry|wixpress|example|ejemplo|domain|dominio)\.|"
    r"^(noreply|no-reply|donotreply)@",
    re.I,
)
REDES = {
    "instagram": "instagram.com",
    "facebook": "facebook.com",
    "tiktok": "tiktok.com",
    "linkedin": "linkedin.com",
    "youtube": "youtube.com",
}
WHATSAPP_RE = re.compile(r"(?:wa\.me/|api\.whatsapp\.com/send\?phone=|whatsapp\.com/send\?phone=)(\+?\d{8,15})")
PALABRAS_CONTACTO = ("contacto", "contact", "contactanos", "contactenos", "nosotros", "about")
# Páginas de "todos mis links" (Linktree y similares): suelen tener el WhatsApp, el Instagram y el email.
AGREGADORES = ("linktr.ee", "beacons.ai", "taplink.cc", "bio.link", "lnk.bio", "campsite.bio", "linkin.bio",
               "msha.ke", "linkbio.co", "solo.to")
MIN_TEXTO_LEGIBLE = 80  # menos texto que esto (y casi sin links): la página se arma con JavaScript o es un control anti-bots


def es_agregador(url: str | None) -> bool:
    host = urlparse(url if (url or "").startswith("http") else f"https://{url}").netloc.lower().removeprefix("www.")
    return any(host == a or host.endswith("." + a) for a in AGREGADORES)

# Señales que sugieren oportunidades para vender software / agentes IA.
SENALES_HTML = {
    "tiene_chat": re.compile(r"tawk\.to|intercom|crisp\.chat|zendesk|tidio|jivosite|manychat|botmaker", re.I),
    "tiene_reservas_online": re.compile(r"calendly|reservas?\s+online|turnos?\s+online|agenda\s+online|"
                                        r"doctoralia|turnito|booksy|agendapro|meitre|woki", re.I),
    "tiene_tienda_online": re.compile(r"woocommerce|shopify|tiendanube|mercadoshops|add[-_]to[-_]cart|"
                                      r"agregar al carrito", re.I),
    "tiene_formulario": re.compile(r"<form", re.I),
    "web_wix_o_plantilla": re.compile(r"wix\.com|wixstatic|godaddy|site123|webnode|jimdo", re.I),
}
COPYRIGHT_RE = re.compile(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?(\d{4})", re.I)


@dataclass
class Investigacion:
    emails: list[str] = field(default_factory=list)
    redes: dict[str, str] = field(default_factory=dict)
    whatsapp: str | None = None
    senales: list[str] = field(default_factory=list)
    texto: str = ""
    paginas: list[str] = field(default_factory=list)
    telefonos: list[str] = field(default_factory=list)  # links tel: de la web
    agregador: str | None = None  # link a su Linktree (o similar), si la web lo tiene
    error: str | None = None

    @property
    def email(self) -> str | None:
        return self.emails[0] if self.emails else None


def limpiar_email(e: str) -> str | None:
    e = unquote(e).strip().strip(".,;:").lower()
    e = e.split("?")[0]
    if not EMAIL_RE.fullmatch(e) or EMAIL_BASURA.search(e):
        return None
    return e


def ordenar_emails(emails: list[str], dominio_web: str | None) -> list[str]:
    """Prioriza emails del dominio propio y los genéricos de contacto."""
    preferidos = ("info", "contacto", "hola", "ventas", "administracion", "consultas", "turnos")

    def clave(e: str) -> tuple[int, int]:
        local, _, dom = e.partition("@")
        mismo_dominio = 0 if dominio_web and dom.endswith(dominio_web) else 1
        generico = 0 if local in preferidos else 1
        return (mismo_dominio, generico)

    return sorted(dict.fromkeys(emails), key=clave)


def analizar_html(html: str, url: str, juzgar_web: bool = True) -> Investigacion:
    """Extrae contacto, redes y señales de una página. No hace red: es la parte testeable.
    `juzgar_web=False` para páginas que no son la web del negocio (su Linktree): solo saca contactos."""
    page = Selector(html, url=url)
    inv = Investigacion(paginas=[url])
    hrefs = [h for h in page.css("a::attr(href)").getall() if h]
    for h in hrefs:
        if h.lower().startswith("tel:") and len(re.sub(r"\D", "", h)) >= 8:
            inv.telefonos.append(unquote(h[4:]).strip())
    inv.telefonos = list(dict.fromkeys(inv.telefonos))
    if not es_agregador(url):
        inv.agregador = next((h for h in hrefs + page.css("script::attr(src)").getall()
                              if h and h.startswith("http") and es_agregador(h)), None)

    emails: list[str] = []
    for h in hrefs:
        if h.lower().startswith("mailto:"):
            if e := limpiar_email(h[7:]):
                emails.append(e)
    texto = page.get_all_text(ignore_tags=("script", "style", "noscript"))
    for m in EMAIL_RE.findall(texto):
        if e := limpiar_email(m):
            emails.append(e)
    inv.emails = list(dict.fromkeys(emails))

    for h in hrefs:
        hl = h.lower()
        for red, dominio in REDES.items():
            if dominio in hl and red not in inv.redes and "/sharer" not in hl and "/share" not in hl:
                inv.redes[red] = h
        if not inv.whatsapp and (m := WHATSAPP_RE.search(h)):
            inv.whatsapp = m.group(1)

    titulo = (page.css("title::text").get() or "").strip()
    inv.texto = re.sub(r"\n{3,}", "\n\n", texto).strip()
    if titulo and titulo not in inv.texto:
        inv.texto = f"{titulo}\n\n{inv.texto}".strip()
    if not juzgar_web:
        return inv

    for nombre, rx in SENALES_HTML.items():
        if rx.search(html):
            inv.senales.append(nombre)
    if len(inv.texto) < MIN_TEXTO_LEGIBLE and len(hrefs) < 3 and not (inv.agregador or inv.emails or inv.whatsapp):
        # Página armada con JavaScript o un control anti-bots: no se puede juzgar si tiene WhatsApp,
        # si se ve bien en el celular, etc. Mejor no inventar señales.
        inv.senales.append("web_no_legible")
        return inv
    if not inv.whatsapp and "whatsapp" not in html.lower():
        inv.senales.append("sin_whatsapp_en_web")
    anios = [int(a) for a in COPYRIGHT_RE.findall(html)]
    if anios and max(anios) <= date.today().year - 3:
        inv.senales.append(f"web_desactualizada_copyright_{max(anios)}")
    if "viewport" not in html.lower():
        inv.senales.append("web_no_adaptada_a_celular")
    return inv


def sumar(inv: Investigacion, sub: Investigacion, url: str) -> None:
    """Agrega a `inv` los contactos encontrados en otra página."""
    inv.paginas.append(url)
    inv.emails = list(dict.fromkeys(inv.emails + sub.emails))
    inv.telefonos = list(dict.fromkeys(inv.telefonos + sub.telefonos))
    for k, v in sub.redes.items():
        inv.redes.setdefault(k, v)
    inv.whatsapp = inv.whatsapp or sub.whatsapp
    if inv.whatsapp and "sin_whatsapp_en_web" in inv.senales:
        inv.senales.remove("sin_whatsapp_en_web")
    if sub.texto:
        inv.texto += "\n\n" + sub.texto


def links_de_contacto(html: str, url: str) -> list[str]:
    page = Selector(html, url=url)
    base = urlparse(url).netloc
    out = []
    for h in page.css("a::attr(href)").getall():
        if not h or h.startswith(("mailto:", "tel:", "#", "javascript:")):
            continue
        full = urljoin(url, h)
        if urlparse(full).netloc != base:
            continue
        if any(p in full.lower() for p in PALABRAS_CONTACTO) and full not in out:
            out.append(full)
    return out[:2]


class SSRFBloqueada(Exception):
    """La URL apunta (o redirige) a una dirección no pública: no se abre."""


MAX_REDIRS = 5


def _fetch_seguro(url: str, timeout: int, retries: int):
    """Como Fetcher.get, pero valida la IP destino ANTES de conectar y sigue los redirects a mano,
    revalidando cada salto. Así una web (que la pone cualquiera en Google Maps) no puede llevar al
    servidor a la red interna ni a la metadata de la nube, ni directo ni vía redirect.

    Residual aceptado (DNS rebinding): validamos con getaddrinfo y curl vuelve a resolver al conectar;
    un atacante con DNS autoritativo propio podría responder una IP pública a la validación y una
    privada en la conexión, dentro de una ventana muy chica. Cerrarlo del todo exige fijar la IP en
    la conexión, que Scrapling/curl_cffi no exponen sin reemplazar el motor de scraping (riesgo para
    la función real). El ataque realista (poner una URL interna como web) ya queda bloqueado."""
    from scrapling.fetchers import Fetcher  # import diferido: carga pesada

    actual = url if url.startswith(("http://", "https://")) else "https://" + url
    for _ in range(MAX_REDIRS + 1):
        if not seguridad.url_externa_segura(actual):
            raise SSRFBloqueada(actual)
        # follow_redirects=False: curl no sigue solo; cada salto pasa por la validación de arriba.
        resp = Fetcher.get(actual, timeout=timeout, stealthy_headers=True, follow_redirects=False, retries=retries)
        if getattr(resp, "status", 200) in (301, 302, 303, 307, 308):
            destino = (resp.headers or {}).get("location") or (resp.headers or {}).get("Location")
            if not destino:
                return resp
            actual = urljoin(actual, destino)
            continue
        return resp
    raise SSRFBloqueada(f"demasiados redirects: {url}")


def investigar(url: str, max_texto: int = 6000) -> Investigacion:
    """Visita la home y hasta 2 páginas de contacto/nosotros del mismo sitio."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        resp = _fetch_seguro(url, timeout=20, retries=1)
    except SSRFBloqueada:
        return Investigacion(error="La web apunta a una dirección no pública; no se abrió (posible SSRF)")
    except Exception as e:  # noqa: BLE001 - cualquier fallo de red se registra en el lead
        return Investigacion(error=f"No se pudo abrir la web: {type(e).__name__}: {e}"[:300])
    if getattr(resp, "status", 200) >= 400:
        return Investigacion(error=f"La web respondió {resp.status}")

    html = resp.html_content
    final_url = getattr(resp, "url", url) or url
    if es_agregador(final_url):  # el "sitio web" es su Linktree: solo contactos
        inv = analizar_html(html, final_url, juzgar_web=False)
        inv.senales.append("usa_linktree_como_web")
    else:
        inv = analizar_html(html, final_url)

    extras = links_de_contacto(html, final_url) if not es_agregador(final_url) else []
    if inv.agregador and not (inv.whatsapp and inv.email and inv.redes.get("instagram")):
        extras.append(inv.agregador)
    for extra in extras:
        try:
            r2 = _fetch_seguro(extra, timeout=15, retries=0)
        except Exception:  # noqa: BLE001 - SSRF bloqueada o fallo de red: se saltea ese link
            continue
        if getattr(r2, "status", 200) >= 400:
            continue
        sumar(inv, analizar_html(r2.html_content, extra, juzgar_web=not es_agregador(extra)), extra)

    dominio = urlparse(final_url).netloc.removeprefix("www.")
    inv.emails = ordenar_emails(inv.emails, dominio)
    inv.texto = inv.texto[:max_texto]
    return inv
