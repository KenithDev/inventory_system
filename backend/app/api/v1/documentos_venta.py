"""Documentos de venta (boletas/facturas) y sus reportes mensuales."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Numeric, cast, func, select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import obtener_o_404
from app.core.database import get_db
from app.core.deps import administrador_o_gerencia, solo_administrador
from app.core.errores import ReferenciaInvalida
from app.core.paginacion import Pagina, ParametrosPagina, paginar
from app.models import (
    Almacen,
    Cliente,
    DocumentoVenta,
    MovimientoInventario,
    Producto,
    Usuario,
)
from app.services.ventas import (
    LineaVentaManual,
    anular_venta,
    crear_documento_venta,
    registrar_venta_manual,
    siguiente_comprobante,
)

router = APIRouter(prefix="/documentos-venta", tags=["Documentos de venta"])


class DocumentoVentaSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tipo_documento: str
    serie: str
    numero: str
    fecha_emision: date
    cliente_id: int
    cliente: str
    almacen_id: int
    almacen: str
    subtotal: Decimal
    igv: Decimal
    total: Decimal
    #: Con valor, el comprobante está anulado y no cuenta en los reportes.
    anulado_en: datetime | None = None
    motivo_anulacion: str | None = None


class DocumentoVentaCrear(BaseModel):
    tipo_documento: str = Field(pattern="^(BOLETA|FACTURA)$")
    serie: str = Field(min_length=1, max_length=10)
    numero: str = Field(min_length=1, max_length=20)
    fecha_emision: date
    cliente_id: int
    almacen_id: int
    subtotal: Decimal = Field(ge=0)
    igv: Decimal = Field(ge=0)
    total: Decimal = Field(ge=0)
    movimiento_ids: list[int] = Field(min_length=1)


class LineaVentaEntrada(BaseModel):
    producto_id: int
    cantidad: Decimal = Field(gt=0)
    valor_unitario: Decimal = Field(ge=0)
    #: CAJA descuenta cajas cerradas; UNIDAD descuenta unidades de cajas ya
    #: abiertas. Son dos existencias distintas.
    medida: Literal["CAJA", "UNIDAD"] = "CAJA"
    #: Solo con medida UNIDAD: si no hay unidades sueltas, abre las cajas
    #: necesarias del lote que vence primero dentro de la misma venta.
    abrir_si_falta: bool = False


class VentaManualCrear(BaseModel):
    """Una venta de mostrador completa: comprobante, cliente y líneas."""

    tipo_documento: str = Field(pattern="^(BOLETA|FACTURA)$")
    serie: str = Field(min_length=1, max_length=10)
    numero: str = Field(min_length=1, max_length=20)
    fecha_emision: date
    numero_doc_cliente: str = Field(min_length=8, max_length=11)
    razon_social: str = Field(min_length=1, max_length=140)
    ubicacion_id: int
    lineas: list[LineaVentaEntrada] = Field(min_length=1)
    observacion: str | None = None


class LoteDescontadoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    lote_id: int
    codigo_lote: str
    fecha_vencimiento: date | None
    cantidad: Decimal


class AperturaAplicadaSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    lote_id: int
    codigo_lote: str
    cajas: int
    unidades_obtenidas: int


class LineaAplicadaSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    producto_id: int
    codigo_sku: str
    producto: str
    cantidad: Decimal
    medida: str
    valor_unitario: Decimal
    total_linea: Decimal
    lotes: list[LoteDescontadoSalida]
    #: Vacío salvo que la venta haya tenido que abrir cajas.
    aperturas: list[AperturaAplicadaSalida]


class VentaManualSalida(BaseModel):
    documento_id: int
    tipo_documento: str
    serie: str
    numero: str
    fecha_emision: date
    cliente: str
    numero_doc_cliente: str
    cliente_nuevo: bool
    subtotal: Decimal
    igv: Decimal
    total: Decimal
    lineas: list[LineaAplicadaSalida]


class LineaReportePorProducto(BaseModel):
    fecha_emision: date
    tipo_documento: str
    serie: str
    numero: str
    ruc: str
    razon_social: str
    cantidad: Decimal
    valor_unitario: Decimal
    total_linea: Decimal


class ReportePorProducto(BaseModel):
    items: list[LineaReportePorProducto]
    total_mes: Decimal


class LineaReporteMensual(BaseModel):
    fecha_emision: date
    almacen: str
    tipo_documento: str
    serie: str
    numero: str
    ruc: str
    razon_social: str
    codigo_sku: str
    producto: str
    valor_venta: Decimal
    #: CAJAS vendidas en esa línea (0 si se vendió por unidad suelta).
    cajas: Decimal
    #: UNIDADES sueltas vendidas (0 si se vendió por caja).
    unidades: int


class ReporteMensual(BaseModel):
    items: list[LineaReporteMensual]
    total_mes: Decimal


def _rango_del_mes(anio: int, mes: int) -> tuple[date, date]:
    """Rango [inicio, fin) del mes indicado."""
    inicio = date(anio, mes, 1)
    fin = date(anio + (mes == 12), (mes % 12) + 1, 1)
    return inicio, fin


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(DocumentoVenta.cliente), joinedload(DocumentoVenta.almacen)
    )


def _a_salida(d: DocumentoVenta) -> DocumentoVentaSalida:
    return DocumentoVentaSalida(
        id=d.id, tipo_documento=d.tipo_documento, serie=d.serie, numero=d.numero,
        fecha_emision=d.fecha_emision, cliente_id=d.cliente_id,
        cliente=d.cliente.razon_social if d.cliente else "",
        almacen_id=d.almacen_id, almacen=d.almacen.nombre if d.almacen else "",
        subtotal=d.subtotal, igv=d.igv, total=d.total,
        anulado_en=d.anulado_en, motivo_anulacion=d.motivo_anulacion,
    )


@router.post(
    "", response_model=DocumentoVentaSalida, status_code=201,
    summary="Registrar un documento de venta",
)
def crear(
    datos: DocumentoVentaCrear,
    db: Session = Depends(get_db),
    usuario=Depends(solo_administrador),
) -> DocumentoVentaSalida:
    documento = crear_documento_venta(
        db,
        tipo_documento=datos.tipo_documento, serie=datos.serie, numero=datos.numero,
        fecha_emision=datos.fecha_emision, cliente_id=datos.cliente_id,
        almacen_id=datos.almacen_id, subtotal=datos.subtotal, igv=datos.igv,
        total=datos.total, movimiento_ids=datos.movimiento_ids,
    )
    completo = obtener_o_404(
        db, DocumentoVenta, documento.id, "el documento de venta",
        consulta=_con_relaciones(select(DocumentoVenta)),
    )
    return _a_salida(completo)


@router.post(
    "/venta", response_model=VentaManualSalida, status_code=201,
    summary="Registrar una venta descontando el inventario (FEFO)",
)
def registrar_venta(
    datos: VentaManualCrear,
    db: Session = Depends(get_db),
    usuario=Depends(solo_administrador),
) -> VentaManualSalida:
    """Crea el comprobante y descuenta el stock (FEFO) en una sola operación."""
    resultado = registrar_venta_manual(
        db,
        tipo_documento=datos.tipo_documento,
        serie=datos.serie,
        numero=datos.numero,
        fecha_emision=datos.fecha_emision,
        numero_doc_cliente=datos.numero_doc_cliente.strip(),
        razon_social=datos.razon_social.strip(),
        ubicacion_id=datos.ubicacion_id,
        lineas=[
            LineaVentaManual(
                producto_id=linea.producto_id,
                cantidad=linea.cantidad,
                valor_unitario=linea.valor_unitario,
                es_unidad=linea.medida == "UNIDAD",
                abrir_si_falta=linea.abrir_si_falta,
            )
            for linea in datos.lineas
        ],
        usuario_id=usuario.id,
        observacion=datos.observacion,
    )
    return VentaManualSalida(**resultado)


@router.get("", response_model=Pagina[DocumentoVentaSalida], summary="Listar documentos de venta")
def listar(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    parametros: ParametrosPagina = Depends(),
    cliente_id: int | None = Query(None, description="Filtrar por cliente"),
    desde: date | None = Query(None, description="Emitidos desde esta fecha"),
    hasta: date | None = Query(None, description="Emitidos hasta esta fecha"),
    incluir_anulados: bool = Query(True, description="Mostrar también los anulados"),
) -> Pagina[DocumentoVentaSalida]:
    condiciones = []
    if cliente_id is not None:
        condiciones.append(DocumentoVenta.cliente_id == cliente_id)
    if desde is not None:
        condiciones.append(DocumentoVenta.fecha_emision >= desde)
    if hasta is not None:
        condiciones.append(DocumentoVenta.fecha_emision <= hasta)
    if not incluir_anulados:
        condiciones.append(DocumentoVenta.anulado_en.is_(None))

    consulta_items = _con_relaciones(select(DocumentoVenta)).order_by(
        DocumentoVenta.fecha_emision.desc(), DocumentoVenta.id.desc()
    )
    return paginar(
        db, DocumentoVenta, parametros,
        condiciones=condiciones, consulta_items=consulta_items, transformar=_a_salida,
    )


class AnulacionVenta(BaseModel):
    motivo: str = Field(min_length=3, max_length=200)


class VentaAnulada(BaseModel):
    documento_id: int
    tipo_documento: str
    serie: str
    numero: str
    anulado_en: datetime
    motivo_anulacion: str
    movimientos_revertidos: int


@router.post(
    "/{documento_id}/anular",
    response_model=VentaAnulada,
    summary="Anular una venta (solo administrador)",
)
def anular(
    documento_id: int,
    datos: AnulacionVenta,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> VentaAnulada:
    """Marca el comprobante como anulado y devuelve la mercadería a su lote.

    El kardex no se toca: por cada salida se registra una entrada de ajuste
    equivalente, así el stock vuelve y la historia sigue siendo legible.
    """
    return VentaAnulada(
        **anular_venta(
            db, documento_id=documento_id, motivo=datos.motivo, usuario_id=usuario.id
        )
    )


class SiguienteComprobante(BaseModel):
    serie: str
    numero: str


@router.get(
    "/siguiente-numero",
    response_model=SiguienteComprobante,
    summary="Serie y número que tocan al siguiente comprobante",
)
def siguiente_numero(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    tipo_documento: Literal["BOLETA", "FACTURA"] = Query(...),
    serie: str | None = Query(None, description="Serie a continuar; por defecto B001/F001"),
) -> SiguienteComprobante:
    """Evita el error de comprobante repetido al registrar una venta."""
    serie_final = (serie or ("B001" if tipo_documento == "BOLETA" else "F001")).upper()
    return SiguienteComprobante(
        serie=serie_final,
        numero=siguiente_comprobante(db, tipo_documento=tipo_documento, serie=serie_final),
    )


@router.get(
    "/reportes/por-producto", response_model=ReportePorProducto,
    summary="Reporte mensual de ventas de un producto",
)
def reporte_por_producto(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    producto_id: int = Query(..., description="Producto a reportar"),
    anio: int = Query(..., ge=2000, le=2100),
    mes: int = Query(..., ge=1, le=12),
) -> ReportePorProducto:
    inicio, fin = _rango_del_mes(anio, mes)
    valor_unitario = func.coalesce(MovimientoInventario.costo_unitario, 0)
    vendidas = MovimientoInventario.cantidad + MovimientoInventario.unidades
    total_linea = cast(vendidas * valor_unitario, Numeric(14, 2))

    filas = db.execute(
        select(
            DocumentoVenta.fecha_emision, DocumentoVenta.tipo_documento,
            DocumentoVenta.serie, DocumentoVenta.numero,
            Cliente.ruc, Cliente.razon_social,
            vendidas, valor_unitario, total_linea,
        )
        .select_from(MovimientoInventario)
        .join(DocumentoVenta, DocumentoVenta.id == MovimientoInventario.documento_venta_id)
        .join(Cliente, Cliente.id == DocumentoVenta.cliente_id)
        .where(
            MovimientoInventario.producto_id == producto_id,
            DocumentoVenta.fecha_emision >= inicio,
            DocumentoVenta.fecha_emision < fin,
        )
        .order_by(DocumentoVenta.fecha_emision, DocumentoVenta.id)
    ).all()

    items = [
        LineaReportePorProducto(
            fecha_emision=f[0], tipo_documento=f[1], serie=f[2], numero=f[3],
            ruc=f[4], razon_social=f[5], cantidad=f[6], valor_unitario=f[7], total_linea=f[8],
        )
        for f in filas
    ]
    total_mes = sum((i.total_linea for i in items), Decimal("0"))
    return ReportePorProducto(items=items, total_mes=total_mes)


class TotalPorPeriodo(BaseModel):
    """Un tramo del resumen: un mes, un almacén o un producto."""

    etiqueta: str
    comprobantes: int
    cajas: Decimal
    unidades: int
    total: Decimal


class ResumenVentas(BaseModel):
    desde: date
    hasta: date
    comprobantes: int
    cajas: Decimal
    unidades: int
    total: Decimal
    por_mes: list[TotalPorPeriodo]
    por_almacen: list[TotalPorPeriodo]
    por_producto: list[TotalPorPeriodo]


@router.get(
    "/reportes/resumen", response_model=ResumenVentas,
    summary="Cuánto se vendió entre dos fechas",
)
def resumen_ventas(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    desde: date = Query(..., description="Primer día incluido"),
    hasta: date = Query(..., description="Último día incluido"),
) -> ResumenVentas:
    """Totales del periodo y su desglose por mes, almacén y producto."""
    if hasta < desde:
        raise ReferenciaInvalida("La fecha final no puede ser anterior a la inicial.")

    valor_unitario = func.coalesce(MovimientoInventario.costo_unitario, 0)
    # Un movimiento mueve cajas O unidades; sumarlas da lo vendido en su medida.
    vendidas = MovimientoInventario.cantidad + MovimientoInventario.unidades
    importe = cast(vendidas * valor_unitario, Numeric(14, 2))

    filas = db.execute(
        select(
            DocumentoVenta.fecha_emision,
            DocumentoVenta.id.label("documento_id"),
            Almacen.nombre.label("almacen"),
            Producto.codigo_sku,
            Producto.nombre.label("producto"),
            MovimientoInventario.cantidad,
            MovimientoInventario.unidades,
            importe.label("importe"),
        )
        .select_from(MovimientoInventario)
        .join(DocumentoVenta, DocumentoVenta.id == MovimientoInventario.documento_venta_id)
        .join(Almacen, Almacen.id == DocumentoVenta.almacen_id)
        .join(Producto, Producto.id == MovimientoInventario.producto_id)
        .where(
            DocumentoVenta.fecha_emision >= desde,
            DocumentoVenta.fecha_emision <= hasta,
            # Un comprobante anulado ya devolvió su mercadería: contarlo
            # inflaría la venta del periodo.
            DocumentoVenta.anulado_en.is_(None),
        )
    ).all()

    def agrupar(clave) -> list[TotalPorPeriodo]:
        acumulado: dict[str, dict] = {}
        for fila in filas:
            grupo = acumulado.setdefault(
                clave(fila),
                {"documentos": set(), "cajas": Decimal("0"), "unidades": 0,
                 "total": Decimal("0")},
            )
            grupo["documentos"].add(fila.documento_id)
            grupo["cajas"] += fila.cantidad
            grupo["unidades"] += fila.unidades
            grupo["total"] += fila.importe

        return [
            TotalPorPeriodo(
                etiqueta=etiqueta,
                comprobantes=len(datos["documentos"]),
                cajas=datos["cajas"],
                unidades=datos["unidades"],
                total=datos["total"],
            )
            for etiqueta, datos in acumulado.items()
        ]

    por_mes = sorted(agrupar(lambda f: f"{f.fecha_emision:%Y-%m}"), key=lambda t: t.etiqueta)
    por_almacen = sorted(agrupar(lambda f: f.almacen), key=lambda t: -t.total)
    por_producto = sorted(
        agrupar(lambda f: f"{f.codigo_sku} — {f.producto}"), key=lambda t: -t.total
    )

    return ResumenVentas(
        desde=desde,
        hasta=hasta,
        comprobantes=len({f.documento_id for f in filas}),
        cajas=sum((f.cantidad for f in filas), Decimal("0")),
        unidades=sum(f.unidades for f in filas),
        total=sum((f.importe for f in filas), Decimal("0")),
        por_mes=por_mes,
        por_almacen=por_almacen,
        por_producto=por_producto,
    )


@router.get(
    "/reportes/mensual", response_model=ReporteMensual,
    summary="Reporte mensual de ventas de todo el catálogo",
)
def reporte_mensual(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    anio: int = Query(..., ge=2000, le=2100),
    mes: int = Query(..., ge=1, le=12),
) -> ReporteMensual:
    inicio, fin = _rango_del_mes(anio, mes)
    valor_unitario = func.coalesce(MovimientoInventario.costo_unitario, 0)
    vendidas = MovimientoInventario.cantidad + MovimientoInventario.unidades
    valor_venta = cast(vendidas * valor_unitario, Numeric(14, 2))

    filas = db.execute(
        select(
            DocumentoVenta.fecha_emision, Almacen.nombre,
            DocumentoVenta.tipo_documento, DocumentoVenta.serie, DocumentoVenta.numero,
            Cliente.ruc, Cliente.razon_social,
            Producto.codigo_sku, Producto.nombre,
            valor_venta, MovimientoInventario.cantidad, MovimientoInventario.unidades,
        )
        .select_from(MovimientoInventario)
        .join(DocumentoVenta, DocumentoVenta.id == MovimientoInventario.documento_venta_id)
        .join(Cliente, Cliente.id == DocumentoVenta.cliente_id)
        .join(Almacen, Almacen.id == DocumentoVenta.almacen_id)
        .join(Producto, Producto.id == MovimientoInventario.producto_id)
        .where(
            DocumentoVenta.fecha_emision >= inicio,
            DocumentoVenta.fecha_emision < fin,
            DocumentoVenta.anulado_en.is_(None),
        )
        .order_by(DocumentoVenta.fecha_emision, DocumentoVenta.id)
    ).all()

    items = [
        LineaReporteMensual(
            fecha_emision=f[0], almacen=f[1], tipo_documento=f[2], serie=f[3], numero=f[4],
            ruc=f[5], razon_social=f[6], codigo_sku=f[7], producto=f[8],
            valor_venta=f[9], cajas=f[10], unidades=f[11],
        )
        for f in filas
    ]
    return ReporteMensual(
        items=items, total_mes=sum((i.valor_venta for i in items), Decimal("0"))
    )
