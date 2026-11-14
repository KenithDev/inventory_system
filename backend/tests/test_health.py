"""Pruebas del Sprint 0.

El criterio de aceptación del sprint es que /api/v1/health responda 200 con
base_datos = "ok". Estas pruebas requieren que PostgreSQL esté levantado:

    docker compose up -d db
    cd backend && pytest
"""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_raiz_responde():
    r = client.get("/")
    assert r.status_code == 200
    assert "version" in r.json()


def test_health_conecta_a_la_base_de_datos():
    r = client.get("/api/v1/health")
    assert r.status_code == 200, f"La API no pudo conectar a la BD: {r.text}"
    datos = r.json()
    assert datos["servicio"] == "ok"
    assert datos["base_datos"] == "ok"
    assert datos["tablas"] >= 19, "Faltan tablas: ¿ejecutaste alembic upgrade head?"


def test_openapi_se_genera():
    """La documentación OpenAPI es un anexo de la tesis: debe existir siempre."""
    r = client.get("/openapi.json")
    assert r.status_code == 200
    assert r.json()["info"]["version"] == app.version
