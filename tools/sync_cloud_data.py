#!/usr/bin/env python3
"""Sincroniza de forma segura los datos biometricos locales (sin GPS ni secretos) hacia un repositorio Git privado.

Nunca copia `.env`, claves API, `agent_audit.json` ni `latest_brief.md`.
Aplica `strip_gps()` sobre cada JSON antes de copiarlo al repositorio privado.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import atomic_write_text, strip_gps  # noqa: E402

SYNC_FILES = (
    "intervals_wellness.json",
    "intervals_activities.json",
    "watch_latest.json",
    "watch_history.jsonl",
    "journal.json",
)
SYNC_DIRS = (
    "intervals_streams",
    "watch_snapshots",
)


def _copy_json_clean(src: Path, dst: Path) -> bool:
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    clean = strip_gps(raw)
    dst.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(dst, json.dumps(clean, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return True


def _copy_jsonl_clean(src: Path, dst: Path) -> bool:
    try:
        lines = src.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    out: list[str] = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = strip_gps(json.loads(ln))
            out.append(json.dumps(obj, ensure_ascii=False))
        except json.JSONDecodeError:
            continue
    dst.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(dst, "\n".join(out) + ("\n" if out else ""), mode=0o600)
    return True


def copy_tree_clean(src_root: Path, dst_root: Path) -> int:
    count = 0
    for fname in SYNC_FILES:
        s = src_root / fname
        if not s.is_file():
            continue
        d = dst_root / fname
        ok = _copy_jsonl_clean(s, d) if fname.endswith(".jsonl") else _copy_json_clean(s, d)
        if ok:
            count += 1
    for dname in SYNC_DIRS:
        sdir = src_root / dname
        if not sdir.is_dir():
            continue
        for f in sorted(sdir.glob("*.json")):
            if _copy_json_clean(f, dst_root / dname / f.name):
                count += 1
    return count


def _run_git(vault_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(vault_dir), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Respaldo/restauracion de datos biometricos locales sin GPS hacia un repositorio privado."
    )
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data", help="Carpeta local data/")
    parser.add_argument(
        "--vault-dir",
        type=Path,
        default=ROOT.parent / "bip6-health-data",
        help="Carpeta local del repositorio privado de datos",
    )
    parser.add_argument("--push", action="store_true", help="Hacer commit y push al repositorio privado")
    parser.add_argument("--pull", action="store_true", help="Descargar del repositorio privado y restaurar en data/")
    args = parser.parse_args()

    if args.pull and args.push:
        sys.stderr.write("Error: usa --push o --pull por separado.\n")
        return 1

    if args.pull:
        if not (args.vault_dir / ".git").is_dir():
            sys.stderr.write(f"Error: {args.vault_dir} no es un repositorio Git inicializado.\n")
            return 1
        p = _run_git(args.vault_dir, ["pull", "--ff-only"])
        if p.returncode != 0:
            sys.stderr.write(p.stderr or "Error al ejecutar git pull.\n")
            return 1
        copied = copy_tree_clean(args.vault_dir / "data", args.data_dir)
        print(f"Restaurados {copied} archivos biometricos sin GPS en {args.data_dir}")
        return 0

    copied = copy_tree_clean(args.data_dir, args.vault_dir / "data")
    print(f"Copiados {copied} archivos biometricos limpios (sin GPS ni secretos) en {args.vault_dir / 'data'}")

    if args.push:
        if not (args.vault_dir / ".git").is_dir():
            sys.stderr.write(f"Error: {args.vault_dir} no es un repositorio Git inicializado.\n")
            return 1
        _run_git(args.vault_dir, ["add", "data"])
        st = _run_git(args.vault_dir, ["status", "--porcelain"])
        if not st.stdout.strip():
            print("Sin cambios nuevos para subir.")
            return 0
        ts = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        c = _run_git(args.vault_dir, ["commit", "-m", f"Respaldo biometrico sin GPS ({ts})"])
        if c.returncode != 0:
            sys.stderr.write(c.stderr or "Error al hacer commit.\n")
            return 1
        pu = _run_git(args.vault_dir, ["push", "origin", "main"])
        if pu.returncode != 0:
            sys.stderr.write(pu.stderr or "Error al hacer push.\n")
            return 1
        print("Respaldo subido correctamente al repositorio privado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
