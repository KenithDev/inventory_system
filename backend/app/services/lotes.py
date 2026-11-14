"""Lotes de producción y descuento FEFO."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.errores import (
    ReferenciaInvalida,
    StockInsuficiente,
    interpretar_error_integridad,
)
from app.models import Alerta, Lote, MovimientoInventario, Producto, StockActual, TipoMovimiento
from app.services.movimientos import _con_relaciones, _construir_movimiento, validar_referencias
from app.services.push import notificar_pendientes

logger = logging.getLogger(__name__)

UMBRALES_VENCIMIENTO_DIAS = (30, 15, 7)


def _hoy() -> date:
    return datetime.now(ZoneInfo(settings.tz)).date()


def _siguiente_codigo_lote(db: Session, producto_id: int, fecha: date) -> str:
    """Genera `L-AAAA-MM-DD-###`: fecha de producción + correlativo del día."""
    prefijo = f"L-{fecha:%Y-%m-%d}"
    existentes = db.scalar(
        select(func.count()).select_from(Lote).where(
            Lote.producto_id == producto_id, Lote.codigo_lote.like(f"{prefijo}-%")
        )
    ) or 0
    return f"{prefijo}-{existentes + 1:03d}"


def _siguiente_referencia_produccion(db: Session, fecha: date) -> str:
    """`PROD-AAAAMMDD-###`: correlativo de corridas de ese día."""
    prefijo = f"PROD-{fecha:%Y%m%d}"
    existentes = db.scalar(
        select(func.count(func.distinct(Lote.referencia_produccion))).where(
            Lote.referencia_produccion.like(f"{prefijo}-%")
        )
    ) or 0
    return f"{prefijo}-{existentes + 1:03d}"


def _crear_lote_con_entrada(
    db: Session,
    *,
    producto_id: int,
    ubicacion_id: int,
    cantidad: Decimal,
    fecha_produccion: date,
    fecha_vencimiento: date | None,
    usuario_id: int,
    costo_unitario: Decimal | None,
    documento_ref: str | None,
    observacion: str | None,
    referencia_produccion: str | None,
) -> Lote:
    """El lote y su ENT_PRODUCCION, sin commit: quien llame decide cuándo."""
    producto = db.scalar(select(Producto).where(Producto.id == producto_id))
    if producto is None:
        raise ReferenciaInvalida(f"No existe el producto con id {producto_id}.")

    tipo_produccion = db.scalar(
        select(TipoMovimiento).where(TipoMovimiento.codigo == "ENT_PRODUCCION")
    )
    if tipo_produccion is None:
        raise ReferenciaInvalida("No existe el tipo de movimiento ENT_PRODUCCION en el catálogo.")

    lote = Lote(
        producto_id=producto_id,
        codigo_lote=_siguiente_codigo_lote(db, producto_id, fecha_produccion),
        fecha_produccion=fecha_produccion,
        fecha_vencimiento=fecha_vencimiento,
        cantidad_inicial=cantidad,
        referencia_produccion=referencia_produccion,
    )
    db.add(lote)
    db.flush()

    _construir_movimiento(
        db,
        producto_id=producto_id,
        ubicacion_id=ubicacion_id,
        tipo_movimiento_id=tipo_produccion.id,
        cantidad=cantidad,
        usuario_id=usuario_id,
        costo_unitario=costo_unitario,
        documento_ref=documento_ref or referencia_produccion,
        observacion=observacion,
        lote_id=lote.id,
        fecha_movimiento=datetime.combine(fecha_produccion, time.min),
    )
    return lote


def registrar_produccion(
    db: Session,
    *,
    producto_id: int,
    ubicacion_id: int,
    cantidad: Decimal,
    fecha_produccion: date,
    fecha_vencimiento: date | None,
    usuario_id: int,
    costo_unitario: Decimal | None = None,
    documento_ref: str | None = None,
    observacion: str | None = None,
    referencia_produccion: str | None = None,
) -> Lote:
    """Registra el lote y su movimiento ENT_PRODUCCION en una sola transacción."""
    lote = _crear_lote_con_entrada(
        db,
        producto_id=producto_id,
        ubicacion_id=ubicacion_id,
        cantidad=cantidad,
        fecha_produccion=fecha_produccion,
        fecha_vencimiento=fecha_vencimiento,
        usuario_id=usuario_id,
        costo_unitario=costo_unitario,
        documento_ref=documento_ref,
        observacion=observacion,
        referencia_produccion=referencia_produccion,
    )
    db.commit()
    db.refresh(lote)
    return lote


@dataclass
class LineaProduccion:
    """Un producto de la corrida: su cantidad en CAJAS y su vencimiento."""

    producto_id: int
    cantidad: Decimal
    fecha_vencimiento: date | None = None
    costo_unitario: Decimal | None = None


def registrar_produccion_multiple(
    db: Session,
    *,
    ubicacion_id: int,
    fecha_produccion: date,
    lineas: list[LineaProduccion],
    usuario_id: int,
    observacion: str | None = None,
) -> tuple[str, list[Lote]]:
    """Registra de una vez todos los productos de una corrida de producción.

    Crea un lote por producto —cada uno vence distinto y el FEFO trabaja por
    producto— pero los enlaza con una `referencia_produccion` común. O entran
    todos, o no entra ninguno.
    """
    if not lineas:
        raise ReferenciaInvalida("Una producción debe registrar al menos un producto.")

    repetidos = {
        linea.producto_id for linea in lineas
        if sum(1 for otra in lineas if otra.producto_id == linea.producto_id) > 1
    }
    if repetidos:
        raise ReferenciaInvalida(
            "Hay productos repetidos en la producción: súmalos en una sola línea."
        )

    referencia = _siguiente_referencia_produccion(db, fecha_produccion)

    lotes = []
    for linea in lineas:
        if linea.cantidad <= 0:
            raise ReferenciaInvalida("Cada producto debe llevar al menos una caja.")
        if linea.cantidad != linea.cantidad.to_integral_value():
            raise ReferenciaInvalida("Las cajas producidas se registran en números enteros.")

        lotes.append(
            _crear_lote_con_entrada(
                db,
                producto_id=linea.producto_id,
                ubicacion_id=ubicacion_id,
                cantidad=linea.cantidad,
                fecha_produccion=fecha_produccion,
                fecha_vencimiento=linea.fecha_vencimiento,
                usuario_id=usuario_id,
                costo_unitario=linea.costo_unitario,
                documento_ref=referencia,
                observacion=observacion,
                referencia_produccion=referencia,
            )
        )

    db.commit()
    for lote in lotes:
        db.refresh(lote)
    return referencia, lotes


@dataclass
class AsignacionFEFO:
    lote_id: int
    cantidad: Decimal


def _seleccionar_lotes_fefo(
    db: Session, producto_id: int, ubicacion_id: int, cantidad_requerida: Decimal
) -> list[AsignacionFEFO]:
    """Lotes con existencia en esa ubicación, del que vence antes al que vence después."""
    filas = db.execute(
        select(StockActual.lote_id, StockActual.cantidad)
        .join(Lote, Lote.id == StockActual.lote_id)
        .where(
            StockActual.producto_id == producto_id,
            StockActual.ubicacion_id == ubicacion_id,
            StockActual.lote_id.is_not(None),
            StockActual.cantidad > 0,
        )
        .order_by(Lote.fecha_vencimiento.asc().nulls_last(), StockActual.lote_id.asc())
    ).all()

    asignaciones: list[AsignacionFEFO] = []
    restante = cantidad_requerida
    for lote_id, disponible in filas:
        if restante <= 0:
            break
        tomar = min(disponible, restante)
        asignaciones.append(AsignacionFEFO(lote_id=lote_id, cantidad=tomar))
        restante -= tomar

    if restante > 0:
        raise StockInsuficiente(
            f"Stock insuficiente: faltan {restante} unidades del producto id {producto_id} "
            f"en la ubicación id {ubicacion_id}, repartidas entre todos sus lotes."
        )
    return asignaciones


@dataclass
class AperturaAutomatica:
    """Caja abierta sobre la marcha para poder completar una venta suelta."""

    lote_id: int
    codigo_lote: str
    cajas: int
    unidades_obtenidas: int


@dataclass
class PlanUnidades:
    asignaciones: list[AsignacionFEFO]
    #: Vacía si ya había unidades sueltas suficientes.
    aperturas: list[AperturaAutomatica]


def _plan_unidades_fefo(
    db: Session,
    producto: Producto,
    ubicacion_id: int,
    unidades_requeridas: int,
    *,
    abrir_si_falta: bool = False,
    usuario_id: int | None = None,
    documento_ref: str | None = None,
    fecha_movimiento: datetime | None = None,
) -> PlanUnidades:
    """FEFO sobre las unidades de cajas ya abiertas.

    Cajas cerradas y unidades sueltas son existencias distintas: tener 80
    cajas no permite vender una lata suelta. Con `abrir_si_falta` la venta
    abre las cajas que hagan falta en la misma transacción; sin él, se exige
    haberlas abierto antes desde Lotes.
    """
    filas = db.execute(
        select(StockActual.lote_id, StockActual.unidades_sueltas)
        .join(Lote, Lote.id == StockActual.lote_id)
        .where(
            StockActual.producto_id == producto.id,
            StockActual.ubicacion_id == ubicacion_id,
            StockActual.lote_id.is_not(None),
            StockActual.unidades_sueltas > 0,
        )
        .order_by(Lote.fecha_vencimiento.asc().nulls_last(), StockActual.lote_id.asc())
    ).all()

    asignaciones: list[AsignacionFEFO] = []
    restante = unidades_requeridas
    for lote_id, disponible in filas:
        if restante <= 0:
            break
        tomar = min(int(disponible), restante)
        asignaciones.append(AsignacionFEFO(lote_id=lote_id, cantidad=Decimal(tomar)))
        restante -= tomar

    if restante <= 0:
        return PlanUnidades(asignaciones=asignaciones, aperturas=[])

    if not abrir_si_falta:
        raise StockInsuficiente(
            f"Faltan {restante} unidades sueltas de '{producto.codigo_sku}'. "
            "Abre una caja de algún lote para convertirla en unidades."
        )

    aperturas = _abrir_para_cubrir(
        db,
        producto=producto,
        ubicacion_id=ubicacion_id,
        unidades_faltantes=restante,
        usuario_id=usuario_id,
        documento_ref=documento_ref,
        fecha_movimiento=fecha_movimiento,
    )
    for apertura in aperturas:
        tomar = min(apertura.unidades_obtenidas, restante)
        asignaciones.append(
            AsignacionFEFO(lote_id=apertura.lote_id, cantidad=Decimal(tomar))
        )
        restante -= tomar

    return PlanUnidades(asignaciones=asignaciones, aperturas=aperturas)


def _abrir_para_cubrir(
    db: Session,
    *,
    producto: Producto,
    ubicacion_id: int,
    unidades_faltantes: int,
    usuario_id: int | None,
    documento_ref: str | None,
    fecha_movimiento: datetime | None = None,
) -> list[AperturaAutomatica]:
    """Abre, en orden FEFO, las cajas mínimas que cubren el faltante."""
    por_caja = producto.unidades_por_caja
    if not por_caja:
        raise ReferenciaInvalida(
            f"El producto '{producto.codigo_sku}' no tiene definidas las unidades por "
            "caja: sin ese dato no se puede abrir una caja para vender suelto."
        )

    cerradas = db.execute(
        select(StockActual.lote_id, StockActual.cantidad)
        .join(Lote, Lote.id == StockActual.lote_id)
        .where(
            StockActual.producto_id == producto.id,
            StockActual.ubicacion_id == ubicacion_id,
            StockActual.lote_id.is_not(None),
            StockActual.cantidad > 0,
        )
        .order_by(Lote.fecha_vencimiento.asc().nulls_last(), StockActual.lote_id.asc())
    ).all()

    aperturas: list[AperturaAutomatica] = []
    restante = unidades_faltantes
    for lote_id, cajas_disponibles in cerradas:
        if restante <= 0:
            break
        # Techo de la división: media caja no existe.
        necesarias = -(-restante // por_caja)
        cajas = min(int(cajas_disponibles), necesarias)
        if cajas <= 0:
            continue

        lote = db.scalar(select(Lote).where(Lote.id == lote_id))
        _movimientos_apertura(
            db,
            producto=producto,
            lote=lote,
            ubicacion_id=ubicacion_id,
            usuario_id=usuario_id,
            cajas=cajas,
            documento_ref=documento_ref or f"APER-{uuid4().hex[:10]}",
            fecha_movimiento=fecha_movimiento,
            observacion=(
                f"Caja abierta al vender por unidad ({cajas * por_caja} und "
                f"del lote {lote.codigo_lote if lote else lote_id})"
            ),
        )
        obtenidas = cajas * por_caja
        aperturas.append(
            AperturaAutomatica(
                lote_id=lote_id,
                codigo_lote=lote.codigo_lote if lote else "",
                cajas=cajas,
                unidades_obtenidas=obtenidas,
            )
        )
        restante -= obtenidas

    if restante > 0:
        raise StockInsuficiente(
            f"No hay cajas suficientes de '{producto.codigo_sku}' para obtener "
            f"{unidades_faltantes} unidades sueltas."
        )
    return aperturas


def _movimientos_apertura(
    db: Session,
    *,
    producto: Producto,
    lote: Lote | None,
    ubicacion_id: int,
    usuario_id: int | None,
    cajas: int,
    documento_ref: str,
    observacion: str,
    fecha_movimiento: datetime | None = None,
) -> int:
    """Los DOS asientos de una apertura, sin commit. Devuelve las unidades.

    El orden importa: primero se descuenta la caja, así el trigger corta
    antes de crear unidades si no había existencia.
    """
    salida = db.scalar(select(TipoMovimiento).where(TipoMovimiento.codigo == "SAL_APERTURA"))
    entrada = db.scalar(select(TipoMovimiento).where(TipoMovimiento.codigo == "ENT_APERTURA"))
    if salida is None or entrada is None:
        raise ReferenciaInvalida("Faltan los tipos de movimiento de apertura de caja.")

    unidades = cajas * (producto.unidades_por_caja or 0)
    comun = {
        "producto_id": producto.id,
        "ubicacion_id": ubicacion_id,
        "usuario_id": usuario_id,
        "lote_id": lote.id if lote else None,
        "documento_ref": documento_ref,
        "observacion": observacion,
    }
    if fecha_movimiento is not None:
        comun["fecha_movimiento"] = fecha_movimiento

    _construir_movimiento(
        db, tipo_movimiento_id=salida.id, cantidad=Decimal(cajas), unidades=0, **comun
    )
    db.flush()
    _construir_movimiento(
        db, tipo_movimiento_id=entrada.id, cantidad=Decimal(0), unidades=unidades, **comun
    )
    db.flush()
    return unidades


def registrar_salida_fefo(
    db: Session,
    *,
    producto_id: int,
    ubicacion_id: int,
    tipo_movimiento_id: int,
    cantidad_total: Decimal,
    usuario_id: int,
    documento_ref: str | None = None,
    observacion: str | None = None,
) -> list[MovimientoInventario]:
    """Registra una salida repartida FEFO: un movimiento por lote asignado."""
    producto = validar_referencias(db, producto_id, ubicacion_id, tipo_movimiento_id)
    if not producto.requiere_lote:
        raise ReferenciaInvalida(
            f"El producto '{producto.codigo_sku}' no está rastreado por lote: "
            "usa POST /movimientos (sin lote_id)."
        )

    tipo = db.scalar(select(TipoMovimiento).where(TipoMovimiento.id == tipo_movimiento_id))
    if tipo is not None and tipo.naturaleza != "-":
        raise ReferenciaInvalida(
            "POST /movimientos/salida-fefo solo admite tipos de movimiento de salida."
        )

    asignaciones = _seleccionar_lotes_fefo(db, producto_id, ubicacion_id, cantidad_total)
    grupo = documento_ref or f"FEFO-{uuid4().hex[:12]}"

    movimientos = [
        _construir_movimiento(
            db,
            producto_id=producto_id,
            ubicacion_id=ubicacion_id,
            tipo_movimiento_id=tipo_movimiento_id,
            cantidad=asignacion.cantidad,
            usuario_id=usuario_id,
            documento_ref=grupo,
            observacion=observacion,
            lote_id=asignacion.lote_id,
        )
        for asignacion in asignaciones
    ]
    db.commit()
    ids = [m.id for m in movimientos]

    try:
        if notificar_pendientes(db):
            db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("La salida FEFO se registró, pero falló el envío de notificaciones.")

    completos = db.scalars(
        _con_relaciones(select(MovimientoInventario))
        .where(MovimientoInventario.id.in_(ids))
        .order_by(MovimientoInventario.id)
    ).all()
    return list(completos)


def lotes_con_existencia(
    db: Session,
    *,
    producto_id: int | None = None,
    dias_max: int | None = None,
    hoy: date | None = None,
    referencia_produccion: str | None = None,
) -> list[tuple[Lote, Decimal, int]]:
    """Lotes con su existencia viva: `(lote, cajas cerradas, unidades sueltas)`.

    Las dos cifras se suman por separado porque son existencias distintas: las
    unidades solo aparecen cuando alguien abrió una caja de ese lote.
    """
    existencia = (
        select(
            StockActual.lote_id,
            func.sum(StockActual.cantidad).label("cajas"),
            func.sum(StockActual.unidades_sueltas).label("unidades"),
        )
        .where(StockActual.lote_id.is_not(None))
        .group_by(StockActual.lote_id)
        .subquery()
    )

    consulta = (
        select(
            Lote,
            func.coalesce(existencia.c.cajas, 0),
            func.coalesce(existencia.c.unidades, 0),
        )
        .outerjoin(existencia, existencia.c.lote_id == Lote.id)
        .options(joinedload(Lote.producto))
    )
    if producto_id is not None:
        consulta = consulta.where(Lote.producto_id == producto_id)
    if referencia_produccion is not None:
        consulta = consulta.where(Lote.referencia_produccion == referencia_produccion)
    if dias_max is not None:
        fecha_limite = (hoy or _hoy()) + timedelta(days=dias_max)
        consulta = consulta.where(
            Lote.fecha_vencimiento.is_not(None), Lote.fecha_vencimiento <= fecha_limite
        )
    consulta = consulta.order_by(Lote.fecha_vencimiento.asc().nulls_last())

    return [
        (lote, Decimal(cajas), int(unidades))
        for lote, cajas, unidades in db.execute(consulta).all()
    ]


def generar_alertas_vencimiento(db: Session, hoy: date | None = None) -> int:
    """Crea alertas VENCIMIENTO a 30/15/7 días para lotes con existencia > 0."""
    fecha = hoy or _hoy()
    creadas = 0

    for umbral in UMBRALES_VENCIMIENTO_DIAS:
        for lote, existencia, sueltas in lotes_con_existencia(db, dias_max=umbral, hoy=fecha):
            # Un lote del que solo quedan unidades sueltas sigue venciendo.
            if (existencia <= 0 and sueltas <= 0) or lote.fecha_vencimiento is None:
                continue

            ya_pendiente = db.scalar(
                select(Alerta.id).where(
                    Alerta.lote_id == lote.id,
                    Alerta.tipo == "VENCIMIENTO",
                    Alerta.valor_referencia == umbral,
                    Alerta.estado == "PENDIENTE",
                )
            )
            if ya_pendiente is not None:
                continue

            dias_restantes = (lote.fecha_vencimiento - fecha).days
            db.add(Alerta(
                producto_id=lote.producto_id,
                lote_id=lote.id,
                tipo="VENCIMIENTO",
                nivel="ALTA" if umbral <= 7 else "MEDIA",
                mensaje=(
                    f"El lote {lote.codigo_lote} vence en {dias_restantes} día(s) "
                    f"({existencia:.0f} cajas y {sueltas} unidades sueltas en existencia)."
                ),
                valor_referencia=Decimal(umbral),
                valor_actual=Decimal(dias_restantes),
                estado="PENDIENTE",
            ))
            creadas += 1

    db.flush()
    return creadas


def abrir_caja(
    db: Session,
    *,
    lote_id: int,
    ubicacion_id: int,
    usuario_id: int,
    cajas: int = 1,
    observacion: str | None = None,
) -> dict:
    """Convierte cajas cerradas de un lote en unidades sueltas.

    Son DOS filas del kardex, no una: sale la caja (SAL_APERTURA) y entran
    sus unidades (ENT_APERTURA). Se hace así porque cada fila del kardex
    tiene una sola unidad de medida — mezclar cajas y unidades en el mismo
    asiento haría ilegible el saldo. Van enlazadas por `documento_ref`.
    """
    if cajas <= 0:
        raise ReferenciaInvalida("Hay que abrir al menos una caja.")

    lote = db.scalar(select(Lote).where(Lote.id == lote_id))
    if lote is None:
        raise ReferenciaInvalida(f"No existe el lote con id {lote_id}.")

    producto = db.scalar(select(Producto).where(Producto.id == lote.producto_id))
    if producto is None:
        raise ReferenciaInvalida("El lote no tiene un producto válido.")
    if not producto.unidades_por_caja:
        raise ReferenciaInvalida(
            f"El producto '{producto.codigo_sku}' no tiene definidas las unidades por "
            "caja: sin ese dato no se sabe en cuántas unidades se convierte."
        )

    grupo = f"APER-{uuid4().hex[:10]}"
    unidades = _movimientos_apertura(
        db,
        producto=producto,
        lote=lote,
        ubicacion_id=ubicacion_id,
        usuario_id=usuario_id,
        cajas=cajas,
        documento_ref=grupo,
        observacion=observacion
        or f"Apertura de {cajas} caja(s) del lote {lote.codigo_lote}",
    )

    try:
        db.commit()
    except IntegrityError as exc:
        # Sin traducir, el 500 resultante viaja sin cabeceras CORS y el
        # navegador lo muestra como "sin conexión con el servidor".
        db.rollback()
        raise interpretar_error_integridad(exc) from exc

    return {
        "lote_id": lote.id,
        "codigo_lote": lote.codigo_lote,
        "producto": producto.nombre,
        "codigo_sku": producto.codigo_sku,
        "cajas_abiertas": cajas,
        "unidades_obtenidas": unidades,
        "unidades_por_caja": producto.unidades_por_caja,
        "documento_ref": grupo,
    }
