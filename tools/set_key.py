#!/usr/bin/env python3
"""Guarda INTERVALS_API_KEY o SYNC_TOKEN en .env (escritura atomica 0600 sin TOCTOU)."""

from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import atomic_write_text, unquote_env_value  # noqa: E402

MIN_SYNC_TOKEN_LEN = 16


def update_env(env_path: Path, example_path: Path, key_name: str, value: str, ensure_sync_token: bool) -> dict[str, int]:
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    elif example_path.is_file():
        lines = example_path.read_text(encoding="utf-8").splitlines()
    else:
        lines = []

    updated: list[str] = []
    seen_target = False
    has_sync = False

    for line in lines:
        if line.startswith(f"{key_name}="):
            updated.append(f"{key_name}={value}")
            seen_target = True
            if key_name == "SYNC_TOKEN":
                has_sync = True
        elif line.startswith("SYNC_TOKEN="):
            existing = unquote_env_value(line.split("=", 1)[1])
            if len(existing) >= MIN_SYNC_TOKEN_LEN:
                updated.append(f"SYNC_TOKEN={existing}")
                has_sync = True
            elif ensure_sync_token:
                updated.append(f"SYNC_TOKEN={secrets.token_hex(24)}")
                has_sync = True
            else:
                updated.append(line)
        else:
            updated.append(line)

    if not seen_target:
        updated.append(f"{key_name}={value}")
    if ensure_sync_token and not has_sync:
        updated.append(f"SYNC_TOKEN={secrets.token_hex(24)}")

    atomic_write_text(env_path, "\n".join(updated) + "\n", mode=0o600)
    return {key_name: len(value)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Configura credenciales en .env de forma segura")
    parser.add_argument("--env", type=Path, default=ROOT / ".env")
    parser.add_argument("--key", default="INTERVALS_API_KEY", choices=["INTERVALS_API_KEY", "SYNC_TOKEN"])
    args = parser.parse_args()

    print("Pega tu clave con Ctrl+Shift+V (o clic derecho -> Pegar). No se vera texto al pegar.")
    try:
        raw = getpass.getpass(f"{args.key}: ")
    except (EOFError, KeyboardInterrupt):
        print("\nCancelado.")
        return 1

    value = raw.strip()
    if not value:
        print("Error: no se recibio ningun texto (recuerda pegar con Ctrl+Shift+V).", file=sys.stderr)
        return 1
    if (
        any(ch.isspace() or ord(ch) < 32 for ch in value)
        or "/" in value
        or '"' in value
        or "'" in value
    ):
        print(
            f"Error: el valor contiene espacios, comillas o '/' ({len(value)} chars); "
            "no parece una clave valida.",
            file=sys.stderr,
        )
        return 1
    if args.key == "SYNC_TOKEN" and len(value) < MIN_SYNC_TOKEN_LEN:
        print(
            f"Error: SYNC_TOKEN debe tener al menos {MIN_SYNC_TOKEN_LEN} caracteres.",
            file=sys.stderr,
        )
        return 1

    lengths = update_env(
        args.env,
        ROOT / ".env.example",
        args.key,
        value,
        ensure_sync_token=(args.key == "INTERVALS_API_KEY"),
    )
    print(f"Guardada OK en {args.env.name} ({lengths[args.key]} caracteres, permisos 0600).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
