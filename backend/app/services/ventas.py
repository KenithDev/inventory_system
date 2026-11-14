"""Documentos de venta."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.errores import CodigoDuplicado, ConflictoEstado, ReferenciaInvalida
from app.models import (
    Cliente,
    DocumentoVenta,
    Lote,
    MovimientoInventario,
    Producto,
    TipoMovimiento,
    Ubicacion,
)

IGV = Decimal("1.18")
DOS_DECIMALES = Decimal("0.01")


def crear_documento_venta(
    db: Session,
    *,
    tipo_documento: str,
    serie: str,
    numero: str,
    fecha_emision: date,
    cliente_id: int,
    almacen_id: int,
    subtotal: Decimal,
    igv: Decimal,
    total: Decimal,
    movimiento_ids: list[int],
) -> DocumentoVenta:
    """Crea la cabecera y enlaza los movimientos de salida que ampara."""
    if not movimiento_ids:
        raise ReferenciaInvalida("Un documento de venta debe enlazar al menos un movimiento.")

    ya_existe = db.scalar(
        select(DocumentoVenta.id).where(
            DocumentoVenta.tipo_documento == tipo_documento,
            DocumentoVenta.serie == serie,
            DocumentoVenta.numero == numero,
        )
    )
    if ya_existe is not None:
        raise CodigoDuplicado(
            f"Ya existe un {tipo_documento.lower()} con serie '{serie}' y número '{numero}'."
        )

    movimientos = db.scalars(
        select(MovimientoInventario)
        .options(joinedload(MovimientoInventario.tipo_movimiento))
        .where(MovimientoInventario.id.in_(movimiento_ids))
    ).all()

    encontrados = {m.id for m in movimientos}
    faltantes = set(movimiento_ids) - encontrados
    if faltantes:
        raise ReferenciaInvalida(f"No existen los movimientos: {sorted(faltantes)}.")

    for movimiento in movimientos:
        if movimiento.tipo_movimiento.naturaleza != "-":
            raise ReferenciaInvalida(
                f"El movimiento {movimiento.id} no es una salida: no puede facturarse."
            )
        if movimiento.documento_venta_id is not None:
            raise ConflictoEstado(
                f"El movimiento {movimiento.id} ya está enlazado a otro documento de venta."
            )

    documento = DocumentoVenta(
        tipo_documento=tipo_documento, serie=serie, numero=numero,
        fecha_emision=fecha_emision, cliente_id=cliente_id, almacen_id=almacen_id,
        subtotal=subtotal, igv=igv, total=total,
    )
    db.add(documento)
    db.flush()

    for movimiento in movimientos:
        movimiento.documento_venta_id = documento.id

    db.commit()
    db.refresh(documento)
    return documento


@dataclass
class LineaVentaManual:
    """Una línea del comprobante tal como la teclea el usuario.

    `es_unidad` decide de qué existencia se descuenta: las cajas cerradas o
    las unidades sueltas de cajas ya abiertas. Son inventarios separados.
    """

    producto_id: int
    cantidad: Decimal
    valor_unitario: Decimal
    es_unidad: bool = False
    #: Solo con `es_unidad`: abre las cajas que falten en esta misma venta.
    abrir_si_falta: bool = False


@dataclass
class LoteDescontado:
    """De qué lote salió cada parte de una línea, en orden FEFO."""

    lote_id: int
    codigo_lote: str
    fecha_vencimiento: date | None
    cantidad: Decimal


@dataclass
class AperturaAplicada:
    """Caja que hubo que abrir para completar la línea."""

    lote_id: int
    codigo_lote: str
    cajas: int
    unidades_obtenidas: int


@dataclass
class LineaAplicada:
    producto_id: int
    codigo_sku: str
    producto: str
    cantidad: Decimal
    #: "CAJA" o "UNIDAD". La interfaz debe decirlo siempre.
    medida: str
    valor_unitario: Decimal
    total_linea: Decimal
    lotes: list[LoteDescontado]
    aperturas: list[AperturaAplicada]


def registrar_venta_manual(
    db: Session,
    *,
    tipo_documento: str,
    serie: str,
    numero: str,
    fecha_emision: date,
    numero_doc_cliente: str,
    razon_social: str,
    ubicacion_id: int,
    lineas: list[LineaVentaManual],
    usuario_id: int,
    observacion: str | None = None,
    fecha_movimiento: datetime | None = None,
) -> dict:
    """Registra una venta completa: descuenta FEFO y crea el comprobante.

    `fecha_movimiento` solo se usa al cargar historial: fecha los asientos del
    kardex en el pasado para que los reportes por mes cuadren. Sin él, los
    movimientos se sellan con la hora en que se registran, que es lo correcto
    para una venta del día.
    """
    from app.services.lotes import (
        _construir_movimiento,
        _plan_unidades_fefo,
        _seleccionar_lotes_fefo,
    )

    if not lineas:
        raise ReferenciaInvalida("Una venta debe tener al menos una línea.")

    ya_existe = db.scalar(
        select(DocumentoVenta.id).where(
            DocumentoVenta.tipo_documento == tipo_documento,
            DocumentoVenta.serie == serie,
            DocumentoVenta.numero == numero,
        )
    )
    if ya_existe is not None:
        raise CodigoDuplicado(
            f"Ya existe un {tipo_documento.lower()} con serie '{serie}' y número '{numero}'."
        )

    ubicacion = db.scalar(select(Ubicacion).where(Ubicacion.id == ubicacion_id))
    if ubicacion is None:
        raise ReferenciaInvalida(f"No existe la ubicación con id {ubicacion_id}.")

    tipo_venta = db.scalar(select(TipoMovimiento).where(TipoMovimiento.codigo == "SAL_VENTA"))
    if tipo_venta is None:
        raise ReferenciaInvalida("No existe el tipo de movimiento SAL_VENTA.")

    cliente = db.scalar(select(Cliente).where(Cliente.ruc == numero_doc_cliente))
    cliente_nuevo = cliente is None
    if cliente is None:
        cliente = Cliente(ruc=numero_doc_cliente, razon_social=razon_social, activo=True)
        db.add(cliente)
        db.flush()

    total = sum(
        (linea.cantidad * linea.valor_unitario for linea in lineas), Decimal("0")
    ).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    subtotal = (total / IGV).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)

    documento = DocumentoVenta(
        tipo_documento=tipo_documento, serie=serie, numero=numero,
        fecha_emision=fecha_emision, cliente_id=cliente.id,
        almacen_id=ubicacion.almacen_id,
        subtotal=subtotal, igv=total - subtotal, total=total,
    )
    db.add(documento)
    db.flush()

    aplicadas: list[LineaAplicada] = []
    for linea in lineas:
        if linea.cantidad <= 0:
            raise ReferenciaInvalida("Toda línea debe tener cantidad mayor que cero.")

        producto = db.scalar(select(Producto).where(Producto.id == linea.producto_id))
        if producto is None:
            raise ReferenciaInvalida(f"No existe el producto con id {linea.producto_id}.")

        aperturas: list[AperturaAplicada] = []
        if linea.es_unidad:
            if linea.cantidad != linea.cantidad.to_integral_value():
                raise ReferenciaInvalida(
                    "Las unidades sueltas se venden en cantidades enteras."
                )
            plan = _plan_unidades_fefo(
                db,
                producto,
                ubicacion_id,
                int(linea.cantidad),
                abrir_si_falta=linea.abrir_si_falta,
                usuario_id=usuario_id,
                documento_ref=f"{serie}-{numero}",
                fecha_movimiento=fecha_movimiento,
            )
            asignaciones = plan.asignaciones
            aperturas = [
                AperturaAplicada(
                    lote_id=a.lote_id,
                    codigo_lote=a.codigo_lote,
                    cajas=a.cajas,
                    unidades_obtenidas=a.unidades_obtenidas,
                )
                for a in plan.aperturas
            ]
        else:
            asignaciones = _seleccionar_lotes_fefo(
                db, producto.id, ubicacion_id, linea.cantidad
            )

        datos_lote = {
            fila.id: fila
            for fila in db.scalars(
                select(Lote).where(Lote.id.in_([a.lote_id for a in asignaciones]))
            )
        }

        lotes_linea: list[LoteDescontado] = []
        extra = {} if fecha_movimiento is None else {"fecha_movimiento": fecha_movimiento}
        for asignacion in asignaciones:
            _construir_movimiento(
                db,
                **extra,
                producto_id=producto.id,
                ubicacion_id=ubicacion_id,
                tipo_movimiento_id=tipo_venta.id,
                # Una fila del kardex mueve cajas O unidades, nunca ambas.
                cantidad=Decimal(0) if linea.es_unidad else asignacion.cantidad,
                unidades=int(asignacion.cantidad) if linea.es_unidad else 0,
                usuario_id=usuario_id,
                documento_ref=f"{serie}-{numero}",
                observacion=observacion,
                lote_id=asignacion.lote_id,
                # Precio con IGV de esta línea: es de donde los reportes de
                # venta sacan el importe (cantidad × costo_unitario).
                costo_unitario=linea.valor_unitario,
            ).documento_venta_id = documento.id

            lote = datos_lote[asignacion.lote_id]
            lotes_linea.append(
                LoteDescontado(
                    lote_id=lote.id,
                    codigo_lote=lote.codigo_lote,
                    fecha_vencimiento=lote.fecha_vencimiento,
                    cantidad=asignacion.cantidad,
                )
            )

        db.flush()

        aplicadas.append(
            LineaAplicada(
                producto_id=producto.id,
                codigo_sku=producto.codigo_sku,
                producto=producto.nombre,
                cantidad=linea.cantidad,
                medida="UNIDAD" if linea.es_unidad else "CAJA",
                valor_unitario=linea.valor_unitario,
                total_linea=(linea.cantidad * linea.valor_unitario).quantize(
                    DOS_DECIMALES, rounding=ROUND_HALF_UP
                ),
                lotes=lotes_linea,
                aperturas=aperturas,
            )
        )

    db.commit()
    db.refresh(documento)

    return {
        "documento_id": documento.id,
        "tipo_documento": documento.tipo_documento,
        "serie": documento.serie,
        "numero": documento.numero,
        "fecha_emision": documento.fecha_emision,
        "cliente": cliente.razon_social,
        "numero_doc_cliente": cliente.ruc,
        "cliente_nuevo": cliente_nuevo,
        "subtotal": documento.subtotal,
        "igv": documento.igv,
        "total": documento.total,
        "lineas": aplicadas,
    }


def anular_venta(
    db: Session,
    *,
    documento_id: int,
    motivo: str,
    usuario_id: int,
) -> dict:
    """Anula un comprobante y devuelve la mercadería a sus lotes.

    El kardex no se reescribe: por cada salida se crea una entrada de ajuste
    del mismo importe, contra el mismo lote. Así el stock vuelve a su sitio y
    la historia sigue contando lo que de verdad pasó, que es lo que exige la
    trazabilidad.
    """
    from app.services.lotes import _construir_movimiento

    documento = db.scalar(select(DocumentoVenta).where(DocumentoVenta.id == documento_id))
    if documento is None:
        raise ReferenciaInvalida(f"No existe el documento de venta {documento_id}.")
    if documento.anulado_en is not None:
        raise ConflictoEstado(
            f"El comprobante {documento.serie}-{documento.numero} ya estaba anulado."
        )
    if not motivo.strip():
        raise ReferenciaInvalida("Anular un comprobante exige un motivo.")

    tipo_reverso = db.scalar(select(TipoMovimiento).where(TipoMovimiento.codigo == "ENT_AJUSTE"))
    if tipo_reverso is None:
        raise ReferenciaInvalida("No existe el tipo de movimiento ENT_AJUSTE.")

    salidas = db.scalars(
        select(MovimientoInventario)
        .where(MovimientoInventario.documento_venta_id == documento.id)
        .order_by(MovimientoInventario.id)
    ).all()
    if not salidas:
        raise ConflictoEstado("El comprobante no tiene movimientos que revertir.")

    referencia = f"ANUL-{documento.serie}-{documento.numero}"
    for salida in salidas:
        _construir_movimiento(
            db,
            producto_id=salida.producto_id,
            ubicacion_id=salida.ubicacion_id,
            tipo_movimiento_id=tipo_reverso.id,
            # Devuelve en la misma medida en que salió: cajas o unidades.
            cantidad=salida.cantidad,
            unidades=salida.unidades,
            usuario_id=usuario_id,
            documento_ref=referencia,
            observacion=f"Anulación de {documento.serie}-{documento.numero}: {motivo.strip()}",
            lote_id=salida.lote_id,
            costo_unitario=salida.costo_unitario,
        )

    documento.anulado_en = datetime.now(timezone.utc)
    documento.motivo_anulacion = motivo.strip()[:200]
    db.commit()
    db.refresh(documento)

    return {
        "documento_id": documento.id,
        "tipo_documento": documento.tipo_documento,
        "serie": documento.serie,
        "numero": documento.numero,
        "anulado_en": documento.anulado_en,
        "motivo_anulacion": documento.motivo_anulacion,
        "movimientos_revertidos": len(salidas),
    }


def siguiente_comprobante(db: Session, *, tipo_documento: str, serie: str) -> str:
    """El número que sigue al último emitido de esa serie.

    Devuelve un correlativo de seis dígitos. Solo mira los números que son
    dígitos: si alguien tecleó una referencia rara, no bloquea la venta.
    """
    numeros = db.scalars(
        select(DocumentoVenta.numero).where(
            DocumentoVenta.tipo_documento == tipo_documento,
            DocumentoVenta.serie == serie,
        )
    ).all()
    ultimo = max((int(n) for n in numeros if n.isdigit()), default=0)
    return f"{ultimo + 1:06d}"
