"""Demo pública (/probar): cada visita crea su demo, nada sale a internet y se borra al vencer."""
import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from sabueso import demo, onboarding, panel, settings
from sabueso.db import DB


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    d = tmp_path / "clientes"
    d.mkdir()
    for mod in (settings, onboarding):
        monkeypatch.setattr(mod, "CLIENTES_DIR", d)
    monkeypatch.setattr(settings, "_cliente_actual", None)
    monkeypatch.setenv("SABUESO_DEMO", "1")
    monkeypatch.setenv("PANEL_CLAVE", "")
    monkeypatch.setenv("PANEL_PROXY", "1")
    monkeypatch.setenv("PANEL_SECRETO", "x" * 32)
    monkeypatch.setattr(demo, "PAUSA", 0.01)
    monkeypatch.setattr(demo, "limpiar_cada_hora", lambda: None)
    return d


def _cliente(ip="1.2.3.4"):
    c = TestClient(panel.crear_app(), base_url="https://sabueso.test")
    c.headers["x-forwarded-for"] = ip
    return c


def test_probar_crea_una_demo_y_entra_directo(entorno):
    c = _cliente()
    c.follow_redirects = False
    r = c.get("/probar", params={"origen": "instagram"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    c.cookies.update(r.cookies)
    yo = c.get("/api/yo").json()
    slug = yo["cliente"]
    assert slug.startswith("demo-") and yo["demo"]["vence"] == (date.today() + timedelta(days=7)).isoformat()
    assert settings.config_cliente(slug)["nombre"] == "Prospecto · Instagram"
    leads = c.get("/api/leads").json()
    assert leads["total"] >= 8
    # nada real: ningún negocio de la demo tiene WhatsApp, Instagram, mail ni web
    for l in DB(settings.db_path(slug)).leads():
        assert not (l["whatsapp"] or l["instagram"] or l["email"] or l["web"] or l["telefono"])


def test_cada_visita_es_otra_demo_y_no_ve_las_demas(entorno):
    a, b = _cliente("1.1.1.1"), _cliente("2.2.2.2")
    a.get("/probar"); b.get("/probar")
    sa, sb = a.get("/api/yo").json()["cliente"], b.get("/api/yo").json()["cliente"]
    assert sa != sb
    assert a.get("/api/leads", params={"cliente": sb}).status_code == 200
    assert a.get("/api/yo").json()["cliente"] == sa  # un cliente nunca puede ver a otro


def test_limites_por_ip_y_por_dia(entorno, monkeypatch):
    c = _cliente("9.9.9.9")
    c.follow_redirects = False
    assert [c.get("/probar").status_code for _ in range(4)] == [303, 303, 303, 429]
    monkeypatch.setenv("DEMO_MAX_DIA", "3")
    assert _cliente("8.8.8.8").get("/probar", follow_redirects=False).status_code == 429


def test_busqueda_simulada_no_sale_a_internet(entorno, monkeypatch):
    monkeypatch.setattr("sabueso.busquedas.iniciar", lambda *a, **k: pytest.fail("búsqueda real en la demo"))
    c = _cliente()
    c.get("/probar")
    antes = c.get("/api/leads").json()["total"]
    r = c.post("/api/busqueda", json={"rubro": "ferretería", "zona": "sur", "cantidad": 20})
    assert r.status_code == 202
    for _ in range(200):
        actual = c.get("/api/busqueda/estado").json()["actual"]
        if actual["estado"] != "corriendo":
            break
        time.sleep(0.02)
    assert actual["estado"] == "listo" and actual["calificados"] == 5
    assert c.get("/api/leads").json()["total"] == antes + 5


def test_sin_sesion_va_a_una_demo_nueva_y_no_hay_clave(entorno):
    c = _cliente()
    c.follow_redirects = False
    assert c.get("/").headers["location"] == "/probar"
    assert c.get("/login").headers["location"] == "/probar"
    c.get("/probar")
    assert c.post("/api/clave", json={"actual": "x", "nueva": "12345678"},
                  headers={"origin": "https://sabueso.test"}).status_code == 400


def test_limpiar_borra_solo_demos_vencidas(entorno):
    viejo = demo.crear("web", hoy=date.today() - timedelta(days=8))
    nuevo = demo.crear("web")
    onboarding.crear_cliente("demo-real", "No es demo")  # empieza con demo- pero no está marcado como demo
    assert demo.limpiar() == [viejo]
    assert set(settings.clientes()) == {nuevo, "demo-real"}


def test_en_modo_demo_no_hay_admin_local_sin_clave(entorno, monkeypatch):
    monkeypatch.setenv("PANEL_PROXY", "0")
    c = TestClient(panel.crear_app(), client=("127.0.0.1", 50000))
    c.follow_redirects = False
    assert c.get("/api/yo").status_code == 401


def test_ip_real_desde_cloudflare(entorno, monkeypatch):
    monkeypatch.setenv("PANEL_IP_HEADER", "cf-connecting-ip")
    c = TestClient(panel.crear_app(), base_url="https://sabueso.test")
    c.follow_redirects = False
    c.headers["x-forwarded-for"] = "5.5.5.5, 172.17.0.1"  # el túnel: igual para todos
    for ip in ("1.1.1.1", "2.2.2.2", "3.3.3.3", "4.4.4.4"):
        assert c.get("/probar", headers={"cf-connecting-ip": ip}).status_code == 303


def test_sin_modo_demo_no_hay_probar(entorno, monkeypatch):
    monkeypatch.setenv("SABUESO_DEMO", "0")
    assert _cliente().get("/probar").status_code == 404
