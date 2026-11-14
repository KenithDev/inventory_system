"""Pruebas de app/core/paginacion.py.

Usa Familia como modelo de prueba: no necesita relaciones para verificar el
conteo, el recorte por página y el `transformar` opcional.
"""
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.paginacion import ParametrosPagina, paginar
from app.models import Base, Familia

TABLAS = [Familia.__table__]


@pytest.fixture
def sesion():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(motor, tables=TABLAS)
    Sesion = sessionmaker(bind=motor, autoflush=False)
    db = Sesion()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(motor, tables=TABLAS)


@pytest.fixture
def cinco_familias(sesion):
    for i in range(5):
        sesion.add(Familia(codigo=f"F{i}", nombre=f"Familia {i}"))
    sesion.commit()


def parametros(pagina: int = 1, tamano: int = 20) -> ParametrosPagina:
    """`ParametrosPagina` recibe sus valores por FastAPI `Query(...)` en
    producción; en la prueba se construye directamente con enteros."""
    return ParametrosPagina(pagina, tamano)


def test_pagina_devuelve_todo_si_el_tamano_alcanza(sesion, cinco_familias):
    p = paginar(sesion, Familia, parametros(pagina=1, tamano=20))
    assert p.total == 5
    assert len(p.items) == 5
    assert p.paginas == 1


def test_pagina_recorta_segun_el_tamano(sesion, cinco_familias):
    p = paginar(sesion, Familia, parametros(pagina=1, tamano=2))
    assert p.total == 5
    assert len(p.items) == 2
    assert p.paginas == 3


def test_ultima_pagina_va_incompleta(sesion, cinco_familias):
    p = paginar(sesion, Familia, parametros(pagina=3, tamano=2))
    assert len(p.items) == 1


def test_paginas_no_se_solapan(sesion, cinco_familias):
    p1 = paginar(sesion, Familia, parametros(pagina=1, tamano=2))
    p2 = paginar(sesion, Familia, parametros(pagina=2, tamano=2))
    ids1 = {f.id for f in p1.items}
    ids2 = {f.id for f in p2.items}
    assert ids1.isdisjoint(ids2)


def test_condiciones_filtran_el_conteo_y_el_listado(sesion, cinco_familias):
    p = paginar(
        sesion, Familia, parametros(),
        condiciones=[Familia.codigo.in_(["F0", "F1"])],
    )
    assert p.total == 2
    assert {f.codigo for f in p.items} == {"F0", "F1"}


def test_sin_datos_devuelve_una_pagina_vacia(sesion):
    p = paginar(sesion, Familia, parametros())
    assert p.total == 0
    assert p.items == []
    assert p.paginas == 1  # nunca 0: una lista vacía sigue siendo "una página"


def test_transformar_convierte_cada_fila(sesion, cinco_familias):
    p = paginar(sesion, Familia, parametros(), transformar=lambda f: f.codigo)
    assert set(p.items) == {"F0", "F1", "F2", "F3", "F4"}


def test_consulta_items_personalizada_controla_el_orden(sesion, cinco_familias):
    consulta = select(Familia).order_by(Familia.nombre.desc())
    p = paginar(sesion, Familia, parametros(), consulta_items=consulta)
    nombres = [f.nombre for f in p.items]
    assert nombres == sorted(nombres, reverse=True)
