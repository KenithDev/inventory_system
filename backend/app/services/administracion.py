"""Correcciones que solo el administrador puede hacer.

Todo lo de este módulo escribe directamente sobre `stock_actual` o sobre el
lote, sin pasar por el kardex. Es deliberado: el administrador pidió poder
cuadrar a mano lo que el sistema calculó, por ejemplo tras un error de carga
inicial que no tiene sentido explicar con un movimiento.

Tiene un coste que conviene tener presente: el kardex deja de explicar el
saldo, y el indicador de exactitud de inventario (EI) —que compara lo que
dice el sistema con el conteo físico— se vuelve trivialmente perfecto si se
usa para «arreglar» diferencias en vez de registrar el conteo. Para el uso
normal está el conteo físico; esto es la salida de emergencia.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errores import ConflictoEstado, ReferenciaInvalida
from app.models import Almacen, Lote, Producto, StockActual, Ubicacion


def _fila_de_stock(
    db: Session, *, producto_id: int, ubicacion_id: int, lote_id: int | None
) -> StockActual:
    fila = db.scalar(
        select(StockActual).where(
            StockActual.producto_id == producto_id,
            StockActual.ubicacion_id == ubicacion_id,
            StockActual.lote_id.is_(None)
            if lote_id is None
            else StockActual.lote_id == lote_id,
        )
    )
    if fila is None:
        raise ReferenciaInvalida(
            "No hay una existencia registrada para ese producto, almacén y lote."
        )
    return fila


def corregir_stock(
    db: Session,
    *,
    producto_id: int,
    ubicacion_id: int,
    lote_id: int | None,
    cantidad: Decimal,
    unidades_sueltas: int,
) -> StockActual:
    """Fija las cajas y las unidades sueltas de una existencia concreta."""
    if cantidad < 0 or unidades_sueltas < 0:
        raise ReferenciaInvalida("Las existencias no pueden quedar en negativo.")

    fila = _fila_de_stock(
        db, producto_id=producto_id, ubicacion_id=ubicacion_id, lote_id=lote_id
    )
    if cantidad < fila.cantidad_reservada:
        raise ConflictoEstado(
            f"Hay {fila.cantidad_reservada} cajas reservadas: no se puede dejar "
            f"el stock por debajo de esa cifra."
        )

    fila.cantidad = cantidad
    fila.unidades_sueltas = unidades_sueltas
    db.commit()
    db.refresh(fila)
    return fila


def corregir_cantidad_lote(
    db: Session, *, lote_id: int, cantidad_inicial: Decimal
) -> Lote:
    """Corrige las cajas producidas de un lote y arrastra su existencia.

    Cambiar el lote sin tocar el stock dejaría el lote diciendo una cosa y el
    almacén otra, así que la diferencia se aplica también a la existencia. Si
    ya se vendió más de la cantidad nueva, se rechaza: el resultado sería un
    saldo negativo.
    """
    if cantidad_inicial < 0:
        raise ReferenciaInvalida("La cantidad producida no puede ser negativa.")

    lote = db.scalar(select(Lote).where(Lote.id == lote_id))
    if lote is None:
        raise ReferenciaInvalida(f"No existe el lote {lote_id}.")

    diferencia = cantidad_inicial - lote.cantidad_inicial
    if diferencia == 0:
        return lote

    filas = db.scalars(select(StockActual).where(StockActual.lote_id == lote.id)).all()
    existencia = sum((f.cantidad for f in filas), Decimal(0))
    if existencia + diferencia < 0:
        raise ConflictoEstado(
            f"Del lote {lote.codigo_lote} solo quedan {existencia} cajas: no se "
            f"puede bajar su producción a {cantidad_inicial} sin dejar el stock "
            "en negativo. Anula antes las ventas que lo consumieron."
        )

    lote.cantidad_inicial = cantidad_inicial
    if filas:
        # La diferencia se carga a la primera existencia del lote: en la
        # práctica un lote vive en un solo almacén.
        filas[0].cantidad += diferencia
    db.commit()
    db.refresh(lote)
    return lote


def contexto_de_stock(db: Session, fila: StockActual) -> dict:
    """Datos legibles de una existencia, para devolverlos tras corregirla."""
    producto = db.get(Producto, fila.producto_id)
    ubicacion = db.get(Ubicacion, fila.ubicacion_id)
    almacen = db.get(Almacen, ubicacion.almacen_id) if ubicacion else None
    lote = db.get(Lote, fila.lote_id) if fila.lote_id else None
    return {
        "producto_id": fila.producto_id,
        "codigo_sku": producto.codigo_sku if producto else "",
        "producto": producto.nombre if producto else "",
        "ubicacion_id": fila.ubicacion_id,
        "almacen": almacen.nombre if almacen else "",
        "lote_id": fila.lote_id,
        "codigo_lote": lote.codigo_lote if lote else None,
        "cantidad": fila.cantidad,
        "unidades_sueltas": fila.unidades_sueltas,
    }
