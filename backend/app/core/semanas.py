"""Semana ISO — utilidad compartida por los indicadores (RF12-14)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True, slots=True)
class SemanaISO:
    anio: int
    semana: int

    @property
    def fecha_inicio(self) -> date:
        """Lunes de esta semana ISO."""
        return date.fromisocalendar(self.anio, self.semana, 1)

    @property
    def fecha_fin_exclusiva(self) -> date:
        """Lunes de la semana siguiente: límite superior exclusivo."""
        return self.fecha_inicio + timedelta(days=7)


def semana_iso_de(fecha: date) -> SemanaISO:
    anio, semana, _ = fecha.isocalendar()
    return SemanaISO(anio, semana)


def semanas_iso_en_rango(desde: date, hasta: date) -> list[SemanaISO]:
    """Todas las semanas ISO que tocan el rango [desde, hasta], en orden."""
    if hasta < desde:
        raise ValueError("'hasta' no puede ser anterior a 'desde'.")

    semanas = []
    cursor = semana_iso_de(desde).fecha_inicio
    fin = semana_iso_de(hasta).fecha_inicio
    while cursor <= fin:
        semanas.append(semana_iso_de(cursor))
        cursor += timedelta(days=7)
    return semanas
