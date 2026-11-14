"""Existencias en tiempo real.  Cubre el RF04."""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import cualquier_rol, solo_administrador
from app.models import Almacen, Lote, Producto, StockActual, Ubicacion, Usuario
from app.services.administracion import contexto_de_stock, corregir_stock
from app.services.stock import ESTADO_BAJO, ESTADO_CRITICO, calcular_estado

router = APIRouter(prefix="/stock", tags=["Stock"])


class ItemStock(BaseModel):
    """Forma pactada en el contrato: añadir campos es seguro, quitarlos no."""

    producto_id: int
    codigo_sku: str
    producto: str
    ubicacion: str
    #: Necesario para corregir la existencia desde la pantalla de Stock.
    ubicacion_id: int
    almacen: str
    #: CAJAS cerradas.
    cantidad: float
    #: UNIDADES de cajas ya abiertas de este lote. Se venden sueltas.
    unidades_sueltas: int
    unidades_por_caja: int | None
    lote_id: int | None
    codigo_lote: str | None
    #: Cuánto vale esta existencia a precio de venta (con IGV). `null` para
    #: quien no debe ver precios (rol almacén).
    valor_venta: float | None
    stock_minimo: float
    estado: str


class RespuestaStock(BaseModel):
    items: list[ItemStock]
    total: int
    #: Suma del valor de venta de las filas devueltas, con los filtros puestos.
    #: `null` para quien no debe ver precios (rol almacén).
    valor_total: float | None


def _valor_de_venta(fila) -> float:
    """Valoriza a PRECIO DE VENTA: cajas × precio de caja + sueltas × precio
    unitario. Si el producto no tiene precio cargado, aporta 0."""
    por_caja = float(fila.precio_por_caja or 0)
    por_unidad = float(fila.precio_por_unidad or 0)
    return float(fila.cantidad) * por_caja + fila.unidades_sueltas * por_unidad


@router.get("", response_model=RespuestaStock, summary="Existencias por producto y ubicación")
def listar(
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(cualquier_rol),
    producto_id: int | None = Query(None, description="Filtrar por producto"),
    ubicacion_id: int | None = Query(None, description="Filtrar por ubicación"),
    lote_id: int | None = Query(None, description="Solo las existencias de ese lote"),
    estado: str | None = Query(None, description="CRITICO, BAJO o NORMAL"),
    solo_con_existencia: bool = Query(False, description="Oculta las filas en cero"),
) -> RespuestaStock:
    """Devuelve la existencia vigente leyendo `stock_actual`."""
    condiciones = []
    if producto_id is not None:
        condiciones.append(StockActual.producto_id == producto_id)
    if ubicacion_id is not None:
        condiciones.append(StockActual.ubicacion_id == ubicacion_id)
    if lote_id is not None:
        condiciones.append(StockActual.lote_id == lote_id)
    if solo_con_existencia:
        # Una caja abierta sin cajas cerradas sigue siendo existencia: si se
        # filtrara solo por cajas, esas unidades desaparecerían de la vista.
        condiciones.append(
            or_(StockActual.cantidad > 0, StockActual.unidades_sueltas > 0)
        )

    filas = db.execute(
        select(
            StockActual.producto_id,
            StockActual.ubicacion_id,
            Producto.codigo_sku,
            Ubicacion.codigo_qr,
            StockActual.cantidad,
            StockActual.unidades_sueltas,
            StockActual.lote_id,
            Producto.nombre,
            Producto.unidades_por_caja,
            Producto.precio_por_caja,
            Producto.precio_por_unidad,
            Producto.stock_minimo,
            Almacen.nombre.label("almacen"),
            Lote.codigo_lote,
        )
        .join(Producto, Producto.id == StockActual.producto_id)
        .join(Ubicacion, Ubicacion.id == StockActual.ubicacion_id)
        .join(Almacen, Almacen.id == Ubicacion.almacen_id)
        .outerjoin(Lote, Lote.id == StockActual.lote_id)
        .where(*condiciones)
        .order_by(Producto.codigo_sku, Ubicacion.codigo_qr)
    ).all()

    items = [
        ItemStock(
            producto_id=fila.producto_id,
            codigo_sku=fila.codigo_sku,
            producto=fila.nombre,
            ubicacion=fila.codigo_qr,
            ubicacion_id=fila.ubicacion_id,
            almacen=fila.almacen,
            cantidad=float(fila.cantidad),
            unidades_sueltas=fila.unidades_sueltas,
            unidades_por_caja=fila.unidades_por_caja,
            lote_id=fila.lote_id,
            codigo_lote=fila.codigo_lote,
            valor_venta=_valor_de_venta(fila),
            stock_minimo=float(fila.stock_minimo),
            estado=calcular_estado(fila.cantidad, fila.stock_minimo),
        )
        for fila in filas
    ]

    if estado:
        items = [i for i in items if i.estado == estado.upper()]

    valor_total = round(sum(i.valor_venta for i in items), 2)

    if usuario.rol.nombre == "almacen":
        for item in items:
            item.valor_venta = None
        valor_total = None

    return RespuestaStock(items=items, total=len(items), valor_total=valor_total)


class ValorPorAlmacen(BaseModel):
    almacen: str
    cajas: float
    unidades_sueltas: int
    #: `null` para quien no debe ver precios (rol almacén).
    valor_venta: float | None


class ResumenStock(BaseModel):
    productos_con_existencia: int
    en_critico: int
    en_bajo: int
    #: Total en CAJAS: es la unidad en que se guarda y se vende el stock.
    cajas_totales: float
    #: Unidades sueltas de cajas ya abiertas, en todos los almacenes.
    unidades_sueltas_totales: int
    #: Cuánto vale todo el inventario si se vendiera a precio de lista.
    #: `null` para quien no debe ver precios (rol almacén).
    valor_venta_total: float | None
    #: El mismo valor, repartido por almacén.
    por_almacen: list[ValorPorAlmacen]


@router.get("/resumen", response_model=ResumenStock, summary="Resumen para el tablero")
def resumen(
    db: Session = Depends(get_db), usuario: Usuario = Depends(cualquier_rol)
) -> ResumenStock:
    """Cifras agregadas. Alimenta las tarjetas de la pantalla de existencias."""
    # Una caja abierta sin cajas cerradas sigue siendo existencia con valor.
    con_existencia = or_(StockActual.cantidad > 0, StockActual.unidades_sueltas > 0)

    filas = db.execute(
        select(
            StockActual.cantidad,
            StockActual.unidades_sueltas,
            Producto.stock_minimo,
            Producto.precio_por_caja,
            Producto.precio_por_unidad,
            Almacen.nombre.label("almacen"),
        )
        .join(Producto, Producto.id == StockActual.producto_id)
        .join(Ubicacion, Ubicacion.id == StockActual.ubicacion_id)
        .join(Almacen, Almacen.id == Ubicacion.almacen_id)
        .where(con_existencia)
    ).all()

    estados = [calcular_estado(f.cantidad, f.stock_minimo) for f in filas]

    acumulado: dict[str, ValorPorAlmacen] = {}
    for fila in filas:
        actual = acumulado.setdefault(
            fila.almacen,
            ValorPorAlmacen(
                almacen=fila.almacen, cajas=0, unidades_sueltas=0, valor_venta=0
            ),
        )
        actual.cajas += float(fila.cantidad)
        actual.unidades_sueltas += fila.unidades_sueltas
        actual.valor_venta += _valor_de_venta(fila)

    por_almacen = sorted(acumulado.values(), key=lambda v: -v.valor_venta)
    valor_venta_total = round(sum(v.valor_venta for v in por_almacen), 2)
    for valor in por_almacen:
        valor.valor_venta = round(valor.valor_venta, 2)

    if usuario.rol.nombre == "almacen":
        for valor in por_almacen:
            valor.valor_venta = None
        valor_venta_total = None

    return ResumenStock(
        productos_con_existencia=len(filas),
        en_critico=estados.count(ESTADO_CRITICO),
        en_bajo=estados.count(ESTADO_BAJO),
        cajas_totales=sum(v.cajas for v in por_almacen),
        unidades_sueltas_totales=sum(v.unidades_sueltas for v in por_almacen),
        valor_venta_total=valor_venta_total,
        por_almacen=por_almacen,
    )


class CorreccionStock(BaseModel):
    """Lo que el administrador declara como existencia real."""

    producto_id: int
    ubicacion_id: int
    #: `null` para la existencia sin lote asignado.
    lote_id: int | None = None
    cantidad: Decimal = Field(..., ge=0, description="Cajas cerradas")
    unidades_sueltas: int = Field(0, ge=0, description="Unidades de cajas abiertas")


class StockCorregido(BaseModel):
    producto_id: int
    codigo_sku: str
    producto: str
    ubicacion_id: int
    almacen: str
    lote_id: int | None
    codigo_lote: str | None
    cantidad: Decimal
    unidades_sueltas: int


@router.put(
    "",
    response_model=StockCorregido,
    summary="Corregir una existencia (solo administrador)",
)
def corregir(
    datos: CorreccionStock,
    db: Session = Depends(get_db),
    _: Usuario = Depends(solo_administrador),
) -> StockCorregido:
    """Fija a mano las cajas y unidades de una existencia.

    Escribe directamente sobre el stock, sin movimiento de kardex. Es la
    salida de emergencia para cuadrar una carga inicial mal hecha; para las
    diferencias del día a día está el conteo físico, que sí deja rastro y es
    lo que alimenta el indicador de exactitud.
    """
    fila = corregir_stock(
        db,
        producto_id=datos.producto_id,
        ubicacion_id=datos.ubicacion_id,
        lote_id=datos.lote_id,
        cantidad=datos.cantidad,
        unidades_sueltas=datos.unidades_sueltas,
    )
    return StockCorregido(**contexto_de_stock(db, fila))
