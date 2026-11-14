"""Genera el par de claves VAPID para las notificaciones push (RF05)."""
from __future__ import annotations

import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402


def base64url(datos: bytes) -> str:
    """Codifica en base64url SIN relleno, que es lo que exige el estándar."""
    return base64.urlsafe_b64encode(datos).decode("ascii").rstrip("=")


def main() -> None:
    clave = ec.generate_private_key(ec.SECP256R1())

    privada = base64url(clave.private_numbers().private_value.to_bytes(32, "big"))
    publica = base64url(
        clave.public_key().public_bytes(
            encoding=serialization.Encoding.X962,
            format=serialization.PublicFormat.UncompressedPoint,
        )
    )

    print("\nAñade estas dos líneas a backend/.env:\n")
    print(f"VAPID_CLAVE_PUBLICA={publica}")
    print(f"VAPID_CLAVE_PRIVADA={privada}")
    print("\nLa clave privada es un secreto: no la subas a Git ni la compartas.\n")


if __name__ == "__main__":
    main()
