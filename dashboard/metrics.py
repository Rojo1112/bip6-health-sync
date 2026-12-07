"""Agregador biometrico local (sin GPS) para BioSync + Intervals.icu + diario rapido.

Combina los archivos JSON locales de data/ sin modificar ningun archivo existente
(excepto data/journal.json cuando el usuario guarda una entrada del diario).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import atomic_write_text, strip_gps  # noqa: E402
from dashboard.algorithms import build_algorithm_audit  # noqa: E402

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _parse_iso_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _safe_num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _safe_int(value: Any) -> int | None:
    n = _safe_num(value)
    return int(round(n)) if n is not None else None


def _safe_fromtimestamp(ts: Any) -> datetime | None:
    n = _safe_num(ts)
    if n is None or n <= 0 or n >= 4102444800:  # 1970-01-01 .. 2100-01-01
        return None
    try:
        return datetime.fromtimestamp(n)
    except (OSError, OverflowError, ValueError):
        return None


def _fmt_hhmm_from_sleep_min(minutes: int) -> str:
    rem = minutes % 1440
    return f"{rem // 60:02d}:{rem % 60:02d}"


def _snapshot_date_and_time(doc: dict[str, Any], path: Path) -> tuple[str | None, datetime | None]:
    rec = _parse_iso_dt(doc.get("received_at"))
    if rec is not None:
        return rec.date().isoformat(), rec
    m = re.match(r"^(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})(\d{2})\.json$", path.name)
    if m:
        d_str = m.group(1)
        try:
            dt = datetime.fromisoformat(f"{d_str}T{m.group(2)}:{m.group(3)}:{m.group(4)}")
            return d_str, dt
        except ValueError:
            return d_str, None
    return None, None


def compute_data_version(data_dir: Path) -> str:
    """Firma rapida basada en nombres, mtimes y tamanos de archivos relevantes."""
    parts: list[str] = []
    for name in (
        "watch_latest.json",
        "intervals_wellness.json",
        "intervals_activities.json",
        "journal.json",
        "agent_audit.json",
    ):
        p = data_dir / name
        if p.is_file():
            try:
                st = p.stat()
                parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                pass
    snaps_dir = data_dir / "watch_snapshots"
    if snaps_dir.is_dir():
        try:
            snaps = sorted(snaps_dir.glob("*.json"))
            parts.append(f"snaps:{len(snaps)}")
            if snaps:
                st = snaps[-1].stat()
                parts.append(f"last:{snaps[-1].name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def load_agent_audit(data_dir: Path) -> dict[str, Any] | None:
    """Lee el ultimo contraste auditado por agente (data/agent_audit.json, sin GPS)."""
    raw = _read_json(data_dir / "agent_audit.json")
    if not isinstance(raw, dict):
        return None
    return strip_gps(raw)


def load_journal(data_dir: Path) -> dict[str, dict[str, Any]]:
    raw = _read_json(data_dir / "journal.json")
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return {}
    clean: dict[str, dict[str, Any]] = {}
    for k, v in entries.items():
        if isinstance(k, str) and DATE_RE.match(k) and isinstance(v, dict):
            clean[k] = strip_gps(v)
    return clean


def save_journal_entry(data_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Valida y guarda una entrada diaria en data/journal.json con permisos 0600."""
    raw_date = str(payload.get("date") or "").strip()
    if not DATE_RE.match(raw_date):
        raise ValueError("invalid_date")
    # Verificar fecha valida de calendario
    date.fromisoformat(raw_date)

    def _opt_scale(key: str) -> int | None:
        val = payload.get(key)
        if val is None or val == "":
            return None
        if isinstance(val, bool):
            raise ValueError(f"invalid_{key}")
        try:
            iv = int(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid_{key}") from exc
        if not 1 <= iv <= 10:
            raise ValueError(f"out_of_range_{key}")
        return iv

    morning_feel = _opt_scale("morning_feel")
    rpe = _opt_scale("rpe")

    preworkout = str(payload.get("preworkout") or "").strip()[:80]
    preworkout_time = str(payload.get("preworkout_time") or "").strip()
    if preworkout_time and not TIME_HHMM_RE.match(preworkout_time):
        raise ValueError("invalid_preworkout_time")
    notes = str(payload.get("notes") or "").strip()[:400]

    entries = load_journal(data_dir)
    if (
        morning_feel is None
        and rpe is None
        and not preworkout
        and not preworkout_time
        and not notes
    ):
        entries.pop(raw_date, None)
        saved_entry: dict[str, Any] | None = None
    else:
        saved_entry = strip_gps(
            {
                "date": raw_date,
                "morning_feel": morning_feel,
                "rpe": rpe,
                "preworkout": preworkout,
                "preworkout_time": preworkout_time,
                "notes": notes,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
        )
        entries[raw_date] = saved_entry

    ordered = {k: entries[k] for k in sorted(entries.keys())}
    doc = {
        "schema": "bip6-journal-v1",
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "entries": ordered,
    }
    atomic_write_text(
        data_dir / "journal.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        mode=0o600,
    )
    return {"date": raw_date, "entry": saved_entry, "total_entries": len(ordered)}


def _extract_sleep_from_watch(sleep_obj: Any, day_str: str) -> dict[str, Any] | None:
    if not isinstance(sleep_obj, dict):
        return None
    info = sleep_obj.get("info")
    if not isinstance(info, dict):
        return None
    total_min = _safe_int(info.get("totalTime"))
    if not total_min or total_min <= 0:
        return None

    start_m = _safe_int(info.get("startTime"))
    end_m = _safe_int(info.get("endTime"))
    score = _safe_int(info.get("score"))
    deep_info = _safe_int(info.get("deepTime"))

    consts = sleep_obj.get("stage_constants")
    rev_const: dict[int, str] = {}
    if isinstance(consts, dict):
        for name, code in consts.items():
            ic = _safe_int(code)
            if ic is not None:
                rev_const[ic] = str(name)

    stage_totals = {"deep": 0, "rem": 0, "light": 0, "wake": 0}
    raw_stages: list[dict[str, Any]] = []
    stages = sleep_obj.get("stages")
    if isinstance(stages, list):
        for seg in stages:
            if not isinstance(seg, dict):
                continue
            model = _safe_int(seg.get("model"))
            st = _safe_int(seg.get("start"))
            en = _safe_int(seg.get("stop"))
            if model is None or st is None or en is None or en < st:
                continue
            dur = en - st + 1
            cname = rev_const.get(model, "")
            if "DEEP" in cname:
                stage_key = "deep"
            elif "REM" in cname:
                stage_key = "rem"
            elif "WAKE" in cname:
                stage_key = "wake"
            else:
                stage_key = "light"
            stage_totals[stage_key] += dur
            raw_stages.append({"stage": stage_key, "start_rel": st - 1440, "stop_rel": en - 1440, "dur": dur})

    if deep_info is not None and stage_totals["deep"] == 0:
        stage_totals["deep"] = deep_info

    net_min = max(0, total_min - stage_totals["wake"])
    start_rel = (start_m - 1440) if start_m is not None else None
    end_rel = (end_m - 1440) if end_m is not None else None

    # Timestamps aproximados en hora local del sistema para cruzar SpO2
    win_start_ts: float | None = None
    win_end_ts: float | None = None
    if start_rel is not None and end_rel is not None:
        try:
            d0 = date.fromisoformat(day_str)
            midnight = datetime(d0.year, d0.month, d0.day, 0, 0)
            win_start_ts = (midnight + timedelta(minutes=start_rel)).timestamp()
            win_end_ts = (midnight + timedelta(minutes=end_rel)).timestamp()
        except ValueError:
            pass

    return {
        "total_min": total_min,
        "net_min": net_min,
        "score": score,
        "deep_min": stage_totals["deep"],
        "rem_min": stage_totals["rem"],
        "light_min": stage_totals["light"],
        "wake_min": stage_totals["wake"],
        "start_hhmm": _fmt_hhmm_from_sleep_min(start_m) if start_m is not None else None,
        "end_hhmm": _fmt_hhmm_from_sleep_min(end_m) if end_m is not None else None,
        "start_rel_min": start_rel,
        "end_rel_min": end_rel,
        "win_start_ts": win_start_ts,
        "win_end_ts": win_end_ts,
        "stages_count": len(raw_stages),
        "raw_stages": raw_stages,
    }


def _audit_hr_today(
    hr_obj: Any,
    snap_dt: datetime | None,
    sleep_parsed: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(hr_obj, dict):
        return {"len": 0, "expected_min": None, "missing_min": None, "aligned": False}
    arr = hr_obj.get("today")
    if not isinstance(arr, list) or not arr:
        return {"len": 0, "expected_min": None, "missing_min": None, "aligned": False}

    clean_arr = [int(x) for x in arr if isinstance(x, (int, float)) and x > 0]
    expected = (snap_dt.hour * 60 + snap_dt.minute) if snap_dt is not None else None
    missing = (expected - len(clean_arr)) if expected is not None else None

    api_max_val: int | None = None
    api_max_min: int | None = None
    api_max_shift: int | None = None
    ds = hr_obj.get("daily_summary")
    if isinstance(ds, dict) and isinstance(ds.get("maximum"), dict):
        mx = ds["maximum"]
        api_max_val = _safe_int(mx.get("hr_value"))
        mx_dt = _safe_fromtimestamp(mx.get("time"))
        if mx_dt is not None:
            api_max_min = mx_dt.hour * 60 + mx_dt.minute
            if api_max_val is not None:
                hits = [idx for idx, v in enumerate(clean_arr) if v == api_max_val]
                if hits:
                    nearest = min(hits, key=lambda idx: abs(idx - api_max_min))
                    api_max_shift = api_max_min - nearest

    aligned = missing is not None and abs(missing) <= 2 and (api_max_shift is None or abs(api_max_shift) <= 2)

    sleep_hr: dict[str, Any] | None = None
    night_hr_points: list[list[float]] = []
    if sleep_parsed and sleep_parsed.get("start_rel_min") is not None and sleep_parsed.get("end_rel_min") is not None:
        s_rel = int(sleep_parsed["start_rel_min"])
        e_rel = int(sleep_parsed["end_rel_min"])
        lo = max(0, s_rel)
        hi = min(len(clean_arr), e_rel)
        if hi > lo + 10:
            seg = clean_arr[lo:hi]
            s_sorted = sorted(seg)
            half = len(seg) // 2
            sleep_hr = {
                "samples": len(seg),
                "mean": round(sum(seg) / len(seg), 1),
                "min": s_sorted[0],
                "max": s_sorted[-1],
                "p10": s_sorted[len(s_sorted) // 10],
                "p90": s_sorted[(9 * len(s_sorted)) // 10],
                "first_half_mean": round(sum(seg[:half]) / half, 1) if half else None,
                "second_half_mean": round(sum(seg[half:]) / (len(seg) - half), 1) if half else None,
                "reliable_alignment": aligned and s_rel >= 0,
            }
            # Curva nocturna compacta cada 2 min para grafica multimodal unificada
            n_step = 2
            for offset in range(0, len(seg), n_step):
                chunk = seg[offset : offset + n_step]
                if chunk:
                    night_hr_points.append([lo + offset, round(sum(chunk) / len(chunk), 1)])

    # Serie muestreada cada 5 min para grafica compacta (y min/max por bloque)
    binned: list[dict[str, Any]] = []
    step = 5
    for idx in range(0, len(clean_arr), step):
        chunk = clean_arr[idx : idx + step]
        if chunk:
            binned.append(
                {
                    "min_idx": idx,
                    "mean": round(sum(chunk) / len(chunk), 1),
                    "min": min(chunk),
                    "max": max(chunk),
                }
            )

    return {
        "len": len(clean_arr),
        "expected_min": expected,
        "missing_min": missing,
        "aligned": aligned,
        "api_max_val": api_max_val,
        "api_max_min": api_max_min,
        "api_max_shift": api_max_shift,
        "sleep_hr": sleep_hr,
        "night_hr_points": night_hr_points,
        "binned_5m": binned,
    }


def build_overview(data_dir: Path) -> dict[str, Any]:
    """Construye la vista completa local (sin GPS) de todos los archivos en data_dir."""
    now = datetime.now().astimezone()
    wellness_doc = _read_json(data_dir / "intervals_wellness.json")
    activities_doc = _read_json(data_dir / "intervals_activities.json")
    latest_watch_doc = _read_json(data_dir / "watch_latest.json")
    journal_entries = load_journal(data_dir)

    wellness_items = wellness_doc.get("items", []) if isinstance(wellness_doc, dict) else []
    activity_items = activities_doc.get("items", []) if isinstance(activities_doc, dict) else []

    # 1) Leer todos los snapshots del reloj en orden cronologico
    snaps_dir = data_dir / "watch_snapshots"
    snap_files = sorted(snaps_dir.glob("*.json")) if snaps_dir.is_dir() else []

    latest_snap_by_day: dict[str, tuple[datetime | None, dict[str, Any], str]] = {}
    spo2_by_ts: dict[int, int] = {}
    stress_by_day: dict[str, dict[str, Any]] = {}
    pai_by_day: dict[str, int] = {}

    for spath in snap_files:
        doc = _read_json(spath)
        if not isinstance(doc, dict) or not isinstance(doc.get("payload"), dict):
            continue
        day_str, dt_obj = _snapshot_date_and_time(doc, spath)
        if not day_str:
            continue
        payload = strip_gps(doc["payload"])
        latest_snap_by_day[day_str] = (dt_obj, payload, spath.name)

        # Fusionar SpO2 deduplicado por timestamp UTC en segundos
        spo2_obj = payload.get("spo2")
        if isinstance(spo2_obj, dict) and isinstance(spo2_obj.get("last_few_hour"), list):
            for pt in spo2_obj["last_few_hour"]:
                if not isinstance(pt, dict):
                    continue
                t_val = _safe_int(pt.get("time"))
                s_val = _safe_int(pt.get("spo2"))
                if t_val is not None and s_val is not None and 50 <= s_val <= 100:
                    spo2_by_ts[t_val] = s_val

        # Reconstruir estres semanal (orden: [D-6 .. D0])
        st_obj = payload.get("stress")
        if isinstance(st_obj, dict):
            lw = st_obj.get("last_week")
            lwh = st_obj.get("last_week_by_hour")
            try:
                snap_date = date.fromisoformat(day_str)
            except ValueError:
                snap_date = None
            if snap_date is not None and isinstance(lw, list) and len(lw) == 7:
                for idx, val in enumerate(lw):
                    d_key = (snap_date - timedelta(days=6 - idx)).isoformat()
                    avg_v = _safe_int(val)
                    valid_h = None
                    if isinstance(lwh, list) and len(lwh) >= (idx + 1) * 24:
                        chunk = lwh[idx * 24 : (idx + 1) * 24]
                        valid_h = sum(1 for x in chunk if isinstance(x, (int, float)) and x > 0)
                    prev = stress_by_day.get(d_key)
                    if avg_v is not None and avg_v > 0:
                        if prev is None or (valid_h or 0) >= (prev.get("valid_hours") or 0):
                            stress_by_day[d_key] = {"avg": avg_v, "valid_hours": valid_h}

        # Reconstruir PAI semanal (orden: newest-first [D0, D-1, ..., D-6])
        pai_obj = payload.get("pai")
        if isinstance(pai_obj, dict) and isinstance(pai_obj.get("last_week"), list):
            try:
                snap_date = date.fromisoformat(day_str)
            except ValueError:
                snap_date = None
            if snap_date is not None:
                for idx, val in enumerate(pai_obj["last_week"]):
                    if idx >= 7:
                        break
                    d_key = (snap_date - timedelta(days=idx)).isoformat()
                    pv = _safe_int(val)
                    if pv is not None:
                        pai_by_day[d_key] = max(pai_by_day.get(d_key, 0), pv)

    # Serie ordenada de SpO2 (filtrando timestamps validos)
    spo2_series: list[dict[str, Any]] = []
    for ts, val in sorted(spo2_by_ts.items()):
        dt_ts = _safe_fromtimestamp(ts)
        if dt_ts is None:
            continue
        spo2_series.append(
            {
                "ts": ts,
                "iso": dt_ts.strftime("%Y-%m-%d %H:%M"),
                "day": dt_ts.strftime("%Y-%m-%d"),
                "hhmm": dt_ts.strftime("%H:%M"),
                "spo2": val,
            }
        )

    # 2) Indexar actividades por dia y lista limpia
    streams_dir = data_dir / "intervals_streams"
    avail_streams = (
        {p.stem for p in streams_dir.glob("*.json")} if streams_dir.is_dir() else set()
    )
    activities_by_day: dict[str, list[dict[str, Any]]] = {}
    activities_clean: list[dict[str, Any]] = []

    for act in activity_items:
        if not isinstance(act, dict):
            continue
        act = strip_gps(act)
        aid = str(act.get("id") or "")
        start_local = str(act.get("start_date_local") or "")
        day_key = start_local[:10] if len(start_local) >= 10 and DATE_RE.match(start_local[:10]) else None
        dur_s = _safe_int(act.get("moving_time")) or _safe_int(act.get("elapsed_time")) or 0
        dist_m = _safe_num(act.get("distance")) or 0.0
        avg_spd = _safe_num(act.get("average_speed"))
        pace_s_km = round(1000.0 / avg_spd) if avg_spd and avg_spd > 0.3 else None
        load = _safe_num(act.get("icu_training_load")) or _safe_num(act.get("hr_load")) or 0.0
        item = {
            "id": aid,
            "date": day_key,
            "start_local": start_local,
            "time_hhmm": start_local[11:16] if len(start_local) >= 16 else "",
            "type": str(act.get("type") or "Workout"),
            "name": str(act.get("name") or act.get("type") or "Entrenamiento"),
            "duration_s": dur_s,
            "distance_m": round(dist_m, 1),
            "pace_s_km": pace_s_km,
            "hr_avg": _safe_int(act.get("average_heartrate")),
            "hr_max": _safe_int(act.get("max_heartrate")),
            "cadence_spm": round(_safe_num(act.get("average_cadence")) * 2, 1)
            if _safe_num(act.get("average_cadence"))
            else None,
            "calories": _safe_int(act.get("calories")),
            "load": round(load, 1),
            "trimp": round(_safe_num(act.get("trimp")) or 0.0, 1) if _safe_num(act.get("trimp")) else None,
            "has_stream": aid in avail_streams,
        }
        activities_clean.append(item)
        if day_key:
            activities_by_day.setdefault(day_key, []).append(item)

    # 3) Indexar wellness de Intervals por fecha
    wellness_by_day: dict[str, dict[str, Any]] = {}
    for row in wellness_items:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("id") or "")
        if DATE_RE.match(rid):
            wellness_by_day[rid] = strip_gps(row)

    # 4) Conjunto unificado de fechas
    all_days = sorted(
        set(wellness_by_day.keys())
        | set(latest_snap_by_day.keys())
        | set(activities_by_day.keys())
        | set(stress_by_day.keys())
        | set(pai_by_day.keys())
        | set(journal_entries.keys())
    )

    daily_series: list[dict[str, Any]] = []
    watch_days_detail: dict[str, dict[str, Any]] = {}

    for d_str in all_days:
        wrow = wellness_by_day.get(d_str, {})
        snap_tuple = latest_snap_by_day.get(d_str)
        snap_dt = snap_tuple[0] if snap_tuple else None
        snap_pl = snap_tuple[1] if snap_tuple else None
        snap_file = snap_tuple[2] if snap_tuple else None

        sleep_watch = _extract_sleep_from_watch(snap_pl.get("sleep"), d_str) if snap_pl else None
        hr_audit = _audit_hr_today(snap_pl.get("heart_rate"), snap_dt, sleep_watch) if snap_pl else None

        # Sueno neto: priorizar Intervals, respaldo reloj
        iv_sleep_secs = _safe_int(wrow.get("sleepSecs"))
        if iv_sleep_secs and iv_sleep_secs > 0:
            sleep_net_min: int | None = round(iv_sleep_secs / 60)
            sleep_source: str | None = "intervals"
        elif sleep_watch:
            sleep_net_min = sleep_watch["net_min"]
            sleep_source = "watch"
        else:
            sleep_net_min = None
            sleep_source = None

        sleep_score = _safe_int(wrow.get("sleepScore"))
        if sleep_score is None and sleep_watch:
            sleep_score = sleep_watch.get("score")

        # rHR: priorizar Intervals, respaldo reloj
        rhr_iv = _safe_int(wrow.get("restingHR"))
        rhr_watch = (
            _safe_int(snap_pl.get("heart_rate", {}).get("resting"))
            if isinstance(snap_pl, dict) and isinstance(snap_pl.get("heart_rate"), dict)
            else None
        )
        if rhr_iv is not None and rhr_iv > 0:
            rhr = rhr_iv
            rhr_source: str | None = "intervals"
        elif rhr_watch is not None and rhr_watch > 0:
            rhr = rhr_watch
            rhr_source = "watch"
        else:
            rhr = None
            rhr_source = None

        hrv = _safe_num(wrow.get("hrv"))
        ln_hrv = round(math.log(hrv), 3) if hrv and hrv > 0 else None

        steps_iv = _safe_int(wrow.get("steps"))
        steps_watch = (
            _safe_int(snap_pl.get("daily", {}).get("steps"))
            if isinstance(snap_pl, dict) and isinstance(snap_pl.get("daily"), dict)
            else None
        )
        step_candidates = [x for x in (steps_iv, steps_watch) if x is not None]
        steps = max(step_candidates) if step_candidates else None

        # SpO2 durante la ventana de sueno de esa noche (+ puntos con rel_min para grafica multimodal)
        spo2_sleep: dict[str, Any] | None = None
        night_spo2_points: list[dict[str, Any]] = []
        if sleep_watch and sleep_watch.get("win_start_ts") and sleep_watch.get("win_end_ts"):
            s_ts = float(sleep_watch["win_start_ts"])
            e_ts = float(sleep_watch["win_end_ts"])
            try:
                d0 = date.fromisoformat(d_str)
                midnight_ts = datetime(d0.year, d0.month, d0.day, 0, 0).timestamp()
            except ValueError:
                midnight_ts = None
            pts = [pt for pt in spo2_series if s_ts <= pt["ts"] <= e_ts]
            if pts:
                vals = [pt["spo2"] for pt in pts]
                spo2_sleep = {
                    "count": len(vals),
                    "min": min(vals),
                    "max": max(vals),
                    "mean": round(sum(vals) / len(vals), 1),
                    "lt94": sum(1 for v in vals if v < 94),
                    "lt90": sum(1 for v in vals if v < 90),
                }
            if midnight_ts is not None:
                pts_ext = [pt for pt in spo2_series if (s_ts - 600) <= pt["ts"] <= (e_ts + 600)]
                for pt in pts_ext:
                    night_spo2_points.append(
                        {
                            "rel_min": round((pt["ts"] - midnight_ts) / 60.0, 1),
                            "hhmm": pt["hhmm"],
                            "spo2": pt["spo2"],
                        }
                    )

        day_acts = activities_by_day.get(d_str, [])
        load_sum = round(sum(a["load"] for a in day_acts), 1)
        st_info = stress_by_day.get(d_str, {})

        entry = {
            "date": d_str,
            "sleep_net_min": sleep_net_min,
            "sleep_total_min": sleep_watch["total_min"] if sleep_watch else sleep_net_min,
            "sleep_score": sleep_score,
            "sleep_source": sleep_source,
            "sleep_start": sleep_watch["start_hhmm"] if sleep_watch else None,
            "sleep_end": sleep_watch["end_hhmm"] if sleep_watch else None,
            "deep_min": sleep_watch["deep_min"] if sleep_watch else None,
            "rem_min": sleep_watch["rem_min"] if sleep_watch else None,
            "light_min": sleep_watch["light_min"] if sleep_watch else None,
            "wake_min": sleep_watch["wake_min"] if sleep_watch else None,
            "rhr": rhr,
            "rhr_source": rhr_source,
            "hrv_rmssd": round(hrv, 1) if hrv is not None else None,
            "ln_hrv": ln_hrv,
            "steps": steps,
            "steps_intervals": steps_iv,
            "steps_watch": steps_watch,
            "stress_avg": st_info.get("avg"),
            "stress_valid_hours": st_info.get("valid_hours"),
            "pai_daily": pai_by_day.get(d_str),
            "spo2_sleep": spo2_sleep,
            "sleep_hr": hr_audit.get("sleep_hr") if hr_audit else None,
            "hr_aligned": hr_audit.get("aligned") if hr_audit else None,
            "hr_missing_min": hr_audit.get("missing_min") if hr_audit else None,
            "activities_count": len(day_acts),
            "training_load": load_sum,
            "ctl": round(_safe_num(wrow.get("ctl")) or 0.0, 2) if wrow else None,
            "atl": round(_safe_num(wrow.get("atl")) or 0.0, 2) if wrow else None,
            "has_watch_snapshot": snap_pl is not None,
            "journal": journal_entries.get(d_str),
        }
        daily_series.append(entry)

        if snap_pl is not None:
            watch_days_detail[d_str] = {
                "date": d_str,
                "snapshot_file": snap_file,
                "received_at": snap_dt.isoformat(timespec="seconds") if snap_dt else None,
                "sleep": {k: v for k, v in sleep_watch.items() if k not in ("win_start_ts", "win_end_ts")}
                if sleep_watch
                else None,
                "hr_audit": hr_audit,
                "spo2_sleep": spo2_sleep,
                "night_spo2_points": night_spo2_points,
            }

    # 5) Estado actual del reloj y alertas tecnicas
    latest_pl = (
        strip_gps(latest_watch_doc.get("payload"))
        if isinstance(latest_watch_doc, dict) and isinstance(latest_watch_doc.get("payload"), dict)
        else {}
    )
    latest_watch_dt = _parse_iso_dt(latest_watch_doc.get("received_at")) if isinstance(latest_watch_doc, dict) else None
    hours_since_watch = (
        round((now - latest_watch_dt).total_seconds() / 3600.0, 2) if latest_watch_dt else None
    )

    iv_fetched_dt = _parse_iso_dt(wellness_doc.get("fetched_at")) if isinstance(wellness_doc, dict) else None
    hours_since_iv = (
        round((now - iv_fetched_dt).total_seconds() / 3600.0, 2) if iv_fetched_dt else None
    )

    today_str = now.date().isoformat()
    today_iv = wellness_by_day.get(today_str, {})
    today_hrv_pending = today_iv.get("hrv") is None

    alerts: list[dict[str, str]] = []
    if hours_since_watch is None:
        alerts.append({"level": "warn", "code": "no_watch_snapshot", "text": "Aun no hay snapshots locales de BioSync."})
    elif hours_since_watch >= 20.0:
        alerts.append(
            {
                "level": "warn",
                "code": "spo2_window_risk",
                "text": f"Han pasado {hours_since_watch:.1f} h desde el ultimo BioSync (sincroniza antes de 24 h para no cortar SpO2).",
            }
        )
    if today_hrv_pending:
        alerts.append(
            {
                "level": "info",
                "code": "hrv_pending",
                "text": "El HRV (rMSSD) de hoy aun no baja de Intervals.icu; usa 'Refrescar Intervals' si ya sincronizaste Zepp en tu iPhone.",
            }
        )

    latest_watch_day = sorted(watch_days_detail.keys())[-1] if watch_days_detail else None
    if latest_watch_day:
        lh = watch_days_detail[latest_watch_day].get("hr_audit") or {}
        if lh and not lh.get("aligned") and lh.get("missing_min"):
            alerts.append(
                {
                    "level": "info",
                    "code": "hr_today_shifted",
                    "text": f"El ultimo snapshot ({latest_watch_day}) tiene {lh['missing_min']} min omitidos en heart_rate.today (el reloj salta minutos sin lectura).",
                }
            )

    # Resumen rolling 7 dias (ultimos 7 dias con dato)
    recent_sleep = [d["sleep_net_min"] for d in daily_series[-7:] if d["sleep_net_min"]]
    recent_rhr = [d["rhr"] for d in daily_series[-7:] if d["rhr"]]
    recent_hrv = [d["hrv_rmssd"] for d in daily_series[-7:] if d["hrv_rmssd"]]
    recent_load = sum(d["training_load"] for d in daily_series[-7:])

    workout_status = latest_pl.get("workout", {}).get("status") if isinstance(latest_pl.get("workout"), dict) else {}
    daily_watch = latest_pl.get("daily") if isinstance(latest_pl.get("daily"), dict) else {}
    pai_watch = latest_pl.get("pai") if isinstance(latest_pl.get("pai"), dict) else {}
    device_watch = latest_pl.get("device") if isinstance(latest_pl.get("device"), dict) else {}

    hr_watch = latest_pl.get("heart_rate") if isinstance(latest_pl.get("heart_rate"), dict) else {}
    device_summary = {
        "name": device_watch.get("deviceName") or "Amazfit Bip 6",
        "app_version": latest_pl.get("app_version"),
        "battery": _safe_int(daily_watch.get("battery")),
        "steps_today": _safe_int(daily_watch.get("steps")),
        "steps_target": _safe_int(daily_watch.get("steps_target")),
        "calories_today": _safe_int(daily_watch.get("calories")),
        "hr_last": _safe_int(hr_watch.get("last")),
        "hr_resting": _safe_int(hr_watch.get("resting")),
        "vo2max": _safe_int(workout_status.get("vo2Max")) if isinstance(workout_status, dict) else None,
        "training_load_watch": _safe_int(workout_status.get("trainingLoad")) if isinstance(workout_status, dict) else None,
        "recovery_hours": _safe_int(workout_status.get("fullRecoveryTime")) if isinstance(workout_status, dict) else None,
        "pai_total": _safe_int(pai_watch.get("total")) if isinstance(pai_watch, dict) else None,
    }
    sync_summary = {
        "watch_received_at": latest_watch_dt.isoformat(timespec="seconds") if latest_watch_dt else None,
        "hours_since_watch": hours_since_watch,
        "watch_snapshots_count": len(snap_files),
        "intervals_fetched_at": iv_fetched_dt.isoformat(timespec="seconds") if iv_fetched_dt else None,
        "hours_since_intervals": hours_since_iv,
        "wellness_days_count": len(wellness_by_day),
        "activities_count": len(activities_clean),
        "streams_count": len(avail_streams),
        "today_hrv_pending": today_hrv_pending,
        "alerts": alerts,
    }
    rolling_7d = {
        "sleep_avg_min": round(sum(recent_sleep) / len(recent_sleep)) if recent_sleep else None,
        "sleep_nights": len(recent_sleep),
        "rhr_avg": round(sum(recent_rhr) / len(recent_rhr), 1) if recent_rhr else None,
        "hrv_avg": round(sum(recent_hrv) / len(recent_hrv), 1) if recent_hrv else None,
        "hrv_nights": len(recent_hrv),
        "load_total": round(recent_load, 1),
    }

    sleep_diagnostics = _build_sleep_diagnostics(daily_series, watch_days_detail)
    local_synthesis = _build_local_synthesis(daily_series, device_summary, sync_summary, activities_clean)
    agent_audit = load_agent_audit(data_dir)
    algorithm_audit = build_algorithm_audit(
        data_dir,
        daily_series,
        activities_clean,
        device_summary,
        latest_pl,
        spo2_series,
    )
    cross_analysis = _build_cross_analysis(daily_series, activities_clean, algorithm_audit)
    executive_verdict = _build_executive_verdict(
        daily_series,
        device_summary,
        sync_summary,
        sleep_diagnostics,
        cross_analysis,
        algorithm_audit,
    )

    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "data_version": compute_data_version(data_dir),
        "today": today_str,
        "device": device_summary,
        "sync_status": sync_summary,
        "rolling_7d": rolling_7d,
        "executive_verdict": executive_verdict,
        "cross_analysis": cross_analysis,
        "sleep_diagnostics": sleep_diagnostics,
        "local_synthesis": local_synthesis,
        "agent_audit": agent_audit,
        "algorithm_audit": algorithm_audit,
        "daily_series": daily_series,
        "watch_days_detail": watch_days_detail,
        "spo2_series": spo2_series[-300:],
        "activities": activities_clean,
        "journal": journal_entries,
    }


def _eval_range(val: float, lo: float, hi: float) -> str:
    if val < lo:
        return "low"
    if val > hi:
        return "high"
    return "ok"


def _build_sleep_diagnostics(
    daily_series: list[dict[str, Any]],
    watch_days_detail: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Calcula porcentajes de fases, eficiencia y comparacion contra rangos adultos de referencia."""
    by_day: dict[str, dict[str, Any]] = {}
    day_lookup = {d["date"]: d for d in daily_series}

    for d_str, wd in sorted(watch_days_detail.items()):
        sl = wd.get("sleep")
        if not isinstance(sl, dict) or not sl.get("total_min"):
            continue
        net_m = int(sl["net_min"] or 0)
        tot_m = int(sl["total_min"] or 0)
        deep_m = int(sl.get("deep_min") or 0)
        rem_m = int(sl.get("rem_min") or 0)
        light_m = int(sl.get("light_min") or 0)
        wake_m = int(sl.get("wake_min") or 0)
        if net_m <= 0 or tot_m <= 0:
            continue

        deep_pct = round(deep_m * 100.0 / net_m, 1)
        rem_pct = round(rem_m * 100.0 / net_m, 1)
        light_pct = round(light_m * 100.0 / net_m, 1)
        wake_pct = round(wake_m * 100.0 / tot_m, 1)
        net_hours = round(net_m / 60.0, 2)
        eff_pct = round(net_m * 100.0 / tot_m, 1)

        d_row = day_lookup.get(d_str, {})
        meters = [
            {
                "id": "total",
                "label": "Sueño neto",
                "value": net_hours,
                "unit": "h",
                "display": f"{net_m // 60}h {net_m % 60:02d}m",
                "scale_min": 4.0,
                "scale_max": 11.0,
                "ref_min": 7.0,
                "ref_max": 9.0,
                "ref_label": "7–9 h (AASM/NSF adultos)",
                "status": _eval_range(net_hours, 7.0, 9.0),
                "color": "cyan",
                "meaning": "Duración real dormido sin contar despertares. La regularidad diaria del horario importa tanto como el total.",
            },
            {
                "id": "deep",
                "label": "Sueño profundo (N3)",
                "value": deep_pct,
                "unit": "%",
                "display": f"{deep_pct} % ({deep_m} m)",
                "scale_min": 0.0,
                "scale_max": 35.0,
                "ref_min": 13.0,
                "ref_max": 23.0,
                "ref_label": "13–23 % del sueño neto",
                "status": _eval_range(deep_pct, 13.0, 23.0),
                "color": "indigo",
                "meaning": "Fase clave de reparación muscular, sistema inmune y recuperación física tras fuerza o trote.",
            },
            {
                "id": "rem",
                "label": "Sueño REM",
                "value": rem_pct,
                "unit": "%",
                "display": f"{rem_pct} % ({rem_m} m)",
                "scale_min": 0.0,
                "scale_max": 35.0,
                "ref_min": 20.0,
                "ref_max": 25.0,
                "ref_label": "20–25 % del sueño neto",
                "status": _eval_range(rem_pct, 20.0, 25.0),
                "color": "violet",
                "meaning": "Consolidación de memoria, coordinación motora y regulación emocional; se concentra en la 2.ª mitad de la noche.",
            },
            {
                "id": "light",
                "label": "Sueño ligero (N1/N2)",
                "value": light_pct,
                "unit": "%",
                "display": f"{light_pct} % ({light_m} m)",
                "scale_min": 25.0,
                "scale_max": 80.0,
                "ref_min": 45.0,
                "ref_max": 55.0,
                "ref_label": "45–55 % del sueño neto",
                "status": _eval_range(light_pct, 45.0, 55.0),
                "color": "sky",
                "meaning": "Base de transición entre ciclos. Un porcentaje algo alto en reloj óptico suele compensar pequeños errores de clasificación PPG.",
            },
            {
                "id": "wake",
                "label": "Despierto nocturno",
                "value": wake_pct,
                "unit": "%",
                "display": f"{wake_pct} % ({wake_m} m)",
                "scale_min": 0.0,
                "scale_max": 20.0,
                "ref_min": 0.0,
                "ref_max": 10.0,
                "ref_label": "< 10 % del tiempo en cama",
                "status": _eval_range(wake_pct, 0.0, 10.0),
                "color": "emerald",
                "meaning": "Fragmentación nocturna. Menos del 10 % indica buena continuidad; si sube, revisar cafeína tardía, calor o estrés.",
            },
        ]

        hr_aud = wd.get("hr_audit") if isinstance(wd.get("hr_audit"), dict) else {}
        by_day[d_str] = {
            "date": d_str,
            "start_hhmm": sl.get("start_hhmm"),
            "end_hhmm": sl.get("end_hhmm"),
            "start_rel_min": sl.get("start_rel_min"),
            "end_rel_min": sl.get("end_rel_min"),
            "net_min": net_m,
            "total_min": tot_m,
            "efficiency_pct": eff_pct,
            "score": sl.get("score"),
            "rhr": d_row.get("rhr"),
            "hrv_rmssd": d_row.get("hrv_rmssd"),
            "spo2_sleep": d_row.get("spo2_sleep"),
            "sleep_hr": hr_aud.get("sleep_hr"),
            "hr_aligned": hr_aud.get("aligned"),
            "night_hr_points": hr_aud.get("night_hr_points") or [],
            "night_spo2_points": wd.get("night_spo2_points") or [],
            "respiration": {
                "available": False,
                "value": None,
                "note": "Sin dato exportado (null en reloj/puente)",
            },
            "raw_stages": sl.get("raw_stages") or [],
            "meters": meters,
        }

    return {
        "caveat": "Rangos poblacionales de referencia en polisomnografía (PSG). El Amazfit Bip 6 estima fases con PPG y acelerómetro (no EEG), sin estudios de validación propios en PubMed; úsalos como tendencia, no como diagnóstico.",
        "by_day": by_day,
    }


def _build_local_synthesis(
    daily_series: list[dict[str, Any]],
    device: dict[str, Any],
    sync_status: dict[str, Any],
    activities: list[dict[str, Any]],
) -> dict[str, Any]:
    """Contraste determinista local que cruza todas las senales registradas."""
    cards: list[dict[str, str]] = []
    valid_sleep = [d for d in daily_series if d.get("sleep_net_min")]
    valid_rhr = [d for d in daily_series if d.get("rhr")]
    valid_hrv = [d for d in daily_series if d.get("hrv_rmssd")]
    valid_spo2 = [d for d in daily_series if d.get("spo2_sleep")]

    status_level = "good"

    # 1. Racha y regularidad del sueno
    if valid_sleep:
        last3 = valid_sleep[-3:]
        good_streak = sum(1 for d in last3 if (d["sleep_net_min"] or 0) >= 420)
        latest_s = valid_sleep[-1]
        s_h = (latest_s["sleep_net_min"] or 0) / 60.0
        late_bed = bool(latest_s.get("sleep_start") and latest_s["sleep_start"] >= "00:30" and latest_s["sleep_start"] < "06:00")
        if good_streak >= 3:
            lvl = "warn" if late_bed else "ok"
            txt = f"{good_streak} noches seguidas ≥7 h (última {latest_s['date']}: {s_h:.1f} h)"
            if late_bed:
                txt += f", pero acostándote tarde ({latest_s['sleep_start']})."
            else:
                txt += ", consolidando recuperación."
        elif s_h < 6.0:
            lvl = "warn"
            status_level = "caution"
            txt = f"Última noche corta ({s_h:.1f} h en {latest_s['date']}); vigila deuda acumulada."
        else:
            lvl = "info"
            txt = f"Última noche: {s_h:.1f} h netas ({latest_s['date']})."
        cards.append({"title": "Sueño y horario", "level": lvl, "text": txt})

    # 2. Contraste carga t-1 vs respuesta cardiaca (rHR + HRV)
    if valid_rhr:
        latest_r = valid_rhr[-1]
        prev_r = valid_rhr[-2] if len(valid_rhr) >= 2 else None
        rhr_delta = (latest_r["rhr"] - prev_r["rhr"]) if prev_r else 0
        # Buscar carga del dia anterior al ultimo rHR
        idx_last = next((i for i, d in enumerate(daily_series) if d["date"] == latest_r["date"]), None)
        prev_load = daily_series[idx_last - 1]["training_load"] if idx_last and idx_last > 0 else 0
        rec_h = device.get("recovery_hours") or 0

        if rhr_delta >= 3 and (prev_load >= 35 or rec_h >= 40):
            status_level = "caution"
            lvl = "warn"
            txt = f"rHR subió +{rhr_delta} bpm ({prev_r['rhr']} → {latest_r['rhr']} bpm) tras carga {prev_load} ayer (reloj estima {rec_h} h de rec.*). Señal de fatiga aguda: prioriza día suave."
        elif rhr_delta >= 4:
            status_level = "caution"
            lvl = "warn"
            txt = f"rHR subió +{rhr_delta} bpm ({prev_r['rhr']} → {latest_r['rhr']} bpm) sin carga extrema registrada; revisa sueño, hidratación o estimulantes."
        else:
            lvl = "ok"
            txt = f"rHR en {latest_r['rhr']} bpm ({'+' if rhr_delta > 0 else ''}{rhr_delta} vs noche previa). "
            if valid_hrv:
                lh = valid_hrv[-1]
                txt += f"Último HRV: {lh['hrv_rmssd']} ms ({lh['date']})."
        if sync_status.get("today_hrv_pending"):
            txt += " Falta sincronizar el HRV de hoy para cierre completo."
        cards.append({"title": "Carga × Respuesta cardíaca", "level": lvl, "text": txt})

    # 3. Tendencia SpO2 nocturno
    if valid_spo2:
        last_sp = valid_spo2[-1]["spo2_sleep"]
        prev_lt90 = sum((d["spo2_sleep"]["lt90"] or 0) for d in valid_spo2[:-1])
        if last_sp["lt90"] > 0:
            status_level = "caution"
            lvl = "warn"
            txt = f"Última noche ({valid_spo2[-1]['date']}) registró {last_sp['lt90']} lectura(s) <90 % (mín {last_sp['min']} %). Vigilar ajuste del reloj y síntomas."
        elif last_sp["lt94"] == 0:
            lvl = "ok"
            extra = " (mejora clara frente a noches previas con <90 %)" if prev_lt90 > 0 else ""
            txt = f"Noche limpia ({valid_spo2[-1]['date']}): {last_sp['count']} lecturas entre {last_sp['min']}–{last_sp['max']} %, 0 <94 %{extra}."
        else:
            lvl = "info"
            txt = f"Última noche ({valid_spo2[-1]['date']}): mín {last_sp['min']} %, 0 <90 %, {last_sp['lt94']} entre 90–93 %."
        cards.append({"title": "Oxigenación nocturna (SpO₂)", "level": lvl, "text": txt})

    # 4. Ultima sesion relevante
    if activities:
        a0 = activities[0]
        dist_txt = f" · {a0['distance_m']/1000:.2f} km" if a0["distance_m"] >= 50 else ""
        lvl = "warn" if a0["load"] >= 45 else "info"
        cards.append(
            {
                "title": "Último entrenamiento",
                "level": lvl,
                "text": f"{a0['date']} {a0['time_hhmm']} · {a0['name']}{dist_txt} · FC {a0['hr_avg']}/{a0['hr_max']} bpm · carga {a0['load']}.",
            }
        )

    headline = (
        "Carga reciente activa: conviene día suave y confirmar HRV de hoy."
        if status_level == "caution"
        else "Señales estables dentro de tu tendencia actual."
    )
    return {
        "status_level": status_level,
        "headline": headline,
        "nights_total": len(valid_sleep),
        "nights_with_stages": sum(1 for d in daily_series if d.get("deep_min") is not None),
        "cards": cards,
    }


def _avg_opt(vals: list[float | int | None]) -> float | None:
    clean = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)]
    return round(sum(clean) / len(clean), 1) if clean else None


WORKOUT_TYPE_LABELS: dict[str, str] = {
    "Run": "Trote / Carrera exterior",
    "VirtualRun": "Trote en banda / indoor",
    "WeightTraining": "Fuerza / Pesas",
    "Swim": "Natación",
    "Workout": "Entrenamiento general",
    "Walk": "Caminata",
    "Ride": "Ciclismo",
}


def _build_cross_analysis(
    daily_series: list[dict[str, Any]],
    activities: list[dict[str, Any]],
    algorithm_audit: dict[str, Any],
) -> dict[str, Any]:
    """Cruza tipo de ejercicio (con foco en trote) <-> FC <-> carga Banister <-> noche siguiente (sueno, rHR, SpO2, HRV)."""
    load_algo = next(
        (a for a in (algorithm_audit.get("algorithms") or []) if a.get("id") == "load"),
        {},
    )
    cmp_by_id: dict[str, dict[str, Any]] = {
        str(c.get("id")): c for c in (load_algo.get("activities") or []) if c.get("id")
    }
    day_by_date: dict[str, dict[str, Any]] = {d["date"]: d for d in daily_series}
    acts_by_day: dict[str, list[dict[str, Any]]] = {}
    for a in activities:
        if a.get("date"):
            acts_by_day.setdefault(a["date"], []).append(a)

    # Precalcular delta de rHR dia a dia (vs dia previo con rHR valido)
    rhr_delta_by_day: dict[str, int | None] = {}
    prev_rhr_val: int | None = None
    for d in daily_series:
        rv = d.get("rhr")
        if isinstance(rv, int) and rv > 0:
            rhr_delta_by_day[d["date"]] = (rv - prev_rhr_val) if prev_rhr_val is not None else 0
            prev_rhr_val = rv
        else:
            rhr_delta_by_day[d["date"]] = None

    # 1) Matriz dia a dia: Ayer (T-1) -> Noche y Hoy (D)
    t_minus_1_matrix: list[dict[str, Any]] = []
    for d in daily_series:
        d_str = d["date"]
        has_night = any(d.get(k) is not None for k in ("sleep_net_min", "rhr", "hrv_rmssd", "spo2_sleep"))
        if not has_night:
            continue
        try:
            prev_str = (date.fromisoformat(d_str) - timedelta(days=1)).isoformat()
        except ValueError:
            continue

        prev_acts_raw = acts_by_day.get(prev_str, [])
        prev_acts: list[dict[str, Any]] = []
        for pa in prev_acts_raw:
            cmp_row = cmp_by_id.get(str(pa.get("id")), {})
            pahr_obj = cmp_row.get("pahr") if isinstance(cmp_row.get("pahr"), dict) else None
            prev_acts.append(
                {
                    "id": pa["id"],
                    "type": pa["type"],
                    "label_es": WORKOUT_TYPE_LABELS.get(pa["type"], pa["type"]),
                    "name": pa["name"],
                    "duration_s": pa["duration_s"],
                    "distance_m": pa["distance_m"],
                    "hr_avg": pa["hr_avg"],
                    "hr_max": pa["hr_max"],
                    "load": pa["load"],
                    "banister_real_m": cmp_row.get("banister_real_m"),
                    "pahr_pct": pahr_obj.get("pahr_pct") if pahr_obj else None,
                }
            )

        was_running = any(pa["type"] in ("Run", "VirtualRun") for pa in prev_acts)
        prev_category = "run" if was_running else ("other" if prev_acts else "rest")
        prev_cat_label = (
            "Post-Trote"
            if prev_category == "run"
            else ("Post-Otro ejercicio" if prev_category == "other" else "Post-Descanso")
        )
        prev_load = round(sum(float(pa.get("load") or 0.0) for pa in prev_acts), 1)
        prev_banister_m = round(sum(float(pa.get("banister_real_m") or 0.0) for pa in prev_acts), 1)
        prev_dist_m = round(sum(float(pa.get("distance_m") or 0.0) for pa in prev_acts), 1)
        prev_hr_max = max([int(pa["hr_max"]) for pa in prev_acts if pa.get("hr_max")] or [0]) or None

        sleep_net = d.get("sleep_net_min")
        deep_pct = (
            round(d["deep_min"] * 100.0 / sleep_net, 1)
            if sleep_net and d.get("deep_min") is not None
            else None
        )
        rem_pct = (
            round(d["rem_min"] * 100.0 / sleep_net, 1)
            if sleep_net and d.get("rem_min") is not None
            else None
        )
        rhr = d.get("rhr")
        rhr_delta = rhr_delta_by_day.get(d_str)
        sl_hr = d.get("sleep_hr") if isinstance(d.get("sleep_hr"), dict) else None
        sp = d.get("spo2_sleep") if isinstance(d.get("spo2_sleep"), dict) else None

        # Conclusión limpia por fila
        verdict_level = "ok"
        notes_parts: list[str] = []
        if was_running:
            dist_km = round(prev_dist_m / 1000.0, 2)
            notes_parts.append(f"Tras trote ({dist_km} km, TRIMP {prev_banister_m})")
        elif prev_acts:
            types_str = ", ".join(sorted({pa["label_es"] for pa in prev_acts}))
            notes_parts.append(f"Tras {types_str} (TRIMP {prev_banister_m})")
        else:
            notes_parts.append("Tras día sin entreno registrado")

        if rhr_delta is not None and rhr_delta >= 3:
            verdict_level = "warn"
            notes_parts.append(f"rHR subió +{rhr_delta} bpm (fatiga aguda)")
        elif rhr is not None:
            notes_parts.append(f"rHR estable ({rhr} bpm)")

        if sp:
            if sp["lt90"] > 0:
                verdict_level = "warn"
                notes_parts.append(f"SpO₂ con {sp['lt90']} punto(s) <90 %")
            else:
                notes_parts.append(f"SpO₂ limpia ({sp['min']}–{sp['max']} %)")

        if sleep_net:
            if sleep_net < 360:
                verdict_level = "warn"
                notes_parts.append(f"sueño corto ({sleep_net // 60}h {sleep_net % 60:02d}m)")
            else:
                notes_parts.append(f"sueño {sleep_net // 60}h {sleep_net % 60:02d}m")

        t_minus_1_matrix.append(
            {
                "date": d_str,
                "prev_date": prev_str,
                "prev_category": prev_category,
                "prev_category_label": prev_cat_label,
                "was_running": was_running,
                "prev_activities": prev_acts,
                "prev_load": prev_load,
                "prev_banister_m": prev_banister_m,
                "prev_distance_m": prev_dist_m,
                "prev_hr_max": prev_hr_max,
                "sleep_net_min": sleep_net,
                "sleep_start": d.get("sleep_start"),
                "sleep_end": d.get("sleep_end"),
                "deep_pct": deep_pct,
                "rem_pct": rem_pct,
                "rhr": rhr,
                "rhr_delta": rhr_delta,
                "sleep_hr_mean": sl_hr.get("mean") if sl_hr else None,
                "hrv_rmssd": d.get("hrv_rmssd"),
                "spo2_min": sp.get("min") if sp else None,
                "spo2_mean": sp.get("mean") if sp else None,
                "spo2_lt90": sp.get("lt90") if sp else None,
                "respiration_available": False,
                "verdict_level": verdict_level,
                "takeaway": " · ".join(notes_parts) + ".",
            }
        )

    # 2) Comparativa agregada: Post-Trote vs Post-Otro ejercicio vs Post-Descanso
    groups_comparison: list[dict[str, Any]] = []
    for g_key, g_label in (
        ("run", "Post-Trote (Run / VirtualRun)"),
        ("other", "Post-Pesas / Otros"),
        ("rest", "Post-Descanso (sin sesión T-1)"),
    ):
        rows = [r for r in t_minus_1_matrix if r["prev_category"] == g_key]
        groups_comparison.append(
            {
                "category": g_key,
                "label": g_label,
                "n": len(rows),
                "dates": [r["date"] for r in rows],
                "sleep_avg_min": round(_avg_opt([r["sleep_net_min"] for r in rows]) or 0)
                if any(r["sleep_net_min"] for r in rows)
                else None,
                "deep_pct_avg": _avg_opt([r["deep_pct"] for r in rows]),
                "rhr_avg": _avg_opt([r["rhr"] for r in rows]),
                "rhr_delta_avg": _avg_opt([r["rhr_delta"] for r in rows]),
                "sleep_hr_avg": _avg_opt([r["sleep_hr_mean"] for r in rows]),
                "hrv_avg": _avg_opt([r["hrv_rmssd"] for r in rows]),
                "spo2_min_avg": _avg_opt([r["spo2_min"] for r in rows]),
                "spo2_lt90_total": sum(int(r["spo2_lt90"] or 0) for r in rows),
                "respiration_available": False,
            }
        )

    # 3) Agregado por tipo de ejercicio <-> FC <-> Banister <-> noche siguiente
    types_seen: list[str] = []
    for preferred in ("Run", "VirtualRun", "WeightTraining", "Swim", "Workout"):
        if any(a.get("type") == preferred for a in activities):
            types_seen.append(preferred)
    for a in activities:
        t = str(a.get("type") or "Workout")
        if t not in types_seen:
            types_seen.append(t)

    by_workout_type: list[dict[str, Any]] = []
    for wtype in types_seen:
        grp = [a for a in activities if str(a.get("type") or "Workout") == wtype]
        cmps = [cmp_by_id.get(str(a["id"]), {}) for a in grp]
        tot_real_m = round(sum(float(c.get("banister_real_m") or 0.0) for c in cmps), 1)
        tot_real_f = round(sum(float(c.get("banister_real_f") or 0.0) for c in cmps), 1)
        tot_watch = round(sum(float(c.get("banister_watch_cfg") or 0.0) for c in cmps), 1)
        bias_pct = round(((tot_watch - tot_real_m) / tot_real_m) * 100.0, 1) if tot_real_m > 0 else None
        pahr_vals = [
            float(c["pahr"]["pahr_pct"])
            for c in cmps
            if isinstance(c.get("pahr"), dict) and c["pahr"].get("pahr_pct") is not None
        ]
        pahr_avg = _avg_opt(pahr_vals)

        # Cruzar con la noche siguiente (fecha actividad + 1 dia)
        next_rows: list[dict[str, Any]] = []
        seen_next_dates: set[str] = set()
        for a in grp:
            if not a.get("date"):
                continue
            try:
                nxt = (date.fromisoformat(a["date"]) + timedelta(days=1)).isoformat()
            except ValueError:
                continue
            if nxt in day_by_date and nxt not in seen_next_dates:
                seen_next_dates.add(nxt)
                next_rows.append(day_by_date[nxt])

        next_rhr_deltas = [rhr_delta_by_day.get(nr["date"]) for nr in next_rows]
        next_spo2_mins = [
            nr["spo2_sleep"]["min"] for nr in next_rows if isinstance(nr.get("spo2_sleep"), dict)
        ]
        next_night = {
            "n_nights": len(next_rows),
            "sleep_avg_min": round(_avg_opt([nr.get("sleep_net_min") for nr in next_rows]) or 0)
            if any(nr.get("sleep_net_min") for nr in next_rows)
            else None,
            "rhr_avg": _avg_opt([nr.get("rhr") for nr in next_rows]),
            "rhr_delta_avg": _avg_opt(next_rhr_deltas),
            "hrv_avg": _avg_opt([nr.get("hrv_rmssd") for nr in next_rows]),
            "spo2_min_avg": _avg_opt(next_spo2_mins),
        }

        is_running = wtype in ("Run", "VirtualRun")
        is_strength = wtype == "WeightTraining"
        hr_avg_m = _avg_opt([a.get("hr_avg") for a in grp])
        hr_max_pk = max([int(a["hr_max"]) for a in grp if a.get("hr_max")] or [0]) or None
        tot_dist = round(sum(float(a.get("distance_m") or 0.0) for a in grp), 1)
        tot_dur = sum(int(a.get("duration_s") or 0) for a in grp)

        if is_running:
            pahr_part = f" · Pa:Hr medio {'+' if (pahr_avg or 0) >= 0 else ''}{pahr_avg} %" if pahr_avg is not None else ""
            takeaway = (
                f"{len(grp)} sesión(es) ({tot_dist/1000:.2f} km), FC media {hr_avg_m or '—'} / pico {hr_max_pk or '—'} bpm"
                f"{pahr_part}. El reloj subestima su carga en {bias_pct if bias_pct is not None else '—'} %."
            )
        elif is_strength:
            takeaway = (
                f"{len(grp)} sesión(es) de fuerza ({tot_dur//60} min). "
                "Ojo PPG muñeca: en pesas suele subestimar ~7 bpm por tensión del antebrazo; evalúa también RPE."
            )
        else:
            takeaway = (
                f"{len(grp)} sesión(es) ({tot_dur//60} min), FC media {hr_avg_m or '—'} / pico {hr_max_pk or '—'} bpm, "
                f"TRIMP calibrado {tot_real_m}."
            )

        by_workout_type.append(
            {
                "type": wtype,
                "label_es": WORKOUT_TYPE_LABELS.get(wtype, wtype),
                "is_running": is_running,
                "ppg_caveat": is_strength,
                "sessions": len(grp),
                "total_duration_s": tot_dur,
                "total_distance_m": tot_dist,
                "hr_avg_mean": hr_avg_m,
                "hr_max_peak": hr_max_pk,
                "intervals_load_total": round(sum(float(a.get("load") or 0.0) for a in grp), 1),
                "banister_real_m_total": tot_real_m,
                "banister_real_f_total": tot_real_f,
                "banister_watch_total": tot_watch,
                "watch_bias_pct": bias_pct,
                "pahr_avg": pahr_avg,
                "next_night": next_night,
                "takeaway": takeaway,
            }
        )

    # 4) Foco especial en el último trote (Run / VirtualRun) y su noche posterior
    latest_run = next((a for a in activities if a.get("type") in ("Run", "VirtualRun")), None)
    running_focus: dict[str, Any] | None = None
    if latest_run:
        rcmp = cmp_by_id.get(str(latest_run["id"]), {})
        next_day_row: dict[str, Any] | None = None
        if latest_run.get("date"):
            try:
                nxt_d = (date.fromisoformat(latest_run["date"]) + timedelta(days=1)).isoformat()
                next_day_row = next((r for r in t_minus_1_matrix if r["date"] == nxt_d), None)
            except ValueError:
                pass
        pahr_obj = rcmp.get("pahr") if isinstance(rcmp.get("pahr"), dict) else None
        pahr_val = pahr_obj.get("pahr_pct") if pahr_obj else None
        dist_km = round((latest_run.get("distance_m") or 0.0) / 1000.0, 2)
        verdict_parts = [
            f"Último trote ({latest_run['date']} · {dist_km} km, FC {latest_run['hr_avg']}/{latest_run['hr_max']} bpm): "
            f"TRIMP calibrado {rcmp.get('banister_real_m', '—')} vs {rcmp.get('banister_watch_cfg', '—')} del reloj"
        ]
        if pahr_val is not None:
            verdict_parts.append(f"desacople Pa:Hr {'+' if pahr_val >= 0 else ''}{pahr_val} %")
        if next_day_row:
            r_txt = (
                f"Noche siguiente ({next_day_row['date']}): sueño {next_day_row['sleep_net_min'] // 60}h {next_day_row['sleep_net_min'] % 60:02d}m"
                if next_day_row.get("sleep_net_min")
                else f"Noche siguiente ({next_day_row['date']})"
            )
            if next_day_row.get("rhr") is not None:
                dlt = next_day_row.get("rhr_delta")
                r_txt += f", rHR {next_day_row['rhr']} bpm ({'+' if (dlt or 0) > 0 else ''}{dlt if dlt is not None else 0})"
            if next_day_row.get("spo2_min") is not None:
                r_txt += f", SpO₂ mín {next_day_row['spo2_min']} % ({next_day_row['spo2_lt90']} <90 %)"
            r_txt += ", respiración sin dato exportado."
            verdict_parts.append(r_txt)

        running_focus = {
            "activity_id": latest_run["id"],
            "date": latest_run["date"],
            "time_hhmm": latest_run["time_hhmm"],
            "type": latest_run["type"],
            "label_es": WORKOUT_TYPE_LABELS.get(latest_run["type"], latest_run["type"]),
            "name": latest_run["name"],
            "distance_km": dist_km,
            "duration_s": latest_run["duration_s"],
            "pace_s_km": latest_run["pace_s_km"],
            "hr_avg": latest_run["hr_avg"],
            "hr_max": latest_run["hr_max"],
            "banister_real_m": rcmp.get("banister_real_m"),
            "banister_watch_cfg": rcmp.get("banister_watch_cfg"),
            "watch_bias_pct": rcmp.get("watch_bias_pct"),
            "pahr_pct": pahr_val,
            "next_night": next_day_row,
            "summary": " · ".join(verdict_parts),
        }

    return {
        "by_workout_type": by_workout_type,
        "t_minus_1_matrix": list(reversed(t_minus_1_matrix)),  # más reciente primero
        "groups_comparison": groups_comparison,
        "running_focus": running_focus,
        "respiration_note": "La frecuencia respiratoria nocturna figura como null en Intervals.icu y no la expone la API actual de BioSync en el Amazfit Bip 6.",
    }


def _build_executive_verdict(
    daily_series: list[dict[str, Any]],
    device: dict[str, Any],
    sync_status: dict[str, Any],
    sleep_diagnostics: dict[str, Any],
    cross_analysis: dict[str, Any],
    algorithm_audit: dict[str, Any],
) -> dict[str, Any]:
    """Construye un veredicto ejecutivo claro y concluyente (sin cajas negras) para la vista principal."""
    matrix = cross_analysis.get("t_minus_1_matrix") or []
    latest_m = matrix[0] if matrix else None
    sleep_algo = next(
        (a for a in (algorithm_audit.get("algorithms") or []) if a.get("id") == "sleep_regularity"),
        {},
    )
    sl_sd = (sleep_algo.get("stats") or {}).get("sd_min")

    score = 75
    factors: list[str] = []

    if latest_m:
        sm = latest_m.get("sleep_net_min")
        if sm is not None:
            if 420 <= sm <= 540:
                score += 12
                factors.append("sueño en rango óptimo (+12)")
            elif sm >= 360:
                score += 4
                factors.append("sueño aceptable (+4)")
            else:
                score -= 12
                factors.append("sueño corto <6 h (−12)")

        rd = latest_m.get("rhr_delta")
        if rd is not None:
            if rd <= 0:
                score += 8
                factors.append("rHR estable o en descenso (+8)")
            elif rd == 3:
                score -= 10
                factors.append("rHR +3 bpm tras carga (−10)")
            elif rd >= 4:
                score -= 16
                factors.append(f"rHR +{rd} bpm (−16)")

        lt90 = latest_m.get("spo2_lt90")
        sp_min = latest_m.get("spo2_min")
        if lt90 is not None:
            if lt90 > 0:
                score -= 12
                factors.append("SpO₂ con lecturas <90 % (−12)")
            elif sp_min is not None and sp_min >= 94:
                score += 5
                factors.append("SpO₂ nocturna limpia ≥94 % (+5)")

        prev_b = float(latest_m.get("prev_banister_m") or 0.0)
        prev_l = float(latest_m.get("prev_load") or 0.0)
        if prev_b >= 95 or prev_l >= 50:
            score -= 8
            factors.append("carga alta ayer (−8)")
        elif prev_b >= 50 or prev_l >= 30:
            score -= 4
            factors.append("carga moderada ayer (−4)")
        elif not latest_m.get("prev_activities"):
            score += 2
            factors.append("descanso ayer (+2)")

    if isinstance(sl_sd, (int, float)) and sl_sd > 90:
        score -= 6
        factors.append(f"irregularidad sueño ±{round(sl_sd)}m (−6)")
    elif isinstance(sl_sd, (int, float)) and sl_sd > 60:
        score -= 3
        factors.append(f"regularidad moderada ±{round(sl_sd)}m (−3)")

    score = max(15, min(98, int(round(score))))
    if score >= 74:
        status_level = "ok"
        status_label = "Listo para carga moderada-alta"
    elif score >= 55:
        status_level = "warn"
        status_label = "Fatiga activa · prioriza sesión suave"
    else:
        status_level = "alert"
        status_label = "Recuperación prioritaria hoy"

    # Tarjeta 1: Que hacer hoy
    rec_h = device.get("recovery_hours")
    if status_level == "ok":
        act_text = (
            "Señales nocturnas estables. Puedes entrenar normal (zona aeróbica o fuerza), "
            "manteniendo hora de sueño regular esta noche."
        )
    elif status_level == "warn":
        extra_hrv = " Confirma el HRV de hoy al sincronizar Zepp." if sync_status.get("today_hrv_pending") else ""
        rec_txt = f" (el reloj estima {rec_h} h de rec.*)" if rec_h else ""
        act_text = (
            f"Hay carga aguda reciente{rec_txt}. Hoy conviene día suave (caminata, movilidad o Z1–Z2 corta) "
            f"y acostarte antes de medianoche.{extra_hrv}"
        )
    else:
        act_text = "Varias señales marcan fatiga acumulada. Prioriza descanso, hidratación y sueño temprano hoy."

    # Tarjeta 2: Impacto del ultimo trote
    rf = cross_analysis.get("running_focus")
    if rf:
        rf_lvl = "warn" if (rf.get("pahr_pct") or 0) >= 5.0 or (rf.get("next_night") or {}).get("rhr_delta", 0) >= 3 else "ok"
        run_card = {
            "id": "running_impact",
            "title": "Impacto del último trote",
            "level": rf_lvl,
            "metric": f"{rf['distance_km']} km · Pa:Hr {'+' if (rf['pahr_pct'] or 0) >= 0 else ''}{rf['pahr_pct'] if rf['pahr_pct'] is not None else '—'} %",
            "text": rf["summary"],
        }
    else:
        run_card = {
            "id": "running_impact",
            "title": "Impacto del último trote",
            "level": "info",
            "metric": "Sin trote reciente",
            "text": "Aún no hay sesiones de tipo Run o VirtualRun en la ventana cargada.",
        }

    # Tarjeta 3: Calidad nocturna, oxigenacion y respiracion
    sd_by_day = sleep_diagnostics.get("by_day") or {}
    latest_sd_key = sorted(sd_by_day.keys())[-1] if sd_by_day else None
    if latest_sd_key:
        sd = sd_by_day[latest_sd_key]
        sp = sd.get("spo2_sleep")
        shr = sd.get("sleep_hr")
        sp_txt = (
            f"SpO₂ {sp['min']}–{sp['max']} % ({sp['lt90']} <90 %)"
            if sp
            else "Sin SpO₂ nocturna"
        )
        hr_txt = f"pulso nocturno medio {shr['mean']} bpm" if shr else "sin pulso nocturno"
        n_lvl = "warn" if (sp and sp["lt90"] > 0) or sd["net_min"] < 360 else "ok"
        night_card = {
            "id": "night_quality",
            "title": "Noche, SpO₂ y respiración",
            "level": n_lvl,
            "metric": f"{sd['net_min'] // 60}h {sd['net_min'] % 60:02d}m · Ef. {sd['efficiency_pct']} %",
            "text": f"{latest_sd_key} ({sd['start_hhmm']}–{sd['end_hhmm']}): {hr_txt}, {sp_txt}. Respiración nocturna: sin dato exportado (null en reloj/puente).",
        }
    else:
        night_card = {
            "id": "night_quality",
            "title": "Noche, SpO₂ y respiración",
            "level": "info",
            "metric": "Sin noche detallada",
            "text": "Sincroniza un snapshot de BioSync para cruzar fases de sueño, pulso nocturno y SpO₂.",
        }

    return {
        "date": latest_m["date"] if latest_m else (daily_series[-1]["date"] if daily_series else None),
        "readiness_score": score,
        "status_level": status_level,
        "status_label": status_label,
        "formula_note": "Índice compuesto local reproducible (base 75 + sueño + ΔrHR + SpO₂ + carga T-1 + regularidad; no médico): "
        + (", ".join(factors) if factors else "sin datos suficientes"),
        "cards": [
            {
                "id": "today_action",
                "title": "Qué hacer hoy",
                "level": status_level,
                "metric": f"Índice local {score}/100",
                "text": act_text,
            },
            run_card,
            night_card,
        ],
    }


def build_agent_brief_markdown(overview: dict[str, Any]) -> str:
    """Genera un paquete compacto en Markdown (sin GPS) para auditoria externa o archivo local."""
    dev = overview.get("device", {})
    sync = overview.get("sync_status", {})
    r7 = overview.get("rolling_7d", {})
    lines = [
        f"# Paquete Biométrico Local para Auditoría Externa ({overview.get('today')})",
        "",
        f"- Dispositivo: {dev.get('name')} (BioSync v{dev.get('app_version') or '?'}, sin GPS)",
        f"- Último BioSync: {sync.get('watch_received_at') or '—'} · Último Intervals: {sync.get('intervals_fetched_at') or '—'}",
        f"- Reloj*: vo2Max={dev.get('vo2max')}, trainingLoad={dev.get('training_load_watch')}, recovery_h={dev.get('recovery_hours')}, PAI={dev.get('pai_total')}, batería={dev.get('battery')}%",
        f"- Media 7d: sueño={r7.get('sleep_avg_min')}m ({r7.get('sleep_nights')}n), rHR={r7.get('rhr_avg')} bpm, HRV={r7.get('hrv_avg')} ms ({r7.get('hrv_nights')}n), carga 7d={r7.get('load_total')}",
        "",
        "## Serie diaria (últimos 10 días)",
        "| Fecha | Sueño neto | Fases (D/R/L/W) | Horario | rHR | HRV | SpO2 mín (<90) | Estrés* | PAI* | Carga | Diario |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for d in (overview.get("daily_series") or [])[-10:]:
        sm = f"{d['sleep_net_min']}m" if d.get("sleep_net_min") else "—"
        st = (
            f"{d['deep_min']}/{d['rem_min']}/{d['light_min']}/{d['wake_min']}"
            if d.get("deep_min") is not None
            else "—"
        )
        sch = f"{d['sleep_start']}-{d['sleep_end']}" if d.get("sleep_start") else "—"
        sp = d.get("spo2_sleep")
        sp_s = f"{sp['min']}% ({sp['lt90']})" if sp else "—"
        j = d.get("journal") or {}
        j_s = ", ".join(
            x
            for x in (
                f"ánimo {j['morning_feel']}/10" if j.get("morning_feel") else "",
                f"RPE {j['rpe']}/10" if j.get("rpe") else "",
                j.get("preworkout") or "",
                j.get("notes") or "",
            )
            if x
        ) or "—"
        lines.append(
            f"| {d['date']} | {sm} | {st} | {sch} | {d.get('rhr') or '—'} | {d.get('hrv_rmssd') or '—'} | {sp_s} | {d.get('stress_avg') or '—'} | {d.get('pai_daily') if d.get('pai_daily') is not None else '—'} | {d.get('training_load')} | {j_s} |"
        )

    acts = (overview.get("activities") or [])[:5]
    if acts:
        lines.extend(["", "## Últimos 5 entrenamientos"])
        for a in acts:
            dist = f" · {a['distance_m']/1000:.2f} km" if a["distance_m"] >= 50 else ""
            lines.append(
                f"- {a['date']} {a['time_hhmm']} · {a['name']} ({a['type']}){dist} · {a['duration_s']}s · FC {a['hr_avg']}/{a['hr_max']} bpm · carga {a['load']}"
            )

    lines.extend(
        [
            "",
            "Nota de auditoría:",
            "Contrasta estos datos biométricos separando valores [medidos], algoritmos propietarios (*) e [hipótesis], y guarda el dictamen estructurado en data/agent_audit.json.",
        ]
    )
    return "\n".join(lines) + "\n"


def load_activity_detail(data_dir: Path, activity_id: str) -> dict[str, Any] | None:
    """Devuelve detalle + stream muestreado (~240 pts max) de una actividad sin GPS."""
    if not SAFE_ID_RE.match(activity_id):
        return None
    acts_doc = _read_json(data_dir / "intervals_activities.json")
    items = acts_doc.get("items", []) if isinstance(acts_doc, dict) else []
    meta = next((strip_gps(a) for a in items if isinstance(a, dict) and str(a.get("id")) == activity_id), None)
    if meta is None:
        return None

    streams_root = (data_dir / "intervals_streams").resolve()
    stream_path = (streams_root / f"{activity_id}.json").resolve()
    stream_doc = _read_json(stream_path) if stream_path.parent == streams_root else None
    st_list = stream_doc.get("streams") if isinstance(stream_doc, dict) else None
    st_map: dict[str, list[Any]] = {}
    if isinstance(st_list, list):
        for s in st_list:
            if isinstance(s, dict) and isinstance(s.get("type"), str) and isinstance(s.get("data"), list):
                st_map[s["type"]] = s["data"]
    elif isinstance(st_list, dict):
        for k, v in st_list.items():
            if isinstance(v, list):
                st_map[str(k)] = v

    times = st_map.get("time") or []
    hrs = st_map.get("heartrate") or []
    vels = st_map.get("velocity_smooth") or []
    cads = st_map.get("cadence") or []

    n = max(len(times), len(hrs))
    points: list[dict[str, Any]] = []
    if n > 0:
        stride = max(1, math.ceil(n / 240))
        for i in range(0, n, stride):
            t_val = _safe_int(times[i]) if i < len(times) else i
            h_chunk = [x for x in hrs[i : i + stride] if isinstance(x, (int, float)) and x > 0]
            v_chunk = [x for x in vels[i : i + stride] if isinstance(x, (int, float)) and x >= 0]
            c_chunk = [x for x in cads[i : i + stride] if isinstance(x, (int, float)) and x >= 0]
            points.append(
                {
                    "t": t_val if t_val is not None else i,
                    "hr": round(sum(h_chunk) / len(h_chunk), 1) if h_chunk else None,
                    "hr_max": int(max(h_chunk)) if h_chunk else None,
                    "vel": round(sum(v_chunk) / len(v_chunk), 2) if v_chunk else None,
                    "cad_spm": round(2 * sum(c_chunk) / len(c_chunk), 1) if c_chunk else None,
                }
            )

    valid_hr = [x for x in hrs if isinstance(x, (int, float)) and x > 0]
    drift: dict[str, Any] | None = None
    if len(valid_hr) >= 20:
        half = len(valid_hr) // 2
        h1 = sum(valid_hr[:half]) / half
        h2 = sum(valid_hr[half:]) / (len(valid_hr) - half)
        drift = {
            "first_half_hr": round(h1, 1),
            "second_half_hr": round(h2, 1),
            "delta_hr": round(h2 - h1, 1),
            "samples": len(valid_hr),
            "min_hr": int(min(valid_hr)),
            "max_hr": int(max(valid_hr)),
        }

    # Distribucion por rangos simples de FC (sin afirmar umbrales fisiologicos)
    buckets = []
    if valid_hr:
        tot = len(valid_hr)
        for label, lo, hi in (
            ("<120", 0, 120),
            ("120-139", 120, 140),
            ("140-154", 140, 155),
            ("155-169", 155, 170),
            ("170-184", 170, 185),
            ("185+", 185, 300),
        ):
            cnt = sum(1 for x in valid_hr if lo <= x < hi)
            buckets.append({"label": label, "seconds": cnt, "pct": round(cnt * 100.0 / tot, 1)})

    avg_spd = _safe_num(meta.get("average_speed"))
    return {
        "id": activity_id,
        "name": str(meta.get("name") or meta.get("type") or "Entrenamiento"),
        "type": str(meta.get("type") or "Workout"),
        "start_local": str(meta.get("start_date_local") or ""),
        "duration_s": _safe_int(meta.get("moving_time")) or _safe_int(meta.get("elapsed_time")) or 0,
        "distance_m": round(_safe_num(meta.get("distance")) or 0.0, 1),
        "pace_s_km": round(1000.0 / avg_spd) if avg_spd and avg_spd > 0.3 else None,
        "hr_avg": _safe_int(meta.get("average_heartrate")),
        "hr_max": _safe_int(meta.get("max_heartrate")),
        "calories": _safe_int(meta.get("calories")),
        "load": round(_safe_num(meta.get("icu_training_load")) or 0.0, 1),
        "trimp": round(_safe_num(meta.get("trimp")) or 0.0, 1) if _safe_num(meta.get("trimp")) else None,
        "drift": drift,
        "hr_buckets": buckets,
        "points": points,
    }
