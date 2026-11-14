"""Configuración de la aplicación leída desde variables de entorno."""
from datetime import date
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    database_url: str = "postgresql+psycopg://inv:inv_dev@localhost:5432/inventario"

    secret_key: str = "clave-de-desarrollo-no-usar-en-produccion"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 7

    environment: str = "development"
    tz: str = "America/Lima"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    #: Orígenes permitidos por patrón, además de los de la lista. Sirve para
    #: los despliegues de vista previa, que cambian de subdominio en cada
    #: publicación y no se pueden enumerar uno a uno. Ejemplo:
    #:   CORS_ORIGIN_REGEX=^https://mi-app[a-z0-9-]*\.example\.com$
    cors_origin_regex: str = ""

    fase_corte_posprueba: date | None = None

    @field_validator("fase_corte_posprueba", mode="before")
    @classmethod
    def validar_fase_corte(cls, v):
        if not v or (isinstance(v, str) and not v.strip()):
            return None
        return v

    cobertura_objetivo_dias: int = 14
    lead_time_defecto_dias: int = 14
    #: Mínimo de productos distintos para que un conteo cerrado cuente en el EI.
    ei_min_productos_conteo: int = 1

    vapid_clave_publica: str = ""
    vapid_clave_privada: str = ""
    vapid_asunto: str = "mailto:soporte@conservaschancay.pe"

    @property
    def push_configurado(self) -> bool:
        return bool(self.vapid_clave_publica and self.vapid_clave_privada)

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def es_desarrollo(self) -> bool:
        return self.environment == "development"

    @property
    def es_prueba(self) -> bool:
        return self.environment == "test"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
