"""Emparejar el nombre de un producto del archivo con el del catálogo.

El Excel del facturador y el catálogo describen el mismo producto con textos
distintos: «FILETE Caballa en Aceite Vegetal Agua y Sal 48 Lts. De ½ Lb. X
170grs. MARITUN» frente a «FILETE Caballa en Aceite Vegetal, Agua y Sal. 48
Lts. de 1/2 Lb. x 170 gr.». Cambian la marca al final, la puntuación, «½» por
«1/2» y algún gramaje. Comparar cadenas tal cual no encuentra nada.

Se combinan dos medidas porque fallan en casos distintos: los tokens no ven el
orden ni los errores de tecleo, y la similitud de caracteres se deja engañar
por textos largos que comparten mucha paja («en Aceite Vegetal Agua y Sal 48
Lts»). Juntas aciertan donde cada una por separado dudaría.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

#: Palabras que aparecen en casi todos los nombres y no distinguen nada.
RUIDO = {
    "EN", "Y", "DE", "DEL", "LA", "EL", "POR", "LTS", "LT", "LB", "X",
    "GR", "GRS", "GRAMOS", "OZ", "ENV", "MM", "A", "CON", "SU", "PARA",
}

#: El pescado es lo que de verdad identifica al producto. Si el archivo dice
#: caballa y el candidato dice lorna, no son el mismo producto por mucho que
#: el resto del texto coincida.
ESPECIES = {
    "ATUN", "BARRILETE", "BONITO", "CABALLA", "JUREL", "MACHETE",
    "ANCHOVETA", "LORNA", "PEJERREY", "SARDINA", "BAGRE", "PERICO",
}

#: Cuánto se rebaja el parecido cuando ambos nombran pescados distintos.
PENALIZACION_ESPECIE = 0.5

#: Por debajo de esto se considera que no hay correspondencia. Calibrado con
#: los nombres reales del facturador: deja pasar «TINAPA Jurel … Especial»
#: (0.66) y descarta «TALL TIPO SALMON - Caballa» cuando no existe ese
#: producto en el catálogo (0.44).
UMBRAL = 0.62


def normalizar(texto: str) -> str:
    """Mayúsculas, sin tildes, sin puntuación y con las fracciones unificadas."""
    plano = unicodedata.normalize("NFD", texto or "")
    plano = "".join(c for c in plano if unicodedata.category(c) != "Mn")
    plano = plano.upper().replace("½", "1/2").replace("¼", "1/4")
    plano = re.sub(r"[^A-Z0-9/ ]+", " ", plano)
    # «170grs», «170 gr» y «170» deben ser la misma cosa.
    plano = re.sub(r"(\d)\s*(GRS?|GRAMOS)\b", r"\1", plano)
    return re.sub(r"\s+", " ", plano).strip()


def _tokens(texto: str) -> set[str]:
    return {p for p in normalizar(texto).split() if p not in RUIDO and len(p) > 1}


def _especies(texto: str) -> set[str]:
    return ESPECIES & set(normalizar(texto).split())


def parecido(uno: str, otro: str) -> float:
    """De 0 a 1. Mezcla coincidencia de palabras y de caracteres."""
    tokens_uno, tokens_otro = _tokens(uno), _tokens(otro)
    union = tokens_uno | tokens_otro
    jaccard = len(tokens_uno & tokens_otro) / len(union) if union else 0.0
    caracteres = SequenceMatcher(None, normalizar(uno), normalizar(otro)).ratio()

    puntuacion = 0.6 * jaccard + 0.4 * caracteres

    especies_uno, especies_otro = _especies(uno), _especies(otro)
    if especies_uno and especies_otro and not (especies_uno & especies_otro):
        puntuacion *= PENALIZACION_ESPECIE

    return round(puntuacion, 3)


def mejor_coincidencia(
    nombre: str, candidatos: dict[int, str], *, umbral: float = UMBRAL
) -> tuple[int, float] | None:
    """El candidato más parecido, o `None` si ninguno llega al umbral.

    `candidatos` va de identificador a nombre. Ante un empate exacto gana el
    identificador menor, para que el resultado no dependa del orden en que la
    base devolvió las filas.
    """
    if not nombre or not nombre.strip() or not candidatos:
        return None

    mejor_id, mejor_puntuacion = None, 0.0
    for identificador, texto in sorted(candidatos.items()):
        puntuacion = parecido(nombre, texto)
        if puntuacion > mejor_puntuacion:
            mejor_id, mejor_puntuacion = identificador, puntuacion

    if mejor_id is None or mejor_puntuacion < umbral:
        return None
    return mejor_id, mejor_puntuacion
