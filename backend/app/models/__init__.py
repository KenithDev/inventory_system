"""Registro central de modelos."""
from app.models.activos import Activo
from app.models.base import Base
from app.models.conteo import Conteo, ConteoDetalle
from app.models.despacho import Despacho, Pedido, PedidoDetalle
from app.models.indicador import IndicadorSemanal
from app.models.maestros import (
    Almacen,
    Cliente,
    Especie,
    Familia,
    Lote,
    Producto,
    Proveedor,
    Ubicacion,
    UnidadMedida,
)
from app.models.operacion import (
    Alerta,
    DemandaHistorica,
    MovimientoInventario,
    StockActual,
    SyncLog,
    TipoMovimiento,
)
from app.models.pronostico import (
    EjecucionML,
    FeatureDemanda,
    ModeloML,
    ParametroROP,
    PrediccionDemanda,
    SugerenciaReabastecimiento,
)
from app.models.seguridad import Auditoria, Dispositivo, Rol, SuscripcionPush, Usuario
from app.models.ventas import DocumentoVenta

__all__ = [
    "Base",
    "Activo",
    "Rol",
    "Usuario",
    "Auditoria",
    "Dispositivo",
    "SuscripcionPush",
    "Familia",
    "Especie",
    "UnidadMedida",
    "Proveedor",
    "Cliente",
    "Almacen",
    "Ubicacion",
    "Producto",
    "Lote",
    "TipoMovimiento",
    "MovimientoInventario",
    "StockActual",
    "SyncLog",
    "Alerta",
    "DemandaHistorica",
    "FeatureDemanda",
    "ModeloML",
    "EjecucionML",
    "PrediccionDemanda",
    "ParametroROP",
    "SugerenciaReabastecimiento",
    "Pedido",
    "PedidoDetalle",
    "Despacho",
    "Conteo",
    "ConteoDetalle",
    "IndicadorSemanal",
    "DocumentoVenta",
]
