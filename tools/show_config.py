#!/usr/bin/env python3
"""Muestra la URL HTTPS privada (Tailscale) y SYNC_TOKEN (ocultos salvo --reveal)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import unquote_env_value  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Muestra configuracion para Zepp -> BioSync")
    parser.add_argument("--reveal", action="store_true", help="Mostrar URL privada y SYNC_TOKEN completos en claro")
    args = parser.parse_args()

    env_path = ROOT / ".env"
    token = ""
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("SYNC_TOKEN="):
                token = unquote_env_value(stripped.split("=", 1)[1])
                break

    try:
        st = json.loads(subprocess.check_output(["tailscale", "status", "--json"], text=True, timeout=5))
        dns = ((st.get("Self") or {}).get("DNSName") or "").rstrip(".")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        dns = ""

    if not dns:
        print("Error: no se pudo leer el dominio DNS de Tailscale.", file=sys.stderr)
        return 1
    if not token:
        print("Error: SYNC_TOKEN no esta definido en .env.", file=sys.stderr)
        return 1

    if not args.reveal:
        print("=== Configuracion detectada (oculta por seguridad) ===")
        print(f"1) URL (/ingest): https://<tailnet-host>/ingest (host: {len(dns)} chars)")
        print(f"2) Token:         *** ({len(token)} chars)")
        print("\nEjecuta con `--reveal` en tu terminal privada para verlos y copiarlos.")
        return 0

    print("=== Copia estos 2 valores en Zepp -> BioSync -> Ajustes ===")
    print(f"1) URL (/ingest): https://{dns}/ingest")
    print(f"2) Token:         {token}")
    print(f"\nPrueba rapida en Safari (iPhone): https://{dns}/health")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
