"""Importación del Excel de ventas del facturador."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import solo_administrador
from app.core.errores import ReferenciaInvalida
from app.models import Usuario
from app.services.importacion_ventas import confirmar, previsualizar

router = APIRouter(prefix="/importaciones", tags=["Importaciones"])

TAMANO_MAXIMO_BYTES = 10 * 1024 * 1024


class PlanLoteSalida(BaseModel):
    model_config = {"from_attributes": True}

    lote_id: int
    codigo_lote: str
    fecha_vencimiento: date | None
    cantidad: Decimal


class ProductoConciliadoSalida(BaseModel):
    model_config = {"from_attributes": True}

    codigo_sku: str
    producto_id: int | None
    nombre: str
    marca: str | None
    unidades_por_caja: int | None
    cantidad_total: Decimal
    total_importe: Decimal
    lineas: int
    stock_disponible: Decimal
    faltante: Decimal
    plan_fefo: list[PlanLoteSalida]
    #: "CODIGO" o "NOMBRE". Lo emparejado por nombre conviene revisarlo antes
    #: de confirmar: el código del archivo no existe en el catálogo actual.
    emparejado_por: str = "CODIGO"
    #: Cómo lo llama el archivo, para poder compararlo con el del catálogo.
    nombre_archivo: str = ""
    #: Parecido entre ambos nombres, de 0 a 1. Solo si se emparejó por nombre.
    similitud: float | None = None


class ExcluidoSalida(BaseModel):
    model_config = {"from_attributes": True}

    fila: int
    codigo_sku: str
    nombre: str
    motivo: str


class VentaPorUnidadSalida(BaseModel):
    """Venta en fracción de caja: no se descuenta, se registra a mano."""

    model_config = {"from_attributes": True}

    fila: int
    codigo_sku: str
    nombre: str
    comprobante: str
    fecha: date
    cajas: Decimal
    importe: Decimal


class PrevisualizacionSalida(BaseModel):
    """Lo que se pinta en la pantalla de conciliación."""

    hash_archivo: str
    fecha_desde: date | None
    fecha_hasta: date | None
    total_lineas: int
    total_importe: Decimal
    coinciden: list[ProductoConciliadoSalida]
    sin_stock: list[ProductoConciliadoSalida]
    no_encontrados: list[ProductoConciliadoSalida]
    excluidos: list[ExcluidoSalida]
    por_unidad: list[VentaPorUnidadSalida]
    comprobantes_ya_importados: list[str]
    advertencias: list[str]
    puede_confirmar: bool


class ResultadoImportacion(BaseModel):
    documentos_creados: int
    movimientos_creados: int
    clientes_nuevos: int
    hash_archivo: str


async def _leer(archivo: UploadFile) -> bytes:
    contenido = await archivo.read()
    if not contenido:
        raise ReferenciaInvalida("El archivo llegó vacío.")
    if len(contenido) > TAMANO_MAXIMO_BYTES:
        raise ReferenciaInvalida(
            f"El archivo supera el máximo de {TAMANO_MAXIMO_BYTES // (1024 * 1024)} MB."
        )
    return contenido


@router.post(
    "/ventas/previsualizar",
    response_model=PrevisualizacionSalida,
    summary="Conciliar un Excel de ventas sin aplicarlo",
)
async def previsualizar_ventas(
    archivo: UploadFile = File(..., description="Reporte General de Productos - Ventas (.xlsx)"),
    ubicacion_id: int = Form(..., description="Ubicación de la que sale la mercadería"),
    db: Session = Depends(get_db),
    _: Usuario = Depends(solo_administrador),
) -> PrevisualizacionSalida:
    """Analiza el archivo y devuelve el plan completo SIN tocar la base."""
    contenido = await _leer(archivo)
    resultado = previsualizar(db, contenido, ubicacion_id)

    return PrevisualizacionSalida(
        **{
            campo: getattr(resultado, campo)
            for campo in (
                "hash_archivo", "fecha_desde", "fecha_hasta", "total_lineas",
                "total_importe", "coinciden", "sin_stock", "no_encontrados",
                "excluidos", "por_unidad", "comprobantes_ya_importados",
                "advertencias",
            )
        },
        puede_confirmar=(
            not resultado.sin_stock
            and not resultado.no_encontrados
            and not resultado.comprobantes_ya_importados
        ),
    )


@router.post(
    "/ventas/confirmar",
    response_model=ResultadoImportacion,
    summary="Aplicar el Excel de ventas al inventario",
)
async def confirmar_ventas(
    archivo: UploadFile = File(...),
    ubicacion_id: int = Form(...),
    hash_archivo: str = Form(..., description="El devuelto por la previsualización"),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(solo_administrador),
) -> ResultadoImportacion:
    """Registra clientes, documentos y salidas FEFO en una sola transacción."""
    contenido = await _leer(archivo)
    resultado = confirmar(db, contenido, ubicacion_id, usuario.id, hash_archivo)
    return ResultadoImportacion(**resultado)
