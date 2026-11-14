"""Alertas de despacho: pedido próximo a vencer, vencido, o ya despachado.  RF11.

Usan la misma tubería de `Alerta` que el stock mínimo y los vencimientos de
lote (RF05/RF10). No tocan el stock: un despacho nunca mueve inventario.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models import Alerta, Cliente, Pedido

DIAS_AVISO_PROXIMO = 3


def _hoy() -> date:
    return datetime.now(timezone.utc).date()


def _cerrar_alertas_pendientes(db: Session, pedido_id: int, *tipos: str) -> None:
    """Marca ATENDIDA cualquier alerta pendiente de esos tipos para el pedido.

    Se usa cuando el pedido cambia de situación (se despacha, o escala de
    "próximo a vencer" a "vencido") y la alerta anterior deja de aplicar.
    """
    ahora = datetime.now(timezone.utc)
    pendientes = db.scalars(
        select(Alerta).where(
            Alerta.pedido_id == pedido_id,
            Alerta.tipo.in_(tipos),
            Alerta.estado == "PENDIENTE",
        )
    ).all()
    for alerta in pendientes:
        alerta.estado = "ATENDIDA"
        alerta.atendida_en = ahora


def generar_alertas_pedidos(db: Session, hoy: date | None = None) -> int:
    """Crea alertas para pedidos PENDIENTE próximos a vencer o ya vencidos.

    Una sola alerta pendiente por pedido y tipo: no se duplica en cada corrida.
    """
    fecha = hoy or _hoy()
    creadas = 0

    pendientes = db.scalars(
        select(Pedido)
        .options(joinedload(Pedido.cliente))
        .where(Pedido.estado == "PENDIENTE")
    ).all()

    for pedido in pendientes:
        dias_restantes = (pedido.fecha_limite - fecha).days

        if dias_restantes < 0:
            _cerrar_alertas_pendientes(db, pedido.id, "DESPACHO_PROXIMO")
            if _tiene_pendiente(db, pedido.id, "DESPACHO_VENCIDO"):
                continue

            db.add(Alerta(
                pedido_id=pedido.id,
                tipo="DESPACHO_VENCIDO",
                nivel="ALTA",
                mensaje=(
                    f"El pedido #{pedido.id} de {pedido.cliente.razon_social} está "
                    f"vencido hace {-dias_restantes} día(s) y no se ha despachado."
                ),
                valor_referencia=Decimal(0),
                valor_actual=Decimal(dias_restantes),
                estado="PENDIENTE",
            ))
            creadas += 1

        elif dias_restantes <= DIAS_AVISO_PROXIMO:
            if _tiene_pendiente(db, pedido.id, "DESPACHO_PROXIMO"):
                continue

            db.add(Alerta(
                pedido_id=pedido.id,
                tipo="DESPACHO_PROXIMO",
                nivel="ALTA" if dias_restantes <= 1 else "MEDIA",
                mensaje=(
                    f"El pedido #{pedido.id} de {pedido.cliente.razon_social} vence "
                    f"en {dias_restantes} día(s) y sigue pendiente."
                ),
                valor_referencia=Decimal(DIAS_AVISO_PROXIMO),
                valor_actual=Decimal(dias_restantes),
                estado="PENDIENTE",
            ))
            creadas += 1

    db.flush()
    return creadas


def _tiene_pendiente(db: Session, pedido_id: int, tipo: str) -> bool:
    return db.scalar(
        select(Alerta.id).where(
            Alerta.pedido_id == pedido_id, Alerta.tipo == tipo, Alerta.estado == "PENDIENTE",
        )
    ) is not None


def generar_alerta_despacho_realizado(
    db: Session, pedido: Pedido, *, cumplio_plazo: bool
) -> Alerta:
    """Cierra los avisos previos del pedido y confirma la entrega.

    Toma el cliente por `cliente_id`: `pedido.cliente` no siempre viene cargado.
    """
    _cerrar_alertas_pendientes(db, pedido.id, "DESPACHO_PROXIMO", "DESPACHO_VENCIDO")

    cliente = db.get(Cliente, pedido.cliente_id)
    razon_social = cliente.razon_social if cliente else ""
    mensaje = (
        f"El pedido #{pedido.id} de {razon_social} se despachó "
        + ("dentro del plazo." if cumplio_plazo else "fuera de plazo.")
    )
    alerta = Alerta(
        pedido_id=pedido.id,
        tipo="DESPACHO_REALIZADO",
        nivel="BAJA" if cumplio_plazo else "MEDIA",
        mensaje=mensaje,
        estado="PENDIENTE",
    )
    db.add(alerta)
    db.flush()
    return alerta
