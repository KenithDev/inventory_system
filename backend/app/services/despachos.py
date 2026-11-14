"""Lógica de negocio del cierre de pedidos por despacho.  RF11."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import asegurar_estado, obtener_o_404
from app.models import Despacho, Pedido, PedidoDetalle
from app.services.pedidos_alertas import generar_alerta_despacho_realizado


def _con_relaciones_despacho(consulta):
    return consulta.options(
        joinedload(Despacho.pedido).joinedload(Pedido.cliente),
        joinedload(Despacho.pedido).joinedload(Pedido.detalles).joinedload(
            PedidoDetalle.producto
        ),
        joinedload(Despacho.registrado_por_usuario),
    )


def registrar_despacho(
    db: Session,
    *,
    pedido_id: int,
    usuario_id: int,
    fecha_real: datetime | None = None,
    observacion: str | None = None,
) -> Despacho:
    """Cierra el pedido completo: fija `fecha_real` y calcula `cumplio_plazo` en este.

    Cierra todos los productos del pedido de una sola vez: no hay despacho parcial.
    """
    pedido = obtener_o_404(db, Pedido, pedido_id, "el pedido")
    asegurar_estado(pedido, "estado", "PENDIENTE", f"El pedido {pedido_id}")

    momento = fecha_real or datetime.now(timezone.utc)

    cumplio_plazo = momento.date() <= pedido.fecha_limite
    despacho = Despacho(
        pedido_id=pedido.id,
        fecha_real=momento,
        cumplio_plazo=cumplio_plazo,
        observacion=observacion,
        registrado_por=usuario_id,
    )
    pedido.estado = "DESPACHADO"

    db.add(despacho)
    generar_alerta_despacho_realizado(db, pedido, cumplio_plazo=cumplio_plazo)
    db.commit()
    db.refresh(despacho)

    return obtener_o_404(
        db, Despacho, despacho.id, "el despacho",
        consulta=_con_relaciones_despacho(select(Despacho)),
    )
