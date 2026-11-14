"""Pruebas que exigen PostgreSQL real — RF03 y RF04.

Por qué están separadas de test_movimientos.py
──────────────────────────────────────────────
Lo que se verifica aquí vive en la base de datos, no en Python:

  · el trigger `fn_actualizar_stock()` que mantiene `stock_actual`;
  · los triggers `trg_kardex_no_update` y `trg_kardex_no_delete` que hacen
    inmutable el kardex;
  · las restricciones CHECK `cantidad_positiva` y `cantidad_no_negativa`.

Todo eso está escrito en PL/pgSQL y en DDL de PostgreSQL (migraciones 0001,
0002 y 0005), así que SQLite no puede ejecutarlo. En la integración continua sí hay
un PostgreSQL con `alembic upgrade head` aplicado, y ahí estas pruebas corren.
Fuera de ese entorno se saltan solas en vez de fallar.

Cada prueba trabaja dentro de una transacción que se deshace al terminar: no
deja nada escrito en la base, ni siquiera al fallar.
"""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DatabaseError, OperationalError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import (
    Lote,
    MovimientoInventario,
    Producto,
    StockActual,
    TipoMovimiento,
    Ubicacion,
    Usuario,
)


def _motor_o_saltar():
    """Devuelve un engine si hay PostgreSQL con el esquema aplicado."""
    if not settings.database_url.startswith("postgresql"):
        pytest.skip("Estas pruebas requieren PostgreSQL.")
    motor = create_engine(settings.database_url, pool_pre_ping=True)
    try:
        with motor.connect() as con:
            existe = con.execute(
                text("SELECT to_regclass('public.movimientos_inventario')")
            ).scalar()
            if existe is None:
                pytest.skip("El esquema no está aplicado: ejecuta 'alembic upgrade head'.")
            trigger = con.execute(
                text(
                    "SELECT 1 FROM pg_trigger WHERE tgname = 'trg_actualizar_stock'"
                )
            ).scalar()
            if trigger is None:
                pytest.skip("Falta el trigger de stock: ejecuta 'alembic upgrade head'.")
    except (OperationalError, DatabaseError) as exc:
        pytest.skip(f"No hay PostgreSQL disponible: {str(exc)[:120]}")
    return motor


@pytest.fixture(scope="module")
def motor():
    return _motor_o_saltar()


@pytest.fixture
def db(motor):
    """Sesión dentro de una transacción que SIEMPRE se deshace.

    Así las pruebas pueden insertar movimientos —que son irreversibles por
    diseño— sin ensuciar la base ni alterar el saldo real.
    """
    conexion = motor.connect()
    transaccion = conexion.begin()
    sesion = Session(bind=conexion)
    try:
        yield sesion
    finally:
        sesion.close()
        transaccion.rollback()
        conexion.close()


@pytest.fixture
def contexto(db):
    """Usa los datos ya cargados en la base en lugar de crear los suyos."""
    producto = db.scalar(select(Producto).where(Producto.activo.is_(True)).limit(1))
    ubicacion = db.scalar(select(Ubicacion).limit(1))
    entrada = db.scalar(select(TipoMovimiento).where(TipoMovimiento.naturaleza == "+").limit(1))
    salida = db.scalar(select(TipoMovimiento).where(TipoMovimiento.naturaleza == "-").limit(1))
    usuario = db.scalar(select(Usuario).limit(1))

    if not all([producto, ubicacion, entrada, salida, usuario]):
        pytest.skip("La base no tiene datos maestros cargados.")

    lote = None
    if producto.requiere_lote:
        lote = Lote(
            producto_id=producto.id, codigo_lote=f"PRUEBA-{uuid.uuid4().hex[:8]}",
            cantidad_inicial=Decimal("0"),
        )
        db.add(lote)
        db.flush()

    return producto, ubicacion, entrada, salida, usuario, lote


def saldo(db, producto_id: int, ubicacion_id: int) -> Decimal:
    # Suma entre lotes: con Bloque D, un producto rastreado por lote puede
    # tener varias filas de stock_actual en la misma ubicación (una por
    # lote) — el saldo total es la suma, no una sola fila.
    return Decimal(
        db.scalar(
            select(func.coalesce(func.sum(StockActual.cantidad), 0)).where(
                StockActual.producto_id == producto_id,
                StockActual.ubicacion_id == ubicacion_id,
            )
        )
    )


def saldo_lote(db, producto_id: int, ubicacion_id: int, lote_id: int | None) -> Decimal:
    """Saldo de la fila EXACTA (producto, ubicación, lote) que upsertea el
    trigger — a diferencia de `saldo()`, que suma entre todos los lotes."""
    fila = db.scalar(
        select(StockActual).where(
            StockActual.producto_id == producto_id,
            StockActual.ubicacion_id == ubicacion_id,
            StockActual.lote_id == lote_id,
        )
    )
    return fila.cantidad if fila else Decimal("0")


def registrar(db, producto, ubicacion, tipo, usuario, cantidad: str, lote=None):
    movimiento = MovimientoInventario(
        uuid_operacion=uuid.uuid4(),
        producto_id=producto.id,
        ubicacion_id=ubicacion.id,
        tipo_movimiento_id=tipo.id,
        usuario_id=usuario.id,
        lote_id=lote.id if lote else None,
        cantidad=Decimal(cantidad),
        documento_ref="PRUEBA",
    )
    db.add(movimiento)
    db.flush()
    db.expire_all()  # obliga a releer lo que escribió el trigger
    return movimiento


# ═══════════ El trigger mantiene stock_actual ═══════════

def test_una_entrada_suma_al_stock(db, contexto):
    """CRITERIO DE ACEPTACIÓN: tras un movimiento, stock_actual refleja el cambio."""
    producto, ubicacion, entrada, _, usuario, lote = contexto
    antes = saldo(db, producto.id, ubicacion.id)

    registrar(db, producto, ubicacion, entrada, usuario, "40", lote=lote)

    assert saldo(db, producto.id, ubicacion.id) == antes + Decimal("40")


def test_una_salida_resta_del_stock(db, contexto):
    """La cantidad va positiva; el signo lo pone la naturaleza del tipo."""
    producto, ubicacion, entrada, salida, usuario, lote = contexto
    registrar(db, producto, ubicacion, entrada, usuario, "100", lote=lote)
    antes = saldo(db, producto.id, ubicacion.id)

    registrar(db, producto, ubicacion, salida, usuario, "30", lote=lote)

    assert saldo(db, producto.id, ubicacion.id) == antes - Decimal("30")


def test_varios_movimientos_se_acumulan(db, contexto):
    producto, ubicacion, entrada, salida, usuario, lote = contexto
    antes = saldo(db, producto.id, ubicacion.id)

    registrar(db, producto, ubicacion, entrada, usuario, "200", lote=lote)
    registrar(db, producto, ubicacion, salida, usuario, "50", lote=lote)
    registrar(db, producto, ubicacion, entrada, usuario, "25", lote=lote)

    assert saldo(db, producto.id, ubicacion.id) == antes + Decimal("175")


def test_el_trigger_graba_el_saldo_posterior(db, contexto):
    """Cada fila del kardex guarda la existencia resultante DE SU LOTE: eso es
    la trazabilidad. No es el total del producto — un producto rastreado por
    lote reparte su existencia en varias filas de stock_actual (Bloque D)."""
    producto, ubicacion, entrada, _, usuario, lote = contexto
    movimiento = registrar(db, producto, ubicacion, entrada, usuario, "60", lote=lote)

    db.refresh(movimiento)
    lote_id = lote.id if lote else None
    assert movimiento.saldo_posterior == saldo_lote(db, producto.id, ubicacion.id, lote_id)


def test_el_stock_coincide_con_la_suma_del_kardex(db, contexto):
    """CRITERIO DE ACEPTACIÓN de RF04: stock_actual coincide con el kardex.

    Se compara la fila de stock_actual con la suma firmada de los movimientos
    de esa combinación producto+ubicación. Que coincidan es lo que justifica
    leer stock_actual en vez de sumar el histórico en cada consulta.
    """
    producto, ubicacion, entrada, salida, usuario, lote = contexto
    registrar(db, producto, ubicacion, entrada, usuario, "300", lote=lote)
    registrar(db, producto, ubicacion, salida, usuario, "120", lote=lote)

    suma_kardex = db.execute(
        text(
            """
            SELECT COALESCE(SUM(
                CASE WHEN t.naturaleza = '+' THEN m.cantidad ELSE -m.cantidad END
            ), 0)
            FROM movimientos_inventario m
            JOIN tipos_movimiento t ON t.id = m.tipo_movimiento_id
            WHERE m.producto_id = :p AND m.ubicacion_id = :u
            """
        ),
        {"p": producto.id, "u": ubicacion.id},
    ).scalar()

    assert saldo(db, producto.id, ubicacion.id) == suma_kardex


# ═══════════ El kardex es inmutable ═══════════

def test_no_se_puede_modificar_un_movimiento(db, contexto):
    producto, ubicacion, entrada, _, usuario, lote = contexto
    movimiento = registrar(db, producto, ubicacion, entrada, usuario, "10", lote=lote)

    with pytest.raises(DatabaseError, match="inmutable"):
        db.execute(
            text("UPDATE movimientos_inventario SET cantidad = 999 WHERE id = :i"),
            {"i": movimiento.id},
        )


def test_no_se_puede_borrar_un_movimiento(db, contexto):
    producto, ubicacion, entrada, _, usuario, lote = contexto
    movimiento = registrar(db, producto, ubicacion, entrada, usuario, "10", lote=lote)

    with pytest.raises(DatabaseError, match="inmutable"):
        db.execute(
            text("DELETE FROM movimientos_inventario WHERE id = :i"), {"i": movimiento.id}
        )


def test_la_base_rechaza_cantidades_no_positivas(db, contexto):
    """Segunda barrera: aunque la API fallara, la restricción CHECK lo impide."""
    producto, ubicacion, entrada, _, usuario, lote = contexto

    with pytest.raises(DatabaseError):
        registrar(db, producto, ubicacion, entrada, usuario, "0", lote=lote)


def test_no_se_puede_descontar_mas_de_lo_disponible(db, contexto):
    """El trigger rechaza la salida (migración 0006).

    Antes de esto, una salida por más de lo disponible dejaba stock_actual
    en negativo en silencio, y el producto desaparecía de cualquier vista
    que filtre "cantidad > 0" (p. ej. RF04) en vez de rechazarse con un
    error.
    """
    producto, ubicacion, entrada, salida, usuario, lote = contexto
    registrar(db, producto, ubicacion, entrada, usuario, "10", lote=lote)

    with pytest.raises(DatabaseError, match="Stock insuficiente"):
        registrar(db, producto, ubicacion, salida, usuario, "999999", lote=lote)


def test_una_salida_normal_sigue_funcionando_tras_el_limite(db, contexto):
    """El límite de la prueba anterior no debe romper una salida legítima.

    Es la prueba que habría detectado el defecto de la primera versión de
    este arreglo: un CHECK declarativo sobre stock_actual rechazaba TODA
    salida con destino existente (ver docstring de la migración 0006), no
    solo las que superaban el stock disponible.
    """
    producto, ubicacion, entrada, salida, usuario, lote = contexto
    registrar(db, producto, ubicacion, entrada, usuario, "100", lote=lote)
    antes = saldo(db, producto.id, ubicacion.id)

    registrar(db, producto, ubicacion, salida, usuario, "30", lote=lote)

    assert saldo(db, producto.id, ubicacion.id) == antes - Decimal("30")


def test_el_uuid_de_operacion_es_unico(db, contexto):
    """Es lo que garantiza la idempotencia al sincronizar sin conexión (RF07)."""
    producto, ubicacion, entrada, _, usuario, lote = contexto
    repetido = uuid.uuid4()

    for _ in range(2):
        db.add(MovimientoInventario(
            uuid_operacion=repetido, producto_id=producto.id, ubicacion_id=ubicacion.id,
            tipo_movimiento_id=entrada.id, usuario_id=usuario.id,
            lote_id=lote.id if lote else None, cantidad=Decimal("5"),
        ))

    with pytest.raises(DatabaseError):
        db.flush()


def test_rechaza_movimiento_sin_lote_si_el_producto_lo_exige(db, contexto):
    """Defensa a nivel de base (migración 0015): además de la validación de
    app/services/movimientos.py, el propio trigger rechaza un movimiento sin
    lote_id cuando `productos.requiere_lote` es True — necesario porque un
    script o una carga masiva puede insertar sin pasar por el servicio."""
    producto, ubicacion, entrada, _, usuario, lote = contexto
    if not producto.requiere_lote:
        pytest.skip("El producto de la muestra no exige lote.")

    with pytest.raises(DatabaseError, match="exige lote_id"):
        db.add(MovimientoInventario(
            uuid_operacion=uuid.uuid4(), producto_id=producto.id, ubicacion_id=ubicacion.id,
            tipo_movimiento_id=entrada.id, usuario_id=usuario.id, cantidad=Decimal("5"),
        ))
        db.flush()
