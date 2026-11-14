"""Gestión del catálogo de productos.  Cubre el RF02."""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.consultas import asegurar_existe, obtener_o_404
from app.core.database import get_db
from app.core.deps import cualquier_rol, solo_administrador
from app.core.paginacion import Pagina, ParametrosPagina, paginar
from app.models import Especie, Familia, Producto, UnidadMedida, Usuario

router = APIRouter(prefix="/productos", tags=["Productos"])


class ProductoSalida(BaseModel):
    """Producto tal como lo devuelve la API, con los nombres ya resueltos."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    codigo_sku: str
    codigo_barras: str | None
    nombre: str
    marca: str | None
    familia_id: int
    familia: str
    especie_id: int
    especie: str
    unidad_id: int
    unidad: str
    presentacion: str | None
    stock_minimo: Decimal
    stock_maximo: Decimal | None
    lead_time_dias: int | None
    nivel_servicio: Decimal
    costo_unitario: Decimal | None
    precio_venta: Decimal | None
    precio_por_caja: Decimal | None
    precio_por_unidad: Decimal | None
    unidades_por_caja: int | None
    #: Si es `true`, todo movimiento de este producto exige `lote_id`
    #: (ver POST /movimientos y POST /movimientos/salida-fefo).
    requiere_lote: bool
    activo: bool


class ProductoCrear(BaseModel):
    codigo_sku: str = Field(min_length=1, max_length=30)
    nombre: str = Field(min_length=1, max_length=140)
    familia_id: int
    especie_id: int
    unidad_id: int
    codigo_barras: str | None = Field(default=None, max_length=50)
    marca: str | None = Field(default=None, max_length=60)
    presentacion: str | None = Field(default=None, max_length=40)
    stock_minimo: Decimal = Field(ge=0)
    stock_maximo: Decimal | None = Field(default=None, ge=0)
    lead_time_dias: int | None = Field(default=None, ge=0, le=365)
    nivel_servicio: Decimal = Field(gt=0, lt=1)
    costo_unitario: Decimal | None = Field(default=None, ge=0)
    precio_venta: Decimal | None = Field(default=None, ge=0)
    precio_por_caja: Decimal | None = Field(default=None, ge=0)
    precio_por_unidad: Decimal | None = Field(default=None, ge=0)
    unidades_por_caja: int | None = Field(default=None, gt=0)

    @field_validator("codigo_sku", "nombre")
    @classmethod
    def sin_espacios_alrededor(cls, v: str) -> str:
        limpio = v.strip()
        if not limpio:
            raise ValueError("No puede estar vacío.")
        return limpio


class ProductoActualizar(BaseModel):
    """Todos los campos son opcionales: es una actualización parcial."""

    nombre: str | None = Field(default=None, min_length=1, max_length=140)
    familia_id: int | None = None
    especie_id: int | None = None
    unidad_id: int | None = None
    codigo_barras: str | None = Field(default=None, max_length=50)
    marca: str | None = Field(default=None, max_length=60)
    presentacion: str | None = Field(default=None, max_length=40)
    stock_minimo: Decimal | None = Field(default=None, ge=0)
    stock_maximo: Decimal | None = Field(default=None, ge=0)
    lead_time_dias: int | None = Field(default=None, ge=0, le=365)
    nivel_servicio: Decimal | None = Field(default=None, gt=0, lt=1)
    costo_unitario: Decimal | None = Field(default=None, ge=0)
    precio_venta: Decimal | None = Field(default=None, ge=0)
    precio_por_caja: Decimal | None = Field(default=None, ge=0)
    precio_por_unidad: Decimal | None = Field(default=None, ge=0)
    unidades_por_caja: int | None = Field(default=None, gt=0)
    activo: bool | None = None


def _a_salida(p: Producto, *, ocultar_precio: bool = False) -> ProductoSalida:
    return ProductoSalida(
        id=p.id,
        codigo_sku=p.codigo_sku,
        codigo_barras=p.codigo_barras,
        nombre=p.nombre,
        marca=p.marca,
        familia_id=p.familia_id,
        familia=p.familia.nombre if p.familia else "",
        especie_id=p.especie_id,
        especie=p.especie.nombre if p.especie else "",
        unidad_id=p.unidad_id,
        unidad=p.unidad.abreviatura if p.unidad else "",
        presentacion=p.presentacion,
        stock_minimo=p.stock_minimo,
        stock_maximo=p.stock_maximo,
        lead_time_dias=p.lead_time_dias,
        nivel_servicio=p.nivel_servicio,
        costo_unitario=None if ocultar_precio else p.costo_unitario,
        precio_venta=None if ocultar_precio else p.precio_venta,
        precio_por_caja=None if ocultar_precio else p.precio_por_caja,
        precio_por_unidad=None if ocultar_precio else p.precio_por_unidad,
        unidades_por_caja=p.unidades_por_caja,
        requiere_lote=p.requiere_lote,
        activo=p.activo,
    )


def _con_relaciones(consulta):
    return consulta.options(
        joinedload(Producto.familia),
        joinedload(Producto.especie),
        joinedload(Producto.unidad),
    )


def _validar_rango_stock(minimo: Decimal, maximo: Decimal | None) -> None:
    if maximo is None:
        return
    if minimo >= maximo:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"El stock mínimo ({minimo}) debe ser menor que el máximo ({maximo}). "
                "Con un mínimo mayor o igual al máximo, el punto de reorden no puede calcularse."
            ),
        )


def _obtener_producto(db: Session, producto_id: int) -> Producto:
    return obtener_o_404(
        db, Producto, producto_id, "el producto", consulta=_con_relaciones(select(Producto))
    )


@router.get("", response_model=Pagina[ProductoSalida], summary="Listar productos")
def listar(
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(cualquier_rol),
    parametros: ParametrosPagina = Depends(),
    familia_id: int | None = Query(None, description="Filtrar por familia"),
    especie_id: int | None = Query(None, description="Filtrar por especie"),
    texto: str | None = Query(None, description="Busca en el SKU y en el nombre"),
    codigo_barras: str | None = Query(
        None, description="Coincidencia exacta con el código de barras (RF06)"
    ),
    activo: bool | None = Query(True, description="null devuelve activos e inactivos"),
) -> Pagina[ProductoSalida]:
    """Listado paginado. Los filtros se combinan entre sí (AND)."""
    condiciones = []
    if familia_id is not None:
        condiciones.append(Producto.familia_id == familia_id)
    if especie_id is not None:
        condiciones.append(Producto.especie_id == especie_id)
    if activo is not None:
        condiciones.append(Producto.activo == activo)
    if texto and texto.strip():
        patron = f"%{texto.strip()}%"
        condiciones.append(
            or_(
                Producto.codigo_sku.ilike(patron),
                Producto.nombre.ilike(patron),
                Producto.marca.ilike(patron),
            )
        )
    if codigo_barras and codigo_barras.strip():
        condiciones.append(Producto.codigo_barras == codigo_barras.strip())

    ocultar_precio = usuario.rol.nombre == "almacen"
    consulta_items = _con_relaciones(select(Producto)).order_by(Producto.codigo_sku)
    return paginar(
        db, Producto, parametros,
        condiciones=condiciones, consulta_items=consulta_items,
        transformar=lambda p: _a_salida(p, ocultar_precio=ocultar_precio),
    )


@router.get("/{producto_id}", response_model=ProductoSalida, summary="Ver un producto")
def ver(
    producto_id: int,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(cualquier_rol),
) -> ProductoSalida:
    return _a_salida(
        _obtener_producto(db, producto_id), ocultar_precio=usuario.rol.nombre == "almacen"
    )


@router.post(
    "",
    response_model=ProductoSalida,
    status_code=status.HTTP_201_CREATED,
    summary="Crear un producto",
)
def crear(
    datos: ProductoCrear,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> ProductoSalida:
    _validar_rango_stock(datos.stock_minimo, datos.stock_maximo)

    if db.scalar(select(Producto).where(Producto.codigo_sku == datos.codigo_sku)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Ya existe un producto con el SKU '{datos.codigo_sku}'.",
        )

    asegurar_existe(db, Familia, datos.familia_id, "la familia")
    asegurar_existe(db, Especie, datos.especie_id, "la especie")
    asegurar_existe(db, UnidadMedida, datos.unidad_id, "la unidad de medida")

    producto = Producto(**datos.model_dump())
    db.add(producto)
    db.commit()
    db.refresh(producto)
    return _a_salida(_obtener_producto(db, producto.id))


@router.patch("/{producto_id}", response_model=ProductoSalida, summary="Actualizar un producto")
def actualizar(
    producto_id: int,
    datos: ProductoActualizar,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> ProductoSalida:
    producto = _obtener_producto(db, producto_id)
    cambios = datos.model_dump(exclude_unset=True)

    if not cambios:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No se envió ningún campo para actualizar.",
        )

    _validar_rango_stock(
        cambios.get("stock_minimo", producto.stock_minimo),
        cambios.get("stock_maximo", producto.stock_maximo),
    )

    if "familia_id" in cambios:
        asegurar_existe(db, Familia, cambios["familia_id"], "la familia")
    if "especie_id" in cambios:
        asegurar_existe(db, Especie, cambios["especie_id"], "la especie")
    if "unidad_id" in cambios:
        asegurar_existe(db, UnidadMedida, cambios["unidad_id"], "la unidad de medida")

    for campo, valor in cambios.items():
        setattr(producto, campo, valor)

    db.commit()
    return _a_salida(_obtener_producto(db, producto_id))


@router.delete("/{producto_id}", response_model=ProductoSalida, summary="Desactivar un producto")
def desactivar(
    producto_id: int,
    db: Session = Depends(get_db),
    _=Depends(solo_administrador),
) -> ProductoSalida:
    """Borrado LÓGICO: marca el producto como inactivo, no lo elimina."""
    producto = _obtener_producto(db, producto_id)
    producto.activo = False
    db.commit()
    return _a_salida(_obtener_producto(db, producto_id))
