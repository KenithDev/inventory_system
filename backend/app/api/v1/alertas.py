"""Alertas de stock mínimo, punto de reorden y vencimiento.  RF05 · RF10."""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import asegurar_estado, obtener_o_404
from app.core.database import get_db
from app.core.deps import administrador_o_gerencia, solo_administrador
from app.core.paginacion import Pagina, ParametrosPagina, paginar
from app.models import Alerta, Pedido, Usuario

router = APIRouter(prefix="/alertas", tags=["Alertas"])

ESTADOS_VALIDOS = {"PENDIENTE", "ATENDIDA", "DESCARTADA"}


class AlertaSalida(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    # Alertas de stock/vencimiento (RF05, RF10): producto lleno, pedido vacío.
    producto_id: int | None
    codigo_sku: str
    producto: str
    lote_id: int | None
    codigo_lote: str | None
    # Alertas de despacho (RF11): pedido lleno, producto vacío.
    pedido_id: int | None
    cliente: str
    fecha_limite_pedido: date | None
    tipo: str
    nivel: str
    mensaje: str
    valor_referencia: float | None
    valor_actual: float | None
    generada_en: datetime
    atendida_por: int | None
    atendida_por_nombre: str | None
    atendida_en: datetime | None
    estado: str


class ContadorAlertas(BaseModel):
    total: int


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(Alerta.producto),
        joinedload(Alerta.lote),
        joinedload(Alerta.pedido).joinedload(Pedido.cliente),
        joinedload(Alerta.atendida_por_usuario),
    )


def _a_salida(a: Alerta) -> AlertaSalida:
    return AlertaSalida(
        id=a.id,
        producto_id=a.producto_id,
        codigo_sku=a.producto.codigo_sku if a.producto else "",
        producto=a.producto.nombre if a.producto else "",
        lote_id=a.lote_id,
        codigo_lote=a.lote.codigo_lote if a.lote else None,
        pedido_id=a.pedido_id,
        cliente=a.pedido.cliente.razon_social if a.pedido and a.pedido.cliente else "",
        fecha_limite_pedido=a.pedido.fecha_limite if a.pedido else None,
        tipo=a.tipo,
        nivel=a.nivel,
        mensaje=a.mensaje,
        valor_referencia=a.valor_referencia,
        valor_actual=a.valor_actual,
        generada_en=a.generada_en,
        atendida_por=a.atendida_por,
        atendida_por_nombre=a.atendida_por_usuario.nombres if a.atendida_por_usuario else None,
        atendida_en=a.atendida_en,
        estado=a.estado,
    )


def _validar_y_armar_condiciones(
    estado: str | None, tipo: str | None,
    producto_id: int | None = None, pedido_id: int | None = None,
) -> list:
    if estado is not None and estado.upper() not in ESTADOS_VALIDOS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Estado inválido. Debe ser uno de: {', '.join(sorted(ESTADOS_VALIDOS))}.",
        )

    condiciones = []
    if estado is not None:
        condiciones.append(Alerta.estado == estado.upper())
    if tipo is not None:
        condiciones.append(Alerta.tipo == tipo.upper())
    if producto_id is not None:
        condiciones.append(Alerta.producto_id == producto_id)
    if pedido_id is not None:
        condiciones.append(Alerta.pedido_id == pedido_id)
    return condiciones


def _obtener_alerta(db: Session, alerta_id: int) -> Alerta:
    return obtener_o_404(
        db, Alerta, alerta_id, "la alerta", consulta=_con_relaciones(select(Alerta))
    )


@router.get("", response_model=Pagina[AlertaSalida], summary="Consultar alertas")
def listar(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    parametros: ParametrosPagina = Depends(),
    estado: str | None = Query(None, description="PENDIENTE, ATENDIDA o DESCARTADA"),
    tipo: str | None = Query(
        None,
        description=(
            "MINIMO, ROP, VENCIMIENTO, DESPACHO_PROXIMO, DESPACHO_VENCIDO o DESPACHO_REALIZADO"
        ),
    ),
    producto_id: int | None = Query(None, description="Filtrar por producto"),
    pedido_id: int | None = Query(None, description="Filtrar por pedido"),
) -> Pagina[AlertaSalida]:
    """Lista las alertas generadas por el trigger, de la más reciente a la más antigua."""
    condiciones = _validar_y_armar_condiciones(estado, tipo, producto_id, pedido_id)

    consulta_items = _con_relaciones(select(Alerta)).order_by(
        Alerta.generada_en.desc(), Alerta.id.desc()
    )
    return paginar(
        db, Alerta, parametros,
        condiciones=condiciones, consulta_items=consulta_items, transformar=_a_salida,
    )


@router.get("/contador", response_model=ContadorAlertas, summary="Contar alertas")
def contar(
    db: Session = Depends(get_db),
    _=Depends(administrador_o_gerencia),
    estado: str | None = Query(None, description="PENDIENTE, ATENDIDA o DESCARTADA"),
    tipo: str | None = Query(None, description="MINIMO, ROP o VENCIMIENTO"),
) -> ContadorAlertas:
    """Total de alertas que cumplen el filtro, sin traer los ítems."""
    condiciones = _validar_y_armar_condiciones(estado, tipo)
    total = db.scalar(select(func.count()).select_from(Alerta).where(*condiciones)) or 0
    return ContadorAlertas(total=total)


@router.patch(
    "/{alerta_id}/atender",
    response_model=AlertaSalida,
    summary="Marcar una alerta como atendida",
)
def atender(
    alerta_id: int,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> AlertaSalida:
    """Marca la alerta como ATENDIDA y registra quién y cuándo lo hizo."""
    alerta = _obtener_alerta(db, alerta_id)
    asegurar_estado(alerta, "estado", "PENDIENTE", f"La alerta {alerta_id}")

    alerta.estado = "ATENDIDA"
    alerta.atendida_por = usuario.id
    alerta.atendida_en = datetime.now(timezone.utc)

    db.commit()
    return _a_salida(_obtener_alerta(db, alerta_id))
