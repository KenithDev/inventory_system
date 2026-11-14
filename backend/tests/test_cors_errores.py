"""Un 500 debe llegar al navegador con cabeceras CORS, o se ve como error de CORS."""
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


def test_error_500_conserva_las_cabeceras_cors():
    origen = settings.cors_list[0] if settings.cors_list else "http://localhost:5173"

    @app.get("/api/v1/_boom")
    def boom():
        raise RuntimeError("fallo simulado de base de datos")

    cliente = TestClient(app, raise_server_exceptions=False)
    r = cliente.get("/api/v1/_boom", headers={"Origin": origen})

    assert r.status_code == 500
    # Sin esta cabecera el navegador descarta la respuesta y muestra un error
    # de CORS en lugar del motivo real.
    assert r.headers.get("access-control-allow-origin") == origen
    assert "detail" in r.json()
