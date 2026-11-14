"""Emparejar nombres del facturador con el catálogo 2026.

Los casos de este archivo son literales del Excel real: la puntuación, las
comillas y el «½» están tal cual salen del sistema de facturación. Si alguien
toca el algoritmo, aquí se ve enseguida si sigue acertando en producción.
"""
import pytest

from app.services.coincidencias import UMBRAL, mejor_coincidencia, normalizar, parecido

# Los 21 productos del catálogo 2026, por id ficticio.
CATALOGO = {
    1: "FILETE Atún en Aceite Vegetal, Agua y Sal. 48 Lts. de 1/2 Lb. x 160 gr.",
    2: "FILETE Barrilete en Aceite Vegetal, Agua y Sal. 48 Lts. de 1/2 Lb. x 170 gr.",
    3: "FILETE Bonito en Aceite Vegetal, Agua y Sal. 48 Lts. de 1/2 Lb. x 160 gr.",
    4: "FILETE Caballa en Aceite Vegetal, Agua y Sal. 48 Lts. de 1/2 Lb. x 170 gr.",
    5: "FILETE Jurel en Aceite Vegetal, Agua y Sal. 48 Lts. de 1/2 Lb. x 170 gr.",
    6: "GRATED Jurel Desmenuzado en Agua y Sal. 48 Lts. de 1/2 Lb. x 160 gr.",
    7: "GRATED Jurel Desmenuzado en Agua, Aceite Vegetal y Sal. 48 Lts. de 1/2 Lb."
       " x 170 gr.",
    8: "GRATED Caballa Desmenuzado en Agua y Sal. 48 Lts. de 1/2 Lb. x 165 gr.",
    9: "GRATED Caballa Desmenuzado en Aceite Vegetal, Agua y Sal. 48 Lts. de 1/2 Lb."
       " x 165 gr.",
    10: "GRATED Machete Desmenuzado en Agua y Sal. 48 Lts. de 1/2 Lb. x 165 gr.",
    11: "TINAPÁ Jurel Entero en Salsa de Tomate. 50 Lts. de 5.5 oz x 165 gr.",
    12: "TINAPÁ Anchoveta Entera en Salsa de Tomate. 50 Lts. de 5.5 oz x 155 gr.",
    13: "TINAPÁ Lorna Entera en Salsa de Tomate. 50 Lts. de 5.5 oz x 155 gr.",
    14: "TINAPÁ Pejerrey Entero en Salsa de Tomate. 50 Lts. de 5.5 oz x 155 gr.",
    15: "TINAPÓN Jurel Entero en Salsa de Tomate. 48 Lts. (Env. 202x402 mm) x 200 gr.",
    16: "TALL Jurel Entero en Agua y Sal. 24 Lts. de 1 Lb. x 425 gr.",
    17: "TALL Machete Entero en Agua y Sal. 24 Lts. de 1 Lb. x 425 gr.",
    18: "TALL TOMATE Jurel Entero en Salsa de Tomate. 24 Lts. de 1 Lb. x 425 gr.",
    19: "TALL TOMATE Machete Entero en Salsa de Tomate. 24 Lts. de 1 Lb. x 420 gr.",
    20: "TALL GRATED Caballa Desmenuzado en Aceite Vegetal, Agua y Sal. 24 Lts. de 1 Lb."
        " x 400 gr.",
    21: "TALL GRATED Jurel Desmenuzado en Aceite Vegetal, Agua y Sal. 24 Lts. de 1 Lb."
        " x 419 gr.",
}


# ═════════════════ Normalización ═════════════════


def test_quita_tildes_y_puntuacion():
    assert normalizar("Atún, en Aceite.") == "ATUN EN ACEITE"


def test_unifica_la_fraccion_de_media_libra():
    """El facturador escribe «½» y el catálogo «1/2»."""
    assert normalizar("De ½ Lb.") == normalizar("de 1/2 Lb.")


def test_el_gramaje_es_el_mismo_se_escriba_como_se_escriba():
    assert normalizar("X 170grs.") == normalizar("x 170 gr")


def test_un_texto_identico_tiene_parecido_uno():
    nombre = CATALOGO[4]
    assert parecido(nombre, nombre) == 1.0


# ═════════════════ Casos reales del facturador ═════════════════

REALES = [
    ('FILETE Caballa en Aceite Vegetal Agua y Sal 48 Lts. De ½ Lb. X 170grs. MARITUN', 4),
    ('FILETE Bonito en Aceite Vegetal Agua y sal por 48 Lts. De 1/2 Lb. X 160gr."RICOFRES"', 3),
    ('FILETE Atun en Agua y Aceite Vegetal por 48 Lts. De 1/2 Lb. X 170gr. "MARITUN"', 1),
    ('FILETE Jurel en Agua y Aceite Vegetal por 48 Lts. De 1/2 Lb. X 170gr."MARITUN"', 5),
    ('TALL TOMATE Jurel Entero en Salsa de Tomate por 24 Lts.de 1 Lb.X 425 grs."RICOFRES"', 18),
    ('TALL TOMATE Machete Entero en Salsa de Tomate por 24 Lts.de 1 Lb.X 420 grs."RICOFRES"', 19),
    ('TALL TIPO SALMON - Jurel Entero en Agua Y Sal por 24 lts.de 1Lb. X 425 grs "RICOFRES"', 16),
    ('FILETE Caballa en Aceite Vegetal y Sal 48 Lts. De ½ Lb.X 170grs "DISAMAR"', 4),
    ('TINAPA Jurel Entero en Salsa de Tomate Especial por 50 lts de 5.5oz X 155 grs .'
     '"PEPACHI"', 11),
    ('TALL TOMATE Jurel Entero en Salsa de Tomate Especial 24 Lts. De 1 Lb. Por 425gr. '
     '"PEPACHI"', 18),
    ('GRATED Caballa Desmenuzado en Aceite Vegetal y Agua 48 Lts. de ½ Lb. x 170gr. "MARITUN"', 9),
]


@pytest.mark.parametrize("nombre,esperado", REALES)
def test_empareja_los_nombres_reales(nombre, esperado):
    hallazgo = mejor_coincidencia(nombre, CATALOGO)
    assert hallazgo is not None, f"No encontró nada para «{nombre[:40]}…»"
    assert hallazgo[0] == esperado


def test_la_marca_del_final_no_estorba():
    """El mismo producto con dos marcas va al mismo sitio."""
    ricofres = ('FILETE Bonito en Aceite Vegetal Agua y sal por 48 Lts. De 1/2 Lb. '
                'X 160gr."RICOFRES"')
    maritun = 'FILETE Bonito en Aceite Vegetal Agua y sal por 48 Lts. De 1/2 Lb. X 160gr."MARITUN"'
    assert mejor_coincidencia(ricofres, CATALOGO)[0] == mejor_coincidencia(maritun, CATALOGO)[0]


# ═════════════════ Lo que NO debe emparejar ═════════════════


def test_no_inventa_un_producto_que_ya_no_existe():
    """La tinapá de caballa se descartó del catálogo 2026: no debe acabar en
    la de lorna solo porque el resto del texto se parezca."""
    assert mejor_coincidencia(
        'TINAPA Caballa Entera en Salsa de Tomate por 50 Lts.de 5,5oz x 155 grs."RICOFRES"',
        CATALOGO,
    ) is None


def test_no_confunde_un_pescado_con_otro():
    """El tall de caballa tampoco existe; el de jurel sí, y no vale."""
    assert mejor_coincidencia(
        'TALL TIPO SALMON - Caballa Entero en Agua Y Sal por 24 lts.de 1Lb. X 425 grs "RICOFRES"',
        CATALOGO,
    ) is None


def test_descarta_lo_que_no_es_un_producto():
    assert mejor_coincidencia(
        "RESIDUO DE PESCADO SARDINA PARA SU PROCESAMIENTO", CATALOGO
    ) is None


def test_un_nombre_vacio_no_empareja_con_nada():
    assert mejor_coincidencia("", CATALOGO) is None
    assert mejor_coincidencia("   ", CATALOGO) is None


def test_sin_candidatos_devuelve_none():
    assert mejor_coincidencia(CATALOGO[4], {}) is None


def test_la_penalizacion_por_especie_baja_el_parecido():
    """Dos textos casi iguales con distinto pescado no deben empatar arriba."""
    caballa = "GRATED Caballa Desmenuzado en Agua y Sal. 48 Lts. de 1/2 Lb. x 165 gr."
    jurel = "GRATED Jurel Desmenuzado en Agua y Sal. 48 Lts. de 1/2 Lb. x 165 gr."
    assert parecido(caballa, jurel) < UMBRAL


def test_ante_empate_gana_el_identificador_menor():
    """Determinismo: el resultado no puede depender del orden de la consulta."""
    texto = "PRODUCTO IDENTICO PARA LOS DOS"
    assert mejor_coincidencia(texto, {7: texto, 3: texto})[0] == 3
