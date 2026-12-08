#!/usr/bin/env python3
"""Cliente de lectura para Intervals.icu API v1 (sin GPS/altitud/clima, historico incremental).

Descarga y fusiona de forma incremental (sin borrar dias anteriores a --days):
- Wellness diario: sueno, pulso en reposo, HRV (rMSSD), SpO2, estres, pasos.
- Actividades: resumen de entrenamientos eliminando campos de GPS/ruta/altitud/clima.
- Opcional (--streams): series ~1 Hz solo de metricas fisiologicas/ritmo.
"""

from __future__ import annotations

import argparse
import base64
from datetime import date, datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import atomic_write_text, ensure_private_dir, load_dotenv, strip_gps  # noqa: E402

BASE_URL = "https://intervals.icu/api/v1"
SAFE_STREAM_TYPES = "time,heartrate,cadence,velocity_smooth,watts,temp"
MAX_RESPONSE_BYTES = 20 * 1024 * 1024  # 20 MiB
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def api_get(path: str, api_key: str, params: dict[str, str] | None = None) -> Any:
    url = f"{BASE_URL}{path}"
    if params:
        url = f"{url}?{urlencode(params)}"
    token = base64.b64encode(f"API_KEY:{api_key}".encode("utf-8")).decode("ascii")
    req = Request(
        url,
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "User-Agent": "bip6-health-sync/1.2",
        },
    )
    with urlopen(req, timeout=20) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("response_too_large")
    return json.loads(raw.decode("utf-8"))


def load_existing_items(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        items = doc.get("items") if isinstance(doc, dict) else None
        if isinstance(items, list):
            return [strip_gps(x) for x in items if isinstance(x, dict)]
    except (OSError, json.JSONDecodeError, ValueError, RecursionError):
        pass
    return []


NON_ZERO_BIOMETRIC_KEYS = frozenset(
    {
        "sleepSecs",
        "sleepScore",
        "restingHR",
        "hrv",
        "steps",
        "ctl",
        "atl",
        "moving_time",
        "elapsed_time",
        "distance",
        "average_heartrate",
        "max_heartrate",
        "calories",
        "icu_training_load",
        "trimp",
    }
)


def merge_by_id(
    existing: list[dict[str, Any]],
    incoming: Any,
    sort_key: str,
    reverse: bool = False,
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for row in existing:
        rid = row.get("id")
        if rid is not None and str(rid):
            merged[str(rid)] = dict(row)
    if isinstance(incoming, list):
        for row in incoming:
            if not isinstance(row, dict):
                continue
            rid = row.get("id")
            if rid is None or not str(rid):
                continue
            key = str(rid)
            prev = merged.get(key)
            if prev is None:
                merged[key] = dict(row)
            else:
                # Preservar campos ya medidos si el nuevo sync trae null, vacio o 0 temporal sobre >0
                combined = dict(prev)
                for k, v in row.items():
                    old_v = combined.get(k)
                    if v is None:
                        if k not in combined:
                            combined[k] = v
                        continue
                    if isinstance(v, str) and not v.strip() and isinstance(old_v, str) and old_v.strip():
                        continue
                    if (
                        k in NON_ZERO_BIOMETRIC_KEYS
                        and isinstance(v, (int, float))
                        and not isinstance(v, bool)
                        and v == 0
                        and isinstance(old_v, (int, float))
                        and not isinstance(old_v, bool)
                        and old_v > 0
                    ):
                        continue
                    combined[k] = v
                merged[key] = combined
    return sorted(merged.values(), key=lambda r: str(r.get(sort_key) or ""), reverse=reverse)


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Sincroniza wellness y entrenamientos desde Intervals.icu (sin GPS)")
    parser.add_argument("--days", type=int, default=30, help="Ventana de consulta hacia atras (1..365, por defecto 30)")
    parser.add_argument("--streams", action="store_true", help="Descargar tambien series de pulso/ritmo sin GPS")
    parser.add_argument("--force-streams", action="store_true", help="Redescargar series aunque ya existan en disco")
    parser.add_argument("--max-streams", type=int, default=10, help="Maximo de actividades recientes con series")
    parser.add_argument("--no-merge", action="store_true", help="Reemplazar archivo local en lugar de conservar historico")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()

    if not 1 <= args.days <= 365:
        print("Error: --days debe estar entre 1 y 365.", file=sys.stderr)
        return 1

    api_key = (os.environ.get("INTERVALS_API_KEY") or "").strip()
    if not api_key:
        print("Error: define INTERVALS_API_KEY en .env o variable de entorno.", file=sys.stderr)
        return 1

    newest = date.today()
    oldest = newest - timedelta(days=args.days)
    params = {"oldest": oldest.isoformat(), "newest": newest.isoformat()}

    try:
        wellness_raw = api_get("/athlete/0/wellness", api_key, params)
        activities_raw = api_get("/athlete/0/activities", api_key, params)
    except HTTPError as exc:
        print(f"Error HTTP {exc.code} desde Intervals.icu: {exc.reason}", file=sys.stderr)
        return 1
    except (URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
        print(f"Error de red conectando a Intervals.icu: {exc}", file=sys.stderr)
        return 1
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        print(f"Respuesta invalida desde Intervals.icu: {exc}", file=sys.stderr)
        return 1

    try:
        wellness_new = strip_gps(wellness_raw)
        activities_new = strip_gps(activities_raw)
    except (ValueError, RecursionError) as exc:
        print(f"Error sanitizando respuesta: {exc}", file=sys.stderr)
        return 1

    ensure_private_dir(args.data_dir)
    wellness_path = args.data_dir / "intervals_wellness.json"
    activities_path = args.data_dir / "intervals_activities.json"

    existing_w = [] if args.no_merge else load_existing_items(wellness_path)
    existing_a = [] if args.no_merge else load_existing_items(activities_path)

    wellness = merge_by_id(existing_w, wellness_new, sort_key="id", reverse=False)
    activities = merge_by_id(existing_a, activities_new, sort_key="start_date_local", reverse=True)

    fetched_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    atomic_write_text(
        wellness_path,
        json.dumps({"fetched_at": fetched_at, "range": params, "gps_stripped": True, "items": wellness}, ensure_ascii=False, indent=2) + "\n",
        mode=0o600,
    )
    atomic_write_text(
        activities_path,
        json.dumps({"fetched_at": fetched_at, "range": params, "gps_stripped": True, "items": activities}, ensure_ascii=False, indent=2) + "\n",
        mode=0o600,
    )

    streams_saved = 0
    streams_skipped = 0
    streams_failed = 0
    if args.streams:
        streams_dir = args.data_dir / "intervals_streams"
        ensure_private_dir(streams_dir)
        for act in activities[: max(0, args.max_streams)]:
            raw_id = act.get("id")
            if raw_id is None:
                continue
            act_id = str(raw_id).strip()
            if not SAFE_ID_RE.match(act_id):
                streams_failed += 1
                continue
            out_file = streams_dir / f"{act_id}.json"
            if out_file.is_file() and not args.force_streams:
                streams_skipped += 1
                continue
            try:
                quoted_id = quote(act_id, safe="")
                st = api_get(f"/activity/{quoted_id}/streams.json", api_key, {"types": SAFE_STREAM_TYPES})
                clean_st = strip_gps(st)
            except (
                HTTPError,
                URLError,
                TimeoutError,
                http.client.HTTPException,
                OSError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValueError,
                RecursionError,
            ):
                streams_failed += 1
                continue
            atomic_write_text(
                out_file,
                json.dumps(
                    {"activity_id": act_id, "types": SAFE_STREAM_TYPES, "gps_stripped": True, "streams": clean_st},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ) + "\n",
                mode=0o600,
            )
            streams_saved += 1

    print(f"OK ({oldest} -> {newest}): {len(wellness)} dias de wellness, {len(activities)} entrenamientos (GPS/clima eliminados).")
    if args.streams:
        print(f"Series (sin latlng/altitude): {streams_saved} nuevas, {streams_skipped} en cache, {streams_failed} fallidas.")
    print(f"Archivos guardados (0600) en: {args.data_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
