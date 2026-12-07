"""Utilidades compartidas de privacidad (sin GPS), .env y escritura atomica segura."""

from __future__ import annotations

import os
from pathlib import Path
import secrets
from typing import Any

MAX_JSON_DEPTH = 32

# Claves permitidas explicitamente aunque contengan la subcadena 'gps'.
ALLOWED_META_KEYS = {"gps_stripped", "gps_included"}

# Lista unificada de claves de geolocalizacion, altitud, zona y clima derivado.
GPS_BLOCKED_KEYS = {
    "lat",
    "lon",
    "lng",
    "latitude",
    "longitude",
    "latlng",
    "start_latlng",
    "end_latlng",
    "stream_latlng",
    "gps",
    "geolocation",
    "bounds",
    "polyline",
    "summary_polyline",
    "route",
    "route_id",
    "track",
    "coordinates",
    "location",
    "locality",
    "sub_locality",
    "country",
    "city",
    "map",
    "altitude",
    "min_altitude",
    "max_altitude",
    "average_altitude",
    "elevation_gain",
    "total_elevation_gain",
    "total_elevation_loss",
    "use_elevation_correction",
    "timezone",
    "time_zone",
    "has_weather",
    "weather",
    "average_weather_temp",
    "min_weather_temp",
    "max_weather_temp",
    "average_feels_like",
    "min_feels_like",
    "max_feels_like",
    "average_wind_speed",
    "average_wind_gust",
    "prevailing_wind_deg",
    "headwind_percent",
    "tailwind_percent",
    "average_clouds",
    "max_rain",
}

GPS_BLOCKED_SUBSTRINGS = (
    "latlng",
    "polyline",
    "geoloc",
    "weather",
    "altitude",
    "coord",
)


def unquote_env_value(raw: str) -> str:
    """Elimina espacios y, si existe, un unico par coincidente de comillas."""
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def load_dotenv(env_path: Path) -> None:
    """Carga pares KEY=VALUE simples de .env sin sobreescribir el entorno."""
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        clean = unquote_env_value(value)
        if key and key not in os.environ and clean:
            os.environ[key] = clean


def _is_blocked_key(key: str) -> bool:
    kl = key.lower()
    if kl in ALLOWED_META_KEYS:
        return False
    if kl in GPS_BLOCKED_KEYS:
        return True
    return any(sub in kl for sub in GPS_BLOCKED_SUBSTRINGS)


def strip_gps(obj: Any, max_depth: int = MAX_JSON_DEPTH) -> Any:
    """Elimina de forma segura y con tope de profundidad claves de GPS/ubicacion/clima."""

    def _walk(node: Any, depth: int) -> Any:
        if depth > max_depth:
            raise ValueError("json_too_deep")
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for k, v in node.items():
                ks = str(k)
                if _is_blocked_key(ks):
                    continue
                out[ks] = _walk(v, depth + 1)
            return out
        if isinstance(node, list):
            return [_walk(item, depth + 1) for item in node]
        return node

    return _walk(obj, 0)


def ensure_private_dir(path: Path) -> None:
    """Crea un directorio si no existe y fija permisos 0700."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    """Escribe de forma atomica con permisos restrictivos desde su creacion (sin TOCTOU)."""
    ensure_private_dir(path.parent)
    tmp_name = f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    tmp_path = path.parent / tmp_name
    data = content.encode("utf-8")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
