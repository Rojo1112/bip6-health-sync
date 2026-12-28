#!/usr/bin/env python3
"""Sincroniza de forma segura los datos biometricos locales (sin GPS ni secretos) hacia un repositorio Git privado.

Nunca copia `.env`, claves API, `agent_audit.json` ni `latest_brief.md`.
Aplica `strip_gps()` sobre cada JSON antes de copiarlo al repositorio privado.
Restaurar solo agrega lo que falta: nunca reemplaza un dato local por uno mas viejo.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import atomic_write_text, strip_gps  # noqa: E402
from intervals.sync_intervals import merge_by_id  # noqa: E402

SYNC_FILES = (
    "intervals_wellness.json",
    "intervals_activities.json",
    "watch_latest.json",
    "watch_history.jsonl",
    "journal.json",
    "athlete_profile.json",
)
SYNC_DIRS = (
    "intervals_streams",
    "watch_snapshots",
)


def _data_files(root: Path) -> Iterator[Path]:
    for fname in SYNC_FILES:
        if (root / fname).is_file():
            yield Path(fname)
    for dname in SYNC_DIRS:
        for f in sorted((root / dname).glob("*.json")):
            yield f.relative_to(root)


def _read_clean(path: Path, problems: list[str]) -> Any:
    """Lee un JSON o JSONL sin GPS. Si esta danado lo anota en problems y devuelve None."""
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix != ".jsonl":
            return strip_gps(json.loads(text))
    except (OSError, ValueError, RecursionError):
        problems.append(path.name)
        return None
    rows = []
    bad = 0
    for ln in text.splitlines():
        if not ln.strip():
            continue
        try:
            rows.append(strip_gps(json.loads(ln)))
        except (ValueError, RecursionError):
            bad += 1
    if bad:
        problems.append(f"{path.name} ({bad} linea(s))")
    return rows


def _write_doc(path: Path, doc: Any) -> None:
    if path.suffix == ".jsonl":
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in doc)
    else:
        text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text, mode=0o600)


def _stamp(doc: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(doc.get("updated_at") or doc.get("received_at"))).timestamp()
    except ValueError:
        return 0.0


def _merge(name: str, local: Any, saved: Any) -> Any:
    """Une el archivo local con el del respaldo. Ante el mismo dia o entreno manda el local."""
    if name.endswith(".jsonl"):
        rows = {json.dumps(row, sort_keys=True): row for row in [*saved, *local] if isinstance(row, dict)}
        return sorted(rows.values(), key=lambda row: str(row.get("received_at")))
    if not isinstance(local, dict) or not isinstance(saved, dict):
        return local
    if name == "journal.json":
        return {**local, "entries": {**(saved.get("entries") or {}), **(local.get("entries") or {})}}
    if name.startswith("intervals_"):
        by_day = name == "intervals_wellness.json"
        items = merge_by_id(
            saved.get("items") or [], local.get("items") or [], "id" if by_day else "start_date_local", reverse=not by_day
        )
        return {**local, "items": items}
    # Perfil y ultima lectura del reloj: vale el mas reciente completo.
    return saved if _stamp(saved) > _stamp(local) else local


def backup(data_dir: Path, vault_data: Path) -> tuple[int, list[str]]:
    """Copia data/ al repositorio privado. Un archivo danado no pisa su copia buena."""
    count = 0
    problems: list[str] = []
    for rel in _data_files(data_dir):
        doc = _read_clean(data_dir / rel, problems)
        if doc is not None:
            _write_doc(vault_data / rel, doc)
            count += 1
    return count, problems


def restore(vault_data: Path, data_dir: Path) -> tuple[int, list[str]]:
    """Agrega a data/ lo que falta. Un archivo local danado se reemplaza por su copia."""
    count = 0
    problems: list[str] = []
    for rel in _data_files(vault_data):
        doc = _read_clean(vault_data / rel, problems)
        if doc is None:
            continue
        target = data_dir / rel
        local = _read_clean(target, []) if target.is_file() else None
        if local is not None:
            # Los envios del reloj y las series no cambian una vez guardados.
            merged = _merge(rel.name, local, doc) if rel.parent == Path(".") else local
            if merged == local:
                continue
            doc = merged
        _write_doc(target, doc)
        count += 1
    return count, problems


def _run_git(vault_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(vault_dir), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def push(vault_dir: Path) -> int:
    """Hace commit si hay cambios y sube tambien lo que quedo pendiente de un intento fallido."""
    add = _run_git(vault_dir, ["add", "data"])
    if add.returncode != 0:
        sys.stderr.write(add.stderr or "Error al preparar los archivos.\n")
        return 1
    if _run_git(vault_dir, ["diff", "--cached", "--quiet"]).returncode != 0:
        ts = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        c = _run_git(vault_dir, ["commit", "-m", f"Respaldo biometrico sin GPS ({ts})"])
        if c.returncode != 0:
            sys.stderr.write(c.stderr or c.stdout or "Error al hacer commit.\n")
            return 1
    ahead = _run_git(vault_dir, ["rev-list", "--count", "origin/main..HEAD"])
    if ahead.returncode == 0 and ahead.stdout.strip() == "0":
        print("Sin cambios nuevos para subir.")
        return 0
    pu = _run_git(vault_dir, ["push", "origin", "main"])
    if pu.returncode != 0:
        sys.stderr.write(pu.stderr or "Error al hacer push.\n")
        sys.stderr.write("El respaldo quedo guardado en este equipo, pero SIN SUBIR. Repite --push cuando haya red.\n")
        return 1
    print("Respaldo subido correctamente al repositorio privado.")
    return 0


def _report(problems: list[str]) -> int:
    if problems:
        sys.stderr.write(f"Atencion: {len(problems)} archivo(s) danado(s), no copiados completos: {', '.join(problems)}\n")
    return 1 if problems else 0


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
    parser.add_argument("--pull", action="store_true", help="Descargar del repositorio privado y agregar a data/ lo que falte")
    args = parser.parse_args()

    if args.pull and args.push:
        sys.stderr.write("Error: usa --push o --pull por separado.\n")
        return 1

    if args.pull:
        if not (args.vault_dir / ".git").is_dir():
            sys.stderr.write(f"Error: {args.vault_dir} no es un repositorio Git inicializado.\n")
            return 1
        p = _run_git(args.vault_dir, ["pull", "--ff-only", "origin", "main"])
        if p.returncode != 0:
            sys.stderr.write(p.stderr or "Error al ejecutar git pull.\n")
            return 1
        copied, problems = restore(args.vault_dir / "data", args.data_dir)
        print(f"Restaurados {copied} archivos en {args.data_dir} (solo lo que faltaba; lo local mas nuevo se conserva)")
        return _report(problems)

    copied, problems = backup(args.data_dir, args.vault_dir / "data")
    print(f"Copiados {copied} archivos biometricos limpios (sin GPS ni secretos) en {args.vault_dir / 'data'}")

    if args.push:
        if not (args.vault_dir / ".git").is_dir():
            sys.stderr.write(f"Error: {args.vault_dir} no es un repositorio Git inicializado.\n")
            return 1
        return max(push(args.vault_dir), _report(problems))
    return _report(problems)


if __name__ == "__main__":
    raise SystemExit(main())
