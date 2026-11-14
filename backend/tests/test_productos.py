"""Pruebas de app/api/v1/productos.py y catalogos.py — RF02.

Criterios de aceptación cubiertos:
  · GET con paginación y filtros por familia, especie, texto y código de
    barras exacto (RF06: un escaneo debe resolver un único producto).
  · POST, PATCH y DELETE lógico.
  · stock_minimo debe ser menor que stock_maximo.
  · No se puede borrar una familia con productos asociados.

Estas pruebas SÍ usan una base de datos real, a diferencia de las de RF01:
las consultas con filtros, ilike, offset/limit y las restricciones de clave
foránea no se pueden verificar con un doble de prueba sin acabar reescribiendo
medio SQLAlchemy. Se usa SQLite en memoria, que basta porque no se emplea
ninguna característica exclusiva de PostgreSQL en estos endpoints.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.deps import usuario_actual
from app.main import app
from app.models import Base, Especie, Familia, Producto, UnidadMedida

# Solo las tablas que tocan estos endpoints. No se usa create_all() sobre todo
# el esquema porque varias tablas usan tipos exclusivos de PostgreSQL (JSONB en
# roles.permisos, INET en auditoria, UUID en movimientos) que SQLite no sabe
# compilar. Esas tablas ya están cubiertas por test_modelos.py, que valida el
# DDL contra el dialecto real de PostgreSQL.
TABLAS = [
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Producto.__table__,
]


@pytest.fixture
def sesion():
    """Base SQLite en memoria, nueva y vacía para cada prueba."""
    motor = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(motor, tables=TABLAS)
    Sesion = sessionmaker(bind=motor, autoflush=False)
    db = Sesion()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(motor, tables=TABLAS)


def usuario(rol: str):
    return SimpleNamespace(
        id=1, username=f"u_{rol}", email=f"{rol}@x.pe", nombres=rol,
        activo=True, rol=SimpleNamespace(nombre=rol),
    )


@pytest.fixture
def datos(sesion):
    """Catálogo mínimo: 2 familias, 2 especies, 1 unidad y 5 productos."""
    filete = Familia(codigo="FIL", nombre="FILETE")
    grated = Familia(codigo="GRA", nombre="GRATED")
    caballa = Especie(codigo="CAB", nombre="Caballa")
    sardina = Especie(codigo="SAR", nombre="Sardina")
    caja = UnidadMedida(nombre="Caja", abreviatura="CJA")
    sesion.add_all([filete, grated, caballa, sardina, caja])
    sesion.flush()

    combinaciones = [
        ("SKU-001", "Filete de caballa", filete, caballa, None),
        ("SKU-002", "Filete de sardina", filete, sardina, None),
        ("SKU-003", "Grated de caballa", grated, caballa, "7801234567890"),
        ("SKU-004", "Grated de sardina", grated, sardina, None),
        ("SKU-005", "Filete especial", filete, caballa, None),
    ]
    for sku, nombre, fam, esp, codigo_barras in combinaciones:
        sesion.add(Producto(
            codigo_sku=sku, nombre=nombre, codigo_barras=codigo_barras,
            familia_id=fam.id, especie_id=esp.id,
            unidad_id=caja.id, stock_minimo=Decimal("10"), stock_maximo=Decimal("100"),
            lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
        ))
    sesion.commit()
    return SimpleNamespace(
        filete=filete.id, grated=grated.id,
        caballa=caballa.id, sardina=sardina.id, caja=caja.id,
    )


@pytest.fixture
def cliente(sesion):
    """TestClient con la sesión real y el rol indicado por `como()`."""
    app.dependency_overrides[get_db] = lambda: sesion

    def como(rol: str = "administrador") -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario(rol)
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


PRODUCTO_NUEVO = {
    "codigo_sku": "SKU-NUEVO",
    "nombre": "Producto de prueba",
    "stock_minimo": "5",
    "stock_maximo": "50",
    "lead_time_dias": 10,
    "nivel_servicio": "0.95",
}


# ═══════════════════════ GET: paginación y filtros ═══════════════════════

def test_listado_devuelve_todos_los_productos(cliente, datos):
    r = cliente().get("/api/v1/productos")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 5
    assert len(cuerpo["items"]) == 5
    assert cuerpo["pagina"] == 1


def test_paginacion_parte_el_listado(cliente, datos):
    r = cliente().get("/api/v1/productos", params={"tamano": 2, "pagina": 1})
    cuerpo = r.json()
    assert len(cuerpo["items"]) == 2
    assert cuerpo["total"] == 5
    assert cuerpo["paginas"] == 3

    r2 = cliente().get("/api/v1/productos", params={"tamano": 2, "pagina": 3})
    assert len(r2.json()["items"]) == 1  # la última página va incompleta


def test_paginas_no_repiten_productos(cliente, datos):
    """El orden es estable (por SKU), así que las páginas no se solapan."""
    p1 = cliente().get("/api/v1/productos", params={"tamano": 2, "pagina": 1}).json()["items"]
    p2 = cliente().get("/api/v1/productos", params={"tamano": 2, "pagina": 2}).json()["items"]
    ids = {p["id"] for p in p1} & {p["id"] for p in p2}
    assert ids == set()


def test_filtro_por_familia(cliente, datos):
    r = cliente().get("/api/v1/productos", params={"familia_id": datos.filete})
    cuerpo = r.json()
    assert cuerpo["total"] == 3
    assert all(p["familia_id"] == datos.filete for p in cuerpo["items"])


def test_filtro_por_especie(cliente, datos):
    r = cliente().get("/api/v1/productos", params={"especie_id": datos.sardina})
    assert r.json()["total"] == 2


def test_filtros_combinados_se_suman(cliente, datos):
    r = cliente().get(
        "/api/v1/productos",
        params={"familia_id": datos.filete, "especie_id": datos.caballa},
    )
    assert r.json()["total"] == 2  # SKU-001 y SKU-005


def test_busqueda_por_texto_en_el_nombre(cliente, datos):
    r = cliente().get("/api/v1/productos", params={"texto": "grated"})
    assert r.json()["total"] == 2


def test_busqueda_por_texto_en_el_sku(cliente, datos):
    r = cliente().get("/api/v1/productos", params={"texto": "SKU-003"})
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["codigo_sku"] == "SKU-003"


def test_busqueda_no_distingue_mayusculas(cliente, datos):
    minus = cliente().get("/api/v1/productos", params={"texto": "filete"}).json()["total"]
    mayus = cliente().get("/api/v1/productos", params={"texto": "FILETE"}).json()["total"]
    assert minus == mayus == 3


def test_filtro_por_codigo_de_barras_exacto(cliente, datos):
    r = cliente().get("/api/v1/productos", params={"codigo_barras": "7801234567890"})
    cuerpo = r.json()
    assert cuerpo["total"] == 1
    assert cuerpo["items"][0]["codigo_sku"] == "SKU-003"


def test_filtro_por_codigo_de_barras_inexistente_no_encuentra_nada(cliente, datos):
    r = cliente().get("/api/v1/productos", params={"codigo_barras": "0000000000000"})
    assert r.json()["total"] == 0


def test_filtro_por_codigo_de_barras_no_hace_coincidencia_parcial(cliente, datos):
    """A diferencia de `texto`, es igualdad exacta: un escaneo no debe ser ambiguo."""
    r = cliente().get("/api/v1/productos", params={"codigo_barras": "780123456789"})
    assert r.json()["total"] == 0


def test_el_listado_incluye_los_nombres_de_familia_y_especie(cliente, datos):
    """La tabla del frontend los muestra sin hacer una segunda llamada."""
    item = cliente().get("/api/v1/productos", params={"texto": "SKU-001"}).json()["items"][0]
    assert item["familia"] == "FILETE"
    assert item["especie"] == "Caballa"


# ═══════════════════════ POST ═══════════════════════

def test_crear_producto(cliente, datos):
    cuerpo = {**PRODUCTO_NUEVO, "familia_id": datos.filete,
              "especie_id": datos.caballa, "unidad_id": datos.caja}
    r = cliente().post("/api/v1/productos", json=cuerpo)
    assert r.status_code == 201
    assert r.json()["codigo_sku"] == "SKU-NUEVO"
    assert r.json()["activo"] is True


def test_crear_con_marca_y_buscarla(cliente, datos):
    """Migración 0017: la marca distingue productos con el mismo nombre y
    entra en la búsqueda por texto (P006 RICOFRES vs P007 MARITUN)."""
    for sku, marca in (("SKU-M1", "RICOFRES"), ("SKU-M2", "MARITUN")):
        cuerpo = {**PRODUCTO_NUEVO, "codigo_sku": sku, "nombre": "Filete de atún especial",
                  "marca": marca, "familia_id": datos.filete,
                  "especie_id": datos.caballa, "unidad_id": datos.caja}
        r = cliente().post("/api/v1/productos", json=cuerpo)
        assert r.status_code == 201
        assert r.json()["marca"] == marca

    busqueda = cliente().get("/api/v1/productos", params={"texto": "maritun"}).json()
    assert busqueda["total"] == 1
    assert busqueda["items"][0]["codigo_sku"] == "SKU-M2"


def test_marca_es_opcional(cliente, datos):
    cuerpo = {**PRODUCTO_NUEVO, "familia_id": datos.filete,
              "especie_id": datos.caballa, "unidad_id": datos.caja}
    r = cliente().post("/api/v1/productos", json=cuerpo)
    assert r.status_code == 201
    assert r.json()["marca"] is None


def test_no_se_puede_repetir_el_sku(cliente, datos):
    cuerpo = {**PRODUCTO_NUEVO, "codigo_sku": "SKU-001", "familia_id": datos.filete,
              "especie_id": datos.caballa, "unidad_id": datos.caja}
    r = cliente().post("/api/v1/productos", json=cuerpo)
    assert r.status_code == 409


def test_no_se_puede_crear_con_familia_inexistente(cliente, datos):
    cuerpo = {**PRODUCTO_NUEVO, "familia_id": 9999,
              "especie_id": datos.caballa, "unidad_id": datos.caja}
    r = cliente().post("/api/v1/productos", json=cuerpo)
    assert r.status_code == 422
    assert "familia" in r.json()["detail"]


# ═══════════════ Validación stock_minimo < stock_maximo ═══════════════

def test_rechaza_minimo_mayor_que_maximo(cliente, datos):
    """CRITERIO DE ACEPTACIÓN DE LA TARJETA."""
    cuerpo = {**PRODUCTO_NUEVO, "stock_minimo": "80", "stock_maximo": "20",
              "familia_id": datos.filete, "especie_id": datos.caballa, "unidad_id": datos.caja}
    r = cliente().post("/api/v1/productos", json=cuerpo)
    assert r.status_code == 422
    assert "menor que el máximo" in r.json()["detail"]


def test_rechaza_minimo_igual_que_maximo(cliente, datos):
    cuerpo = {**PRODUCTO_NUEVO, "stock_minimo": "50", "stock_maximo": "50",
              "familia_id": datos.filete, "especie_id": datos.caballa, "unidad_id": datos.caja}
    assert cliente().post("/api/v1/productos", json=cuerpo).status_code == 422


def test_patch_que_invalida_el_rango_se_rechaza(cliente, datos):
    """Solo se envía el máximo, pero queda por debajo del mínimo ya guardado.

    Es el caso que se escaparía si se validara únicamente lo que llega en la
    petición en lugar del estado resultante.
    """
    id_ = cliente().get("/api/v1/productos", params={"texto": "SKU-001"}).json()["items"][0]["id"]
    r = cliente().patch(f"/api/v1/productos/{id_}", json={"stock_maximo": "3"})
    assert r.status_code == 422
    assert "menor que el máximo" in r.json()["detail"]


# ═══════════════════════ PATCH ═══════════════════════

def test_actualizar_solo_el_nombre(cliente, datos):
    id_ = cliente().get("/api/v1/productos", params={"texto": "SKU-002"}).json()["items"][0]["id"]
    r = cliente().patch(f"/api/v1/productos/{id_}", json={"nombre": "Nombre corregido"})
    assert r.status_code == 200
    assert r.json()["nombre"] == "Nombre corregido"
    assert r.json()["codigo_sku"] == "SKU-002"  # lo no enviado no cambia


def test_patch_vacio_se_rechaza(cliente, datos):
    id_ = cliente().get("/api/v1/productos", params={"texto": "SKU-002"}).json()["items"][0]["id"]
    assert cliente().patch(f"/api/v1/productos/{id_}", json={}).status_code == 422


def test_patch_de_producto_inexistente_es_404(cliente, datos):
    assert cliente().patch("/api/v1/productos/9999", json={"nombre": "X"}).status_code == 404


# ═══════════════════════ DELETE lógico ═══════════════════════

def test_delete_desactiva_pero_no_borra(cliente, datos, sesion):
    """CRITERIO DE ACEPTACIÓN: el borrado es lógico."""
    id_ = cliente().get("/api/v1/productos", params={"texto": "SKU-004"}).json()["items"][0]["id"]

    r = cliente().delete(f"/api/v1/productos/{id_}")
    assert r.status_code == 200
    assert r.json()["activo"] is False

    # Sigue en la base de datos: el kardex conserva referencias a él.
    assert sesion.get(Producto, id_) is not None

    # Ya no aparece en el listado por defecto…
    assert cliente().get("/api/v1/productos").json()["total"] == 4
    # …pero sí al pedir explícitamente los inactivos.
    inactivos = cliente().get("/api/v1/productos", params={"activo": False}).json()
    assert inactivos["total"] == 1


# ═══════════════════════ Permisos (RF01 aplicado a RF02) ═══════════════════════

def test_almacen_puede_leer_productos(cliente, datos):
    assert cliente("almacen").get("/api/v1/productos").status_code == 200


def test_almacen_no_puede_crear_productos(cliente, datos):
    cuerpo = {**PRODUCTO_NUEVO, "familia_id": datos.filete,
              "especie_id": datos.caballa, "unidad_id": datos.caja}
    assert cliente("almacen").post("/api/v1/productos", json=cuerpo).status_code == 403


def test_gerencia_no_puede_borrar_productos(cliente, datos):
    id_ = cliente().get("/api/v1/productos", params={"texto": "SKU-001"}).json()["items"][0]["id"]
    assert cliente("gerencia").delete(f"/api/v1/productos/{id_}").status_code == 403


# ═══════════════════════ Catálogos ═══════════════════════

def test_listar_familias(cliente, datos):
    r = cliente().get("/api/v1/catalogos/familias")
    assert r.status_code == 200
    assert len(r.json()) == 2


def test_no_se_puede_borrar_una_familia_con_productos(cliente, datos):
    """CRITERIO DE ACEPTACIÓN DE LA TARJETA DE CATÁLOGOS."""
    r = cliente().delete(f"/api/v1/catalogos/familias/{datos.filete}")
    assert r.status_code == 409
    assert "3 registros asociados" in r.json()["detail"]


def test_si_se_puede_borrar_una_familia_sin_productos(cliente, datos):
    creada = cliente().post(
        "/api/v1/catalogos/familias", json={"codigo": "TMP", "nombre": "Temporal"}
    )
    assert creada.status_code == 201
    r = cliente().delete(f"/api/v1/catalogos/familias/{creada.json()['id']}")
    assert r.status_code == 204


def test_no_se_puede_borrar_una_especie_con_productos(cliente, datos):
    assert cliente().delete(f"/api/v1/catalogos/especies/{datos.caballa}").status_code == 409


def test_no_se_repite_el_codigo_de_familia(cliente, datos):
    r = cliente().post("/api/v1/catalogos/familias", json={"codigo": "FIL", "nombre": "Otra"})
    assert r.status_code == 409


def test_editar_una_familia(cliente, datos):
    r = cliente().patch(
        f"/api/v1/catalogos/familias/{datos.grated}",
        json={"codigo": "GRA", "nombre": "GRATED FINO"},
    )
    assert r.status_code == 200
    assert r.json()["nombre"] == "GRATED FINO"


def test_almacen_no_puede_crear_familias(cliente, datos):
    r = cliente("almacen").post(
        "/api/v1/catalogos/familias", json={"codigo": "X", "nombre": "X"}
    )
    assert r.status_code == 403
