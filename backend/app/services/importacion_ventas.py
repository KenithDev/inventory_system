"""Importación del Excel de ventas del sistema de facturación."""
from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO

import openpyxl
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errores import CodigoDuplicado, ConflictoEstado, ReferenciaInvalida
from app.models import (
    Cliente,
    DocumentoVenta,
    Lote,
    Producto,
    StockActual,
    TipoMovimiento,
    Ubicacion,
)
from app.services.coincidencias import mejor_coincidencia
from app.services.movimientos import _construir_movimiento

FILA_CABECERA = 4
IGV = Decimal("1.18")
DOS_DECIMALES = Decimal("0.01")

CODIGOS_EXCLUIDOS = {"P113"}

TIPOS_DOCUMENTO = {"BOLETA": "BOLETA", "FACTURA": "FACTURA"}

TOLERANCIA_CAJAS = Decimal("0.02")


def _sin_tildes(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn"
    )


def _normalizar_tipo(crudo: str) -> str | None:
    limpio = _sin_tildes(crudo or "").upper()
    for palabra, codigo in TIPOS_DOCUMENTO.items():
        if palabra in limpio:
            return codigo
    return None


@dataclass
class LineaVenta:
    fila: int
    fecha: date
    tipo_documento: str
    serie: str
    numero: str
    numero_doc_cliente: str
    cliente: str
    codigo_sku: str
    nombre_archivo: str
    cantidad: Decimal
    valor_unitario: Decimal
    total: Decimal
    cantidad_reconstruida: bool


@dataclass
class PlanLote:
    lote_id: int
    codigo_lote: str
    fecha_vencimiento: date | None
    cantidad: Decimal


@dataclass
class ProductoConciliado:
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
    plan_fefo: list[PlanLote] = field(default_factory=list)
    #: "CODIGO" si el SKU del archivo existe en el catálogo; "NOMBRE" si hubo
    #: que buscarlo por parecido de texto. Lo segundo conviene revisarlo.
    emparejado_por: str = "CODIGO"
    #: Cómo se llama en el archivo. Solo interesa cuando difiere del catálogo.
    nombre_archivo: str = ""
    #: De 0 a 1. Solo con `emparejado_por = "NOMBRE"`.
    similitud: float | None = None


@dataclass
class Previsualizacion:
    hash_archivo: str
    fecha_desde: date | None
    fecha_hasta: date | None
    total_lineas: int
    total_importe: Decimal
    coinciden: list[ProductoConciliado]
    sin_stock: list[ProductoConciliado]
    no_encontrados: list[ProductoConciliado]
    excluidos: list[dict]
    #: Ventas por unidad (fracción de caja). No se descuentan: hay que abrir
    #: una caja y registrarlas a mano, porque el stock se lleva en cajas.
    por_unidad: list[dict]
    comprobantes_ya_importados: list[str]
    advertencias: list[str]


def _hash(contenido: bytes) -> str:
    return hashlib.sha256(contenido).hexdigest()


def _reconstruir_cantidad(
    cantidad_archivo: Decimal, valor_unitario: Decimal, total: Decimal
) -> tuple[Decimal, bool]:
    """(cantidad, se_reconstruyó). Ver decisión 1 del docstring."""
    if not valor_unitario or valor_unitario <= 0:
        return cantidad_archivo, False

    exacta = total / IGV / valor_unitario
    if abs(exacta - cantidad_archivo) > TOLERANCIA_CAJAS:
        return cantidad_archivo, False

    if cantidad_archivo == cantidad_archivo.to_integral_value():
        return cantidad_archivo, True

    return exacta, True


def parsear(
    contenido: bytes,
) -> tuple[list[LineaVenta], list[dict], list[str], list[LineaVenta]]:
    """(líneas en cajas enteras, excluidas, advertencias, ventas por unidad)."""
    try:
        wb = openpyxl.load_workbook(BytesIO(contenido), read_only=True, data_only=True)
    except Exception as exc:
        raise ReferenciaInvalida(
            "El archivo no se pudo leer como Excel (.xlsx). ¿Es el reporte correcto?"
        ) from exc

    hoja = wb.worksheets[0]
    filas = list(hoja.iter_rows(min_row=1, values_only=True))
    wb.close()

    if len(filas) < FILA_CABECERA or not filas[FILA_CABECERA - 1]:
        raise ReferenciaInvalida("El archivo no tiene la cabecera esperada en la fila 4.")
    cabecera = [str(c or "").strip() for c in filas[FILA_CABECERA - 1]]
    if "Cod. Interno" not in cabecera or "Valor Unit." not in cabecera:
        raise ReferenciaInvalida(
            "La fila 4 no contiene las columnas esperadas (Cod. Interno, Valor Unit.). "
            "¿Es el 'Reporte General de Productos - Ventas'?"
        )

    lineas: list[LineaVenta] = []
    excluidas: list[dict] = []
    advertencias: list[str] = []

    for i, fila in enumerate(filas[FILA_CABECERA:], start=FILA_CABECERA + 1):
        fecha_cruda = fila[0]
        if fecha_cruda is None or not str(fecha_cruda)[:4].isdigit():
            continue

        codigo = str(fila[6] or "").strip()
        if not codigo:
            advertencias.append(f"Fila {i}: sin código de producto, se omitió.")
            continue
        if codigo in CODIGOS_EXCLUIDOS:
            excluidas.append({
                "fila": i, "codigo_sku": codigo,
                "nombre": str(fila[8] or "")[:80],
                "motivo": "en la lista de exclusión (no es producto terminado)",
            })
            continue

        tipo = _normalizar_tipo(str(fila[1] or ""))
        if tipo is None:
            advertencias.append(f"Fila {i}: tipo de documento no reconocido, se omitió.")
            continue

        fecha = fecha_cruda.date() if hasattr(fecha_cruda, "date") else (
            date.fromisoformat(str(fecha_cruda)[:10])
        )
        cantidad_archivo = Decimal(str(fila[10] or 0))
        valor_unitario = Decimal(str(fila[12] or 0))
        total = Decimal(str(fila[13] or 0))
        cantidad, reconstruida = _reconstruir_cantidad(cantidad_archivo, valor_unitario, total)

        lineas.append(LineaVenta(
            fila=i,
            fecha=fecha,
            tipo_documento=tipo,
            serie=str(fila[2] or "").strip(),
            numero=str(fila[3] or "").strip(),
            numero_doc_cliente=str(fila[4] or "").strip(),
            cliente=str(fila[5] or "").strip()[:140],
            codigo_sku=codigo,
            nombre_archivo=str(fila[8] or "").strip()[:140],
            cantidad=cantidad,
            valor_unitario=valor_unitario,
            total=total,
            cantidad_reconstruida=reconstruida,
        ))

    if not lineas:
        raise ReferenciaInvalida("El archivo no contiene ninguna línea de venta válida.")

    _compensar_redondeos(lineas)

    # El stock se lleva en cajas enteras: una línea de 0.25 cajas no se puede
    # descontar sin abrir una caja, y eso es una decisión del almacén, no del
    # archivo. Se apartan para que el usuario las registre a mano.
    enteras, fraccionarias = [], []
    for linea in lineas:
        (enteras if linea.cantidad == linea.cantidad.to_integral_value()
         else fraccionarias).append(linea)

    if not enteras and fraccionarias:
        raise ReferenciaInvalida(
            "Todas las ventas del archivo son por unidad (fracción de caja). "
            "Regístralas a mano abriendo una caja."
        )

    return enteras, excluidas, advertencias, fraccionarias


def _compensar_redondeos(lineas: list[LineaVenta]) -> None:
    """Redondea cada línea a 2 decimales compensando por producto (decisión 2)."""
    por_sku: dict[str, list[LineaVenta]] = {}
    for linea in lineas:
        por_sku.setdefault(linea.codigo_sku, []).append(linea)

    for grupo in por_sku.values():
        centesimas_exactas = [linea.cantidad * 100 for linea in grupo]
        truncadas = [int(valor) for valor in centesimas_exactas]
        total_objetivo = int(
            (sum(linea.cantidad for linea in grupo) * 100).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        sobrante = total_objetivo - sum(truncadas)

        orden = sorted(
            range(len(grupo)),
            key=lambda i: centesimas_exactas[i] - truncadas[i],
            reverse=True,
        )
        for posicion in range(sobrante):
            truncadas[orden[posicion % len(orden)]] += 1

        for linea, centesimas in zip(grupo, truncadas, strict=True):
            linea.cantidad = (Decimal(centesimas) / 100).quantize(DOS_DECIMALES)


def _cargar_lotes_fefo(
    db: Session, ubicacion_id: int, producto_ids: set[int]
) -> dict[int, list[list]]:
    """Existencia por producto en orden FEFO, leída de una sola vez.

    La importación descuenta cientos de líneas. Consultar el stock en cada
    una multiplica los viajes a la base y hace que la petición tarde tanto
    que el proxy del hosting la corta antes de recibir respuesta —lo que en
    el navegador se ve como un error de CORS—. Aquí se lee todo junto y el
    descuento se hace en memoria.

    Cada entrada es `[lote_id, disponible, codigo_lote, vencimiento]`, con
    `disponible` mutable para ir restándole lo que consume cada línea.
    """
    filas = db.execute(
        select(
            StockActual.producto_id, StockActual.lote_id, StockActual.cantidad,
            Lote.codigo_lote, Lote.fecha_vencimiento,
        )
        .join(Lote, Lote.id == StockActual.lote_id)
        .where(
            StockActual.producto_id.in_(producto_ids),
            StockActual.ubicacion_id == ubicacion_id,
            StockActual.lote_id.is_not(None),
            StockActual.cantidad > 0,
        )
        .order_by(Lote.fecha_vencimiento.asc().nulls_last(), StockActual.lote_id.asc())
    ).all()

    por_producto: dict[int, list[list]] = {}
    for producto_id, lote_id, cantidad, codigo, vencimiento in filas:
        por_producto.setdefault(producto_id, []).append(
            [lote_id, Decimal(cantidad), codigo, vencimiento]
        )
    return por_producto


def _tomar_de_memoria(
    disponibles: list[list], cantidad: Decimal
) -> tuple[list[PlanLote], Decimal]:
    """Reparte `cantidad` en orden FEFO y descuenta lo tomado de la lista."""
    plan: list[PlanLote] = []
    restante = cantidad
    for fila in disponibles:
        if restante <= 0:
            break
        if fila[1] <= 0:
            continue
        tomar = min(fila[1], restante)
        plan.append(PlanLote(
            lote_id=fila[0], codigo_lote=fila[2],
            fecha_vencimiento=fila[3], cantidad=tomar,
        ))
        fila[1] -= tomar
        restante -= tomar
    return plan, max(restante, Decimal("0"))


def _plan_fefo(
    db: Session, producto_id: int, ubicacion_id: int, cantidad: Decimal
) -> tuple[list[PlanLote], Decimal]:
    """Como _seleccionar_lotes_fefo, pero devuelve el faltante en vez de lanzar."""
    filas = db.execute(
        select(StockActual.lote_id, StockActual.cantidad, Lote.codigo_lote,
               Lote.fecha_vencimiento)
        .join(Lote, Lote.id == StockActual.lote_id)
        .where(
            StockActual.producto_id == producto_id,
            StockActual.ubicacion_id == ubicacion_id,
            StockActual.lote_id.is_not(None),
            StockActual.cantidad > 0,
        )
        .order_by(Lote.fecha_vencimiento.asc().nulls_last(), StockActual.lote_id.asc())
    ).all()

    plan: list[PlanLote] = []
    restante = cantidad
    for lote_id, disponible, codigo, vencimiento in filas:
        if restante <= 0:
            break
        tomar = min(disponible, restante)
        plan.append(PlanLote(
            lote_id=lote_id, codigo_lote=codigo,
            fecha_vencimiento=vencimiento, cantidad=tomar,
        ))
        restante -= tomar
    return plan, max(restante, Decimal("0"))


@dataclass
class ProductoResuelto:
    """A qué producto del catálogo va un código del archivo, y cómo se supo."""

    producto: Producto | None
    emparejado_por: str  # "CODIGO" | "NOMBRE"
    similitud: float | None = None


def resolver_productos(
    db: Session, lineas: list[LineaVenta]
) -> dict[str, ProductoResuelto]:
    """Empareja cada código del archivo con un producto del catálogo.

    Primero por `codigo_sku`, que es exacto. Los que no aparecen —el catálogo
    se renumeró en 2026 y los archivos viejos traen los códigos antiguos— se
    buscan por el nombre impreso en el comprobante.
    """
    codigos = {linea.codigo_sku for linea in lineas}

    por_codigo = {
        p.codigo_sku: p
        for p in db.scalars(select(Producto).where(Producto.codigo_sku.in_(codigos)))
    }

    resueltos: dict[str, ProductoResuelto] = {
        codigo: ProductoResuelto(producto=por_codigo[codigo], emparejado_por="CODIGO")
        for codigo in codigos
        if codigo in por_codigo
    }

    huerfanos = codigos - set(resueltos)
    if not huerfanos:
        return resueltos

    # Solo se ofrecen productos activos: un código viejo no debe resucitar un
    # producto dado de baja.
    catalogo = {
        p.id: p for p in db.scalars(select(Producto).where(Producto.activo.is_(True)))
    }
    nombres = {id_: p.nombre for id_, p in catalogo.items()}

    # El nombre del archivo es el mismo en todas las líneas de un código; basta
    # con mirar la primera que lo traiga.
    nombre_de: dict[str, str] = {}
    for linea in lineas:
        if linea.codigo_sku in huerfanos and linea.nombre_archivo:
            nombre_de.setdefault(linea.codigo_sku, linea.nombre_archivo)

    for codigo in huerfanos:
        hallazgo = mejor_coincidencia(nombre_de.get(codigo, ""), nombres)
        if hallazgo is None:
            resueltos[codigo] = ProductoResuelto(producto=None, emparejado_por="CODIGO")
            continue
        producto_id, similitud = hallazgo
        resueltos[codigo] = ProductoResuelto(
            producto=catalogo[producto_id],
            emparejado_por="NOMBRE",
            similitud=similitud,
        )
    return resueltos


def previsualizar(db: Session, contenido: bytes, ubicacion_id: int) -> Previsualizacion:
    ubicacion = db.scalar(select(Ubicacion).where(Ubicacion.id == ubicacion_id))
    if ubicacion is None:
        raise ReferenciaInvalida(f"No existe la ubicación con id {ubicacion_id}.")

    lineas, excluidas, advertencias, por_unidad = parsear(contenido)

    resueltos = resolver_productos(db, lineas)

    # Se agrupa por PRODUCTO, no por código: dos códigos viejos del archivo
    # pueden apuntar al mismo producto del catálogo nuevo, y si se calcularan
    # por separado cada uno creería tener todo el stock disponible.
    grupos: dict[object, list[LineaVenta]] = {}
    for linea in lineas:
        resuelto = resueltos[linea.codigo_sku]
        clave = resuelto.producto.id if resuelto.producto else linea.codigo_sku
        grupos.setdefault(clave, []).append(linea)

    coinciden: list[ProductoConciliado] = []
    sin_stock: list[ProductoConciliado] = []
    no_encontrados: list[ProductoConciliado] = []

    for grupo in sorted(grupos.values(), key=lambda g: sorted({x.codigo_sku for x in g})):
        cantidad_total = sum(linea.cantidad for linea in grupo)
        total_importe = sum(linea.total for linea in grupo)
        resuelto = resueltos[grupo[0].codigo_sku]
        producto = resuelto.producto
        # Varios códigos del archivo pueden acabar en el mismo producto.
        sku = ", ".join(sorted({linea.codigo_sku for linea in grupo}))

        if producto is None:
            no_encontrados.append(ProductoConciliado(
                codigo_sku=sku, producto_id=None,
                nombre=grupo[0].nombre_archivo,
                marca=None, unidades_por_caja=None,
                cantidad_total=cantidad_total, total_importe=total_importe,
                lineas=len(grupo), stock_disponible=Decimal("0"),
                faltante=cantidad_total,
                nombre_archivo=grupo[0].nombre_archivo,
            ))
            continue

        plan, faltante = _plan_fefo(db, producto.id, ubicacion_id, cantidad_total)
        disponible = db.scalar(
            select(func.coalesce(func.sum(StockActual.cantidad), 0)).where(
                StockActual.producto_id == producto.id,
                StockActual.ubicacion_id == ubicacion_id,
            )
        ) or Decimal("0")

        conciliado = ProductoConciliado(
            codigo_sku=sku, producto_id=producto.id, nombre=producto.nombre,
            marca=producto.marca, unidades_por_caja=producto.unidades_por_caja,
            cantidad_total=cantidad_total, total_importe=total_importe,
            lineas=len(grupo), stock_disponible=Decimal(disponible),
            faltante=faltante, plan_fefo=plan,
            emparejado_por=resuelto.emparejado_por,
            nombre_archivo=grupo[0].nombre_archivo,
            similitud=resuelto.similitud,
        )
        (coinciden if faltante == 0 else sin_stock).append(conciliado)

    claves = {(linea.tipo_documento, linea.serie, linea.numero) for linea in lineas}
    ya_importados = [
        f"{tipo} {serie}-{numero}"
        for tipo, serie, numero in claves
        if db.scalar(
            select(DocumentoVenta.id).where(
                DocumentoVenta.tipo_documento == tipo,
                DocumentoVenta.serie == serie,
                DocumentoVenta.numero == numero,
            )
        ) is not None
    ]

    no_reconstruidas = sum(1 for linea in lineas if not linea.cantidad_reconstruida)
    if no_reconstruidas:
        advertencias.append(
            f"{no_reconstruidas} línea(s) no cuadraron con la fórmula de importe "
            "y usan la cantidad del archivo tal cual."
        )

    return Previsualizacion(
        hash_archivo=_hash(contenido),
        fecha_desde=min(linea.fecha for linea in lineas),
        fecha_hasta=max(linea.fecha for linea in lineas),
        total_lineas=len(lineas),
        total_importe=sum(linea.total for linea in lineas),
        coinciden=coinciden,
        sin_stock=sin_stock,
        no_encontrados=no_encontrados,
        excluidos=excluidas,
        por_unidad=[
            {
                "fila": linea.fila,
                "codigo_sku": linea.codigo_sku,
                "nombre": linea.nombre_archivo,
                "comprobante": f"{linea.serie}-{linea.numero}",
                "fecha": linea.fecha,
                "cajas": linea.cantidad,
                "importe": linea.total,
            }
            for linea in por_unidad
        ],
        comprobantes_ya_importados=sorted(ya_importados),
        advertencias=advertencias,
    )


def confirmar(
    db: Session,
    contenido: bytes,
    ubicacion_id: int,
    usuario_id: int,
    hash_esperado: str,
) -> dict:
    """Ejecuta la importación. Todo o nada: una sola transacción."""
    if _hash(contenido) != hash_esperado:
        raise ConflictoEstado(
            "El archivo no coincide con el previsualizado. Vuelve a previsualizar "
            "antes de confirmar."
        )

    prevista = previsualizar(db, contenido, ubicacion_id)
    if prevista.no_encontrados:
        skus = ", ".join(p.codigo_sku for p in prevista.no_encontrados)
        raise ReferenciaInvalida(
            f"Hay productos sin correspondencia en el catálogo ({skus}). "
            "Créalos o exclúyelos antes de confirmar."
        )
    if prevista.sin_stock:
        skus = ", ".join(
            f"{p.codigo_sku} (faltan {p.faltante})" for p in prevista.sin_stock
        )
        raise ConflictoEstado(f"Stock insuficiente para: {skus}.")
    if prevista.comprobantes_ya_importados:
        raise CodigoDuplicado(
            "Estos comprobantes ya están registrados: "
            + ", ".join(prevista.comprobantes_ya_importados[:5])
            + ("…" if len(prevista.comprobantes_ya_importados) > 5 else "")
            + ". ¿Se está subiendo el mismo archivo dos veces?"
        )

    lineas, _, _, _ = parsear(contenido)
    ubicacion = db.scalar(select(Ubicacion).where(Ubicacion.id == ubicacion_id))
    tipo_venta = db.scalar(
        select(TipoMovimiento).where(TipoMovimiento.codigo == "SAL_VENTA")
    )
    if tipo_venta is None:
        raise ReferenciaInvalida("No existe el tipo de movimiento SAL_VENTA.")

    # Mismo criterio que la vista previa, incluido el emparejado por nombre:
    # si aquí se resolviera distinto, se descontaría de otro producto.
    resueltos = resolver_productos(db, lineas)
    productos = {
        codigo: resuelto.producto
        for codigo, resuelto in resueltos.items()
        if resuelto.producto is not None
    }

    # Todos los clientes del archivo en una sola consulta, y los que falten
    # se crean juntos: antes era una consulta por cada documento distinto.
    docs_cliente = {linea.numero_doc_cliente for linea in lineas}
    clientes: dict[str, Cliente] = {
        c.ruc: c
        for c in db.scalars(select(Cliente).where(Cliente.ruc.in_(docs_cliente)))
    }
    for linea in lineas:
        if linea.numero_doc_cliente in clientes:
            continue
        nuevo = Cliente(
            ruc=linea.numero_doc_cliente, razon_social=linea.cliente, activo=True
        )
        db.add(nuevo)
        clientes[linea.numero_doc_cliente] = nuevo
    db.flush()

    por_comprobante: dict[tuple, list[LineaVenta]] = {}
    for linea in lineas:
        clave = (linea.tipo_documento, linea.serie, linea.numero)
        por_comprobante.setdefault(clave, []).append(linea)

    documentos: dict[tuple, DocumentoVenta] = {}
    for clave, grupo in por_comprobante.items():
        tipo, serie, numero = clave
        total = sum(linea.total for linea in grupo)
        subtotal = (total / IGV).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
        documento = DocumentoVenta(
            tipo_documento=tipo, serie=serie, numero=numero,
            fecha_emision=grupo[0].fecha,
            cliente_id=clientes[grupo[0].numero_doc_cliente].id,
            almacen_id=ubicacion.almacen_id,
            subtotal=subtotal, igv=total - subtotal, total=total,
        )
        db.add(documento)
        documentos[clave] = documento
    db.flush()

    disponibles = _cargar_lotes_fefo(
        db, ubicacion_id, {p.id for p in productos.values()}
    )

    movimientos_creados = 0
    for linea in sorted(lineas, key=lambda x: (x.fecha, x.serie, x.numero)):
        producto = productos[linea.codigo_sku]
        if linea.cantidad <= 0:
            continue
        plan, faltante = _tomar_de_memoria(
            disponibles.get(producto.id, []), linea.cantidad
        )
        if faltante > 0:
            raise ConflictoEstado(
                f"El stock de {linea.codigo_sku} cambió durante la importación "
                f"(faltan {faltante}). No se importó nada."
            )
        documento = documentos[(linea.tipo_documento, linea.serie, linea.numero)]
        for asignacion in plan:
            movimiento = _construir_movimiento(
                db,
                producto_id=producto.id,
                ubicacion_id=ubicacion_id,
                tipo_movimiento_id=tipo_venta.id,
                cantidad=asignacion.cantidad,
                usuario_id=usuario_id,
                documento_ref=f"{linea.serie}-{linea.numero}",
                lote_id=asignacion.lote_id,
                # La venta ocurrió el día del comprobante, no el día de la
                # carga: `registrado_en` guarda aparte cuándo se importó.
                fecha_movimiento=datetime.combine(linea.fecha, time.min),
                # Precio unitario del comprobante, con IGV. Sin esto los
                # reportes de venta salen en cero: calculan el importe como
                # cantidad × costo_unitario (ver app/api/v1/documentos_venta.py).
                costo_unitario=linea.valor_unitario,
            )
            movimiento.documento_venta_id = documento.id
            movimientos_creados += 1

    db.commit()
    return {
        "documentos_creados": len(documentos),
        "movimientos_creados": movimientos_creados,
        "clientes_nuevos": sum(1 for c in clientes.values() if c.id is not None),
        "hash_archivo": prevista.hash_archivo,
    }
