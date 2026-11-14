"""Pedidos y su cierre por despacho.  RF11."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import asegurar_estado, asegurar_existe, obtener_o_404
from app.core.database import get_db
from app.core.deps import solo_administrador
from app.core.paginacion import Pagina, ParametrosPagina, paginar
from app.models import Cliente, Despacho, Pedido, PedidoDetalle, Producto, Usuario
from app.services.despachos import registrar_despacho

router = APIRouter(tags=["Despachos"])

ESTADOS_PEDIDO_VALIDOS = {"PENDIENTE", "DESPACHADO", "CANCELADO"}
MAX_PRODUCTOS_POR_PEDIDO = 50


class PedidoDetalleSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    producto_id: int
    codigo_sku: str
    producto: str
    cantidad: Decimal


class PedidoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    cliente_id: int
    cliente: str
    fecha_limite: date
    estado: str
    observacion: str | None
    creado_por: int
    creado_por_nombre: str
    creado_en: datetime
    fuera_de_plazo: bool
    fecha_real: datetime | None
    cumplio_plazo: bool | None
    items: list[PedidoDetalleSalida]


class PedidoDetalleCrear(BaseModel):
    producto_id: int
    cantidad: Decimal = Field(gt=0)


class PedidoCrear(BaseModel):
    """Un pedido agrupa uno o más productos para el mismo cliente y fecha límite."""

    cliente_id: int
    fecha_limite: date
    observacion: str | None = Field(default=None)
    items: list[PedidoDetalleCrear] = Field(min_length=1, max_length=MAX_PRODUCTOS_POR_PEDIDO)

    @field_validator("items")
    @classmethod
    def sin_productos_repetidos(cls, items: list[PedidoDetalleCrear]) -> list[PedidoDetalleCrear]:
        ids = [i.producto_id for i in items]
        if len(ids) != len(set(ids)):
            raise ValueError("Hay productos repetidos en el pedido.")
        return items


class PedidoActualizar(BaseModel):
    """Todos los campos son opcionales: es una actualización parcial.

    Solo la cabecera se puede editar así; para cambiar los productos hay que
    cancelar el pedido y crear uno nuevo.
    """

    fecha_limite: date | None = None
    observacion: str | None = None


class DespachoSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pedido_id: int
    cliente: str
    fecha_limite: date
    fecha_real: datetime
    cumplio_plazo: bool
    observacion: str | None
    registrado_por: int
    registrado_por_nombre: str
    registrado_en: datetime
    items: list[PedidoDetalleSalida]


class DespachoCrear(BaseModel):
    pedido_id: int
    fecha_real: datetime | None = Field(
        default=None, description="Si se omite, se usa el momento actual."
    )
    observacion: str | None = Field(default=None)


def _con_relaciones_pedido(consulta):
    return consulta.options(
        joinedload(Pedido.cliente),
        joinedload(Pedido.creado_por_usuario),
        joinedload(Pedido.despacho),
        joinedload(Pedido.detalles).joinedload(PedidoDetalle.producto),
    )


def _items_de(detalles: list[PedidoDetalle]) -> list[PedidoDetalleSalida]:
    return [
        PedidoDetalleSalida(
            producto_id=d.producto_id,
            codigo_sku=d.producto.codigo_sku if d.producto else "",
            producto=d.producto.nombre if d.producto else "",
            cantidad=d.cantidad,
        )
        for d in detalles
    ]


def _a_salida_pedido(p: Pedido, hoy: date) -> PedidoSalida:
    return PedidoSalida(
        id=p.id,
        cliente_id=p.cliente_id,
        cliente=p.cliente.razon_social if p.cliente else "",
        fecha_limite=p.fecha_limite,
        estado=p.estado,
        observacion=p.observacion,
        creado_por=p.creado_por,
        creado_por_nombre=p.creado_por_usuario.nombres if p.creado_por_usuario else "",
        creado_en=p.creado_en,
        fuera_de_plazo=p.estado == "PENDIENTE" and p.fecha_limite < hoy,
        fecha_real=p.despacho.fecha_real if p.despacho else None,
        cumplio_plazo=p.despacho.cumplio_plazo if p.despacho else None,
        items=_items_de(p.detalles),
    )


def _con_relaciones_despacho(consulta):
    return consulta.options(
        joinedload(Despacho.pedido).joinedload(Pedido.cliente),
        joinedload(Despacho.pedido).joinedload(Pedido.detalles).joinedload(
            PedidoDetalle.producto
        ),
        joinedload(Despacho.registrado_por_usuario),
    )


def _a_salida_despacho(d: Despacho) -> DespachoSalida:
    return DespachoSalida(
        id=d.id,
        pedido_id=d.pedido_id,
        cliente=d.pedido.cliente.razon_social if d.pedido and d.pedido.cliente else "",
        fecha_limite=d.pedido.fecha_limite if d.pedido else date.today(),
        fecha_real=d.fecha_real,
        cumplio_plazo=d.cumplio_plazo,
        observacion=d.observacion,
        registrado_por=d.registrado_por,
        registrado_por_nombre=d.registrado_por_usuario.nombres if d.registrado_por_usuario else "",
        registrado_en=d.registrado_en,
        items=_items_de(d.pedido.detalles) if d.pedido else [],
    )


def _obtener_pedido(db: Session, pedido_id: int) -> Pedido:
    return obtener_o_404(
        db, Pedido, pedido_id, "el pedido", consulta=_con_relaciones_pedido(select(Pedido))
    )


def _obtener_despacho(db: Session, despacho_id: int) -> Despacho:
    return obtener_o_404(
        db, Despacho, despacho_id, "el despacho",
        consulta=_con_relaciones_despacho(select(Despacho)),
    )


def _error_422_estado() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=f"Estado inválido. Debe ser uno de: {', '.join(sorted(ESTADOS_PEDIDO_VALIDOS))}.",
    )


def _error_422_sin_cambios() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="No se envió ningún campo para actualizar.",
    )


@router.get("/pedidos", response_model=Pagina[PedidoSalida], summary="Listar pedidos")
def listar_pedidos(
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
    parametros: ParametrosPagina = Depends(),
    estado: str | None = Query(None, description="PENDIENTE, DESPACHADO o CANCELADO"),
    cliente_id: int | None = Query(None),
    producto_id: int | None = Query(None, description="Solo pedidos que incluyan este producto"),
    fuera_de_plazo: bool | None = Query(
        None, description="true: solo pendientes con fecha_limite ya vencida"
    ),
) -> Pagina[PedidoSalida]:
    """Listado paginado, ordenado por el pedido más próximo a vencer primero."""
    if estado is not None and estado.upper() not in ESTADOS_PEDIDO_VALIDOS:
        raise _error_422_estado()

    hoy = datetime.now(timezone.utc).date()

    condiciones = []
    if estado is not None:
        condiciones.append(Pedido.estado == estado.upper())
    if cliente_id is not None:
        condiciones.append(Pedido.cliente_id == cliente_id)
    if producto_id is not None:
        condiciones.append(
            Pedido.id.in_(
                select(PedidoDetalle.pedido_id).where(PedidoDetalle.producto_id == producto_id)
            )
        )
    if fuera_de_plazo:
        condiciones.append(Pedido.estado == "PENDIENTE")
        condiciones.append(Pedido.fecha_limite < hoy)

    consulta_items = _con_relaciones_pedido(select(Pedido)).order_by(
        Pedido.fecha_limite.asc(), Pedido.id.desc()
    )
    return paginar(
        db, Pedido, parametros,
        condiciones=condiciones, consulta_items=consulta_items,
        transformar=lambda p: _a_salida_pedido(p, hoy),
    )


@router.get("/pedidos/{pedido_id}", response_model=PedidoSalida, summary="Ver un pedido")
def ver_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> PedidoSalida:
    hoy = datetime.now(timezone.utc).date()
    return _a_salida_pedido(_obtener_pedido(db, pedido_id), hoy)


@router.post(
    "/pedidos",
    response_model=PedidoSalida,
    status_code=status.HTTP_201_CREATED,
    summary="Crear un pedido",
)
def crear_pedido(
    datos: PedidoCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> PedidoSalida:
    """Crea la cabecera y un `PedidoDetalle` por cada producto, en una sola transacción.

    Se valida el cliente y todos los productos antes de insertar: si una
    referencia no existe, no se crea nada.
    """
    asegurar_existe(db, Cliente, datos.cliente_id, "el cliente")
    for item in datos.items:
        asegurar_existe(db, Producto, item.producto_id, "el producto")

    pedido = Pedido(
        cliente_id=datos.cliente_id,
        fecha_limite=datos.fecha_limite,
        observacion=datos.observacion,
        creado_por=usuario.id,
    )
    pedido.detalles = [
        PedidoDetalle(producto_id=item.producto_id, cantidad=item.cantidad)
        for item in datos.items
    ]
    db.add(pedido)
    db.commit()
    db.refresh(pedido)

    hoy = datetime.now(timezone.utc).date()
    return _a_salida_pedido(_obtener_pedido(db, pedido.id), hoy)


@router.patch("/pedidos/{pedido_id}", response_model=PedidoSalida, summary="Actualizar un pedido")
def actualizar_pedido(
    pedido_id: int,
    datos: PedidoActualizar,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> PedidoSalida:
    """Solo se puede editar un pedido PENDIENTE: uno ya despachado o cancelado es historial."""
    pedido = _obtener_pedido(db, pedido_id)
    asegurar_estado(
        pedido, "estado", "PENDIENTE", f"El pedido {pedido_id}", sufijo="y no admite cambios"
    )

    cambios = datos.model_dump(exclude_unset=True)
    if not cambios:
        raise _error_422_sin_cambios()

    for campo, valor in cambios.items():
        setattr(pedido, campo, valor)

    db.commit()

    hoy = datetime.now(timezone.utc).date()
    return _a_salida_pedido(_obtener_pedido(db, pedido_id), hoy)


@router.patch(
    "/pedidos/{pedido_id}/cancelar", response_model=PedidoSalida, summary="Cancelar un pedido"
)
def cancelar_pedido(
    pedido_id: int,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> PedidoSalida:
    pedido = _obtener_pedido(db, pedido_id)
    asegurar_estado(pedido, "estado", "PENDIENTE", f"El pedido {pedido_id}")

    pedido.estado = "CANCELADO"
    db.commit()

    hoy = datetime.now(timezone.utc).date()
    return _a_salida_pedido(_obtener_pedido(db, pedido_id), hoy)


@router.get("/despachos", response_model=Pagina[DespachoSalida], summary="Listar despachos")
def listar_despachos(
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
    parametros: ParametrosPagina = Depends(),
    cumplio_plazo: bool | None = Query(None),
    pedido_id: int | None = Query(None),
) -> Pagina[DespachoSalida]:
    condiciones = []
    if cumplio_plazo is not None:
        condiciones.append(Despacho.cumplio_plazo == cumplio_plazo)
    if pedido_id is not None:
        condiciones.append(Despacho.pedido_id == pedido_id)

    consulta_items = _con_relaciones_despacho(select(Despacho)).order_by(
        Despacho.fecha_real.desc(), Despacho.id.desc()
    )
    return paginar(
        db, Despacho, parametros,
        condiciones=condiciones, consulta_items=consulta_items, transformar=_a_salida_despacho,
    )


@router.get("/despachos/{despacho_id}", response_model=DespachoSalida, summary="Ver un despacho")
def ver_despacho(
    despacho_id: int,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> DespachoSalida:
    return _a_salida_despacho(_obtener_despacho(db, despacho_id))


@router.post(
    "/despachos",
    response_model=DespachoSalida,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar el despacho de un pedido (lo cierra completo)",
)
def registrar_despacho_endpoint(
    datos: DespachoCrear,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> DespachoSalida:
    """Cierra el pedido completo: fija `fecha_real` y calcula `cumplio_plazo` en este instante.

    No hay despacho parcial: se cierran todos los productos del pedido a la vez.
    """
    despacho = registrar_despacho(
        db,
        pedido_id=datos.pedido_id,
        usuario_id=usuario.id,
        fecha_real=datos.fecha_real,
        observacion=datos.observacion,
    )
    return _a_salida_despacho(despacho)
