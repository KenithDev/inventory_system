"""Envío de notificaciones push de alertas de stock.  Cubre el RF05."""
from __future__ import annotations

import itertools
import json
import logging
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.models import Alerta, Producto, Rol, SuscripcionPush, Usuario

logger = logging.getLogger(__name__)

ROLES_NOTIFICADOS = ("administrador", "almacen")

MAXIMO_POR_TANDA = 20


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def enviar_a_suscripcion(suscripcion: SuscripcionPush, carga: dict) -> bool:
    """Envía a un único dispositivo. Devuelve False si la suscripción ya no vale."""
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info={
                "endpoint": suscripcion.endpoint,
                "keys": {
                    "p256dh": suscripcion.clave_p256dh,
                    "auth": suscripcion.clave_auth,
                },
            },
            data=json.dumps(carga, ensure_ascii=False),
            vapid_private_key=settings.vapid_clave_privada,
            vapid_claims={"sub": settings.vapid_asunto},
            ttl=60 * 60 * 12,
        )
        return True

    except WebPushException as exc:
        codigo = getattr(exc.response, "status_code", None)
        if codigo in (404, 410):
            logger.info("Suscripción %s caducada: se desactiva.", suscripcion.id)
            return False
        logger.warning("Fallo al enviar push a %s (HTTP %s): %s", suscripcion.id, codigo, exc)
        return True

    except Exception:  # noqa: BLE001 — red caída, DNS, etc.
        logger.exception("Error inesperado enviando push a la suscripción %s.", suscripcion.id)
        return True


def _destinatarios(db: Session) -> list[SuscripcionPush]:
    return list(
        db.scalars(
            select(SuscripcionPush)
            .join(Usuario, Usuario.id == SuscripcionPush.usuario_id)
            .join(Rol, Rol.id == Usuario.rol_id)
            .where(
                SuscripcionPush.activa.is_(True),
                Usuario.activo.is_(True),
                Rol.nombre.in_(ROLES_NOTIFICADOS),
            )
        ).all()
    )


TIPOS_DESPACHO = ("DESPACHO_PROXIMO", "DESPACHO_VENCIDO", "DESPACHO_REALIZADO")


def _carga_de_alerta(alerta: Alerta, sku: str) -> dict:
    """Contenido que recibe el service worker del navegador."""
    if alerta.tipo in TIPOS_DESPACHO:
        return _carga_de_alerta_despacho(alerta)

    titulo = {
        "MINIMO": "Stock bajo el mínimo",
        "ROP": "Toca reponer",
        "VENCIMIENTO": "Producto por vencer",
    }.get(alerta.tipo, "Alerta de inventario")

    cuerpo = alerta.mensaje
    if alerta.valor_actual is not None and alerta.valor_referencia is not None:
        cuerpo = (
            f"{sku}: quedan {alerta.valor_actual:g} "
            f"(mínimo {alerta.valor_referencia:g})."
        )

    return {
        "titulo": titulo,
        "cuerpo": cuerpo,
        "url": "/alertas",
        "etiqueta": f"alerta-{alerta.producto_id}",
        "alerta_id": alerta.id,
    }


def _carga_de_alerta_despacho(alerta: Alerta) -> dict:
    """Un pedido, no un producto: el mensaje ya trae todo el contexto que hace falta."""
    titulo = {
        "DESPACHO_PROXIMO": "Pedido por vencer",
        "DESPACHO_VENCIDO": "Pedido vencido sin despachar",
        "DESPACHO_REALIZADO": "Pedido despachado",
    }.get(alerta.tipo, "Alerta de despacho")

    return {
        "titulo": titulo,
        "cuerpo": alerta.mensaje,
        "url": "/despachos",
        "etiqueta": f"despacho-{alerta.pedido_id}",
        "alerta_id": alerta.id,
    }


def _fecha_vencimiento_de(alerta: Alerta) -> date | None:
    return alerta.lote.fecha_vencimiento if alerta.lote else None


def _carga_de_vencimientos_agrupados(fecha_vencimiento: date | None, alertas: list[Alerta]) -> dict:
    """Un solo aviso para todos los lotes que vencen el mismo día — RF05,."""
    cuando = f"el {fecha_vencimiento:%d/%m}" if fecha_vencimiento else "pronto"
    cantidad = len(alertas)
    return {
        "titulo": "Lotes por vencer",
        "cuerpo": f"{cantidad} {'lote vence' if cantidad == 1 else 'lotes vencen'} "
                  f"{cuando}. Revisa el panel de alertas.",
        "url": "/alertas?tipo=VENCIMIENTO",
        "etiqueta": f"vencimiento-{fecha_vencimiento or 'sin-fecha'}",
        "alerta_id": alertas[0].id,
    }


def notificar_pendientes(db: Session, limite: int = MAXIMO_POR_TANDA) -> int:
    """Envía las alertas pendientes que aún no se han notificado."""
    if not settings.push_configurado:
        return 0

    alertas = list(
        db.scalars(
            select(Alerta)
            .options(joinedload(Alerta.lote))
            .where(Alerta.estado == "PENDIENTE", Alerta.notificada_en.is_(None))
            .order_by(Alerta.generada_en)
            .limit(limite)
        ).all()
    )
    if not alertas:
        return 0

    suscripciones = _destinatarios(db)
    if not suscripciones:
        for alerta in alertas:
            alerta.notificada_en = _ahora()
        return 0

    ids = {a.producto_id for a in alertas if a.producto_id is not None}
    skus = dict(
        db.execute(select(Producto.id, Producto.codigo_sku).where(Producto.id.in_(ids))).all()
        if ids else []
    )

    vencimiento = sorted(
        (a for a in alertas if a.tipo == "VENCIMIENTO"),
        key=lambda a: _fecha_vencimiento_de(a) or date.max,
    )
    otras = [a for a in alertas if a.tipo != "VENCIMIENTO"]

    cargas: list[tuple[dict, list[Alerta]]] = [
        (_carga_de_alerta(a, skus.get(a.producto_id, "")), [a]) for a in otras
    ]
    for _fecha, grupo in itertools.groupby(vencimiento, key=_fecha_vencimiento_de):
        grupo = list(grupo)
        cargas.append((_carga_de_vencimientos_agrupados(_fecha, grupo), grupo))

    enviadas = 0
    for carga, grupo in cargas:
        for suscripcion in suscripciones:
            if enviar_a_suscripcion(suscripcion, carga):
                suscripcion.ultimo_envio_en = _ahora()
            else:
                suscripcion.activa = False
        for alerta in grupo:
            alerta.notificada_en = _ahora()
        enviadas += len(grupo)

    logger.info("Notificadas %s alertas a %s dispositivos.", enviadas, len(suscripciones))
    return enviadas
