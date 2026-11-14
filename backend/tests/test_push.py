"""Pruebas de las notificaciones push de alertas — RF05.

Se sustituye el envío real (`enviar_a_suscripcion`) por un doble: probar
contra los servidores de Google o Mozilla haría las pruebas lentas, frágiles
y dependientes de la red. Lo que se verifica aquí es la lógica que rodea al
envío, que es donde están las decisiones:

  · que no se avise dos veces de la misma alerta;
  · que solo reciban los roles que corresponden;
  · que una suscripción caducada se dé de baja sola;
  · que sin nadie suscrito no se acumule un histórico que llegue de golpe.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import push as push_api
from app.core.database import get_db
from app.core.deps import usuario_actual
from app.main import app
from app.models import (
    Alerta,
    Base,
    Especie,
    Familia,
    Lote,
    Producto,
    Rol,
    SuscripcionPush,
    UnidadMedida,
    Usuario,
)
from app.services import push as servicio_push

TABLAS = [
    Rol.__table__,
    Usuario.__table__,
    SuscripcionPush.__table__,
    Familia.__table__,
    Especie.__table__,
    UnidadMedida.__table__,
    Producto.__table__,
    Lote.__table__,
    Alerta.__table__,
]


@pytest.fixture
def sesion():
    motor = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(motor, tables=TABLAS)
    Sesion = sessionmaker(bind=motor, autoflush=False)
    db = Sesion()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(motor, tables=TABLAS)


@pytest.fixture(autouse=True)
def push_configurado(monkeypatch):
    """Sin claves VAPID el servicio no envía nada: se simulan configuradas."""
    monkeypatch.setattr(servicio_push.settings, "vapid_clave_publica", "clave-publica-falsa")
    monkeypatch.setattr(servicio_push.settings, "vapid_clave_privada", "clave-privada-falsa")


@pytest.fixture
def enviados(monkeypatch):
    """Captura los envíos en lugar de hacerlos de verdad."""
    registro: list[dict] = []

    def falso(suscripcion, carga):
        registro.append({"suscripcion_id": suscripcion.id, "carga": carga})
        return True

    monkeypatch.setattr(servicio_push, "enviar_a_suscripcion", falso)
    return registro


@pytest.fixture
def datos(sesion):
    roles = {}
    for i, nombre in enumerate(("administrador", "almacen", "gerencia"), start=1):
        rol = Rol(id=i, nombre=nombre)
        sesion.add(rol)
        roles[nombre] = rol
    sesion.flush()

    usuarios = {}
    for i, nombre in enumerate(("administrador", "almacen", "gerencia"), start=1):
        u = Usuario(
            id=i, rol_id=roles[nombre].id, username=nombre, email=f"{nombre}@x.pe",
            password_hash="x", nombres=f"Usuario {nombre}", activo=True,
        )
        sesion.add(u)
        usuarios[nombre] = u

    fam = Familia(codigo="FIL", nombre="FILETE")
    esp = Especie(codigo="CAB", nombre="Caballa")
    uni = UnidadMedida(nombre="Caja", abreviatura="CJA")
    sesion.add_all([fam, esp, uni])
    sesion.flush()

    prod = Producto(
        codigo_sku="FIL-C", nombre="Filete de caballa", familia_id=fam.id, especie_id=esp.id,
        unidad_id=uni.id, stock_minimo=Decimal("100"), stock_maximo=Decimal("1000"),
        lead_time_dias=14, nivel_servicio=Decimal("0.95"), activo=True,
    )
    sesion.add(prod)
    sesion.commit()
    return SimpleNamespace(usuarios=usuarios, producto=prod)


def suscribir(sesion, usuario, sufijo: str = "a") -> SuscripcionPush:
    s = SuscripcionPush(
        usuario_id=usuario.id,
        endpoint=f"https://push.example/{usuario.username}-{sufijo}",
        clave_p256dh="p256dh-falsa",
        clave_auth="auth-falsa",
    )
    sesion.add(s)
    sesion.commit()
    return s


def crear_alerta(sesion, producto, mensaje="Stock bajo") -> Alerta:
    a = Alerta(
        producto_id=producto.id, tipo="MINIMO", nivel="ALTA", mensaje=mensaje,
        valor_referencia=Decimal("100"), valor_actual=Decimal("40"), estado="PENDIENTE",
        generada_en=datetime.now(timezone.utc),
    )
    sesion.add(a)
    sesion.commit()
    return a


def crear_lote(sesion, producto, codigo: str, fecha_vencimiento) -> Lote:
    lote = Lote(
        producto_id=producto.id, codigo_lote=codigo, fecha_vencimiento=fecha_vencimiento,
        cantidad_inicial=Decimal("10"),
    )
    sesion.add(lote)
    sesion.commit()
    return lote


def crear_alerta_vencimiento(sesion, producto, lote, dias_restantes: int) -> Alerta:
    a = Alerta(
        producto_id=producto.id, lote_id=lote.id, tipo="VENCIMIENTO", nivel="MEDIA",
        mensaje=f"El lote {lote.codigo_lote} vence pronto.",
        valor_referencia=Decimal("30"), valor_actual=Decimal(dias_restantes),
        estado="PENDIENTE", generada_en=datetime.now(timezone.utc),
    )
    sesion.add(a)
    sesion.commit()
    return a


# ═══════════════════ Idempotencia ═══════════════════

def test_una_alerta_se_notifica_una_sola_vez(sesion, datos, enviados):
    """Lo esencial: el servicio se llama muchas veces (tras cada movimiento y
    cada 5 minutos), y el operario no puede recibir el mismo aviso repetido."""
    suscribir(sesion, datos.usuarios["almacen"])
    crear_alerta(sesion, datos.producto)

    assert servicio_push.notificar_pendientes(sesion) == 1
    sesion.commit()
    assert len(enviados) == 1

    # Segunda pasada: ya está marcada, no se reenvía.
    assert servicio_push.notificar_pendientes(sesion) == 0
    assert len(enviados) == 1


def test_la_alerta_queda_marcada_con_la_fecha(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"])
    alerta = crear_alerta(sesion, datos.producto)
    assert alerta.notificada_en is None

    servicio_push.notificar_pendientes(sesion)
    sesion.commit()

    sesion.refresh(alerta)
    assert alerta.notificada_en is not None


def test_una_alerta_atendida_no_se_notifica(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"])
    alerta = crear_alerta(sesion, datos.producto)
    alerta.estado = "ATENDIDA"
    sesion.commit()

    assert servicio_push.notificar_pendientes(sesion) == 0
    assert enviados == []


# ═══════════════════ Quién recibe ═══════════════════

def test_reciben_administrador_y_almacen(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["administrador"])
    suscribir(sesion, datos.usuarios["almacen"])
    crear_alerta(sesion, datos.producto)

    servicio_push.notificar_pendientes(sesion)
    assert len(enviados) == 2


def test_gerencia_no_recibe_avisos_de_stock(sesion, datos, enviados):
    """Gerencia consulta indicadores, no repone: notificarle cada producto
    bajo mínimo sería ruido."""
    suscribir(sesion, datos.usuarios["gerencia"])
    crear_alerta(sesion, datos.producto)

    servicio_push.notificar_pendientes(sesion)
    assert enviados == []


def test_un_usuario_desactivado_no_recibe(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"])
    datos.usuarios["almacen"].activo = False
    sesion.commit()
    crear_alerta(sesion, datos.producto)

    servicio_push.notificar_pendientes(sesion)
    assert enviados == []


def test_un_usuario_con_dos_dispositivos_recibe_en_ambos(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"], "celular")
    suscribir(sesion, datos.usuarios["almacen"], "tablet")
    crear_alerta(sesion, datos.producto)

    servicio_push.notificar_pendientes(sesion)
    assert len(enviados) == 2


def test_una_suscripcion_inactiva_no_recibe(sesion, datos, enviados):
    s = suscribir(sesion, datos.usuarios["almacen"])
    s.activa = False
    sesion.commit()
    crear_alerta(sesion, datos.producto)

    servicio_push.notificar_pendientes(sesion)
    assert enviados == []


# ═══════════════════ Contenido del aviso ═══════════════════

def test_el_aviso_lleva_el_sku_y_las_cantidades(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"])
    crear_alerta(sesion, datos.producto)

    servicio_push.notificar_pendientes(sesion)
    carga = enviados[0]["carga"]

    assert "FIL-C" in carga["cuerpo"]
    assert "40" in carga["cuerpo"]     # existencia actual
    assert "100" in carga["cuerpo"]    # mínimo
    assert carga["url"] == "/alertas"
    # La etiqueta agrupa por producto: avisos sucesivos del mismo SKU se
    # reemplazan en lugar de apilarse en el celular.
    assert carga["etiqueta"] == f"alerta-{datos.producto.id}"


# ═══════════════════ Casos borde ═══════════════════

def test_sin_suscriptores_no_se_acumula_historico(sesion, datos, enviados):
    """Si nadie tiene avisos activos, las alertas se marcan igualmente.

    Si no, el primer usuario que activara las notificaciones recibiría de
    golpe todas las alertas acumuladas desde el inicio del sistema.
    """
    alerta = crear_alerta(sesion, datos.producto)

    assert servicio_push.notificar_pendientes(sesion) == 0
    sesion.commit()

    sesion.refresh(alerta)
    assert alerta.notificada_en is not None


def test_sin_claves_vapid_no_hace_nada(sesion, datos, enviados, monkeypatch):
    """El inventario debe funcionar aunque el push no esté configurado."""
    monkeypatch.setattr(servicio_push.settings, "vapid_clave_privada", "")
    suscribir(sesion, datos.usuarios["almacen"])
    alerta = crear_alerta(sesion, datos.producto)

    assert servicio_push.notificar_pendientes(sesion) == 0
    assert enviados == []
    # No se marca: cuando se configuren las claves, se avisará.
    sesion.refresh(alerta)
    assert alerta.notificada_en is None


def test_una_suscripcion_caducada_se_desactiva(sesion, datos, monkeypatch):
    """El navegador responde 410 cuando el usuario desinstaló la app."""
    monkeypatch.setattr(servicio_push, "enviar_a_suscripcion", lambda s, c: False)
    s = suscribir(sesion, datos.usuarios["almacen"])
    crear_alerta(sesion, datos.producto)

    servicio_push.notificar_pendientes(sesion)
    sesion.commit()

    sesion.refresh(s)
    assert s.activa is False


def test_se_respeta_el_limite_por_tanda(sesion, datos, enviados):
    """Una carga masiva no debe bloquear la petición que la disparó."""
    suscribir(sesion, datos.usuarios["almacen"])
    for i in range(8):
        crear_alerta(sesion, datos.producto, mensaje=f"Alerta {i}")

    assert servicio_push.notificar_pendientes(sesion, limite=3) == 3
    assert len(enviados) == 3


def test_las_mas_antiguas_se_notifican_primero(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"])
    vieja = crear_alerta(sesion, datos.producto, mensaje="La primera")
    vieja.generada_en = datetime.now(timezone.utc) - timedelta(hours=3)
    crear_alerta(sesion, datos.producto, mensaje="La segunda")
    sesion.commit()

    servicio_push.notificar_pendientes(sesion, limite=1)
    # El commit es necesario antes del refresh: notificar_pendientes deja el
    # cambio pendiente en la sesión a propósito, y refresh() recarga desde la
    # base descartando lo que no se haya confirmado.
    sesion.commit()

    sesion.refresh(vieja)
    assert vieja.notificada_en is not None


# ═══════════════════ Endpoints ═══════════════════

@pytest.fixture
def cliente(sesion):
    app.dependency_overrides[get_db] = lambda: sesion

    def como(usuario) -> TestClient:
        app.dependency_overrides[usuario_actual] = lambda: usuario
        return TestClient(app)

    yield como
    app.dependency_overrides.clear()


SUSCRIPCION = {
    "endpoint": "https://push.example/nueva",
    "keys": {"p256dh": "clave-p", "auth": "clave-a"},
    "user_agent": "Android/Chrome",
}


def test_suscribir_guarda_el_dispositivo(cliente, datos, sesion, monkeypatch):
    monkeypatch.setattr(push_api.settings, "vapid_clave_publica", "x")
    monkeypatch.setattr(push_api.settings, "vapid_clave_privada", "y")

    r = cliente(datos.usuarios["almacen"]).post("/api/v1/push/suscribir", json=SUSCRIPCION)
    assert r.status_code == 201
    assert r.json() == {"activa": True, "dispositivos": 1}


def test_suscribirse_dos_veces_no_duplica(cliente, datos, sesion, monkeypatch):
    """El navegador puede renovar sus claves y reenviar la misma suscripción."""
    monkeypatch.setattr(push_api.settings, "vapid_clave_publica", "x")
    monkeypatch.setattr(push_api.settings, "vapid_clave_privada", "y")
    c = cliente(datos.usuarios["almacen"])

    c.post("/api/v1/push/suscribir", json=SUSCRIPCION)
    r = c.post("/api/v1/push/suscribir", json=SUSCRIPCION)

    assert r.json()["dispositivos"] == 1


def test_gerencia_no_puede_suscribirse(cliente, datos, monkeypatch):
    """No recibiría nada: guardar la fila solo generaría confusión."""
    monkeypatch.setattr(push_api.settings, "vapid_clave_publica", "x")
    monkeypatch.setattr(push_api.settings, "vapid_clave_privada", "y")

    r = cliente(datos.usuarios["gerencia"]).post("/api/v1/push/suscribir", json=SUSCRIPCION)
    assert r.status_code == 403


def test_suscribir_sin_claves_configuradas_es_503(cliente, datos, monkeypatch):
    monkeypatch.setattr(push_api.settings, "vapid_clave_publica", "")
    monkeypatch.setattr(push_api.settings, "vapid_clave_privada", "")

    r = cliente(datos.usuarios["almacen"]).post("/api/v1/push/suscribir", json=SUSCRIPCION)
    assert r.status_code == 503


def test_la_clave_publica_no_requiere_sesion(cliente, datos):
    r = TestClient(app).get("/api/v1/push/clave-publica")
    assert r.status_code == 200
    assert "clave_publica" in r.json()


def test_prueba_sin_dispositivos_es_404(cliente, datos):
    r = cliente(datos.usuarios["almacen"]).post("/api/v1/push/prueba")
    assert r.status_code == 404


def test_roles_notificados_exige_sesion(cliente, datos):
    """A diferencia de /clave-publica, este endpoint SÍ exige sesión: no hay
    ninguna razón para que sea público, y no exigirla fue un descuido
    detectado en la auditoría de seguridad — regresión a no repetir."""
    r = TestClient(app).get("/api/v1/push/roles-notificados")
    assert r.status_code == 401


def test_roles_notificados_con_sesion(cliente, datos):
    r = cliente(datos.usuarios["almacen"]).get("/api/v1/push/roles-notificados")
    assert r.status_code == 200
    assert set(r.json()["roles"]) == {"administrador", "almacen"}


# ═══════════════════ Agrupación de vencimientos (Bloque D) ═══════════════════

def test_varios_lotes_el_mismo_dia_generan_un_solo_aviso(sesion, datos, enviados):
    """CRITERIO: si vencen 8 lotes el mismo día, una sola notificación con el
    resumen — no ocho avisos seguidos que lleven a desactivar el push."""
    suscribir(sesion, datos.usuarios["almacen"])
    mismo_dia = date(2026, 9, 1)
    for i in range(3):
        lote = crear_lote(sesion, datos.producto, f"L-{i}", mismo_dia)
        crear_alerta_vencimiento(sesion, datos.producto, lote, dias_restantes=20)

    notificadas = servicio_push.notificar_pendientes(sesion)

    assert notificadas == 3          # las tres alertas quedan marcadas...
    assert len(enviados) == 1        # ...pero se manda un solo push
    assert "3 lotes vencen" in enviados[0]["carga"]["cuerpo"]


def test_lotes_en_dias_distintos_generan_avisos_separados(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"])
    lote1 = crear_lote(sesion, datos.producto, "L-1", date(2026, 9, 1))
    lote2 = crear_lote(sesion, datos.producto, "L-2", date(2026, 9, 5))
    crear_alerta_vencimiento(sesion, datos.producto, lote1, dias_restantes=20)
    crear_alerta_vencimiento(sesion, datos.producto, lote2, dias_restantes=24)

    servicio_push.notificar_pendientes(sesion)

    assert len(enviados) == 2
    etiquetas = {e["carga"]["etiqueta"] for e in enviados}
    assert etiquetas == {"vencimiento-2026-09-01", "vencimiento-2026-09-05"}


def test_vencimiento_no_se_mezcla_con_minimo(sesion, datos, enviados):
    """MINIMO/ROP siguen un aviso por alerta: agrupar solo aplica a VENCIMIENTO."""
    suscribir(sesion, datos.usuarios["almacen"])
    crear_alerta(sesion, datos.producto)  # tipo MINIMO
    lote = crear_lote(sesion, datos.producto, "L-1", date(2026, 9, 1))
    crear_alerta_vencimiento(sesion, datos.producto, lote, dias_restantes=20)

    notificadas = servicio_push.notificar_pendientes(sesion)

    assert notificadas == 2
    assert len(enviados) == 2  # un push por MINIMO + un push (agrupado) por VENCIMIENTO
    titulos = {e["carga"]["titulo"] for e in enviados}
    assert titulos == {"Stock bajo el mínimo", "Lotes por vencer"}


def test_un_solo_lote_tambien_usa_el_formato_agrupado(sesion, datos, enviados):
    suscribir(sesion, datos.usuarios["almacen"])
    lote = crear_lote(sesion, datos.producto, "L-1", date(2026, 9, 1))
    crear_alerta_vencimiento(sesion, datos.producto, lote, dias_restantes=20)

    servicio_push.notificar_pendientes(sesion)

    assert "1 lote vence" in enviados[0]["carga"]["cuerpo"]
