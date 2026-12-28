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
from dashboard.algorithms import (  # noqa: E402
    BASE_WINDOW_DAYS,
    LN_HRV_MIN_SD,
    RHR_MIN_SD,
    _load_stream_map,
    build_algorithm_audit,
    hrv_trend,
    personal_base,
    watch_bias_text,
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
NON_STIM_NEGATION_RE = re.compile(
    r"\b(?:sin\s+cafe[ií]na|libre\s+de\s+cafe[ií]na|descafeinad[oa]?|decaf|stim[\s-]?free|non[\s-]?stim)\b",
    re.IGNORECASE,
)
NON_STIM_SUPP_RE = re.compile(
    r"\b(?:creatina|creatine|electrolit\w*|agua|sal|beta[\s-]?alanina|citrulina|prote[ií]na|whey|bcaa|magnesio|taurina)\b",
    re.IGNORECASE,
)
STIM_POS_RE = re.compile(
    r"\b(?:cafe[ií]na|caf[eé]|espresso|tinto|pre[\s-]?entreno|preworkout|red\s*bull|monster|guaran[aá]|energizante|t[eé]\s+(?:verde|negro)|mate|psyc[ho]*t[hi]*c|saw|teacrin\w*|theacrin\w*|yohimbin\w*|rauwolscin\w*)\b",
    re.IGNORECASE,
)
PSYCHOTIC_SAW_RE = re.compile(
    r"(?:psyc[ho]*t[hi]*c[^\n]{0,20}\bsaw\b|\bsaw\b[^\n]{0,20}psyc[ho]*t[hi]*c|\binsane\s+labz\b[^\n]{0,20}\bsaw\b)",
    re.IGNORECASE,
)
HIGH_STIM_RE = re.compile(
    r"(?:teacrin\w*|theacrin\w*|yohimbin\w*|rauwolscin\w*|dicaffeine|di[\s-]?caffeine|dmha|3[5-9]\d\s*mg|4\d\d\s*mg)",
    re.IGNORECASE,
)
TEACRINE_RE = re.compile(r"(?:teacrin\w*|theacrin\w*)", re.IGNORECASE)
YOHIMBINE_RE = re.compile(r"(?:yohimbin\w*|rauwolscin\w*)", re.IGNORECASE)
HALF_SCOOP_RE = re.compile(r"(?:1/2|½|\b0[.,]5\b|\bmedi[oa]\s+scoop\b|\bhalf\s+scoop\b)", re.IGNORECASE)


def _classify_stimulant_formula(pre_txt: str, notes: str = "") -> dict[str, bool]:
    """Clasifica si el pre-entreno es Psychotic SAW o multi-estimulante de alta potencia."""
    blob = f"{pre_txt} {notes}".strip()
    is_saw = bool(PSYCHOTIC_SAW_RE.search(blob))
    has_teacrine = is_saw or bool(TEACRINE_RE.search(blob))
    has_yohimbine = is_saw or bool(YOHIMBINE_RE.search(blob))
    is_multi = is_saw or bool(HIGH_STIM_RE.search(blob))
    half_scoop = bool(HALF_SCOOP_RE.search(blob))
    return {
        "is_multi_stim": is_multi,
        "is_psychotic_saw": is_saw,
        "has_teacrine": has_teacrine,
        "has_yohimbine": has_yohimbine,
        "half_scoop": half_scoop,
    }


def _is_multi_stim_formula(pre_txt: str, notes: str = "") -> bool:
    """True si el pre-entreno incluye dosis >300 mg o multi-estimulantes (TeaCrine, yohimbina, DiCaffeine)."""
    return _classify_stimulant_formula(pre_txt, notes)["is_multi_stim"]


def _is_caffeine_intake(pre_txt: str) -> bool:
    """True si el texto del diario sugiere ingesta con cafeina/estimulantes."""
    ignore_pre = {"", "ninguno", "ninguna", "no", "nada", "sin", "none", "-"}
    pre_low = pre_txt.strip().lower()
    if pre_low in ignore_pre:
        return False
    if NON_STIM_NEGATION_RE.search(pre_low):
        return False
    if NON_STIM_SUPP_RE.search(pre_low) and not STIM_POS_RE.search(pre_low):
        return False
    return True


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


def _merge_day_watch_payload(prev: dict[str, Any] | None, inc: dict[str, Any]) -> dict[str, Any]:
    """Fusiona varios snapshots BioSync del mismo dia sin perder sueno ni series HR/SpO2 ya recibidas."""
    if not isinstance(prev, dict):
        return inc
    out = dict(prev)
    for k, v in inc.items():
        if v is None:
            continue
        if k == "sleep" and isinstance(v, dict) and isinstance(prev.get("sleep"), dict):
            prev_sl = prev["sleep"]
            prev_stages = prev_sl.get("stages") if isinstance(prev_sl.get("stages"), list) else []
            new_stages = v.get("stages") if isinstance(v.get("stages"), list) else []
            merged_sl = dict(prev_sl)
            merged_sl.update({sk: sv for sk, sv in v.items() if sv is not None})
            if len(prev_stages) > len(new_stages):
                merged_sl["stages"] = prev_stages
            prev_naps = prev_sl.get("naps") if isinstance(prev_sl.get("naps"), list) else []
            new_naps = v.get("naps") if isinstance(v.get("naps"), list) else []
            if len(prev_naps) > len(new_naps):
                merged_sl["naps"] = prev_naps
            if not v.get("info") and prev_sl.get("info"):
                merged_sl["info"] = prev_sl["info"]
            out["sleep"] = merged_sl
        elif k == "heart_rate" and isinstance(v, dict) and isinstance(prev.get("heart_rate"), dict):
            prev_hr = prev["heart_rate"]
            prev_td = prev_hr.get("today") if isinstance(prev_hr.get("today"), list) else []
            new_td = v.get("today") if isinstance(v.get("today"), list) else []
            merged_hr = dict(prev_hr)
            merged_hr.update({hk: hv for hk, hv in v.items() if hv is not None})
            if len(prev_td) > len(new_td):
                merged_hr["today"] = prev_td
            out["heart_rate"] = merged_hr
        elif k == "daily" and isinstance(v, dict) and isinstance(prev.get("daily"), dict):
            merged_d = dict(prev["daily"])
            for dk, dv in v.items():
                if dv is None:
                    continue
                if dk in ("steps", "calories") and isinstance(dv, (int, float)) and isinstance(merged_d.get(dk), (int, float)):
                    merged_d[dk] = max(merged_d[dk], dv)
                else:
                    merged_d[dk] = dv
            out["daily"] = merged_d
        else:
            out[k] = v
    return out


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
        "athlete_profile.json",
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


# Sintomas del diario: clave -> (texto, grupo). El grupo decide el consejo; el panel no diagnostica.
# urgent: ir a urgencias. heart: no entrenar hasta tener revision medica. ill: descansar. mild: solo algo suave.
SYMPTOMS: dict[str, tuple[str, str]] = {
    "chest_pain": ("Dolor en el pecho", "urgent"),
    "breathless": ("Falta de aire", "urgent"),
    "faint": ("Mareo o desmayo", "urgent"),
    "palpitations": ("Latidos fuertes o irregulares", "heart"),
    "fever": ("Fiebre", "ill"),
    "body_aches": ("Malestar o dolor del cuerpo", "ill"),
    "cough": ("Tos", "ill"),
    "sore_throat": ("Dolor de garganta", "mild"),
    "congestion": ("Mocos o congestión", "mild"),
    "headache": ("Dolor de cabeza", "mild"),
}
# Mas de una semana con dolor de garganta es motivo de consulta (CDC).
SORE_THROAT_MAX_DAYS = 7


def _entry_symptoms(entry: Any) -> list[str] | None:
    """None: sin respuesta ese dia. Lista vacia: marco que no tiene sintomas."""
    raw = entry.get("symptoms") if isinstance(entry, dict) else None
    if not isinstance(raw, list):
        return None
    known = [k for k in SYMPTOMS if k in raw]
    # Una lista con claves desconocidas no equivale a "sin sintomas".
    return known if known or not raw else None


def _symptom_states(daily_series: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Sintomas activos por dia. Siguen activos hasta que el diario diga que ya no hay ninguno."""
    states: dict[str, dict[str, Any]] = {}
    since: dict[str, str] = {}
    start = ""
    for d in sorted(daily_series, key=lambda x: str(x.get("date") or "")):
        day = str(d.get("date") or "")
        answer = _entry_symptoms(d.get("journal"))
        if answer is not None:
            if not since:
                start = day
            since = {k: since.get(k, day) for k in answer}
        if since:
            states[day] = {
                "keys": list(since),
                "labels": [SYMPTOMS[k][0] for k in since],
                "since": start,
                "carried": answer is None,
                "sore_throat_days": (date.fromisoformat(day) - date.fromisoformat(since["sore_throat"])).days + 1
                if "sore_throat" in since
                else 0,
            }
    return states


def _symptom_message(state: dict[str, Any], day_str: str) -> dict[str, str]:
    """Consejo de un dia con sintomas: nunca da permiso para entrenar normal."""
    groups = {SYMPTOMS[k][1] for k in state["keys"]}
    names = [x[:1].lower() + x[1:] for x in state["labels"]]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} y {names[-1]}"
    red_flags = "Si aparece dolor en el pecho, falta de aire, mareo o desmayo, ve a urgencias."
    if "urgent" in groups:
        level, label = "alert", "No entrenes · ve a urgencias"
        advice = "Si lo sientes ahora, ve a urgencias. No entrenes ni tomes estimulantes hasta que te revise un médico."
    elif "heart" in groups:
        level, label = "alert", "No entrenes · pide revisión médica"
        advice = f"No entrenes ni tomes preentreno hasta que te revise un médico. {red_flags}"
    elif "ill" in groups:
        level, label = "alert", "Estás enfermo · descansa"
        advice = f"Descansa y no tomes preentreno. {red_flags}"
    else:
        level, label = "warn", "Con síntomas · solo algo suave o descansa"
        advice = f"Como mucho, camina suave. {red_flags}"
    parts = [f"Registraste: {listed}.", advice]
    if state["sore_throat_days"] > SORE_THROAT_MAX_DAYS:
        parts.append(f"Llevas {state['sore_throat_days']} días con dolor de garganta: consulta al médico.")
    if state["carried"]:
        y, m, d = state["since"].split("-")
        # El ano solo se muestra si es otro: asi se nota cuando se escribio mal.
        since = f"{d}/{m}" if day_str.startswith(y) else f"{d}/{m}/{y}"
        parts.append(f"Sigue activo desde el {since}: cuando ya no tengas ninguno, márcalo en el Diario.")
    return {"level": level, "label": label, "action": " ".join(parts)}


def save_journal_entry(data_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Valida y guarda una entrada diaria en data/journal.json con permisos 0600."""
    raw_date = str(payload.get("date") or "").strip()
    if not DATE_RE.match(raw_date):
        raise ValueError("invalid_date")
    # Una fecha futura es un error al escribirla, y sus sintomas moverian el consejo de Hoy a ese dia.
    if date.fromisoformat(raw_date) > date.today():
        raise ValueError("future_date")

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

    def _opt_float(key: str, lo: float, hi: float) -> float | None:
        val = payload.get(key)
        if val is None or val == "":
            return None
        if isinstance(val, bool):
            raise ValueError(f"invalid_{key}")
        try:
            fv = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid_{key}") from exc
        if not math.isfinite(fv) or not lo <= fv <= hi:
            raise ValueError(f"out_of_range_{key}")
        return round(fv, 2)

    kcal_intake = _opt_float("kcal_intake", 0.0, 12000.0)
    protein_g = _opt_float("protein_g", 0.0, 500.0)
    water_l = _opt_float("water_l", 0.0, 15.0)
    last_meal_time = str(payload.get("last_meal_time") or "").strip()
    if last_meal_time and not TIME_HHMM_RE.match(last_meal_time):
        raise ValueError("invalid_last_meal_time")
    raw_cr_taken = payload.get("creatine_taken")
    if raw_cr_taken is None or raw_cr_taken == "":
        creatine_taken: bool | None = None
    elif isinstance(raw_cr_taken, bool):
        creatine_taken = raw_cr_taken
    else:
        raise ValueError("invalid_creatine_taken")

    entries = load_journal(data_dir)
    if "symptoms" in payload:
        raw_symptoms = payload["symptoms"]
        if raw_symptoms is not None and (
            not isinstance(raw_symptoms, list) or any(not isinstance(k, str) or k not in SYMPTOMS for k in raw_symptoms)
        ):
            raise ValueError("invalid_symptoms")
        symptoms = None if raw_symptoms is None else [k for k in SYMPTOMS if k in raw_symptoms]
    else:
        # Un formulario que no conoce los sintomas no debe borrarlos.
        symptoms = _entry_symptoms(entries.get(raw_date))
    if (
        symptoms is None
        and morning_feel is None
        and rpe is None
        and not preworkout
        and not preworkout_time
        and not notes
        and kcal_intake is None
        and protein_g is None
        and water_l is None
        and not last_meal_time
        and creatine_taken is None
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
                "kcal_intake": int(round(kcal_intake)) if kcal_intake is not None else None,
                "protein_g": int(round(protein_g)) if protein_g is not None else None,
                "water_l": water_l,
                "last_meal_time": last_meal_time,
                "creatine_taken": creatine_taken,
                "symptoms": symptoms,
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


def _age_on_date(birth_date_str: str | None, ref_day: date) -> int | None:
    if not birth_date_str or not DATE_RE.match(birth_date_str):
        return None
    try:
        bd = date.fromisoformat(birth_date_str)
    except ValueError:
        return None
    age = ref_day.year - bd.year - ((ref_day.month, ref_day.day) < (bd.month, bd.day))
    return age if 10 <= age <= 110 else None


def load_athlete_profile(data_dir: Path) -> dict[str, Any]:
    """Lee data/athlete_profile.json (solo local, nunca subido al repo publico)."""
    doc = _read_json(data_dir / "athlete_profile.json")
    if not isinstance(doc, dict):
        return {
            "configured": False,
            "weight_kg": 75.0,
            "height_cm": 175.0,
            "birth_date": None,
            "age_years": 25,
            "sex": "male",
            "creatine_daily_g": 0.0,
        }
    w = _safe_num(doc.get("weight_kg"))
    h = _safe_num(doc.get("height_cm"))
    bd = str(doc.get("birth_date") or "").strip() or None
    age_fb = _safe_int(doc.get("age_years"))
    cr = _safe_num(doc.get("creatine_daily_g"))
    sex = str(doc.get("sex") or "male").strip().lower()
    if sex not in ("male", "female"):
        sex = "male"
    today_d = datetime.now().astimezone().date()
    age_calc = _age_on_date(bd, today_d) or (age_fb if (age_fb and 10 <= age_fb <= 110) else 25)
    return {
        "configured": bool(w and h),
        "weight_kg": round(w, 1) if (w and 30.0 <= w <= 250.0) else 75.0,
        "height_cm": round(h, 1) if (h and 120.0 <= h <= 240.0) else 175.0,
        "birth_date": bd if (bd and DATE_RE.match(bd)) else None,
        "age_years": age_calc,
        "sex": sex,
        "creatine_daily_g": round(cr, 1) if (cr is not None and 0.0 <= cr <= 20.0) else 0.0,
    }


def save_athlete_profile(data_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Valida y guarda la biometria base del atleta en data/athlete_profile.json (0600)."""
    def _req_num(key: str, lo: float, hi: float) -> float:
        val = payload.get(key)
        if isinstance(val, bool) or val is None or val == "":
            raise ValueError(f"invalid_{key}")
        try:
            fv = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid_{key}") from exc
        if not math.isfinite(fv) or not lo <= fv <= hi:
            raise ValueError(f"out_of_range_{key}")
        return round(fv, 1)

    weight_kg = _req_num("weight_kg", 30.0, 250.0)
    height_cm = _req_num("height_cm", 120.0, 240.0)
    sex = str(payload.get("sex") or "male").strip().lower()
    if sex not in ("male", "female"):
        raise ValueError("invalid_sex")

    birth_date = str(payload.get("birth_date") or "").strip()
    age_years: int | None = None
    if birth_date:
        if not DATE_RE.match(birth_date):
            raise ValueError("invalid_birth_date")
        date.fromisoformat(birth_date)
        age_years = _age_on_date(birth_date, datetime.now().astimezone().date())
        if age_years is None:
            raise ValueError("out_of_range_birth_date")
    else:
        raw_age = payload.get("age_years")
        if isinstance(raw_age, bool) or raw_age is None or raw_age == "":
            raise ValueError("invalid_age_years")
        age_years = int(raw_age)
        if not 10 <= age_years <= 110:
            raise ValueError("out_of_range_age_years")

    raw_cr = payload.get("creatine_daily_g")
    if raw_cr is None or raw_cr == "":
        creatine_daily_g = 0.0
    elif isinstance(raw_cr, bool):
        raise ValueError("invalid_creatine_daily_g")
    else:
        try:
            creatine_daily_g = round(float(raw_cr), 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_creatine_daily_g") from exc
        if not math.isfinite(creatine_daily_g) or not 0.0 <= creatine_daily_g <= 20.0:
            raise ValueError("out_of_range_creatine_daily_g")

    doc = strip_gps(
        {
            "schema": "bip6-athlete-profile-v1",
            "weight_kg": weight_kg,
            "height_cm": height_cm,
            "birth_date": birth_date or None,
            "age_years": age_years,
            "sex": sex,
            "creatine_daily_g": creatine_daily_g,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
    )
    atomic_write_text(
        data_dir / "athlete_profile.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        mode=0o600,
    )
    return load_athlete_profile(data_dir)


def _hhmm_to_minutes(hhmm: str | None) -> int | None:
    if not hhmm:
        return None
    s = str(hhmm).strip()
    if not TIME_HHMM_RE.match(s):
        return None
    h_s, m_s = s.split(":", 1)
    return int(h_s) * 60 + int(m_s)


MIN_SESSION_S = 30


def _detect_recording_artifact(
    act: dict[str, Any],
    sleep_start_rel: int | None = None,
    sleep_end_rel: int | None = None,
) -> str | None:
    """Detecta grabaciones que no son una sesion real.

    Inicios accidentales de pocos segundos (cualquier tipo) y caminatas Walk fantasma: solapadas con sueno
    o pausadas >1 h con velocidad <0,6 km/h.
    """
    recording_s = max(
        int(act.get("recording_s") or 0),
        int(act.get("duration_s") or 0),
        int(act.get("moving_s") or 0),
    )
    if 0 < recording_s < MIN_SESSION_S:
        return "accidental_start"
    if str(act.get("type") or "") != "Walk" or recording_s < 1800:
        return None
    dist_m = float(act.get("distance_m") or 0.0)
    avg_speed_kmh = (dist_m / 1000.0) / (recording_s / 3600.0) if recording_s > 0 else 0.0
    hr_avg = _safe_num(act.get("hr_avg"))

    if sleep_start_rel is not None and sleep_end_rel is not None and avg_speed_kmh < 0.6:
        act_s = _hhmm_to_minutes(act.get("time_hhmm"))
        if act_s is not None:
            act_e = act_s + (recording_s / 60.0)
            ov1 = max(0.0, min(act_e, float(sleep_end_rel)) - max(float(act_s), float(sleep_start_rel)))
            ov2 = max(0.0, min(act_e - 1440.0, float(sleep_end_rel)) - max(float(act_s) - 1440.0, float(sleep_start_rel)))
            if max(ov1, ov2) >= 30.0:
                return "sleep_overlap_phantom"

    if recording_s >= 7200 and avg_speed_kmh < 0.25 and (hr_avg is not None and hr_avg < 75.0):
        return "sleep_overlap_phantom"

    if recording_s >= 3600 and avg_speed_kmh < 0.6 and dist_m < 1500.0:
        return "walk_paused_artifact"

    return None


RUN_TYPES = ("Run", "VirtualRun")
# Umbrales decididos localmente (no validados clinicamente) para separar trotar de caminar.
RUN_CADENCE_SPM = 140.0
RUN_MIN_TIME_FRACTION = 0.20
WALK_MAX_AVG_CADENCE_SPM = 110.0
WALK_MAX_SPEED_MS = 1.8


def _is_walk_like_run(act: dict[str, Any], data_dir: Path) -> bool:
    """Indica si una sesion guardada como trote (Run / VirtualRun) fue en realidad una caminata.

    Manda la cadencia ~1 Hz. La velocidad queda de ultimo recurso: en banda el reloj la estima.
    """
    if str(act.get("type") or "") not in RUN_TYPES:
        return False
    cadence = [
        float(c)
        for c in (_load_stream_map(data_dir, str(act.get("id") or "")).get("cadence") or [])
        if isinstance(c, (int, float)) and not isinstance(c, bool) and c >= 0
    ]
    moving = sorted(c for c in cadence if c > 0)
    if len(moving) >= 60:
        # Intervals guarda zancadas/min de una pierna; x2 para pasos/min.
        factor = 2.0 if moving[len(moving) // 2] < 120.0 else 1.0
        running = sum(1 for c in cadence if c * factor >= RUN_CADENCE_SPM)
        return running / len(cadence) < RUN_MIN_TIME_FRACTION
    avg_cadence = _safe_num(act.get("cadence_spm"))
    if avg_cadence:
        return avg_cadence < WALK_MAX_AVG_CADENCE_SPM
    dist_m = float(act.get("distance_m") or 0.0)
    dur_s = int(act.get("duration_s") or 0)
    return dist_m > 0 and dur_s > 0 and dist_m / dur_s < WALK_MAX_SPEED_MS


def _keytel_gross_kcal_per_min(hr: float, weight_kg: float, age_years: int, sex: str) -> float:
    """Ecuacion de Keytel et al. (2005, J Sports Sci) en kcal/min brutas desde FC, peso, edad y sexo."""
    if sex == "female":
        kj_min = -20.4022 + 0.4472 * hr - 0.1263 * weight_kg + 0.0740 * age_years
    else:
        kj_min = -55.0969 + 0.6309 * hr + 0.1988 * weight_kg + 0.2017 * age_years
    return max(0.0, kj_min / 4.184)


def _audit_activity_eat(
    act: dict[str, Any],
    *,
    weight_kg: float,
    age_years: int,
    sex: str,
    bmr_per_min: float,
    met_ranges: dict[str, tuple[float, float]],
    stim_affected: bool,
    data_dir: Path | None,
    walk_artifact: str | None = None,
) -> dict[str, Any]:
    """Audita el gasto neto (EAT) de una sesion usando streams 1 Hz, ACSM, Compendium 2024 y detector de perfil."""
    raw_c = int(round(float(act.get("calories") or 0)))
    atype = str(act.get("type") or "Workout")
    moving_s = int(act.get("moving_s") or act.get("duration_s") or 0)
    recording_s = int(act.get("recording_s") or act.get("duration_s") or moving_s)
    if recording_s < moving_s:
        recording_s = moving_s
    dur_s = int(act.get("duration_s") or moving_s or recording_s)
    dist_m = float(act.get("distance_m") or 0.0)
    dist_km = dist_m / 1000.0
    aid = str(act.get("id") or "")

    # Artefacto de caminata grabada durante el sueno: 0 kcal de ejercicio (no sumar calorias dormido)
    if walk_artifact == "sleep_overlap_phantom":
        return {
            "id": aid,
            "name": act.get("name") or atype,
            "type": atype,
            "time_hhmm": act.get("time_hhmm") or "",
            "duration_s": dur_s,
            "moving_s": moving_s,
            "recording_s": recording_s,
            "calories": 0,
            "calories_raw": raw_c,
            "met_low": 0,
            "met_high": 0,
            "audit_reason": "sleep_overlap_phantom",
            "stim_affected": False,
            "sex_profile_mismatch": False,
            "regime_ref_kcal": None,
            "regime_gap_kcal": 0.0,
        }

    mlo, mhi = met_ranges.get(atype, (3.5, 6.0))
    stop_s_meta = max(0, recording_s - moving_s)
    stand_net_meta = 0.35 * weight_kg * (stop_s_meta / 3600.0)

    if atype == "Walk":
        # En Walk, Compendium (2,8-3,8 MET) aplica solo al tiempo en movimiento; parado se modela a ~0,35 MET netos.
        met_lo = max(0.0, (mlo - 1.0) * weight_kg * (moving_s / 3600.0)) + stand_net_meta
        met_hi = max(0.0, (mhi - 1.0) * weight_kg * (moving_s / 3600.0)) + stand_net_meta
    else:
        # En WeightTraining (Compendium 02054/02050) y deportes continuos, los MET ya cubren icu_recording_time.
        met_lo = max(0.0, (mlo - 1.0) * weight_kg * (recording_s / 3600.0))
        met_hi = max(0.0, (mhi - 1.0) * weight_kg * (recording_s / 3600.0))

    st_map = _load_stream_map(data_dir, aid) if (data_dir and aid) else {}
    t_arr = st_map.get("time") if isinstance(st_map.get("time"), list) else None
    hr_arr = st_map.get("heartrate") if isinstance(st_map.get("heartrate"), list) else None
    v_arr = st_map.get("velocity_smooth") if isinstance(st_map.get("velocity_smooth"), list) else None
    cad_arr = st_map.get("cadence") if isinstance(st_map.get("cadence"), list) else None

    # Detector simetrico de perfil de sexo opuesto en origen (0,80 * Keytel opuesto): solo alerta (Opcion A), sin sobrescribir.
    sex_profile_mismatch = False
    regime_ref_kcal: int | None = None
    regime_gap_kcal = 0.0
    km_mov_net: float | None = None
    st_stop_s = 0.0
    st_mov_s = 0.0
    if t_arr and hr_arr and len(t_arr) == len(hr_arr) and len(t_arr) >= 2:
        w_src = float(act.get("icu_weight") or weight_kg)
        opp_sex = "female" if sex == "male" else "male"
        k08_own = 0.0
        k08_opp = 0.0
        hr_valid_samples = 0
        has_motion_stream = (
            atype == "Walk"
            and ((v_arr is not None and len(v_arr) == len(t_arr)) or (cad_arr is not None and len(cad_arr) == len(t_arr)))
        )
        if has_motion_stream:
            km_mov_net = 0.0
        for i in range(1, len(t_arr)):
            ti = t_arr[i]
            tp = t_arr[i - 1]
            if not (isinstance(ti, (int, float)) and isinstance(tp, (int, float))):
                continue
            dt = float(ti) - float(tp)
            if not (0.0 < dt <= 5.0):
                continue
            hr = hr_arr[i]
            hr_ok = isinstance(hr, (int, float)) and 30.0 < float(hr) < 240.0
            if hr_ok:
                hr_f = float(hr)
                hr_valid_samples += 1
                k08_own += 0.80 * _keytel_gross_kcal_per_min(hr_f, w_src, age_years, sex) * (dt / 60.0)
                k08_opp += 0.80 * _keytel_gross_kcal_per_min(hr_f, w_src, age_years, opp_sex) * (dt / 60.0)
            if has_motion_stream and km_mov_net is not None:
                stopped = False
                if v_arr is not None and isinstance(v_arr[i], (int, float)):
                    stopped = float(v_arr[i]) <= 0.3
                elif cad_arr is not None and isinstance(cad_arr[i], (int, float)):
                    stopped = float(cad_arr[i]) <= 0.0
                if stopped:
                    st_stop_s += dt
                else:
                    st_mov_s += dt
                    if hr_ok:
                        gross_m = _keytel_gross_kcal_per_min(float(hr), weight_kg, age_years, sex)
                        km_mov_net += max(0.0, gross_m - bmr_per_min) * (dt / 60.0)

        if (
            recording_s >= 60
            and hr_valid_samples >= 30
            and raw_c > 0
            and k08_opp > 5.0
            and k08_own > 5.0
        ):
            err_opp = abs(raw_c - k08_opp) / k08_opp
            ratio_own = raw_c / k08_own
            diverges = (ratio_own <= 0.68) if sex == "male" else (ratio_own >= 1.35)
            if err_opp <= 0.12 and diverges:
                sex_profile_mismatch = True
                regime_ref_kcal = int(round(k08_own))
                regime_gap_kcal = abs(k08_own - raw_c)

    # Saneamiento quirurgico de EAT segun deporte y evidencia disponible
    audit_reason: str | None = None
    if atype == "Walk":
        # ACSM neto caminando: 0,50 kcal/kg/km (0% plano) a 1,40 kcal/kg/km (+10% cuesta)
        acsm_0 = 0.50 * weight_kg * dist_km
        acsm_10 = 1.40 * weight_kg * dist_km
        if walk_artifact == "walk_paused_artifact":
            # Grabacion olvidada/pausada >1 h con <0,6 km/h: no asumir horas "de pie continuo"; solo distancia real + <=15 min de pie.
            capped_stop_s = min(st_stop_s if st_stop_s > 0 else float(recording_s), 900.0)
            stand_cap = 0.35 * weight_kg * (capped_stop_s / 3600.0)
            mov_base = (
                min(max(km_mov_net, acsm_0), acsm_10)
                if (km_mov_net is not None and dist_m >= 50.0)
                else (0.5 * (acsm_0 + acsm_10) if dist_m >= 50.0 else 0.0)
            )
            c_est = mov_base + stand_cap
            met_lo = acsm_0
            met_hi = acsm_10 + stand_cap
            base_reason = "walk_paused_artifact"
        elif km_mov_net is not None and (st_mov_s + st_stop_s) >= 30.0:
            stand_net = 0.35 * weight_kg * (st_stop_s / 3600.0)
            if dist_m >= 50.0:
                c_est = min(max(km_mov_net, acsm_0), acsm_10) + stand_net
            else:
                c_est = min(max(km_mov_net + stand_net, met_lo), met_hi)
            base_reason = "walk_stopped_filtered"
        else:
            raw_mov_prop = (raw_c * (moving_s / max(1.0, float(recording_s)))) if raw_c > 0 else None
            if dist_m >= 50.0:
                mov_est = (
                    min(max(raw_mov_prop, acsm_0), acsm_10)
                    if raw_mov_prop is not None
                    else 0.5 * (acsm_0 + acsm_10)
                )
                c_est = mov_est + stand_net_meta
            else:
                c_est = (
                    min(max(raw_mov_prop + stand_net_meta, met_lo), met_hi)
                    if raw_mov_prop is not None
                    else 0.5 * (met_lo + met_hi)
                )
            base_reason = "walk_fallback_bounded"
        if stim_affected and c_est > met_hi:
            c_est = met_hi
            base_reason = "walk_stim_cap"
        audited_c = int(round(c_est))
        if audited_c != raw_c:
            audit_reason = base_reason
    elif atype == "WeightTraining":
        if stim_affected and raw_c > 0:
            audited_c = int(round(0.5 * (met_lo + met_hi)))
            audit_reason = "stim_met_mid"
        elif raw_c > met_hi and met_hi > 0:
            # Guardia 1: solo tope superior en techo Compendium 2024 (6,0 MET bruto = 5,0 MET neto); nunca subir sesiones suaves.
            audited_c = int(round(met_hi))
            audit_reason = "met_ceiling_cap"
        else:
            audited_c = raw_c
    else:
        if stim_affected and raw_c > met_hi and met_hi > 0:
            audited_c = int(round(met_hi))
            audit_reason = "stim_met_cap"
        else:
            audited_c = raw_c

    return {
        "id": aid,
        "name": act.get("name") or atype,
        "type": atype,
        "time_hhmm": act.get("time_hhmm") or "",
        "duration_s": dur_s,
        "moving_s": moving_s,
        "recording_s": recording_s,
        "calories": audited_c,
        "calories_raw": raw_c,
        "met_low": int(round(met_lo)),
        "met_high": int(round(met_hi)),
        "audit_reason": audit_reason,
        "stim_affected": stim_affected,
        "sex_profile_mismatch": sex_profile_mismatch,
        "regime_ref_kcal": regime_ref_kcal,
        "regime_gap_kcal": round(regime_gap_kcal, 1),
    }


def _build_energy_and_load(
    daily_series: list[dict[str, Any]],
    activities: list[dict[str, Any]],
    algorithm_audit: dict[str, Any],
    profile: dict[str, Any],
    *,
    data_dir: Path | None = None,
    today_str: str | None = None,
    latest_watch_dt: datetime | None = None,
) -> dict[str, Any]:
    """Calcula EWMA aguda/cronica (Williams 2017), sRPE (Foster 2001) y TDEE con presupuesto 24 h + EAT auditado + TEF."""
    w = float(profile.get("weight_kg") or 75.0)
    h = float(profile.get("height_cm") or 175.0)
    sex = str(profile.get("sex") or "male")
    birth_date = profile.get("birth_date")
    age_fallback = int(profile.get("age_years") or 25)
    creatine_g = float(profile.get("creatine_daily_g") or 0.0)
    bmi = round(w / ((h / 100.0) ** 2), 1) if h > 0 else None
    prot_lo = int(round(w * 1.6))
    prot_hi = int(round(w * 2.0))
    # Hidratacion orientativa (~35 ml/kg + 0,4 L extra con creatina >=3 g/dia; Kreider 2017 ISSN)
    water_goal_l = round(w * 0.035 + (0.4 if creatine_g >= 3.0 else 0.0), 1)
    # Coste NETO por paso caminando (Hall et al. 2004 / Loftin et al. 2010: ~0,00040 kcal/kg/paso; BMR ya cubre 24 h)
    kcal_per_step = round(0.00040 * w, 4)

    load_algo = next((a for a in (algorithm_audit.get("algorithms") or []) if a.get("id") == "load"), {})
    cmp_by_id = {str(x["id"]): x for x in (load_algo.get("activities") or []) if x.get("id")}

    acts_by_day: dict[str, list[dict[str, Any]]] = {}
    for a in activities:
        ad = a.get("date")
        if ad:
            acts_by_day.setdefault(ad, []).append(a)

    # TRIMP diario y calendario continuo (sin saltos por dias faltantes) para EWMA 7d/28d (Williams et al. 2017, BJSM)
    trimp_by_day: dict[str, float] = {}
    parsed_dates: list[date] = []
    daily_by_date: dict[str, dict[str, Any]] = {}
    walk_artifacts_by_id: dict[str, str] = {}
    for d in daily_series:
        dk = d.get("date")
        if not dk:
            continue
        daily_by_date[dk] = d
        try:
            parsed_dates.append(date.fromisoformat(dk))
        except ValueError:
            continue
        t_sum = 0.0
        for a in acts_by_day.get(dk, []):
            aid_s = str(a.get("id") or "")
            art = a.get("artifact")
            if art:
                walk_artifacts_by_id[aid_s] = art
                # Excluir artefactos de grabacion abierta del TRIMP/EWMA diario
                continue
            cm = cmp_by_id.get(aid_s, {})
            b_val = cm.get("banister_real_m")
            t_sum += (
                float(b_val)
                if isinstance(b_val, (int, float)) and b_val > 0.0
                else float(a.get("trimp") or a.get("load") or 0.0)
            )
        trimp_by_day[dk] = round(t_sum, 1)

    lam_a = 2.0 / (7.0 + 1.0)   # 0.25
    lam_c = 2.0 / (28.0 + 1.0)  # ~0.06897
    ewma_by_day: dict[str, dict[str, Any]] = {}
    if parsed_dates:
        d_cur = min(parsed_dates)
        d_end = max(parsed_dates)
        e_a = 0.0
        e_c = 0.0
        t_n = 0
        while d_cur <= d_end:
            dk = d_cur.isoformat()
            t_val = trimp_by_day.get(dk, 0.0)
            if t_n == 0 and t_val <= 0.0:
                ewma_by_day[dk] = {
                    "acute": 0.0,
                    "chronic": 0.0,
                    "ratio": None,
                    "cal_days": 0,
                }
            else:
                t_n += 1
                e_a = t_val * lam_a + (1.0 - lam_a) * e_a
                e_c = t_val * lam_c + (1.0 - lam_c) * e_c
                # Normalizacion de sesgo de inicializacion en cero: E_hat = E_t / (1 - (1 - lambda)^t)
                a_hat = e_a / (1.0 - (1.0 - lam_a) ** t_n)
                c_hat = e_c / (1.0 - (1.0 - lam_c) ** t_n)
                ratio = round(a_hat / c_hat, 2) if c_hat >= 5.0 else None
                ewma_by_day[dk] = {
                    "acute": round(a_hat, 1),
                    "chronic": round(c_hat, 1),
                    "ratio": ratio,
                    "cal_days": t_n,
                }
            d_cur += timedelta(days=1)

    recent_7_trimps = [trimp_by_day.get(d["date"], 0.0) for d in daily_series[-7:] if d.get("date")]
    trimp_7d_avg = round(sum(recent_7_trimps) / len(recent_7_trimps), 1) if recent_7_trimps else 0.0

    # Rangos MET del Compendium 2024 (Herrmann/Ainsworth 2024)
    met_ranges: dict[str, tuple[float, float]] = {
        "WeightTraining": (3.5, 6.0),
        "Walk": (2.8, 3.8),
        "Hike": (4.5, 6.5),
        "Run": (7.0, 10.5),
        "VirtualRun": (6.5, 9.5),
        "Ride": (4.0, 8.0),
        "VirtualRide": (4.0, 8.0),
        "Swim": (5.5, 8.5),
    }

    by_day: dict[str, dict[str, Any]] = {}
    for d in daily_series:
        dk = d.get("date")
        if not dk:
            continue
        try:
            ref_d = date.fromisoformat(dk)
        except ValueError:
            ref_d = datetime.now().astimezone().date()
        age_d = _age_on_date(birth_date, ref_d) or age_fallback
        bmr_kcal = int(round(10.0 * w + 6.25 * h - 5.0 * age_d + (5.0 if sex == "male" else -161.0)))
        bmr_per_min = bmr_kcal / 1440.0

        prev_cal_str = (ref_d - timedelta(days=1)).isoformat()
        j = d.get("journal") if isinstance(d.get("journal"), dict) else {}
        prev_row = daily_by_date.get(prev_cal_str, {})
        prev_j = prev_row.get("journal") if isinstance(prev_row.get("journal"), dict) else {}
        stim_info_today = _classify_stimulant_formula(str(j.get("preworkout") or ""), str(j.get("notes") or ""))
        stim_info_prev = _classify_stimulant_formula(str(prev_j.get("preworkout") or ""), str(prev_j.get("notes") or ""))
        stim_today = stim_info_today["is_multi_stim"]
        stim_prev = stim_info_prev["is_multi_stim"]
        pre_min_today = _hhmm_to_minutes(j.get("preworkout_time"))

        day_acts = acts_by_day.get(dk, [])
        eat_sessions: list[dict[str, Any]] = []
        eat_kcal = 0
        eat_raw_kcal = 0
        eat_met_lo = 0.0
        eat_met_hi = 0.0
        steps_in_workouts_est = 0
        total_workout_min = 0.0
        total_wkt_rec_s = 0
        has_strength_today = False
        any_stim_affected = False
        any_sex_mismatch = False
        regime_gap_total = 0.0
        regime_ref_total = 0

        for a in day_acts:
            atype = str(a.get("type") or "Workout")
            if atype == "WeightTraining":
                has_strength_today = True
            act_min = _hhmm_to_minutes(a.get("time_hhmm"))
            # Guardia 2: aplicar confusor multi-estimulante solo a sesiones posteriores a la toma (-15 min tolerancia).
            stim_affected = bool(
                stim_today
                and (pre_min_today is None or act_min is None or act_min >= pre_min_today - 15)
            )
            w_art = walk_artifacts_by_id.get(str(a.get("id") or ""))
            sess = _audit_activity_eat(
                a,
                weight_kg=w,
                age_years=age_d,
                sex=sex,
                bmr_per_min=bmr_per_min,
                met_ranges=met_ranges,
                stim_affected=stim_affected,
                data_dir=data_dir,
                walk_artifact=w_art,
            )
            eat_sessions.append(sess)
            eat_kcal += sess["calories"]
            eat_raw_kcal += sess["calories_raw"]
            eat_met_lo += sess["met_low"]
            eat_met_hi += sess["met_high"]
            # Artefactos fantasma no restan tiempo despierto no-ambulatorio ni pasos reales del dia
            if w_art == "sleep_overlap_phantom":
                continue
            if w_art == "walk_paused_artifact":
                dist_a = float(a.get("distance_m") or 0.0)
                steps_in_workouts_est += int(round(dist_a / 0.75)) if dist_a > 0 else 0
                total_wkt_rec_s += min(sess["recording_s"], 900)
                continue
            total_workout_min += sess["recording_s"] / 60.0
            total_wkt_rec_s += sess["recording_s"]
            if sess["stim_affected"]:
                any_stim_affected = True
            if sess["sex_profile_mismatch"]:
                any_sex_mismatch = True
                regime_gap_total += sess["regime_gap_kcal"]
                regime_ref_total += sess["regime_ref_kcal"] or sess["calories_raw"]
            else:
                regime_ref_total += sess["calories"]

            # Evitar doble conteo de pasos en sesiones de trote o caminata usando cadence_spm real
            if atype in ("Run", "VirtualRun", "Walk", "Hike"):
                cad_spm = _safe_num(a.get("cadence_spm"))
                spm_total = cad_spm or (155.0 if "Run" in atype else 105.0)
                steps_in_workouts_est += int(round((sess["moving_s"] / 60.0) * spm_total))

        steps_total = int(d.get("steps") or 0)
        steps_neat_net = max(0, steps_total - steps_in_workouts_est)
        neat_steps_kcal = int(round(steps_neat_net * kcal_per_step))

        # Presupuesto estricto de 24 h (Black 1996; Levine 2002):
        # - Sueno: -5 % sobre BMR/h (~0,95 MET); fallback 7,5 h si no hay registro
        # - Horas despierto no-ambulatorias: +15 % sobre BMR/h (~75 % sentado + 25 % pie/aseo, sin doble conteo de pasos/entreno)
        sl_min_raw = d.get("sleep_net_min")
        has_sleep = isinstance(sl_min_raw, (int, float)) and float(sl_min_raw) > 0
        sleep_h = (float(sl_min_raw) / 60.0) if has_sleep else 7.5
        wkt_rec_h = total_wkt_rec_s / 3600.0
        walk_neat_h = (steps_neat_net / 100.0) / 60.0
        awake_nonamb_h = max(0.0, 24.0 - sleep_h - wkt_rec_h - walk_neat_h)
        bmr_h = bmr_kcal / 24.0
        neat_postural_kcal = max(0, int(round(0.15 * bmr_h * awake_nonamb_h - 0.05 * bmr_h * sleep_h)))

        # Efecto termico de los alimentos (Westerterp 2004): 10 % de ingesta si existe; /0,90 bajo equilibrio estimado
        kcal_in = j.get("kcal_intake")
        pre_tef = bmr_kcal + neat_postural_kcal + neat_steps_kcal + eat_kcal
        if isinstance(kcal_in, (int, float)) and float(kcal_in) >= 0.0:
            tef_kcal = int(round(0.10 * float(kcal_in)))
            tef_source = "intake"
        else:
            tef_kcal = int(round(pre_tef / 0.90 - pre_tef))
            tef_source = "equilibrium"

        tdee_kcal = pre_tef + tef_kcal
        pal_est = round(tdee_kcal / max(1, bmr_kcal), 2)

        # Banda de incertidumbre propagada por componente (RSS) con piso minimo >=10 % (Frankenfield 2005)
        err_bmr = 0.10 * bmr_kcal
        err_post = 0.50 * neat_postural_kcal
        err_steps = 0.20 * neat_steps_kcal
        err_tef = 0.25 * tef_kcal
        if eat_kcal > 0 or regime_gap_total > 0:
            err_eat = (
                max(0.25 * eat_kcal, 0.50 * max(0.0, eat_met_hi - eat_met_lo))
                + 0.50 * regime_gap_total
                + (0.15 * eat_kcal if any_stim_affected else 0.0)
            )
        else:
            err_eat = 0.0
        rss_err = math.sqrt(err_bmr**2 + err_post**2 + err_steps**2 + err_tef**2 + err_eat**2)
        tdee_err = max(rss_err, 0.10 * tdee_kcal)
        tdee_err_pct = int(round((tdee_err / max(1, tdee_kcal)) * 100.0))
        tdee_low = int(round(tdee_kcal - tdee_err))
        tdee_high = int(round(tdee_kcal + tdee_err))

        # Dia parcial en curso (hoy): BMR cubre 24 h pero pasos/sesiones llegan hasta el ultimo corte
        is_partial_day = bool(today_str and dk == today_str)
        partial_cutoff_hhmm: str | None = None
        if is_partial_day:
            candidates_hhmm = [str(d.get("watch_snapshot_hhmm") or "")]
            if latest_watch_dt and latest_watch_dt.date().isoformat() == dk:
                candidates_hhmm.append(latest_watch_dt.strftime("%H:%M"))
            for s in eat_sessions:
                if s.get("time_hhmm"):
                    candidates_hhmm.append(str(s["time_hhmm"]))
            valid_hhmm = [x for x in candidates_hhmm if TIME_HHMM_RE.match(x)]
            partial_cutoff_hhmm = max(valid_hhmm) if valid_hhmm else None

        trimp_day = trimp_by_day.get(dk, 0.0)
        trimp_prev = trimp_by_day.get(prev_cal_str, 0.0)
        trimp_2d = round(trimp_day + trimp_prev, 1)

        ew = ewma_by_day.get(dk) or {"acute": trimp_day, "chronic": trimp_day, "ratio": None, "cal_days": 1}
        ew_acute = float(ew["acute"])
        ew_chronic = float(ew["chronic"])
        ew_ratio = ew["ratio"]
        ew_mature = int(ew["cal_days"]) >= 28

        # Mapeo visual de perilla sobre EWMA aguda/cronica (Williams 2017): 1.0 -> 50%, 1.5 -> 75%, >=2.0 -> 100%
        if ew_ratio is not None:
            strain_pct = max(0, min(100, int(round((ew_ratio / 2.0) * 100.0))))
        else:
            strain_pct = max(0, min(100, int(round((ew_acute / 60.0) * 100.0))))

        if ew_ratio is not None:
            if ew_ratio >= 1.5:
                strain_zone = "Pico agudo (arranque)" if not ew_mature else "Pico agudo EWMA"
                strain_level = "alert"
            elif ew_ratio >= 1.2:
                strain_zone = "Carga alta"
                strain_level = "warn"
            elif ew_ratio >= 0.8:
                strain_zone = "Zona productiva"
                strain_level = "ok"
            else:
                strain_zone = "Descarga / reposo"
                strain_level = "info"
        else:
            if strain_pct >= 78:
                strain_zone = "Pico agudo (arranque)"
                strain_level = "alert"
            elif strain_pct >= 58:
                strain_zone = "Carga alta"
                strain_level = "warn"
            elif strain_pct >= 28:
                strain_zone = "Zona productiva"
                strain_level = "ok"
            else:
                strain_zone = "Descarga / reposo"
                strain_level = "info"

        stim_confounder = bool((stim_today and trimp_day > 0) or (stim_prev and trimp_prev > 0))

        # Pista primaria sRPE = minutos x RPE (Foster 2001 / Scott 2016) para fuerza o dias con estimulante
        rpe_val = j.get("rpe")
        srpe_au = int(round(total_workout_min * float(rpe_val))) if (isinstance(rpe_val, (int, float)) and total_workout_min > 0) else None
        srpe_recommended = bool((has_strength_today or stim_today) and total_workout_min > 0)

        ew_tag = (
            f"EWMA aguda {ew_acute} vs crónica {ew_chronic} (ratio {ew_ratio}×"
            + ("" if ew_mature else f"; arranque frío n={ew['cal_days']}<28 d")
            + ")"
            if ew_ratio is not None
            else f"EWMA aguda {ew_acute} TRIMP (arranque frío n={ew['cal_days']}<28 d)"
        )
        if trimp_day == 0 and trimp_prev > 0:
            plain_base = f"Hoy sin entreno aún; sigues asimilando {trimp_prev} TRIMP de ayer ({ew_tag})."
        elif trimp_day > 0 and trimp_prev > 0:
            plain_base = f"Llevas {trimp_day} TRIMP hoy + {trimp_prev} de ayer ({ew_tag})."
        elif trimp_day > 0:
            plain_base = f"Carga hoy: {trimp_day} TRIMP ({ew_tag})."
        else:
            plain_base = f"Sin carga cardiovascular reciente en 48 h ({ew_tag})."

        srpe_note = (
            f" Carga subjetiva sRPE (Foster 2001): {srpe_au} UA ({int(round(total_workout_min))} min × RPE {rpe_val})."
            if srpe_au is not None
            else (
                " Registra RPE (1–10) para calcular sRPE (más fiable que FC en pesas o con estimulantes; Foster 2001 / Scott 2016)."
                if srpe_recommended
                else ""
            )
        )
        if stim_today and trimp_day > 0:
            stim_note = (
                " ⚠ Multi-estimulante hoy (cafeína alta + yohimbina/TeaCrine; Barnes 2022 / He 2017) "
                "eleva el pulso y sesga las kcal* crudas del reloj."
            )
        elif stim_prev and trimp_prev > 0:
            stim_note = (
                " ⚠ El TRIMP de ayer lleva sesgo multi-estimulante; hoy (>20 h) la teacrina residual "
                "no altera significativamente la FC (Taylor 2016)."
            )
        else:
            stim_note = ""
        strain_plain = f"{plain_base}{srpe_note}{stim_note}"

        prot_in = j.get("protein_g")
        water_in = j.get("water_l")
        last_meal = j.get("last_meal_time") or ""
        creatine_taken_today = j.get("creatine_taken")
        balance_kcal = (int(kcal_in) - tdee_kcal) if isinstance(kcal_in, (int, float)) else None

        cr_bit = ""
        if creatine_g >= 3.0:
            sep_bit = (
                " Separa la toma de creatina varias horas del pre-entreno alto en cafeína (Elosegui 2022)."
                if stim_today or _is_caffeine_intake(str(j.get("preworkout") or ""))
                else ""
            )
            cr_bit = (
                f" Creatina basal {creatine_g:g} g/día (Kreider 2017 ISSN): no es estimulante ni otorga bono automático de recuperación "
                f"(Northeast & Clifford 2021; Doma 2022); apunta a ≥{water_goal_l} L de agua (+0,5–1,5 kg agua intracelular).{sep_bit}"
            )

        eat_stim_warning = (
            f"⚠ Reloj reportó {eat_raw_kcal} kcal* bajo multi-estimulante; EAT auditado a {eat_kcal} kcal "
            f"(ref. Compendium 2024: ~{int(round(eat_met_lo))}–{int(round(eat_met_hi))} kcal)."
            if any_stim_affected and eat_raw_kcal > 0
            else None
        )

        eat_audit_notes: list[str] = []
        if eat_stim_warning:
            eat_audit_notes.append(eat_stim_warning)
        elif eat_raw_kcal > 0 and eat_kcal != eat_raw_kcal:
            reasons = {s["audit_reason"] for s in eat_sessions if s.get("audit_reason")}
            parts_r: list[str] = []
            if "sleep_overlap_phantom" in reasons:
                parts_r.append("grabación Walk solapada con sueño descartada (0 kcal / 0 TRIMP)")
            if "walk_paused_artifact" in reasons:
                parts_r.append("caminata pausada >1 h acotada a distancia real")
            if "walk_stopped_filtered" in reasons or "walk_fallback_bounded" in reasons:
                parts_r.append("minutos detenidos sin pausar filtrados en caminata")
            if "met_ceiling_cap" in reasons:
                parts_r.append("tope techo Compendium 2024 en fuerza (6,0 MET)")
            why_txt = f" ({'; '.join(parts_r)})" if parts_r else ""
            eat_audit_notes.append(
                f"EAT auditado: {eat_kcal} kcal vs {eat_raw_kcal} kcal* crudas del reloj{why_txt}."
            )
        if any_sex_mismatch:
            eat_audit_notes.append(
                f"⚠ Posible perfil de sexo opuesto en origen (Intervals/Zepp): el archivo trae {eat_raw_kcal} kcal* "
                f"(ref. perfil local ~{regime_ref_total} kcal); no sobrescrito, incertidumbre RSS ampliada."
            )

        if balance_kcal is not None:
            if is_partial_day:
                cut_bit = f" hasta las {partial_cutoff_hhmm}" if partial_cutoff_hhmm else ""
                nutri_fb = (
                    f"Ingesta {int(kcal_in)} kcal ({'+' if balance_kcal >= 0 else ''}{balance_kcal} kcal vs TDEE provisional "
                    f"— día en curso{cut_bit}, espera el cierre del día para evaluar déficit/superávit).{cr_bit}"
                )
            elif balance_kcal < -500:
                nutri_fb = f"Ingesta {int(kcal_in)} kcal ({balance_kcal} kcal vs TDEE estimado): déficit marcado; vigila proteína ({prot_lo}–{prot_hi} g).{cr_bit}"
            elif balance_kcal > 450:
                nutri_fb = f"Ingesta {int(kcal_in)} kcal (+{balance_kcal} kcal vs TDEE estimado): superávit energético.{cr_bit}"
            else:
                nutri_fb = f"Ingesta {int(kcal_in)} kcal ({'+' if balance_kcal >= 0 else ''}{balance_kcal} kcal vs TDEE): balance controlado.{cr_bit}"
        else:
            nutri_fb = f"Meta orientativa: proteína {prot_lo}–{prot_hi} g/día · agua ≥{water_goal_l} L.{cr_bit}"

        by_day[dk] = {
            "date": dk,
            "age_years": age_d,
            "bmr_kcal": bmr_kcal,
            "sleep_h_used": round(sleep_h, 2),
            "sleep_assumed": not has_sleep,
            "awake_nonamb_h": round(awake_nonamb_h, 2),
            "neat_postural_kcal": neat_postural_kcal,
            "steps_total": steps_total,
            "steps_in_workouts_est": steps_in_workouts_est,
            "steps_neat_net": steps_neat_net,
            "kcal_per_step": kcal_per_step,
            "neat_kcal": neat_steps_kcal,
            "eat_kcal": eat_kcal,
            "eat_raw_kcal": eat_raw_kcal,
            "eat_met_ref_low": int(round(eat_met_lo)) if eat_sessions else None,
            "eat_met_ref_high": int(round(eat_met_hi)) if eat_sessions else None,
            "eat_stim_warning": eat_stim_warning,
            "eat_audit_notes": eat_audit_notes,
            "sex_profile_mismatch": any_sex_mismatch,
            "eat_sessions": eat_sessions,
            "tef_kcal": tef_kcal,
            "tef_source": tef_source,
            "tdee_kcal": tdee_kcal,
            "tdee_low_kcal": tdee_low,
            "tdee_high_kcal": tdee_high,
            "tdee_err_pct": tdee_err_pct,
            "pal_est": pal_est,
            "is_partial_day": is_partial_day,
            "partial_cutoff_hhmm": partial_cutoff_hhmm,
            "watch_active_cal": d.get("watch_calories"),
            "trimp_day": trimp_day,
            "trimp_prev": trimp_prev,
            "trimp_2d": trimp_2d,
            "trimp_7d_avg": trimp_7d_avg,
            "ewma_acute": ew_acute,
            "ewma_chronic": ew_chronic,
            "ewma_ratio": ew_ratio,
            "ewma_mature": ew_mature,
            "srpe_au": srpe_au,
            "srpe_recommended": srpe_recommended,
            "strain_pct": strain_pct,
            "strain_zone": strain_zone,
            "strain_level": strain_level,
            "stimulant_hr_confounder": stim_confounder,
            "strain_plain_explanation": strain_plain,
            "nutrition": {
                "kcal_intake": kcal_in,
                "protein_g": prot_in,
                "water_l": water_in,
                "last_meal_time": last_meal,
                "creatine_taken": creatine_taken_today,
                "balance_kcal": balance_kcal,
                "water_goal_l": water_goal_l,
                "creatine_daily_g": creatine_g,
                "feedback": nutri_fb,
            },
        }

    return {
        "athlete_profile": {
            **profile,
            "bmi": bmi,
            "protein_goal_lo_g": prot_lo,
            "protein_goal_hi_g": prot_hi,
            "water_goal_l": water_goal_l,
            "kcal_per_step": kcal_per_step,
        },
        "caveat": (
            "[límite científico] Carga: EWMA 7d/28d (Williams et al. 2017, BJSM; arranque en frío si n<28 d; ACWR no predice lesión de forma causal, Impellizzeri et al. 2020, IJSPP) "
            "+ sRPE (Foster 2001 / Scott 2016). Calorías (presupuesto 24 h): BMR Mifflin-St Jeor (1990, ±10 % Frankenfield 2005) + actividad base despierto/sueño (~0,15×BMR/h no-ambulatorio, −0,05×BMR/h sueño; Black 1996 / Levine 2002) "
            "+ pasos netos (~0,00040 kcal/kg/paso; Hall 2004 / Loftin 2010) + EAT auditado (filtra paradas en Walk con banda ACSM 0–10 % y tope Compendium 2024 6,0 MET en fuerza; error wearable 27–93 %, Shcherbina 2017 / O'Driscoll 2020 BJSM) "
            "+ TEF (~10 % ingesta o equilibrio; Westerterp 2004). Banda propagada por RSS (piso ≥10 %); pasos intra-gym en fuerza (~20–45 kcal) no descontados sin serie por minuto. "
            "Creatina 5 g/día (Kreider 2017; Northeast & Clifford 2021; Doma 2022) no añade bono automático de recuperación."
        ),
        "by_day": by_day,
    }


def _nap_minutes(sleep_obj: Any) -> int | None:
    """Minutos de siesta de ese dia; None si el reloj no envio la lista (no se sabe si hubo).

    Intervals.icu solo trae la noche, asi que sumar la siesta no la cuenta dos veces. Las que empiezan antes
    de las 00:00 son del dia anterior y las que pisan la noche ya estan en ella.
    """
    naps = sleep_obj.get("naps") if isinstance(sleep_obj, dict) else None
    if not isinstance(naps, list):
        return None
    info = sleep_obj.get("info") if isinstance(sleep_obj.get("info"), dict) else {}
    night_start, night_end = _safe_int(info.get("startTime")), _safe_int(info.get("endTime"))
    total = 0
    for nap in naps:
        if not isinstance(nap, dict):
            continue
        start, stop = _safe_int(nap.get("start")), _safe_int(nap.get("stop"))
        length = _safe_int(nap.get("length"))
        if start is None or stop is None or not length or not 0 < length <= stop - start + 1 or start < 1440:
            continue
        if night_start is not None and night_end is not None and start < night_end and stop > night_start:
            continue
        total += length
    return total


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


HR_ANCHOR_MIN_MINUTES = 8  # minutos de entreno necesarios para comparar dos curvas de pulso
HR_ANCHOR_MIN_SD = 4.0  # sin subidas y bajadas de pulso, cualquier corrimiento encaja
HR_ANCHOR_MAX_ERROR = 4.0  # lpm de diferencia media tolerada en el mejor encaje
HR_ANCHOR_MIN_MARGIN = 1.5  # lpm que debe empeorar cualquier otro corrimiento a mas de 3 min
NIGHT_HR_MAX_SPREAD = 1.0  # lpm que puede cambiar la media nocturna segun la hora supuesta


def _workout_hr_by_minute(data_dir: Path, activities: list[dict[str, Any]], day_str: str) -> list[dict[int, float]]:
    """Pulso medio por minuto del dia en cada entreno con stream: es la referencia con hora exacta."""
    out: list[dict[int, float]] = []
    midnight = datetime.fromisoformat(day_str)
    for act in activities:
        if not act.get("has_stream"):
            continue
        try:
            start = datetime.fromisoformat(str(act.get("start_local") or "")).replace(tzinfo=None)
        except ValueError:
            continue
        stream = _load_stream_map(data_dir, str(act.get("id") or ""))
        by_min: dict[int, list[float]] = {}
        first_s = (start - midnight).total_seconds()
        for sec, hr in zip(stream.get("time") or [], stream.get("heartrate") or []):
            if isinstance(sec, (int, float)) and isinstance(hr, (int, float)) and hr > 0:
                minute = int((first_s + sec) // 60)
                if 0 <= minute < 1440:
                    by_min.setdefault(minute, []).append(float(hr))
        means = {m: sum(v) / len(v) for m, v in by_min.items() if len(v) > 20}
        if len(means) >= HR_ANCHOR_MIN_MINUTES and _stdev(list(means.values())) >= HR_ANCHOR_MIN_SD:
            out.append(means)
    return out


def _stdev(vals: list[float]) -> float:
    mean = sum(vals) / len(vals)
    return math.sqrt(sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)) if len(vals) > 1 else 0.0


def _hr_time_anchors(
    arr: list[int], missing: int, workouts: list[dict[int, float]], peak: tuple[int, int] | None
) -> list[tuple[int, int]]:
    """Pares (posicion, minutos omitidos hasta ahi): entrenos encajados en la serie y pico del dia con hora."""
    found: list[tuple[int, int, int]] = []
    for means in workouts:
        errors: dict[int, float] = {}
        for shift in range(0, missing + 1):
            diffs = [abs(arr[m - shift] - hr) for m, hr in means.items() if 0 <= m - shift < len(arr)]
            if len(diffs) >= max(HR_ANCHOR_MIN_MINUTES, 0.8 * len(means)):
                errors[shift] = sum(diffs) / len(diffs)
        if not errors:
            continue
        best = min(errors, key=errors.__getitem__)
        rivals = [e for s, e in errors.items() if abs(s - best) > 3]
        if errors[best] > HR_ANCHOR_MAX_ERROR or (rivals and min(rivals) - errors[best] < HR_ANCHOR_MIN_MARGIN):
            continue
        found.append((min(means) - best, max(means) - best, best))
    if peak is not None:
        # El reloj guarda la hora exacta de su pulso maximo; solo sirve si ese valor sale en un unico momento.
        hits = [pos for pos, hr in enumerate(arr) if hr == peak[0]]
        if hits and hits[-1] - hits[0] <= 2 and 0 <= peak[1] - hits[0] <= missing:
            found.append((hits[0], hits[-1], peak[1] - hits[0]))
    anchors: list[tuple[int, int]] = [(0, 0)]
    for first, last, shift in sorted(found):
        # Los minutos omitidos solo pueden acumularse: un encaje que los reduzca es falso.
        if first > anchors[-1][0] and shift >= anchors[-1][1]:
            anchors.extend([(first, shift), (last, shift)])
    anchors.append((max(len(arr), anchors[-1][0] + 1), missing))
    return anchors


def _hr_clock(
    arr: list[int], missing: int | None, workouts: list[dict[int, float]], peak: tuple[int, int] | None = None
) -> tuple[list[int], list[int]]:
    """Minuto del dia de cada lectura y su error maximo posible.

    heart_rate.today omite minutos sin dejar hueco. Entre dos puntos conocidos los omitidos se
    reparten por igual, porque no se sabe donde faltan; el error es la distancia al peor caso.
    """
    miss = max(0, missing or 0)
    anchors = _hr_time_anchors(arr, miss, workouts, peak) if miss > 2 else [(0, 0), (max(1, len(arr)), miss)]
    clock: list[int] = []
    error: list[int] = []
    seg = 0
    for pos in range(len(arr)):
        while seg < len(anchors) - 2 and pos >= anchors[seg + 1][0]:
            seg += 1
        (p0, s0), (p1, s1) = anchors[seg], anchors[seg + 1]
        shift = s0 + (s1 - s0) * (pos - p0) / (p1 - p0)
        clock.append(int(round(pos + shift)))
        error.append(math.ceil(max(shift - s0, s1 - shift)))
    return clock, error


def _asleep_minutes(sleep_parsed: dict[str, Any]) -> set[int]:
    """Minutos del dia en que el reloj te dio por dormido (sin los despertares)."""
    lo, hi = max(0, int(sleep_parsed["start_rel_min"])), int(sleep_parsed["end_rel_min"])
    awake = {
        m
        for st in sleep_parsed.get("raw_stages") or []
        if st["stage"] == "wake"
        for m in range(st["start_rel"], st["stop_rel"] + 1)
    }
    return {m for m in range(lo, hi) if m not in awake}


def _audit_hr_today(
    hr_obj: Any,
    snap_dt: datetime | None,
    sleep_parsed: dict[str, Any] | None,
    workouts: list[dict[int, float]] | None = None,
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
        if mx_dt is not None and (snap_dt is None or mx_dt.date() == snap_dt.date()):
            api_max_min = mx_dt.hour * 60 + mx_dt.minute
            if api_max_val is not None:
                hits = [idx for idx, v in enumerate(clean_arr) if v == api_max_val]
                if hits:
                    nearest = min(hits, key=lambda idx: abs(idx - api_max_min))
                    api_max_shift = api_max_min - nearest

    aligned = missing is not None and abs(missing) <= 2 and (api_max_shift is None or abs(api_max_shift) <= 2)

    peak = (api_max_val, api_max_min) if api_max_val is not None and api_max_min is not None else None
    clock, clock_err = _hr_clock(clean_arr, missing, workouts or [], peak)
    # Si hay mas lecturas que minutos transcurridos, la serie no es de este envio y su hora no se conoce.
    clock_known = missing is not None and missing >= -2

    sleep_hr: dict[str, Any] | None = None
    night_hr_points: list[list[float]] = []
    if sleep_parsed and sleep_parsed.get("start_rel_min") is not None and sleep_parsed.get("end_rel_min") is not None:
        asleep = _asleep_minutes(sleep_parsed)
        lo, hi = max(0, int(sleep_parsed["start_rel_min"])), int(sleep_parsed["end_rel_min"])
        night = [pos for pos, m in enumerate(clock) if lo <= m < hi]
        seg = [clean_arr[pos] for pos in night if clock[pos] in asleep]
        if len(seg) > 10:
            s_sorted = sorted(seg)
            half = len(seg) // 2
            err = max(clock_err[pos] for pos in night)
            # Cuanto cambiaria la media si la hora real estuviera en cualquiera de los extremos posibles.
            means = []
            for off in {round(err * k / 6) for k in range(-6, 7)}:
                alt = [clean_arr[pos] for pos, m in enumerate(clock) if m + off in asleep]
                if alt:
                    means.append(sum(alt) / len(alt))
            spread = round(max(means) - min(means), 1)
            coverage = len(seg) / max(1, len(asleep))
            sleep_hr = {
                "samples": len(seg),
                "mean": round(sum(seg) / len(seg), 1),
                "min": s_sorted[0],
                "max": s_sorted[-1],
                "p10": s_sorted[len(s_sorted) // 10],
                "p90": s_sorted[(9 * len(s_sorted)) // 10],
                "first_half_mean": round(sum(seg[:half]) / half, 1),
                "second_half_mean": round(sum(seg[half:]) / (len(seg) - half), 1),
                "time_error_min": err,
                "mean_spread": spread,
                "reliable_alignment": clock_known and spread <= NIGHT_HR_MAX_SPREAD and 0.8 <= coverage <= 1.2,
            }
            # Curva nocturna compacta cada 2 min para grafica multimodal unificada
            pairs: dict[int, list[int]] = {}
            for pos in night:
                pairs.setdefault(clock[pos] // 2 * 2, []).append(clean_arr[pos])
            night_hr_points = [[m, round(sum(v) / len(v), 1)] for m, v in sorted(pairs.items())]

    # Serie muestreada cada 5 min para grafica compacta (y min/max por bloque)
    blocks: dict[int, list[int]] = {}
    for pos, m in enumerate(clock):
        blocks.setdefault(m // 5 * 5, []).append(clean_arr[pos])
    binned = [
        {"min_idx": m, "mean": round(sum(v) / len(v), 1), "min": min(v), "max": max(v)}
        for m, v in sorted(blocks.items())
    ]

    return {
        "len": len(clean_arr),
        "expected_min": expected,
        "missing_min": missing,
        "aligned": aligned,
        "time_error_min": max(clock_err) if clock_err and clock_known else None,
        "api_max_val": api_max_val,
        "api_max_min": api_max_min,
        "api_max_shift": api_max_shift,
        "sleep_hr": sleep_hr,
        "night_hr_points": night_hr_points,
        "binned_5m": binned,
    }


def _rolling_7d(daily_series: list[dict[str, Any]], day_str: str) -> dict[str, Any]:
    """Medias de los 7 dias de calendario que terminan en day_str (el sueno es solo el de la noche)."""
    first = _days_before(day_str, 6)
    rows = [d for d in daily_series if first <= d["date"] <= day_str]
    sleep, rhr, hrv = ([d[k] for d in rows if d[k]] for k in ("sleep_net_min", "rhr", "hrv_rmssd"))
    return {
        "sleep_avg_min": round(sum(sleep) / len(sleep)) if sleep else None,
        "sleep_nights": len(sleep),
        "rhr_avg": round(sum(rhr) / len(rhr), 1) if rhr else None,
        "hrv_avg": round(sum(hrv) / len(hrv), 1) if hrv else None,
        "hrv_nights": len(hrv),
        "load_total": round(sum(d["training_load"] for d in rows), 1),
    }


def build_overview(data_dir: Path, now: datetime | None = None) -> dict[str, Any]:
    """Construye la vista completa local (sin GPS) de todos los archivos en data_dir."""
    now = now or datetime.now().astimezone()
    today_str = now.date().isoformat()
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
        prev_tuple = latest_snap_by_day.get(day_str)
        merged_payload = _merge_day_watch_payload(prev_tuple[1] if prev_tuple else None, payload)
        latest_snap_by_day[day_str] = (dt_obj, merged_payload, spath.name)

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
                    s21_00 = None
                    if isinstance(lwh, list) and len(lwh) >= (idx + 1) * 24:
                        chunk = lwh[idx * 24 : (idx + 1) * 24]
                        valid_h = sum(1 for x in chunk if isinstance(x, (int, float)) and x > 0)
                        late_vals = [float(x) for x in chunk[21:24] if isinstance(x, (int, float)) and x > 0]
                        if late_vals:
                            s21_00 = round(sum(late_vals) / len(late_vals), 1)
                    prev = stress_by_day.get(d_key)
                    if avg_v is not None and avg_v > 0:
                        if prev is None or (valid_h or 0) >= (prev.get("valid_hours") or 0):
                            stress_by_day[d_key] = {
                                "avg": avg_v,
                                "valid_hours": valid_h,
                                "evening_21_00": s21_00,
                            }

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
        moving_s = _safe_int(act.get("moving_time")) or 0
        elapsed_s = _safe_int(act.get("elapsed_time")) or moving_s
        rec_raw = _safe_int(act.get("icu_recording_time"))
        recording_s = max(moving_s, rec_raw) if (rec_raw and rec_raw > 0) else (moving_s or elapsed_s)
        dur_s = moving_s or elapsed_s
        dist_m = _safe_num(act.get("distance")) or 0.0
        avg_spd = _safe_num(act.get("average_speed"))
        pace_s_km = round(1000.0 / avg_spd) if avg_spd and avg_spd > 0.3 else None
        load = _safe_num(act.get("icu_training_load")) or _safe_num(act.get("hr_load")) or 0.0
        raw_cad = _safe_num(act.get("average_cadence"))
        cadence_spm = (
            round(raw_cad * 2.0, 1)
            if (raw_cad is not None and 0.0 < raw_cad < 120.0)
            else (round(raw_cad, 1) if (raw_cad is not None and raw_cad >= 120.0) else None)
        )
        item = {
            "id": aid,
            "date": day_key,
            "start_local": start_local,
            "time_hhmm": start_local[11:16] if len(start_local) >= 16 else "",
            "type": str(act.get("type") or "Workout"),
            "name": str(act.get("name") or act.get("type") or "Entrenamiento"),
            "duration_s": dur_s,
            "moving_s": moving_s,
            "elapsed_s": elapsed_s,
            "recording_s": recording_s,
            "distance_m": round(dist_m, 1),
            "pace_s_km": pace_s_km,
            "hr_avg": _safe_int(act.get("average_heartrate")),
            "hr_max": _safe_int(act.get("max_heartrate")),
            "cadence_spm": cadence_spm,
            "calories": _safe_int(act.get("calories")),
            "icu_weight": _safe_num(act.get("icu_weight")),
            "load": round(load, 1),
            "trimp": round(_safe_num(act.get("trimp")) or 0.0, 1) if _safe_num(act.get("trimp")) else None,
            "has_stream": aid in avail_streams,
            # Grabacion falsa (se completa abajo, cuando se conoce la ventana de sueno del dia).
            "artifact": None,
        }
        # "type" conserva lo que dijo el reloj; "cross_type" es lo que de verdad se hizo.
        item["walk_like"] = _is_walk_like_run(item, data_dir)
        item["cross_type"] = (
            item["type"] if not item["walk_like"] else ("VirtualWalk" if item["type"] == "VirtualRun" else "Walk")
        )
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
    # Hoy siempre tiene su fila, aunque no haya llegado nada: si falta, el ultimo dia con datos pasaria por hoy.
    if all_days and today_str not in all_days:
        all_days = sorted([*all_days, today_str])

    daily_series: list[dict[str, Any]] = []
    watch_days_detail: dict[str, dict[str, Any]] = {}

    for d_str in all_days:
        wrow = wellness_by_day.get(d_str, {})
        snap_tuple = latest_snap_by_day.get(d_str)
        snap_dt = snap_tuple[0] if snap_tuple else None
        snap_pl = snap_tuple[1] if snap_tuple else None
        snap_file = snap_tuple[2] if snap_tuple else None

        sleep_watch = _extract_sleep_from_watch(snap_pl.get("sleep"), d_str) if snap_pl else None
        hr_audit = (
            _audit_hr_today(
                snap_pl.get("heart_rate"),
                snap_dt,
                sleep_watch,
                _workout_hr_by_minute(data_dir, activities_by_day.get(d_str, []), d_str),
            )
            if snap_pl
            else None
        )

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

        nap_min = _nap_minutes(snap_pl.get("sleep")) if snap_pl else None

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
        watch_calories = (
            _safe_int(snap_pl.get("daily", {}).get("calories"))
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
                vals = sorted(pt["spo2"] for pt in pts)
                n_v = len(vals)
                mid_i = n_v // 2
                med_v = float(vals[mid_i]) if n_v % 2 == 1 else round((vals[mid_i - 1] + vals[mid_i]) / 2.0, 1)
                p05_v = float(vals[max(0, int(0.05 * (n_v - 1)))])
                lt90_sub = [pt for pt in pts if pt["spo2"] < 90]
                lt90_pairs = sum(
                    1
                    for i in range(1, len(lt90_sub))
                    if lt90_sub[i]["ts"] - lt90_sub[i - 1]["ts"] <= 900
                )
                spo2_sleep = {
                    "count": n_v,
                    "min": vals[0],
                    "max": vals[-1],
                    "mean": round(sum(vals) / n_v, 1),
                    "median": med_v,
                    "p05": p05_v,
                    "lt94": sum(1 for v in vals if v < 94),
                    "lt90": len(lt90_sub),
                    "lt90_clustered_pairs": lt90_pairs,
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
        for a in day_acts:
            a["artifact"] = _detect_recording_artifact(
                a,
                sleep_watch["start_rel_min"] if sleep_watch else None,
                sleep_watch["end_rel_min"] if sleep_watch else None,
            )
        load_sum = round(sum(a["load"] for a in day_acts if not a["artifact"]), 1)
        st_info = stress_by_day.get(d_str, {})

        entry = {
            "date": d_str,
            "sleep_net_min": sleep_net_min,
            "sleep_total_min": sleep_watch["total_min"] if sleep_watch else sleep_net_min,
            "nap_min": nap_min,
            "sleep_with_naps_min": sleep_net_min + (nap_min or 0) if sleep_net_min else None,
            "sleep_score": sleep_score,
            "sleep_source": sleep_source,
            "sleep_start": sleep_watch["start_hhmm"] if sleep_watch else None,
            "sleep_end": sleep_watch["end_hhmm"] if sleep_watch else None,
            "sleep_start_rel_min": sleep_watch["start_rel_min"] if sleep_watch else None,
            "sleep_end_rel_min": sleep_watch["end_rel_min"] if sleep_watch else None,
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
            "stress_21_00_mean": st_info.get("evening_21_00"),
            "pai_daily": pai_by_day.get(d_str),
            "spo2_sleep": spo2_sleep,
            "sleep_hr": hr_audit.get("sleep_hr") if hr_audit else None,
            "hr_aligned": hr_audit.get("aligned") if hr_audit else None,
            "hr_missing_min": hr_audit.get("missing_min") if hr_audit else None,
            "hr_time_error_min": hr_audit.get("time_error_min") if hr_audit else None,
            "activities_count": len(day_acts),
            "training_load": load_sum,
            "ctl": round(_safe_num(wrow.get("ctl")) or 0.0, 2) if wrow else None,
            "atl": round(_safe_num(wrow.get("atl")) or 0.0, 2) if wrow else None,
            "has_watch_snapshot": snap_pl is not None,
            "watch_calories": watch_calories,
            "watch_snapshot_hhmm": snap_dt.strftime("%H:%M") if snap_dt else None,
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
                "text": "El HRV (rMSSD) de hoy aun no baja de Intervals.icu; pulsa 'Sincronizar' si ya sincronizaste Zepp en tu iPhone.",
            }
        )

    latest_watch_day = sorted(watch_days_detail.keys())[-1] if watch_days_detail else None
    if latest_watch_day:
        lh = watch_days_detail[latest_watch_day].get("hr_audit") or {}
        if lh and not lh.get("aligned") and (lh.get("missing_min") or 0) > 0:
            alerts.append(
                {
                    "level": "info",
                    "code": "hr_today_shifted",
                    "text": f"El reloj omitió {lh['missing_min']} min de pulso el {latest_watch_day}. La hora de la curva se corrigió con un error de hasta {lh['time_error_min']} min.",
                }
            )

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
    # Cada dia lleva su propia media: al mirar un dia pasado no vale la de hoy.
    rolling_7d_by_day = {d["date"]: _rolling_7d(daily_series, d["date"]) for d in daily_series}

    sleep_diagnostics = _build_sleep_diagnostics(daily_series, watch_days_detail)
    # Las grabaciones falsas siguen visibles en la lista, pero no cuentan en ningun calculo.
    activities_valid = [a for a in activities_clean if not a["artifact"]]
    agent_audit = load_agent_audit(data_dir)
    # Los dias con sintomas no describen tu normalidad: no entran en ningun rango personal.
    sick_days = set(_symptom_states(daily_series))
    algorithm_audit = build_algorithm_audit(
        data_dir,
        daily_series,
        activities_valid,
        device_summary,
        latest_pl,
        spo2_series,
        sick_days,
    )
    cross_analysis = _build_cross_analysis(daily_series, activities_valid, algorithm_audit, sick_days)
    for wt in cross_analysis["by_workout_type"]:
        wt["excluded_sessions"] = sum(
            1 for a in activities_clean if a["artifact"] and a["cross_type"] == wt["type"]
        )
    # Inyectar alertas cronobiologicas (Leota <4 h y Gardiner cafeina) en sleep_regularity
    sl_algo = next(
        (a for a in (algorithm_audit.get("algorithms") or []) if a.get("id") == "sleep_regularity"),
        None,
    )
    if isinstance(sl_algo, dict):
        late_al = cross_analysis.get("late_exercise_alerts") or []
        caf_al = cross_analysis.get("caffeine_alerts") or []
        sl_algo.setdefault("stats", {})["late_exercise_alerts"] = late_al
        sl_algo.setdefault("stats", {})["caffeine_alerts"] = caf_al
        if late_al:
            la0 = late_al[0]
            sl_algo.setdefault("audit_checks", []).insert(
                0,
                f"[medido · Leota et al., Nat. Commun. abr 2025] Ejercicio intenso <4 h antes de dormir ({la0['date']} fin {la0['act_end_hhmm']} → sueño {la0['sleep_start_hhmm']}, brecha {la0['gap_label']}): {la0['measured_impact']}. {la0['study_bias']}",
            )
        if caf_al:
            ca0 = caf_al[0]
            sl_algo.setdefault("audit_checks", []).insert(
                1 if late_al else 0,
                f"[medido · Gardiner et al., Sleep Med. Rev. 2023] {ca0['summary']}",
            )
    executive_verdict = _build_executive_verdict(
        daily_series,
        device_summary,
        sync_summary,
        sleep_diagnostics,
        cross_analysis,
        algorithm_audit,
        today_str,
    )
    local_synthesis = _build_local_synthesis(
        daily_series, device_summary, sync_summary, activities_valid, executive_verdict
    )
    athlete_profile = load_athlete_profile(data_dir)
    energy_and_load = _build_energy_and_load(
        daily_series,
        activities_clean,
        algorithm_audit,
        athlete_profile,
        data_dir=data_dir,
        today_str=today_str,
        latest_watch_dt=latest_watch_dt,
    )

    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "data_version": compute_data_version(data_dir),
        "today": today_str,
        "device": device_summary,
        "sync_status": sync_summary,
        "rolling_7d": rolling_7d_by_day.get(today_str) or _rolling_7d([], today_str),
        "rolling_7d_by_day": rolling_7d_by_day,
        "executive_verdict": executive_verdict,
        "energy_and_load": energy_and_load,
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
        "symptom_options": [{"key": k, "label": label} for k, (label, _) in SYMPTOMS.items()],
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

        def _eval_ppg_stage(val: float, lo: float, hi: float) -> str:
            """Las fases opticas PPG nunca disparan alerta roja ('alert'): solo ok / info / warn suave."""
            if val < lo:
                return "warn"
            if val > hi:
                return "info"
            return "ok"

        d_row = day_lookup.get(d_str, {})
        meters = [
            {
                "id": "total",
                "label": "Sueño neto [medido]",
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
                "meaning": "Duración total dormido (alta fiabilidad en wearables; sensibilidad sueño/vigilia >90 % frente a PSG). La regularidad lun–vie importa tanto como el total.",
            },
            {
                "id": "deep",
                "label": "Sueño profundo (N3)*",
                "value": deep_pct,
                "unit": "%",
                "display": f"{deep_pct} % ({deep_m} m)",
                "scale_min": 0.0,
                "scale_max": 35.0,
                "ref_min": 13.0,
                "ref_max": 23.0,
                "ref_label": "13–23 % (orientativo PSG)",
                "status": _eval_ppg_stage(deep_pct, 13.0, 23.0),
                "color": "indigo",
                "meaning": "Estimación óptica* (PPG+acelerómetro). En validaciones multi-dispositivo (Miller 2022, Sensors; Schyvens 2024/2025), 4 fases cae a 50–75 % (κ=0,20–0,53) y NO existe validación PSG publicada del Amazfit Bip 6.",
            },
            {
                "id": "rem",
                "label": "Sueño REM*",
                "value": rem_pct,
                "unit": "%",
                "display": f"{rem_pct} % ({rem_m} m)",
                "scale_min": 0.0,
                "scale_max": 35.0,
                "ref_min": 20.0,
                "ref_max": 25.0,
                "ref_label": "20–25 % (orientativo PSG)",
                "status": _eval_ppg_stage(rem_pct, 20.0, 25.0),
                "color": "violet",
                "meaning": "Estimación óptica* (PPG+acelerómetro). Precisión 4 fases 50–75 % (κ=0,20–0,53; especificidad vigilia 29–52 %; Miller 2022; Schyvens 2024/2025). Sin PSG publicada del Bip 6; en pruebas N=1 (The Quantified Scientist), REM y vigilia son lo más impreciso.",
            },
            {
                "id": "light",
                "label": "Sueño ligero (N1/N2)*",
                "value": light_pct,
                "unit": "%",
                "display": f"{light_pct} % ({light_m} m)",
                "scale_min": 25.0,
                "scale_max": 80.0,
                "ref_min": 45.0,
                "ref_max": 55.0,
                "ref_label": "45–55 % (orientativo PSG)",
                "status": _eval_ppg_stage(light_pct, 45.0, 55.0),
                "color": "sky",
                "meaning": "Estimación óptica* de transición. Un porcentaje elevado en relojes de muñeca suele reflejar confusión de PPG con REM o microdespertares, no necesariamente mal descanso.",
            },
            {
                "id": "wake",
                "label": "Despierto nocturno*",
                "value": wake_pct,
                "unit": "%",
                "display": f"{wake_pct} % ({wake_m} m)",
                "scale_min": 0.0,
                "scale_max": 20.0,
                "ref_min": 0.0,
                "ref_max": 10.0,
                "ref_label": "< 10 % en cama (orientativo)",
                "status": "warn" if wake_pct > 10.0 else "ok",
                "color": "emerald",
                "meaning": "La especificidad de vigilia nocturna en wearables ópticos es limitada (29–52 % vs PSG; Miller 2022). Contrasta siempre con cómo te sentiste al despertar.",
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
        "caveat": "Rangos orientativos de polisomnografía (PSG). El Amazfit Bip 6 estima fases con BioTracker 6.0 PPG + acelerómetro (sin validación PSG publicada; en wearables la precisión en 4 fases es 50–75 %, κ=0,20–0,53). Anti-ortosomnia (Baron et al., JCSM 2017): no persigas porcentajes diarios perfectos; prioriza horarios regulares y cómo te sientes al despertar.",
        "anti_orthosomnia_note": "Anti-ortosomnia (Baron et al., JCSM 2017): las fases ópticas diarias tienen amplio margen de error; úsalas solo como tendencia gruesa y nunca dejes que un porcentaje de REM/Profundo te genere ansiedad nocturna.",
        "by_day": by_day,
    }


def _build_local_synthesis(
    daily_series: list[dict[str, Any]],
    device: dict[str, Any],
    sync_status: dict[str, Any],
    activities: list[dict[str, Any]],
    verdict: dict[str, Any],
) -> dict[str, Any]:
    """Contraste determinista local que cruza todas las senales registradas.

    El titular y el nivel salen del veredicto de Hoy, para no dar dos consejos distintos el mismo dia.
    """
    cards: list[dict[str, str]] = []
    valid_sleep = [d for d in daily_series if d.get("sleep_net_min")]
    valid_rhr = [d for d in daily_series if d.get("rhr")]
    valid_hrv = [d for d in daily_series if d.get("hrv_rmssd")]
    valid_spo2 = [d for d in daily_series if d.get("spo2_sleep")]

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
        rec_h = _recent_recovery_hours(device, sync_status) or 0

        if rhr_delta >= 3 and (prev_load >= 35 or rec_h >= 40):
            lvl = "warn"
            txt = f"rHR subió +{rhr_delta} bpm ({prev_r['rhr']} → {latest_r['rhr']} bpm) tras carga {prev_load} ayer (reloj estima {rec_h} h de rec.*). Compara contra la noche previa; el consejo de Hoy usa tu base de varios días."
        elif rhr_delta >= 4:
            lvl = "warn"
            txt = f"rHR subió +{rhr_delta} bpm ({prev_r['rhr']} → {latest_r['rhr']} bpm) sin carga extrema registrada; revisa sueño, hidratación o estimulantes."
        else:
            lvl = "ok"
            old = "" if latest_r is daily_series[-1] else f" el {latest_r['date']}"
            txt = f"rHR en {latest_r['rhr']} bpm{old} ({'+' if rhr_delta > 0 else ''}{rhr_delta} vs noche previa). "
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

    return {
        "status_level": verdict["status_level"],
        "headline": f"Entreno: {verdict['status_label']}. Sueño: {verdict['sleep']['label']}.",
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
    "VirtualWalk": "Caminata en banda",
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
    sick_days: set[str],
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

    # Diferencia del pulso en reposo con tu base personal: la misma base, con el mismo minimo de dias, que el
    # indice de entreno. Sin esa base no hay diferencia que dar.
    rhr_delta_by_day: dict[str, int | None] = {}
    rhr_baseline_by_day: dict[str, float | None] = {}
    rhr_high_by_day: dict[str, bool] = {}
    for d in daily_series:
        sig = _body_signals(daily_series, d["date"], sick_days)["rhr"]
        known = sig["dev"] is not None
        rhr_baseline_by_day[d["date"]] = round(sig["base"][0], 1) if known else None
        rhr_delta_by_day[d["date"]] = int(round(sig["value"] - sig["base"][0])) if known else None
        rhr_high_by_day[d["date"]] = known and sig["dev"] >= 1

    # 1) Matriz dia a dia: Ayer (T-1) -> Noche y Hoy (D)
    t_minus_1_matrix: list[dict[str, Any]] = []
    days_without_night: list[dict[str, Any]] = []  # no se comparan, pero el veredicto necesita saber que hubo la vispera
    for d in daily_series:
        d_str = d["date"]
        has_night = any(d.get(k) is not None for k in ("sleep_net_min", "rhr", "hrv_rmssd", "spo2_sleep"))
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
                    "cross_type": pa["cross_type"],
                    "label_es": WORKOUT_TYPE_LABELS.get(pa["cross_type"], pa["cross_type"]),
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
        prev_acts.sort(
            key=lambda x: (float(x.get("banister_real_m") or 0.0), int(x.get("duration_s") or 0)),
            reverse=True,
        )

        was_running = any(pa["cross_type"] in RUN_TYPES for pa in prev_acts)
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

        if rhr_high_by_day.get(d_str):
            verdict_level = "warn"
            notes_parts.append(f"rHR +{rhr_delta} bpm sobre tu base, más de lo que sueles variar")
        elif rhr_delta is not None:
            notes_parts.append(f"rHR sin subida fuera de lo habitual ({rhr} bpm)")
        elif rhr is not None:
            notes_parts.append(f"rHR {rhr} bpm (aún sin base para comparar)")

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

        (t_minus_1_matrix if has_night else days_without_night).append(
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
                "rhr_baseline": rhr_baseline_by_day.get(d_str),
                "rhr_delta": rhr_delta,
                "rhr_high": rhr_high_by_day.get(d_str, False),
                "sleep_hr_mean": sl_hr.get("mean") if sl_hr else None,
                "sleep_hr_aligned": bool(sl_hr and sl_hr["reliable_alignment"]),
                "hrv_rmssd": d.get("hrv_rmssd"),
                "spo2_min": sp.get("min") if sp else None,
                "spo2_median": sp.get("median") if sp else None,
                "spo2_p05": sp.get("p05") if sp else None,
                "spo2_mean": sp.get("mean") if sp else None,
                "spo2_lt90": sp.get("lt90") if sp else None,
                "spo2_lt90_clustered": sp.get("lt90_clustered_pairs") if sp else None,
                "respiration_available": False,
                "verdict_level": verdict_level,
                "takeaway": " · ".join(notes_parts) + ".",
            }
        )

    # 2) Comparativa agregada: Post-Trote vs Post-Otro ejercicio vs Post-Descanso
    groups_comparison: list[dict[str, Any]] = []
    for g_key, g_label in (
        ("run", "Post-Trote (calle o banda)"),
        ("other", "Post-Pesas / Otros"),
        ("rest", "Post-Descanso (sin sesión T-1)"),
    ):
        rows = [r for r in t_minus_1_matrix if r["prev_category"] == g_key]
        # Con la hora de la curva en duda, la media de la noche puede incluir minutos despierto: no se promedia.
        night_hrs = [r["sleep_hr_mean"] for r in rows if r["sleep_hr_aligned"] and r["sleep_hr_mean"] is not None]
        groups_comparison.append(
            {
                "category": g_key,
                "label": g_label,
                "n": len(rows),
                "low_sample": len(rows) < 5,
                "dates": [r["date"] for r in rows],
                "sleep_avg_min": round(_avg_opt([r["sleep_net_min"] for r in rows]) or 0)
                if any(r["sleep_net_min"] for r in rows)
                else None,
                "deep_pct_avg": _avg_opt([r["deep_pct"] for r in rows]),
                "rhr_avg": _avg_opt([r["rhr"] for r in rows]),
                "rhr_delta_avg": _avg_opt([r["rhr_delta"] for r in rows]),
                "rhr_delta_n": sum(1 for r in rows if r["rhr_delta"] is not None),
                "sleep_hr_avg": _avg_opt(night_hrs),
                "sleep_hr_n": len(night_hrs),
                "hrv_avg": _avg_opt([r["hrv_rmssd"] for r in rows]),
                "spo2_median_avg": _avg_opt([r["spo2_median"] for r in rows]),
                "spo2_p05_avg": _avg_opt([r["spo2_p05"] for r in rows]),
                "spo2_lt90_clustered_total": sum(int(r["spo2_lt90_clustered"] or 0) for r in rows),
                "respiration_available": False,
            }
        )

    # 3) Agregado por tipo de ejercicio <-> FC <-> Banister <-> noche siguiente
    types_seen: list[str] = []
    for preferred in ("Run", "VirtualRun", "WeightTraining", "Swim", "Workout"):
        if any(a["cross_type"] == preferred for a in activities):
            types_seen.append(preferred)
    for a in activities:
        t = a["cross_type"]
        if t not in types_seen:
            types_seen.append(t)

    by_workout_type: list[dict[str, Any]] = []
    for wtype in types_seen:
        grp = [a for a in activities if a["cross_type"] == wtype]
        cmps = [cmp_by_id.get(str(a["id"]), {}) for a in grp]
        tot_real_m = round(sum(float(c.get("banister_real_m") or 0.0) for c in cmps), 1)
        tot_real_f = round(sum(float(c.get("banister_real_f") or 0.0) for c in cmps), 1)
        tot_watch = round(sum(float(c.get("banister_watch_cfg") or 0.0) for c in cmps), 1)
        tot_real_hi = round(sum(float(c.get("banister_real_hi") or 0.0) for c in cmps), 1)
        bias_pct, bias_hi_pct = (
            round((tot_watch - ref) / ref * 100.0, 1) if ref > 0 else None for ref in (tot_real_m, tot_real_hi)
        )
        pahr_vals = [
            float(c["pahr"]["pahr_pct"])
            for c in cmps
            if isinstance(c.get("pahr"), dict) and c["pahr"].get("pahr_pct") is not None
        ]
        pahr_avg = _avg_opt(pahr_vals)
        pahr_any_non_stat = any(
            isinstance(c.get("pahr"), dict) and c["pahr"].get("non_stationary") for c in cmps
        )

        # Cruzar con la noche siguiente (fecha actividad + 1 dia) y detectar dias mixtos (colinealidad)
        next_rows: list[dict[str, Any]] = []
        seen_next_dates: set[str] = set()
        mixed_days: list[str] = []
        for a in grp:
            ad = a.get("date")
            if not ad:
                continue
            same_day_types = {x["cross_type"] for x in acts_by_day.get(ad, [])}
            if len(same_day_types) > 1 and ad not in mixed_days:
                mixed_days.append(ad)
            try:
                nxt = (date.fromisoformat(ad) + timedelta(days=1)).isoformat()
            except ValueError:
                continue
            if nxt in day_by_date and nxt not in seen_next_dates:
                seen_next_dates.add(nxt)
                next_rows.append(day_by_date[nxt])

        next_rhr_deltas = [rhr_delta_by_day.get(nr["date"]) for nr in next_rows]
        next_spo2_meds = [
            nr["spo2_sleep"]["median"]
            for nr in next_rows
            if isinstance(nr.get("spo2_sleep"), dict) and nr["spo2_sleep"].get("median") is not None
        ]
        next_spo2_p05s = [
            nr["spo2_sleep"]["p05"]
            for nr in next_rows
            if isinstance(nr.get("spo2_sleep"), dict) and nr["spo2_sleep"].get("p05") is not None
        ]
        next_spo2_clustered = sum(
            int(nr["spo2_sleep"].get("lt90_clustered_pairs") or 0)
            for nr in next_rows
            if isinstance(nr.get("spo2_sleep"), dict)
        )
        low_sample_warn = (
            f"n={len(next_rows)} (<5 noches): muestra insuficiente para atribuir causalidad."
            if len(next_rows) < 5
            else None
        )
        collinearity_warn = (
            f"Colinealidad en {', '.join(sorted(mixed_days))}: coincidió con otra modalidad el mismo día (evita doble conteo)."
            if mixed_days
            else None
        )
        next_night = {
            "n_nights": len(next_rows),
            "sleep_avg_min": round(_avg_opt([nr.get("sleep_net_min") for nr in next_rows]) or 0)
            if any(nr.get("sleep_net_min") for nr in next_rows)
            else None,
            "rhr_avg": _avg_opt([nr.get("rhr") for nr in next_rows]),
            "rhr_delta_avg": _avg_opt(next_rhr_deltas),
            "rhr_delta_n": sum(1 for x in next_rhr_deltas if x is not None),
            "hrv_avg": _avg_opt([nr.get("hrv_rmssd") for nr in next_rows]),
            "spo2_median_avg": _avg_opt(next_spo2_meds),
            "spo2_p05_avg": _avg_opt(next_spo2_p05s),
            "spo2_lt90_clustered_total": next_spo2_clustered,
        }

        is_running = wtype in RUN_TYPES
        is_strength = wtype == "WeightTraining"
        is_swim = wtype == "Swim"
        hr_avg_m = _avg_opt([a.get("hr_avg") for a in grp])
        hr_max_pk = max([int(a["hr_max"]) for a in grp if a.get("hr_max")] or [0]) or None
        tot_dist = round(sum(float(a.get("distance_m") or 0.0) for a in grp), 1)
        tot_dur = sum(int(a.get("duration_s") or 0) for a in grp)

        if is_running:
            pahr_part = (
                f" · Pa:Hr medio {'+' if (pahr_avg or 0) >= 0 else ''}{pahr_avg} %"
                + (" (no estacionario / sin barómetro)" if pahr_any_non_stat else " (sin barómetro)")
                if pahr_avg is not None
                else ""
            )
            takeaway = (
                f"{len(grp)} sesión(es) ({tot_dist/1000:.2f} km), FC {hr_avg_m or '—'}/{hr_max_pk or '—'} bpm"
                f"{pahr_part}. TRIMP: {watch_bias_text(bias_pct, bias_hi_pct)}."
            )
        elif is_strength:
            takeaway = (
                f"{len(grp)} sesión(es) de fuerza ({tot_dur//60} min). "
                "[límite PPG] En pesas el sensor de muñeca subestima ~−7 a −10+ bpm (Zhang et al., 2020); evalúa también RPE."
            )
        elif is_swim:
            takeaway = (
                f"{len(grp)} sesión(es) de natación ({tot_dur//60} min). "
                "[límite PPG acuático] En agua el sensor óptico presenta errores de 13 a >50 bpm por agua, brazada y vasoconstricción."
            )
        else:
            takeaway = (
                f"{len(grp)} sesión(es) ({tot_dur//60} min), FC {hr_avg_m or '—'}/{hr_max_pk or '—'} bpm, "
                f"TRIMP calibrado {tot_real_m} (PPG en actividad: +30 % error vs reposo; Bent 2020)."
            )
        if collinearity_warn:
            takeaway += f" {collinearity_warn}"
        elif low_sample_warn:
            takeaway += f" {low_sample_warn}"

        by_workout_type.append(
            {
                "type": wtype,
                "label_es": WORKOUT_TYPE_LABELS.get(wtype, wtype),
                "is_running": is_running,
                "ppg_caveat": is_strength or is_swim,
                "ppg_caveat_reason": (
                    "Fuerza PPG (−7 a −10+ bpm)"
                    if is_strength
                    else ("Agua PPG (13 a >50 bpm)" if is_swim else None)
                ),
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
                "watch_bias_hi_pct": bias_hi_pct,
                "pahr_avg": pahr_avg,
                "pahr_non_stationary": pahr_any_non_stat,
                "low_sample_warning": low_sample_warn,
                "mixed_days": sorted(mixed_days),
                "collinearity_warning": collinearity_warn,
                "next_night": next_night,
                "takeaway": takeaway,
            }
        )

    # 4) Regla de las 4 horas (Leota et al., Nature Communications, abril 2025)
    # Precalcular delta de FC media en sueno respecto a la noche fiable anterior
    sleep_hr_delta_by_day: dict[str, float | None] = {}
    prev_shr_val: float | None = None
    for d in daily_series:
        sh = d.get("sleep_hr") if isinstance(d.get("sleep_hr"), dict) else None
        mv = sh.get("mean") if sh and sh["reliable_alignment"] else None
        if isinstance(mv, (int, float)) and mv > 0:
            sleep_hr_delta_by_day[d["date"]] = round(float(mv) - prev_shr_val, 1) if prev_shr_val is not None else None
            prev_shr_val = float(mv)
        else:
            sleep_hr_delta_by_day[d["date"]] = None

    def _sleep_start_dt_for_night_ending(night_date_str: str) -> datetime | None:
        nd = day_by_date.get(night_date_str)
        if not nd:
            return None
        s_rel = nd.get("sleep_start_rel_min")
        if not isinstance(s_rel, (int, float)):
            return None
        try:
            d0 = date.fromisoformat(night_date_str)
            return datetime(d0.year, d0.month, d0.day, 0, 0) + timedelta(minutes=float(s_rel))
        except ValueError:
            return None

    late_exercise_alerts: list[dict[str, Any]] = []
    for a in activities:
        load_v = float(a.get("load") or 0.0)
        hr_mx = int(a.get("hr_max") or 0)
        hr_av = int(a.get("hr_avg") or 0)
        mov_s = int(a.get("moving_s") or a.get("duration_s") or 0)
        elap_s = int(a.get("elapsed_s") or a.get("duration_s") or 0)
        if not (load_v >= 20.0 or hr_mx >= 165 or (mov_s >= 1200 and hr_av >= 140)):
            continue
        start_str = str(a.get("start_local") or "")
        if len(start_str) < 16:
            continue
        try:
            start_dt = datetime.fromisoformat(start_str[:19])
        except ValueError:
            continue
        act_end_dt = start_dt + timedelta(seconds=elap_s)
        try:
            # Si la actividad empieza de madrugada (00:00-05:59), pertenece a la noche que termina ese mismo dia.
            night_date_str = (
                start_dt.date().isoformat()
                if start_dt.hour < 6
                else (start_dt.date() + timedelta(days=1)).isoformat()
            )
        except ValueError:
            continue
        sleep_start_dt = _sleep_start_dt_for_night_ending(night_date_str)
        if sleep_start_dt is None:
            continue
        gap_sec = (sleep_start_dt - act_end_dt).total_seconds()
        gap_hours = round(gap_sec / 3600.0, 2)
        if 0.0 <= gap_hours < 4.0:
            gap_min = int(round(gap_sec / 60.0))
            gap_label = f"{gap_min // 60}h {gap_min % 60:02d}m"
            nd = day_by_date.get(night_date_str, {})
            act_day_row = day_by_date.get(start_dt.date().isoformat(), {})
            rhr_d = rhr_delta_by_day.get(night_date_str)
            night_hr = nd.get("sleep_hr") if isinstance(nd.get("sleep_hr"), dict) else {}
            shr_m = night_hr.get("mean")
            shr_ok = bool(night_hr.get("reliable_alignment"))
            shr_d = sleep_hr_delta_by_day.get(night_date_str)
            st_21_00 = act_day_row.get("stress_21_00_mean")
            hrv_v = nd.get("hrv_rmssd")

            imp_parts: list[str] = []
            if rhr_d is not None:
                imp_parts.append(f"ΔrHR {'+' if rhr_d > 0 else ''}{rhr_d} bpm")
            if shr_m is not None:
                d_s = f" ({'+' if shr_d > 0 else ''}{shr_d} vs la noche fiable anterior)" if shr_d is not None else ""
                imp_parts.append(f"FC sueño {shr_m} bpm{d_s}" if shr_ok else f"FC sueño ≈{shr_m} bpm (hora dudosa)")
            if st_21_00 is not None:
                imp_parts.append(f"estrés 21–00 h: {st_21_00}*")
            if hrv_v is not None:
                imp_parts.append(f"HRV {hrv_v} ms")
            else:
                imp_parts.append("HRV pendiente")

            late_exercise_alerts.append(
                {
                    "activity_id": a["id"],
                    "date": start_dt.date().isoformat(),
                    "night_date": night_date_str,
                    "activity_name": a["name"],
                    "activity_type": a["type"],
                    "act_end_hhmm": act_end_dt.strftime("%H:%M"),
                    "sleep_start_hhmm": sleep_start_dt.strftime("%H:%M"),
                    "gap_min": gap_min,
                    "gap_hours": gap_hours,
                    "gap_label": gap_label,
                    "rhr_delta": rhr_d,
                    "sleep_hr_mean": shr_m,
                    "sleep_hr_delta": shr_d,
                    "sleep_hr_reliable": shr_ok,
                    "stress_21_00_mean": st_21_00,
                    "hrv_rmssd": hrv_v,
                    "measured_impact": " · ".join(imp_parts),
                    "study_ref": "Leota et al., Nature Communications (abril 2025)",
                    "study_bias": "Sesgo del estudio: cohorte observacional WHOOP (N=14.689) con métrica propietaria 'strain'; asociación observacional, no causalidad absoluta.",
                }
            )

    # 5) Regla Cafeína / Pre-entreno (Gardiner et al., Sleep Medicine Reviews 2023, 24 estudios)
    caffeine_alerts: list[dict[str, Any]] = []
    latest_series_date = daily_series[-1]["date"] if daily_series else None
    for d in daily_series:
        j = d.get("journal")
        if not isinstance(j, dict):
            continue
        pre_txt = str(j.get("preworkout") or "").strip()
        pre_time = str(j.get("preworkout_time") or "").strip()
        pre_notes = str(j.get("notes") or "").strip()
        if not TIME_HHMM_RE.match(pre_time) or not _is_caffeine_intake(pre_txt):
            continue
        stim_cls = _classify_stimulant_formula(pre_txt, pre_notes)
        is_multi_stim = stim_cls["is_multi_stim"]
        is_saw = stim_cls["is_psychotic_saw"]
        has_teacrine = stim_cls["has_teacrine"]
        has_yohimbine = stim_cls["has_yohimbine"]
        half_scoop = stim_cls["half_scoop"]
        try:
            d_day = date.fromisoformat(d["date"])
            hh, mm = (int(x) for x in pre_time.split(":"))
            intake_dt = datetime(d_day.year, d_day.month, d_day.day, hh, mm)
            night_date_str = d_day.isoformat() if hh < 6 else (d_day + timedelta(days=1)).isoformat()
        except ValueError:
            continue
        sleep_start_dt = _sleep_start_dt_for_night_ending(night_date_str)
        if sleep_start_dt is None:
            # Aviso preventivo para hoy antes de dormir si se registró ingesta de cafeína/pre-entreno.
            if d["date"] == latest_series_date:
                cut_coffee_dt = intake_dt + timedelta(hours=8.8)
                cut_high_dt = intake_dt + timedelta(hours=13.2)
                cut_coffee = cut_coffee_dt.strftime("%H:%M") + (
                    " (+1d)" if cut_coffee_dt.date() > intake_dt.date() else ""
                )
                cut_high = cut_high_dt.strftime("%H:%M") + (
                    " (+1d)" if cut_high_dt.date() > intake_dt.date() else ""
                )
                if is_multi_stim or intake_dt.hour >= 13:
                    prev_lvl = "warn"
                elif intake_dt.hour >= 9:
                    prev_lvl = "info"
                else:
                    prev_lvl = "ok"
                blend_note = (
                    " Psychotic SAW (proprietary blend ~4,27 g sin mg públicos de TeaCrine/yohimbina; He 2017 / Barnes 2022): evita estimulantes por 24 h."
                    if is_saw
                    else (
                        " Multi-estimulante (TeaCrine t½ 16,5–26,1 h potenciada por cafeína, He et al. 2017; yohimbina eleva FC): evita estimulantes hoy."
                        if is_multi_stim
                        else ""
                    )
                )
                caffeine_alerts.append(
                    {
                        "date": d["date"],
                        "night_date": night_date_str,
                        "preworkout": pre_txt,
                        "preworkout_time": pre_time,
                        "sleep_start_hhmm": None,
                        "gap_hours": None,
                        "preventive": True,
                        "multi_stim": is_multi_stim,
                        "severe_sleep_delay": False,
                        "badge_label": f"Ingesta {pre_time} · corte ≥{cut_coffee} (café) / ≥{cut_high} (alto)",
                        "level": prev_lvl,
                        "threshold_note": f"Preventivo hoy: ≥8,8 h ({cut_coffee}) café ~107 mg · ≥13,2 h ({cut_high}) dosis alta ~217,5 mg",
                        "summary": (
                            f"{d['date']} {pre_time} ({pre_txt}): "
                            f"margen de referencia Gardiner et al. (2023, 24 estudios): ≥8,8 h (desde {cut_coffee}, café ~107 mg) y ≥13,2 h (desde {cut_high}, ~217,5 mg).{blend_note}"
                        ),
                    }
                )
            continue
        gap_h = round((sleep_start_dt - intake_dt).total_seconds() / 3600.0, 2)
        if gap_h < 0 or gap_h > 24:
            continue
        night_row = day_by_date.get(night_date_str, {})
        night_sleep_min = night_row.get("sleep_net_min")
        short_sleep_night = isinstance(night_sleep_min, (int, float)) and night_sleep_min < 420
        severe_delay = 2 <= sleep_start_dt.hour < 8
        multi_cutoff = 13.2 if half_scoop else 16.0

        if is_multi_stim:
            if severe_delay and (intake_dt.hour >= 10 or short_sleep_night):
                lvl = "warn"
                threshold_note = (
                    f"retraso severo de sueño ({sleep_start_dt.strftime('%H:%M')}) tras multi-estimulante"
                    + (" (proprietary blend sin mg públicos de TeaCrine/yohimbina)" if is_saw else "")
                    + ": brecha larga por latencia, no por toma temprana"
                )
            elif gap_h < multi_cutoff:
                lvl = "warn"
                threshold_note = (
                    f"< {multi_cutoff:.1f} h para multi-estimulante"
                    + (" (½ scoop)" if half_scoop else " (1 scoop · >300 mg / TeaCrine t½ 16,5–26,1 h)")
                )
            else:
                lvl = "info"
                threshold_note = f"≥ {multi_cutoff:.1f} h tras multi-estimulante (vigilar carry-over de TeaCrine 16,5–26,1 h)"
        else:
            if gap_h < 8.8:
                lvl = "warn"
                threshold_note = "< 8,8 h (referencia café ~107 mg)"
            elif gap_h < 13.2:
                lvl = "info"
                threshold_note = "< 13,2 h (referencia dosis alta ~217,5 mg)"
            elif severe_delay and intake_dt.hour >= 14:
                lvl = "info"
                threshold_note = (
                    f"inicio tardío ({sleep_start_dt.strftime('%H:%M')}) tras cafeína ≥14:00 "
                    "(correlación observacional, no causalidad confirmada)"
                )
            else:
                lvl = "ok"
                threshold_note = "≥ 13,2 h (ventana amplia)"

        carry_parts: list[str] = []
        if is_saw:
            carry_parts.append(
                "Psychotic SAW es proprietary blend (~4,27 g sin mg públicos de TeaCrine/yohimbina)."
            )
        if has_teacrine:
            carry_parts.append(
                "He et al. (2017, J. Caffeine Res.): la cafeína eleva Cmax y AUC de TeaCrine (t½ 16,5–26,1 h) sin cambiar t½; posibles restos activos al día siguiente → evita estimulantes."
            )
        if has_yohimbine:
            carry_parts.append(
                "Barnes et al. (2022, IJERPH): yohimbina HCl aguda eleva significativamente FC y catecolaminas en esfuerzo."
            )
        carry_txt = (" " + " ".join(carry_parts)) if carry_parts else ""

        caffeine_alerts.append(
            {
                "date": d["date"],
                "night_date": night_date_str,
                "preworkout": pre_txt,
                "preworkout_time": pre_time,
                "sleep_start_hhmm": sleep_start_dt.strftime("%H:%M"),
                "gap_hours": gap_h,
                "preventive": False,
                "multi_stim": is_multi_stim,
                "severe_sleep_delay": severe_delay,
                "badge_label": (
                    f"Sueño tardío {sleep_start_dt.strftime('%H:%M')} ({gap_h:.1f} h tras multi-est.)"
                    if (severe_delay and is_multi_stim)
                    else f"{gap_h:.1f} h antes de dormir"
                ),
                "level": lvl,
                "threshold_note": threshold_note,
                "summary": (
                    f"{d['date']} {pre_time} ({pre_txt}) → sueño {sleep_start_dt.strftime('%H:%M')} "
                    f"(brecha {gap_h:.1f} h · {threshold_note}). Gardiner 2023 (24 estudios): "
                    f"−45 min sueño total, −11,4 min profundo, −7 % eficiencia.{carry_txt}"
                ),
            }
        )

    # 6) Foco especial en el último trote sustancial (trote real >=10 min o >=1 km; fallback al más reciente)
    run_acts = [a for a in activities if a["cross_type"] in RUN_TYPES]
    latest_run = next(
        (
            a
            for a in run_acts
            if (a.get("duration_s") or 0) >= 600 or (a.get("distance_m") or 0.0) >= 1000.0
        ),
        run_acts[0] if run_acts else None,
    )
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
        pahr_non_stat = bool(pahr_obj.get("non_stationary")) if pahr_obj else False
        pahr_walk_pct = pahr_obj.get("walk_pct") if pahr_obj else None
        pahr_caveat = pahr_obj.get("caveat_short") if pahr_obj else "sin barómetro ni GPS"
        late_match = next((x for x in late_exercise_alerts if x["activity_id"] == latest_run["id"]), None)

        dist_km = round((latest_run.get("distance_m") or 0.0) / 1000.0, 2)
        verdict_parts = [
            f"[medido] Último trote ({latest_run['date']} · {dist_km} km, FC {latest_run['hr_avg']}/{latest_run['hr_max']} bpm): "
            f"[algoritmo validado] TRIMP calibrado {rcmp.get('banister_real_m', '—')} vs {rcmp.get('banister_watch_cfg', '—')} del reloj"
        ]
        if pahr_val is not None:
            verdict_parts.append(
                f"Pa:Hr {'+' if pahr_val >= 0 else ''}{pahr_val} % [límite: {pahr_caveat}]"
            )
        if late_match:
            verdict_parts.append(
                f"Regla <4 h (Leota 2025): fin {late_match['act_end_hhmm']} → sueño {late_match['sleep_start_hhmm']} (brecha {late_match['gap_label']})"
            )
        if next_day_row:
            r_txt = (
                f"Noche siguiente ({next_day_row['date']}): sueño {next_day_row['sleep_net_min'] // 60}h {next_day_row['sleep_net_min'] % 60:02d}m"
                if next_day_row.get("sleep_net_min")
                else f"Noche siguiente ({next_day_row['date']})"
            )
            if next_day_row.get("rhr") is not None:
                dlt = next_day_row.get("rhr_delta")
                r_txt += f", rHR {next_day_row['rhr']} bpm" + (f" ({'+' if dlt > 0 else ''}{dlt} vs tu base)" if dlt is not None else "")
            if next_day_row.get("spo2_median") is not None:
                r_txt += f", SpO₂ med {next_day_row['spo2_median']}% / p05 {next_day_row['spo2_p05']}% ({next_day_row['spo2_lt90_clustered'] or 0} pares <90 %)"
            r_txt += ", respiración null."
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
            "watch_bias_hi_pct": rcmp.get("watch_bias_hi_pct"),
            "pahr_pct": pahr_val,
            "pahr_non_stationary": pahr_non_stat,
            "pahr_walk_pct": pahr_walk_pct,
            "pahr_caveat": pahr_caveat,
            "late_exercise_alert": late_match,
            "next_night": next_day_row,
            "summary": " · ".join(verdict_parts),
        }

    return {
        "by_workout_type": by_workout_type,
        "t_minus_1_matrix": list(reversed(t_minus_1_matrix)),  # más reciente primero
        "days_without_night": days_without_night,
        "groups_comparison": groups_comparison,
        "late_exercise_alerts": late_exercise_alerts,
        "caffeine_alerts": caffeine_alerts,
        "running_focus": running_focus,
        "respiration_note": "La frecuencia respiratoria nocturna figura como null en Intervals.icu y no la expone la API actual de BioSync en el Amazfit Bip 6.",
    }


# Criterios decididos localmente, no validados clinicamente.
# Historial: 7 dias con dato propio dentro de los ultimos 14 (uno viejo no sirve para compararse).
MIN_HISTORY_DAYS = 7
HISTORY_WINDOW_DAYS = 14
SLEEP_WINDOW_DAYS = 7
MIN_WEEK_NIGHTS = 5
SHORT_NIGHT_MIN = 360
VERY_SHORT_NIGHT_MIN = 240
MAX_SHORT_NIGHTS = 3
# Por encima de 4 h y de 6 h el tope sube poco a poco durante 30 min en vez de desaparecer de golpe. Margen decidido
# el 2026-12-28: en 6 relojes de muneca (Schyvens 2025, n=62) el sueno total sale de media entre 6 y 40 min de mas
# frente a polisomnografia. En el Bip 6 no esta medido.
SLEEP_MARGIN_MIN = 30
# Topes del indice: 73 impide el verde (>=74) y 54 obliga a descansar (<55).
MAX_SCORE = 95
MIN_GREEN = 74
MAX_EASY = 73
MAX_REST = 54
# Desviacion combinada (en veces tu variacion normal) desde la que el consejo cambia. Criterio propio, sin validar.
STRAIN_EASY = 1.5
STRAIN_REST = 2.5
# Una senal sola muy desviada pide un dia suave; "descansa" exige que la otra apunte al mismo lado.
SINGLE_SIGNAL_EASY = 2.0
SECOND_SIGNAL_DEV = 0.5


def _days_before(day_str: str, days: int) -> str:
    return (date.fromisoformat(day_str) - timedelta(days=days)).isoformat()


def _fmt_hours(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60:02d}m"


def _shortness(minutes: int, limit: int) -> float:
    """1 en el limite o por debajo; baja poco a poco hasta 0 a SLEEP_MARGIN_MIN por encima."""
    return max(0.0, min(1.0, (limit + SLEEP_MARGIN_MIN - minutes) / SLEEP_MARGIN_MIN))


def _sleep_pressure(today_min: int | None, week_mins: list[int]) -> float:
    """Cuanto limita el sueno el indice: 0 nada, 1 justo en el limite (4 h hoy, o 6 h con otras 2 noches cortas).

    week_mins son las horas de los 7 dias, incluido hoy. Quien decide el ambar es _build_executive_verdict con los
    limites estrictos; esto solo evita que cruzarlos por unos minutos mueva el indice 20 puntos.
    """
    if today_min is None:
        return 0.0
    nights = sum(_shortness(m, SHORT_NIGHT_MIN) for m in week_mins)
    weekly = max(0.0, min(1.0, nights - (MAX_SHORT_NIGHTS - 1)))
    return max(_shortness(today_min, VERY_SHORT_NIGHT_MIN), min(_shortness(today_min, SHORT_NIGHT_MIN), weekly))


def _weekly_sleep_sd(daily_series: list[dict[str, Any]], day_str: str | None) -> float | None:
    """Variacion (SD, min) de las horas dormidas en los 7 dias que terminan en day_str; None si hay <5 noches."""
    if not day_str:
        return None
    first = _days_before(day_str, SLEEP_WINDOW_DAYS - 1)
    nights = [
        float(d["sleep_net_min"])
        for d in daily_series
        if first <= str(d.get("date") or "") <= day_str
        and isinstance(d.get("sleep_net_min"), (int, float))
        and d["sleep_net_min"] > 0
    ]
    if len(nights) < MIN_WEEK_NIGHTS:
        return None
    mean = sum(nights) / len(nights)
    return math.sqrt(sum((x - mean) ** 2 for x in nights) / (len(nights) - 1))


def _sleep_message(
    sleep_min: int | None,
    week_sd: float | None,
    spo2_pairs: int = 0,
    spo2_median: float | None = None,
    nap_min: int = 0,
) -> dict[str, Any]:
    """Resume como durmio, aparte del permiso para entrenar. Juzga la noche mas la siesta."""
    if sleep_min is None:
        return {"level": "info", "label": "Sin dato de sueño", "text": "No llegó el sueño de esta noche.", "week_sd_min": None}
    total = sleep_min + nap_min
    if total < 360:
        level, label = "alert", "Dormiste poco"
    elif total < 420:
        level, label = "warn", "Dormiste algo menos de 7 h"
    elif total <= 540:
        level, label = "ok", "Dormiste suficiente"
    else:
        level, label = "info", "Dormiste más de 9 h"
    parts = [
        f"{_fmt_hours(total)} de sueño: {_fmt_hours(sleep_min)} de noche y {_fmt_hours(nap_min)} de siesta."
        if nap_min
        else f"{_fmt_hours(sleep_min)} de sueño."
    ]
    if sleep_min < 360:
        parts.append("Adelanta la hora de dormir esta noche.")
    irregular = week_sd is not None and week_sd > 90
    low_oxygen = spo2_pairs > 0 or (spo2_median is not None and spo2_median < 94.0)
    if irregular and week_sd is not None:
        parts.append(f"En los últimos 7 días tus horas variaron ±{round(week_sd)} min; busca un horario parecido.")
    if low_oxygen:
        parts.append(
            "Hubo lecturas bajas de oxígeno: revisa el ajuste de la correa y, si se repite varias noches, consúltalo."
        )
    if (irregular or low_oxygen) and level in ("ok", "info"):
        level = "warn"
    return {
        "level": level,
        "label": label,
        "text": " ".join(parts),
        "week_sd_min": round(week_sd) if week_sd is not None else None,
    }


def _body_signals(daily_series: list[dict[str, Any]], day_str: str, sick_days: set[str]) -> dict[str, Any]:
    """Cuanto se apartan ese dia el pulso en reposo y la HRV de tu propia variacion.

    Cada desviacion se mide en veces tu variacion normal y es positiva cuando apunta a fatiga (pulso
    alto, HRV baja). La carga y los estimulantes no se suman: lo que le hacen al cuerpo ya sale aqui.
    """
    day = next((d for d in daily_series if d["date"] == day_str), {})
    recent_start = _days_before(day_str, HISTORY_WINDOW_DAYS)
    out: dict[str, Any] = {"strain": None, "hrv_trend_low": False}
    devs: list[float] = []
    for name, key, sign, min_sd, transform in (
        ("rhr", "rhr", 1, RHR_MIN_SD, float),
        ("hrv", "hrv_rmssd", -1, LN_HRV_MIN_SD, math.log),
    ):
        base = personal_base(daily_series, day_str, key, sick_days, min_sd=min_sd, transform=transform)
        recent = sum(1 for d in daily_series if d.get(key) and recent_start <= d["date"] < day_str)
        usable = base is not None and base[2] >= MIN_HISTORY_DAYS and recent >= MIN_HISTORY_DAYS
        dev = sign * (transform(float(day[key])) - base[0]) / base[1] if usable and day.get(key) else None
        out[name] = {"value": day.get(key), "base": base if usable else None, "recent": recent, "dev": dev}
        if dev is not None:
            devs.append(dev)
    if devs:
        out["strain"] = sum(devs) / math.sqrt(len(devs))

    hrv_base = out["hrv"]["base"]
    if hrv_base:
        med, sd, _ = hrv_base
        out["hrv_day_floor_ms"] = round(math.exp(med - sd), 1)
        out["hrv_band_ms"] = (round(math.exp(med - 0.5 * sd), 1), round(math.exp(med + 0.5 * sd), 1))
        trend = hrv_trend(daily_series, day_str, sick_days)
        if trend is not None:
            out["hrv_trend_ms"] = round(math.exp(trend), 1)
            out["hrv_trend_low"] = trend < med - 0.5 * sd
    return out


def _body_level(sig: dict[str, Any]) -> str | None:
    """'ok', 'warn' (suave) o 'alert' (descansa) segun las senales del cuerpo; None si no hay con que comparar."""
    if sig["strain"] is None:
        return None
    rhr, hrv = sig["rhr"]["dev"], sig["hrv"]["dev"]
    both = rhr is not None and hrv is not None and min(rhr, hrv) >= SECOND_SIGNAL_DEV
    hrv_low = sig["hrv_trend_low"] or (hrv is not None and hrv >= 1)
    if both and sig["strain"] >= STRAIN_REST:
        return "alert"
    if rhr is not None and round(sig["rhr"]["value"] - sig["rhr"]["base"][0]) >= 4 and hrv_low:
        return "alert"
    # HRV sostenidamente baja: solo frena si la de hoy tampoco se ha recuperado.
    trend_holds = sig["hrv_trend_low"] and hrv is not None and hrv >= SECOND_SIGNAL_DEV
    single = max(d for d in (rhr, hrv) if d is not None) >= SINGLE_SIGNAL_EASY
    return "warn" if sig["strain"] >= STRAIN_EASY or single or trend_holds else "ok"


def _fmt_dev(dev: float) -> str:
    return f"{abs(dev):.1f}".replace(".", ",") + f" veces tu variación {'hacia la fatiga' if dev > 0 else 'a favor'}"


def _strain_score(strain: float, level: str) -> int:
    """Pasa la desviacion a la escala 0-100 del anillo: 74 es el limite del verde y 55 el del ambar."""
    if strain < STRAIN_EASY:
        raw = 74 + min(21.0, (STRAIN_EASY - strain) * 8.4)
    else:
        raw = 74 - (strain - STRAIN_EASY) * 19
    low, high = {"ok": (MIN_GREEN, MAX_SCORE), "warn": (55, MAX_EASY), "alert": (15, MAX_REST)}[level]
    return max(low, min(high, round(raw)))


def _recent_recovery_hours(device: dict[str, Any], sync_status: dict[str, Any]) -> int | None:
    """Horas de recuperacion del reloj, solo si las envio hace menos de un dia."""
    age_h = sync_status.get("hours_since_watch")
    return device.get("recovery_hours") if age_h is not None and age_h < 24 else None


def _verdict_message(
    level: str,
    recovery_bits: list[str],
    *,
    load_label: str | None = None,
    stimulant: bool = False,
    had_session_yesterday: bool = False,
    recovery_hours: int | None = None,
) -> dict[str, str]:
    """Redacta el consejo de un dia en que el cuerpo se aparta de tu rango."""
    listed = recovery_bits[0] if len(recovery_bits) == 1 else f"{', '.join(recovery_bits[:-1])} y {recovery_bits[-1]}"
    parts = [f"Motivo principal: {listed}."]
    if load_label:
        parts.append(f"El día anterior tuviste una carga {load_label}, que puede explicarlo.")
        if recovery_hours:
            parts.append(f"El reloj estima {recovery_hours} h de recuperación*.")
    if stimulant:
        parts.append("El estimulante del día anterior también puede alterar estas medidas.")
    if not load_label and not stimulant:
        parts.append(
            ("El día anterior la carga fue ligera" if had_session_yesterday else "El día anterior fue de descanso")
            + ": puede ser sueño, estrés o que te estés enfermando. Si tienes síntomas, anótalos en el diario."
        )
    parts.append(
        "Conviene un día suave: caminata, movilidad o trote muy fácil."
        if level == "warn"
        else "Prioriza el descanso y acuéstate temprano."
    )
    return {
        "tag": "SIN RECUPERAR",
        "label": f"Recuperación incompleta · {'entrena suave' if level == 'warn' else 'prioriza descanso'}",
        "action": " ".join(parts),
    }


def _build_executive_verdict(
    daily_series: list[dict[str, Any]],
    device: dict[str, Any],
    sync_status: dict[str, Any],
    sleep_diagnostics: dict[str, Any],
    cross_analysis: dict[str, Any],
    algorithm_audit: dict[str, Any],
    today_str: str,
) -> dict[str, Any]:
    """Indice heuristico local no validado clinicamente + alertas cronobiologicas (Leota 2025, Gardiner 2023).

    El consejo principal es siempre el de hoy: el de un dia anterior solo se ve al elegir ese dia.
    """
    matrix = cross_analysis.get("t_minus_1_matrix") or []
    sleep_algo = next(
        (a for a in (algorithm_audit.get("algorithms") or []) if a.get("id") == "sleep_regularity"),
        {},
    )
    late_alerts = cross_analysis.get("late_exercise_alerts") or []
    caf_alerts = cross_analysis.get("caffeine_alerts") or []
    hrv_pending = bool(sync_status.get("today_hrv_pending"))
    sd_by_day = sleep_diagnostics.get("by_day") or {}
    daily_by_date = {d["date"]: d for d in daily_series if isinstance(d, dict) and d.get("date")}
    rec_h = _recent_recovery_hours(device, sync_status)
    advice_day = today_str if daily_by_date else None
    symptom_states = _symptom_states(daily_series)
    sick_days = set(symptom_states)

    def _evaluate_day(m_row: dict[str, Any] | None) -> dict[str, Any]:
        recovery_bits: list[str] = []
        factors_d: list[str] = []
        insights_d: list[dict[str, Any]] = []
        day_str = m_row.get("date") if m_row else advice_day
        day_obj = daily_by_date.get(day_str or "", {})
        sd_row = sd_by_day.get(day_str or "")
        day_late = [la for la in late_alerts if la.get("night_date") == day_str]
        day_caf = [ca for ca in caf_alerts if ca.get("date") == day_str or ca.get("night_date") == day_str]

        # sm es la noche; slept suma la siesta, que solo se conoce si el reloj envio datos ese dia.
        sm = day_obj.get("sleep_net_min")
        nap = day_obj.get("nap_min")
        slept = day_obj.get("sleep_with_naps_min")
        sig = _body_signals(daily_series, day_str, sick_days) if day_str else {"strain": None}
        rhr_sig, hrv_sig = (
            sig.get(k) or {"value": None, "dev": None, "base": None, "recent": 0} for k in ("rhr", "hrv")
        )
        rhr_dev, hrv_dev = rhr_sig["dev"], hrv_sig["dev"]
        rd = m_row.get("rhr_delta") if (m_row and rhr_dev is not None) else None
        rhr_base = m_row.get("rhr_baseline") if m_row else None
        rhr_val = m_row.get("rhr") if m_row else day_obj.get("rhr")
        sl_hr_mean = m_row.get("sleep_hr_mean") if m_row else None
        sl_hr_aligned = bool(m_row.get("sleep_hr_aligned")) if m_row else False
        hrv_val = (
            m_row.get("hrv_rmssd")
            if (m_row and m_row.get("hrv_rmssd") is not None)
            else (m_row.get("hrv") if m_row else day_obj.get("hrv_rmssd"))
        )
        lt90_cl = (m_row.get("spo2_lt90_clustered") or 0) if m_row else 0
        sp_med = m_row.get("spo2_median") if m_row else None
        sp_p05 = (sd_row.get("spo2_sleep") or {}).get("p05") if isinstance(sd_row, dict) else None
        prev_b = float((m_row.get("prev_banister_m") if m_row else 0.0) or 0.0)
        prev_l = float((m_row.get("prev_load") if m_row else 0.0) or 0.0)
        prev_acts = (m_row.get("prev_activities") if m_row else None) or []

        # Pulso nocturno: solo informa. Se compara con noches previas cuya hora tambien sea fiable.
        hist_start = _days_before(day_str, BASE_WINDOW_DAYS) if day_str else ""
        prior_sl_hrs = [
            float(d_p["sleep_hr"]["mean"])
            for d_p in daily_series
            if day_str is not None
            and hist_start <= str(d_p.get("date") or "") < day_str
            and isinstance(d_p.get("sleep_hr"), dict)
            and d_p["sleep_hr"]["reliable_alignment"]
            and d_p["date"] not in sick_days
        ]
        sl_hr_delta = (
            round(float(sl_hr_mean) - (sum(prior_sl_hrs) / len(prior_sl_hrs)), 1)
            if (sl_hr_aligned and isinstance(sl_hr_mean, (int, float)) and len(prior_sl_hrs) >= MIN_HISTORY_DAYS)
            else None
        )
        week_sd = _weekly_sleep_sd(daily_series, day_str)
        week_start = _days_before(day_str, SLEEP_WINDOW_DAYS - 1) if day_str else ""
        week_slept = [
            d_p["sleep_with_naps_min"]
            for d_p in daily_series
            if week_start <= str(d_p.get("date") or "") <= (day_str or "") and d_p.get("sleep_with_naps_min")
        ]
        short_nights = sum(1 for m in week_slept if m < SHORT_NIGHT_MIN)
        sleep_block = _sleep_message(sm, week_sd, lt90_cl, sp_med, nap or 0)

        night_stim_warn = [
            ca for ca in day_caf if ca.get("night_date") == day_str and (ca.get("severe_sleep_delay") or ca.get("multi_stim")) and ca.get("level") == "warn"
        ]

        load_label: str | None = None
        hrv_bits = []
        if m_row:
            night_hr_elevated = sl_hr_delta is not None and sl_hr_delta >= 2.5
            if rhr_dev is not None:
                factors_d.append(f"pulso en reposo {rhr_val} vs base {rhr_base} ({_fmt_dev(rhr_dev)})")
                if rhr_dev >= 1:
                    recovery_bits.append(f"tu pulso en reposo está {rd} bpm sobre tu base")
            if hrv_dev is not None:
                factors_d.append(
                    f"HRV {hrv_val} ms vs base {math.exp(hrv_sig['base'][0]):.1f} ({_fmt_dev(hrv_dev)})"
                )
            hrv_low_day = hrv_dev is not None and hrv_dev >= 1
            if hrv_low_day:
                hrv_bits.append(f"tu HRV bajó a {hrv_val:g} ms (tu rango de un día empieza en {sig['hrv_day_floor_ms']:g})")
            if sig["hrv_trend_low"]:
                hrv_bits.append(
                    f"{'su' if hrv_low_day else 'tu HRV'} media de 7 días ({sig['hrv_trend_ms']:g} ms) está bajo tu rango (desde {sig['hrv_band_ms'][0]:g})"
                )
            recovery_bits.extend(hrv_bits)

            prev_date_key = m_row.get("prev_date") if m_row else None
            prev_day_obj = daily_by_date.get(prev_date_key or "", {})
            prev_j_obj = prev_day_obj.get("journal") if isinstance(prev_day_obj.get("journal"), dict) else {}
            prev_stim = _classify_stimulant_formula(
                str(prev_j_obj.get("preworkout") or ""), str(prev_j_obj.get("notes") or "")
            )["is_multi_stim"]

            if prev_b >= 95 or prev_l >= 50:
                load_label = "alta"
            elif prev_b >= 50 or prev_l >= 30:
                load_label = "moderada"

            # ---------- Explicaciones cientificas profundas por metrica del dia ----------
            # 1) rHR
            rhr_status = "info" if rhr_dev is None else "alert" if rhr_dev >= 2 else "warn" if rhr_dev >= 1 else "ok"
            rhr_causes: list[str] = []
            if day_late:
                rhr_causes.append(f"entreno tardío ({day_late[0]['gap_label']} antes de dormir)")
            if night_stim_warn:
                rhr_causes.append(f"multi-estimulante / retraso sueño ({night_stim_warn[0].get('sleep_start_hhmm')})")
            if night_hr_elevated:
                rhr_causes.append(f"pulso medio nocturno alto ({sl_hr_mean} bpm, +{sl_hr_delta} vs tus noches previas)")
            if prev_b >= 50 or prev_l >= 30:
                rhr_causes.append(f"carga del día anterior (TRIMP cal. {round(prev_b, 1)})")
            if slept is not None and slept < 390:
                rhr_causes.append(f"sueño corto ({_fmt_hours(slept)})")
            if not rhr_causes:
                rhr_causes.append("sin sobrecarga aguda registrada el día previo" if rhr_status == "ok" else "posible fatiga residual, hidratación, cena tardía o estrés no medido")
            insights_d.append(
                {
                    "id": "rhr",
                    "title": "Pulso en reposo (rHR)",
                    "value": f"{rhr_val} bpm" if rhr_val is not None else "—",
                    "delta": (
                        f"{'+' if rd > 0 else ''}{rd} bpm vs basal {rhr_base}"
                        + (f" · FC sueño {'' if sl_hr_aligned else '≈'}{sl_hr_mean}" if sl_hr_mean is not None else "")
                        if rd is not None
                        else (
                            f"Base en construcción ({rhr_sig['recent']} de {MIN_HISTORY_DAYS} días recientes)"
                            if rhr_sig["base"] is None
                            else "Sin dato de este día"
                        )
                    ),
                    "status": rhr_status,
                    "status_label": {"alert": "Elevado", "warn": "Algo alto", "ok": "Estable"}.get(rhr_status, "Sin dato"),
                    "evidence": "[medido] rHR vs tu mediana de 28 días (Buchheit 2014)",
                    "meaning": "Refleja el tono simpático y el coste cardiovascular basal al dormir. Se compara con tu mediana de los 28 días previos, sin días con síntomas, y con cuánto suele variar.",
                    "why": f"Asociado a: {', '.join(rhr_causes)}.",
                    "recommendation": (
                        "Prioriza intensidad baja (Z1–Z2 o movilidad), hidratación, cero estimulantes hoy y terminar entrenos >4 h antes de dormir."
                        if rhr_status in ("warn", "alert")
                        else "Tu pulso en reposo no pide frenar."
                    ),
                    "source": "Buchheit (2014, Front. Physiol.) · Leota et al. (2025, Nat. Commun.)",
                }
            )

            # 2) Sueño
            sl_status = "ok" if (slept is not None and 420 <= slept <= 540) else ("warn" if (slept is not None and slept >= 360) else ("alert" if slept is not None else "info"))
            sl_eff = sd_row.get("efficiency_pct") if isinstance(sd_row, dict) else None
            sl_sched = f"{sd_row['start_hhmm']}–{sd_row['end_hhmm']}" if isinstance(sd_row, dict) else "sin horario BioSync"
            insights_d.append(
                {
                    "id": "sleep",
                    "title": "Sueño neto y regularidad",
                    "value": f"{sm // 60}h {sm % 60:02d}m" if sm is not None else "—",
                    "delta": (f"Ef. {sl_eff}% · {sl_sched}" if sl_eff is not None else sl_sched)
                    + (f" · siesta {_fmt_hours(nap)}" if nap else ""),
                    "status": sl_status,
                    "status_label": "En rango 7–9 h" if sl_status == "ok" else ("Corto" if sl_status in ("warn", "alert") else "Sin dato"),
                    "evidence": "[medido] duración · [límite] fases ópticas*",
                    "meaning": "La duración total y la regularidad de horarios tienen alta validez en muñeca y predicen recuperación y riesgo cardiometabólico mejor que los porcentajes de fases PPG* (50–75 % precisión vs PSG).",
                    "why": (
                        f"En los últimos 7 días tus horas de sueño variaron ±{round(week_sd)} min"
                        + (" (irregularidad alta >90 min)." if week_sd > 90 else ".")
                        if week_sd is not None
                        else f"Hacen falta {MIN_WEEK_NIGHTS} noches en los últimos 7 días para medir la regularidad."
                    )
                    + (" Sin envío del reloj este día no se sabe si hubo siesta." if nap is None else ""),
                    "recommendation": "Mantén una hora fija de acostarte y despertar (ventana ±30–45 min) en lugar de compensar solo el fin de semana (Depner 2019).",
                    "source": "Depner et al. (2019, Curr. Biol.) · Windred et al. (2024, Sleep) · Miller (2022)",
                }
            )

            # 3) HRV
            band = sig.get("hrv_band_ms")
            hrv_n = hrv_sig["base"][2] if hrv_sig["base"] else 0
            trend_ms = sig.get("hrv_trend_ms")
            trend_txt = f"media 7d {trend_ms:g} ms" if trend_ms is not None else "sin media de 7 días"
            insights_d.append(
                {
                    "id": "hrv",
                    "title": "HRV autonómica (rMSSD)",
                    "value": f"{hrv_val} ms" if isinstance(hrv_val, (int, float)) else "Pendiente",
                    "delta": (
                        f"{trend_txt} · rango {band[0]:g}–{band[1]:g} (n={hrv_n})"
                        if band
                        else f"Base en construcción ({hrv_sig['recent']} de {MIN_HISTORY_DAYS} noches recientes)"
                    ),
                    "status": (
                        "warn" if (sig["hrv_trend_low"] or hrv_low_day) else "ok" if hrv_dev is not None else "info"
                    ),
                    "status_label": (
                        "Baja sostenida"
                        if sig["hrv_trend_low"]
                        else "Baja hoy"
                        if hrv_low_day
                        else "En tu rango"
                        if hrv_dev is not None
                        else "Pendiente"
                        if not isinstance(hrv_val, (int, float))
                        else "Sin base"
                    ),
                    "evidence": "[algoritmo publicado] banda para la media de 7 días (Plews/Buchheit) · "
                    + ("base madura" if hrv_n >= 14 else f"[límite] provisional n={hrv_n}<14"),
                    "meaning": "ln(rMSSD) estima la modulación parasimpática vagal. La banda (±0,5 de tu variación) juzga la media de 7 días; una noche suelta varía mucho más, así que solo cuenta como baja si se aparta más de 1 vez tu variación.",
                    "why": (
                        f"Tu media de 7 días está bajo tu rango (desde {band[0]:g} ms), señal compatible con fatiga acumulada."
                        if sig["hrv_trend_low"]
                        else f"El valor de hoy está bajo tu rango de un día (desde {sig['hrv_day_floor_ms']:g} ms), aunque la media de 7 días no."
                        if hrv_low_day
                        else "Está dentro de lo que sueles variar de un día a otro."
                        if hrv_dev is not None
                        else f"Hacen falta {MIN_HISTORY_DAYS} noches previas para comparar este valor contigo."
                        if isinstance(hrv_val, (int, float))
                        else "Intervals.icu aún no ha recibido el dato HRV de esta noche."
                    ),
                    "recommendation": (
                        "Baja la intensidad y mira si se recupera en los próximos días."
                        if (sig["hrv_trend_low"] or hrv_low_day)
                        else "Sigue midiendo cada noche: con 14 o más el rango es más estable."
                    ),
                    "source": "Plews et al. (2012, 2014) · Buchheit (2014) · Manresa-Rocamora et al. (2021)",
                }
            )

            # 4) SpO2 y respiración
            sp_status = "alert" if lt90_cl > 0 else ("warn" if (sp_med is not None and sp_med < 94.0) else ("ok" if sp_med is not None else "info"))
            insights_d.append(
                {
                    "id": "spo2",
                    "title": "Oxigenación nocturna (SpO₂)",
                    "value": f"Med {sp_med}%" if sp_med is not None else "Sin serie BioSync",
                    "delta": f"p05 {sp_p05}% · {lt90_cl} pares <90%" if sp_med is not None else "Resp: null",
                    "status": sp_status,
                    "status_label": "Desaturación en clúster" if lt90_cl > 0 else ("Normal (sin bono)" if sp_status == "ok" else ("Mediana baja" if sp_status == "warn" else "Sin dato")),
                    "evidence": "[medido] BioTracker 6.0 · [límite] ISO 80601-2-61",
                    "meaning": "La SpO₂ óptica de muñeca sirve solo como tendencia basal. Se usa mediana y pares consecutivos <90 % para ignorar artefactos aislados por movimiento o mala sujeción.",
                    "why": (
                        f"Se detectaron {lt90_cl} par(es) consecutivo(s) <90 % durante el sueño."
                        if lt90_cl > 0
                        else "Sin clústeres nocturnos <90 %; frecuencia respiratoria no exportada por el Bip 6 (null)."
                    ),
                    "recommendation": (
                        "Verifica ajuste de correa; si se repite en varias noches o hay somnolencia diurna, consulta evaluación clínica (PSG)."
                        if sp_status in ("warn", "alert")
                        else "Sin señales de alarma en tendencia basal; no entra en el índice de entreno."
                    ),
                    "source": "ISO 80601-2-61 / AASM (promediado PSG ≤3 s vs suavizado muñeca)",
                }
            )

            # 5) Carga previa T-1
            ld_status = "warn" if (prev_b >= 95 or prev_l >= 50) else ("info" if (prev_b >= 50 or prev_l >= 30) else "ok")
            prev_names = (
                ", ".join(
                    str(a.get("name") or a.get("type") or "Sesión") if isinstance(a, dict) else str(a)
                    for a in prev_acts[:2]
                )
                if prev_acts
                else "Sin actividad registrada"
            )
            insights_d.append(
                {
                    "id": "load",
                    "title": "Carga interna previa (T-1)",
                    "value": f"TRIMP {round(prev_b, 1)}" if prev_b > 0 else "Descanso",
                    "delta": f"Intervals {round(prev_l, 1)} · {prev_names}" if prev_acts else "0 sesiones ayer",
                    "status": ld_status,
                    "status_label": "Carga alta ayer" if ld_status == "warn" else ("Moderada" if ld_status == "info" else "Ligera / descanso"),
                    "evidence": "[algoritmo validado] Banister TRIMPexp 1 Hz calibrado",
                    "meaning": "Calcula la carga interna exponencial usando tu rHR medida y tu pico de FC observado en vez de las zonas por defecto del reloj. Tu máximo real no está medido: si es mayor que ese pico, la carga verdadera es algo menor.",
                    "why": (
                        (
                            f"Sesión(es) del día anterior: {prev_names}. ⚠ Multi-estimulante registrado ayer (cafeína alta + yohimbina/TeaCrine) infló la FC y el TRIMP de sesión; usa sRPE (min × RPE) como referencia principal."
                            if prev_stim
                            else f"Sesión(es) del día anterior: {prev_names}. En pesas sin estimulante el PPG suele subestimar −7 a −10+ bpm y en natación 13 a >50 bpm."
                        )
                        if prev_acts
                        else "Sin sesiones registradas el día previo, favoreciendo recuperación aguda."
                    ),
                    "recommendation": (
                        "Alterna hoy con carga suave o técnica para asimilar el estímulo sin acumular fatiga."
                        if ld_status == "warn"
                        else "Carga previa asumible; puedes progresar manteniendo control de horario."
                    ),
                    "source": "Banister (1991) · Bent et al. (2020) · Zhang et al. (2020)",
                }
            )

            # 6) Cronobiología (<4 h + cafeína)
            bed_rel = day_obj.get("sleep_start_rel_min")
            bed_known = isinstance(bed_rel, (int, float))
            bed_very_late = bed_known and bed_rel >= 120  # 02:00 o despues
            bed_late = bed_known and 30 <= bed_rel < 120  # 00:30-01:59
            ch_conflict = bool(day_late) or any(c.get("level") == "warn" for c in day_caf)
            ch_warn = ch_conflict or bed_very_late
            ch_info = any(c.get("level") == "info" for c in day_caf) or bed_late or not bed_known
            ch_status = "warn" if ch_warn else ("info" if ch_info else "ok")
            ch_val = (
                f"Brecha {day_late[0]['gap_label']}"
                if day_late
                else (
                    day_caf[0]["badge_label"]
                    if day_caf
                    else (f"Te dormiste a las {day_obj.get('sleep_start')}" if bed_known else "Sin hora de dormir")
                )
            )
            ch_why_parts: list[str] = []
            if day_late:
                ch_why_parts.append(
                    f"Entreno terminó {day_late[0]['gap_label']} antes de dormir ({day_late[0]['act_end_hhmm']} → {day_late[0]['sleep_start_hhmm']})"
                )
            if day_caf:
                ch_why_parts.append(day_caf[0]["threshold_note"])
            if bed_very_late or bed_late:
                ch_why_parts.append(f"Te dormiste a las {day_obj.get('sleep_start')}")
            elif not bed_known:
                ch_why_parts.append("BioSync no trajo la hora de dormir de esta noche, así que no se puede evaluar")
            insights_d.append(
                {
                    "id": "chrono",
                    "title": "Cronobiología (horario + cafeína)",
                    "value": ch_val,
                    "delta": f"{len(day_late)} alerta <4h · {len(day_caf)} cruce cafeína",
                    "status": ch_status,
                    "status_label": (
                        "Interferencia probable"
                        if ch_conflict
                        else (
                            "Muy tarde"
                            if bed_very_late
                            else (
                                "Vigilar margen"
                                if any(c.get("level") == "info" for c in day_caf)
                                else ("Algo tarde" if bed_late else ("Alineado" if bed_known else "Sin dato"))
                            )
                        )
                    ),
                    "evidence": "[medido] hora de dormir · [algoritmo validado] Leota 2025 · Gardiner 2023",
                    "meaning": "Entrenar intenso a <4 h del sueño eleva la FC nocturna y retrasa el inicio del sueño; la cafeína recorta sueño total (−45 min medio) y profundo (−11,4 min) si se toma dentro de 8,8–13,2 h.",
                    "why": " · ".join(ch_why_parts) if ch_why_parts else "Sin entrenos tardíos (<4 h) ni cafeína tardía registrados para este día.",
                    "recommendation": (
                        "Adelanta la sesión intensa o la toma de pre-entreno en los próximos días y observa mañana tu rHR y latencia."
                        if (day_late or day_caf) and ch_status != "ok"
                        else (
                            "Adelanta la hora de dormir poco a poco y mantenla parecida todos los días."
                            if (bed_very_late or bed_late)
                            else (
                                "Buen margen entre entrenamiento, estimulantes y hora de dormir."
                                if bed_known
                                else "Abre BioSync en el reloj cada mañana para guardar la hora de dormir."
                            )
                        )
                    ),
                    "source": "Leota et al. (2025, Nat. Commun.) · Gardiner et al. (2023, Sleep Med. Rev.)",
                }
            )

        late_bit_d = (
            f" Alerta <4 h (Leota 2025): tu sesión terminó {day_late[0]['gap_label']} antes de dormir ({day_late[0]['act_end_hhmm']} → {day_late[0]['sleep_start_hhmm']})."
            if day_late
            else ""
        )
        is_today = day_str == advice_day
        extra_hrv_d = " Provisional hasta confirmar HRV de hoy." if (hrv_pending and is_today) else ""
        cause_d: str | None = None
        level_d = _body_level(sig)
        final_score: int | None = _strain_score(sig["strain"], level_d) if level_d else None
        in_range = [
            name
            for name, good in (
                ("tu pulso en reposo", rhr_dev is not None and rhr_dev < 1),
                ("tu HRV", hrv_dev is not None and not hrv_bits),
            )
            if good
        ]
        subject = " y ".join(in_range)
        range_note = (
            f"{subject[:1].upper()}{subject[1:]} {'están' if len(in_range) > 1 else 'está'} en tu rango habitual."
            if in_range
            else ""
        )
        off_notes = [f"{b[:1].upper()}{b[1:]}." for b in recovery_bits]
        sleep_cap = slept is not None and (
            slept < VERY_SHORT_NIGHT_MIN or (slept < SHORT_NIGHT_MIN and short_nights >= MAX_SHORT_NIGHTS)
        )
        sleep_pressure = _sleep_pressure(slept, week_slept)
        # Historial de lo que llego hoy: el de la otra senal no sirve para juzgar este dia.
        arrived = [(n, s) for n, s in (("pulso en reposo", rhr_sig), ("HRV", hrv_sig)) if s["value"]]
        compared = arrived or [("pulso en reposo", rhr_sig), ("HRV", hrv_sig)]
        hist_n = max(s["recent"] for _, s in compared)
        if level_d is None:
            # Sin base propia o sin datos del dia no se juzga: mejor callar que inventar un permiso o un freno.
            st_lvl = "info"
            last_day = max(
                (d for d, x in daily_by_date.items() if d < (day_str or "") and (x.get("rhr") or x.get("hrv_rmssd"))),
                default=None,
            )
            if is_today and not arrived and last_day:
                st_tag = "SIN DATOS"
                st_lbl = "Sin veredicto · faltan los datos de hoy"
                age = (date.fromisoformat(advice_day) - date.fromisoformat(last_day)).days
                act_txt_d = (
                    "Aún no llegan tu pulso en reposo ni tu HRV de hoy; los últimos son de "
                    f"{'ayer' if age == 1 else f'hace {age} días'} ({last_day[8:]}/{last_day[5:7]}). "
                    "Abre Zepp en el iPhone y pulsa Sincronizar. Mientras tanto, guíate por cómo te sientes."
                )
            elif hist_n < MIN_HISTORY_DAYS:
                st_tag = "SIN HISTORIAL"
                st_lbl = f"Sin veredicto · {hist_n} de {MIN_HISTORY_DAYS} días"
                act_txt_d = (
                    f"Hacen falta {MIN_HISTORY_DAYS} días con {' o '.join(n for n, _ in compared)} en los últimos {HISTORY_WINDOW_DAYS} para compararte contigo. "
                    "Mientras tanto, guíate por cómo te sientes."
                )
            elif arrived:
                # Hay lecturas recientes de sobra: si aun asi no hay base, es porque eran dias con sintomas.
                st_tag = "SIN HISTORIAL"
                st_lbl = "Sin veredicto · pocos días sanos"
                act_txt_d = (
                    f"Los días con síntomas no sirven para compararte y quedan menos de {MIN_HISTORY_DAYS} días sanos "
                    f"en los últimos {BASE_WINDOW_DAYS}. Vuelve poco a poco y guíate por cómo te sientes."
                )
            else:
                st_tag = "SIN DATOS"
                st_lbl = "Sin veredicto · faltan pulso y HRV"
                act_txt_d = "No hay pulso en reposo ni HRV de este día. Sincroniza el reloj o guíate por cómo te sientes."
        elif level_d == "ok" and sleep_cap:
            # El sueno no resta puntos, pero impide el verde.
            final_score = MAX_EASY
            st_lvl = "warn"
            cause_d = "sleep"
            st_tag = "POCO SUEÑO"
            missing = (VERY_SHORT_NIGHT_MIN if slept < VERY_SHORT_NIGHT_MIN else SHORT_NIGHT_MIN) - slept
            near_limit = missing <= SLEEP_MARGIN_MIN
            if slept < VERY_SHORT_NIGHT_MIN:
                factors_d.append(f"menos de 4 h de sueño (tope {MAX_EASY})")
                st_lbl = "Dormiste muy poco · solo algo suave"
                reason = f"Motivo principal: dormiste {_fmt_hours(slept)}" + (
                    f", a {missing} min del límite de 4 h." if near_limit else "."
                )
                advice_d = "Haz solo algo suave, como caminata o movilidad, o descansa."
            else:
                factors_d.append(f"{short_nights} noches de menos de 6 h en 7 días (tope {MAX_EASY})")
                st_lbl = "Varias noches cortas · solo sesión corta"
                reason = f"Motivo principal: llevas {short_nights} noches de menos de 6 h en los últimos 7 días" + (
                    f"; la de hoy se quedó a {missing} min de las 6 h." if near_limit else "."
                )
                advice_d = "Si entrenas, que sea corto y sin buscar marcas."
            act_txt_d = " ".join(x for x in (reason, range_note, *off_notes, advice_d) if x) + f"{late_bit_d}{extra_hrv_d}"
        elif level_d == "ok":
            st_lvl = "ok"
            sleep_top = round(MAX_SCORE - (MAX_SCORE - MIN_GREEN) * sleep_pressure)
            if final_score > sleep_top:
                final_score = sleep_top
                factors_d.append(f"sueño cerca del límite (tope {sleep_top})")
            st_tag = "ENTRENA"
            st_lbl = "Puedes entrenar"
            tips: list[str] = list(off_notes)
            if load_label == "alta":
                st_lbl = "Puedes entrenar · alterna la carga"
                tips.append("El día anterior la carga fue alta: hoy haz algo distinto o más suave.")
            if hrv_bits:
                st_lbl = "Puedes entrenar · baja la intensidad"
                tips.append("Baja la intensidad.")
            elif off_notes:
                tips.append("Por sí solo no basta para frenarte.")
            if night_stim_warn:
                tips.append("Tomaste un estimulante y te dormiste tarde: hoy evítalo.")
            if slept is None:
                tips.append("No llegó el sueño de esta noche: si dormiste menos de 4 h, haz solo algo suave.")
            elif slept < SHORT_NIGHT_MIN or sleep_pressure > 0:
                st_lbl = "Puedes entrenar · sesión más corta"
                over = slept - (SHORT_NIGHT_MIN if slept >= SHORT_NIGHT_MIN else VERY_SHORT_NIGHT_MIN)
                limit_h = "6 h" if slept >= SHORT_NIGHT_MIN else "4 h"
                close = f", solo {over} min sobre el límite de {limit_h}" if over else f", justo en el límite de {limit_h}"
                tips.append(
                    f"Como dormiste {_fmt_hours(slept)}{close if over < SLEEP_MARGIN_MIN else ''}, "
                    "haz una sesión más corta y, si puedes, temprano."
                )
            if not tips:
                tips.append("Entrena normal.")
            act_txt_d = " ".join(x for x in (range_note, *tips) if x) + f"{late_bit_d}{extra_hrv_d}"
        else:
            st_lvl = level_d
            cause_d = "recovery"
            msg = _verdict_message(
                st_lvl,
                recovery_bits,
                load_label=load_label,
                stimulant=bool(night_stim_warn),
                had_session_yesterday=bool(prev_acts),
                recovery_hours=rec_h if is_today else None,
            )
            st_tag, st_lbl, act_txt_d = msg["tag"], msg["label"], msg["action"]
            if slept is not None and slept < VERY_SHORT_NIGHT_MIN:
                act_txt_d += f" Además, dormiste solo {_fmt_hours(slept)}."
            act_txt_d += f"{late_bit_d}{extra_hrv_d}"

        # Con sintomas el indice no se aplica: ningun pulso ni HRV normal da permiso para entrenar.
        symptoms = symptom_states.get(day_str or "")
        index_without = final_score
        if symptoms:
            msg = _symptom_message(symptoms, day_str)
            final_score = None
            st_lvl, st_tag, st_lbl, act_txt_d = msg["level"], "SÍNTOMAS", msg["label"], msg["action"]
            cause_d = "symptoms"
            for ins in insights_d:
                if ins["id"] in ("rhr", "hrv", "load"):
                    ins["recommendation"] = "Con síntomas registrados, no te guíes por este dato para entrenar."

        return {
            "date": day_str,
            "symptoms": symptoms,
            "readiness_score": final_score,
            "status_level": st_lvl,
            "status_tag": st_tag,
            "status_label": st_lbl,
            "main_cause": cause_d,
            "action_text": act_txt_d,
            "sleep": sleep_block,
            # Solo los avisos de este dia (la sesion/toma o la noche que le sigue); los demas quedan en el historial.
            "late_exercise_alerts": [la for la in late_alerts if day_str in (la.get("date"), la.get("night_date"))],
            "caffeine_alerts": day_caf,
            "formula_note": f"[heurística local no validada] Desviación combinada: cuánto se apartan tu pulso en reposo y tu HRV de tu propia variación (mediana de {BASE_WINDOW_DAYS} días, sin días con síntomas). Suave desde 1,5 (o 2 en una sola señal); descanso desde 2,5 si las dos coinciden. La carga y los estimulantes no restan: explican. El sueño solo impide el verde (tope {MAX_EASY}) con menos de 4 h o con 3 noches de menos de 6 h en 7 días, contando la siesta si el reloj la envió; en los {SLEEP_MARGIN_MIN} min siguientes a esos límites el tope sube de {MIN_GREEN} a {MAX_SCORE} (margen propio: los relojes suelen contar sueño de más). "
            + (f"Este día: {round(sig['strain'], 1) + 0.0:.1f}. ".replace(".", ",", 1) if sig["strain"] is not None else "")
            + (
                "Con síntomas registrados el índice no se aplica"
                + (f" (sin ellos habría dado {index_without}). " if index_without is not None else ". ")
                if symptoms
                else f"Sin veredicto ({hist_n} días con dato en los últimos {HISTORY_WINDOW_DAYS}; mínimo {MIN_HISTORY_DAYS}). "
                if final_score is None
                else ""
            )
            + "Factores de este día: "
            + (", ".join(factors_d) if factors_d else "sin datos suficientes"),
            "insights": insights_d,
        }

    by_day_verdicts: dict[str, dict[str, Any]] = {}
    # Todos los dias de la serie tienen su veredicto, aunque no llegara la noche: si falta alguno, la pagina
    # no tendria que mostrar y el de hoy pasaria por suyo.
    for row_m in (*matrix, *(cross_analysis.get("days_without_night") or [])):
        d_key = row_m.get("date")
        if d_key:
            by_day_verdicts[d_key] = _evaluate_day(row_m)

    latest_eval = by_day_verdicts.get(advice_day or "") or _evaluate_day(None)
    score = latest_eval["readiness_score"]
    status_level = latest_eval["status_level"]
    status_label = latest_eval["status_label"]
    act_text = latest_eval["action_text"]

    # Tarjeta 2: Impacto del ultimo trote (con salvedad explicita no estacionario + sin barometro)
    rf = cross_analysis.get("running_focus")
    if rf:
        rf_lvl = "warn" if (rf.get("next_night") or {}).get("rhr_high") or rf.get("late_exercise_alert") else "ok"
        pahr_badge = (
            f"Pa:Hr {'+' if rf['pahr_pct'] >= 0 else ''}{rf['pahr_pct']} % "
            + (f"(no estacionario: {rf['pahr_walk_pct']} % caminata · sin barómetro)" if rf.get("pahr_non_stationary") else "(sin barómetro)")
            if rf.get("pahr_pct") is not None
            else f"Pa:Hr N/A ({rf.get('pahr_caveat') or '<15 min'})"
        )
        run_card = {
            "id": "running_impact",
            "title": "Impacto del último trote",
            "level": rf_lvl,
            "metric": f"{rf['distance_km']} km · {pahr_badge}",
            "text": rf["summary"],
        }
    else:
        run_card = {
            "id": "running_impact",
            "title": "Impacto del último trote",
            "level": "info",
            "metric": "Sin trote reciente",
            "text": "Aún no hay trotes en la ventana cargada (las caminatas en banda no cuentan).",
        }

    # Tarjeta 3: Calidad nocturna, oxigenacion y respiracion
    sd_by_day = sleep_diagnostics.get("by_day") or {}
    latest_sd_key = sorted(sd_by_day.keys())[-1] if sd_by_day else None
    if latest_sd_key:
        sd = sd_by_day[latest_sd_key]
        sp = sd.get("spo2_sleep")
        shr = sd.get("sleep_hr")
        sp_txt = (
            f"SpO₂ med {sp['median']}% / p05 {sp['p05']}% ({sp['lt90_clustered_pairs']} pares <90 %)"
            if sp
            else "Sin SpO₂ nocturna"
        )
        hr_txt = f"pulso nocturno medio {'' if shr['reliable_alignment'] else '≈'}{shr['mean']} bpm" if shr else "sin pulso nocturno"
        n_lvl = "warn" if (sp and sp.get("lt90_clustered_pairs", 0) > 0) or sd["net_min"] < 360 else "ok"
        night_card = {
            "id": "night_quality",
            "title": "Noche, SpO₂ y respiración",
            "level": n_lvl,
            "metric": f"{sd['net_min'] // 60}h {sd['net_min'] % 60:02d}m · Ef. {sd['efficiency_pct']} %",
            "text": f"{latest_sd_key} ({sd['start_hhmm']}–{sd['end_hhmm']}): {hr_txt}, {sp_txt}. Respiración nocturna: sin dato exportado (null).",
        }
    else:
        night_card = {
            "id": "night_quality",
            "title": "Noche, SpO₂ y respiración",
            "level": "info",
            "metric": "Sin noche detallada",
            "text": "Sincroniza un snapshot de BioSync para cruzar fases ópticas estimadas*, pulso nocturno y SpO₂.",
        }

    return {
        "date": advice_day,
        "readiness_score": score,
        "is_heuristic": True,
        "heuristic_label": "Índice de entreno · heurística local (límites no validados clínicamente)",
        "hrv_pending_badge": "Provisional: HRV de hoy pendiente" if hrv_pending and score is not None else None,
        "status_level": status_level,
        "status_tag": latest_eval["status_tag"],
        "status_label": status_label,
        "main_cause": latest_eval["main_cause"],
        "symptoms": latest_eval["symptoms"],
        "sleep": latest_eval["sleep"],
        "late_exercise_alerts": late_alerts,
        "caffeine_alerts": caf_alerts,
        "formula_note": latest_eval["formula_note"],
        "by_day": by_day_verdicts,
        "cards": [
            {
                "id": "today_action",
                "title": "Qué hacer hoy",
                "level": status_level,
                "metric": f"Heurística local {score}/100"
                if score is not None
                else "Síntomas registrados"
                if latest_eval["symptoms"]
                else "Sin veredicto",
                "text": act_text,
            },
            run_card,
            night_card,
        ],
    }


def build_agent_brief_markdown(overview: dict[str, Any]) -> str:
    """Genera un paquete compacto en Markdown (sin GPS) con citas cientificas y separacion de niveles de evidencia."""
    dev = overview.get("device", {})
    sync = overview.get("sync_status", {})
    r7 = overview.get("rolling_7d", {})
    cross = overview.get("cross_analysis", {})
    lines = [
        f"# Paquete Biométrico Local para Auditoría Externa ({overview.get('today')})",
        "",
        f"- [medido] Dispositivo: {dev.get('name')} · BioTracker 6.0 PPG (5PD+2LED; sin ECG, sin barómetro, sin temp. cutánea, sin EDA, sin GPS)",
        f"- [medido] Último BioSync: {sync.get('watch_received_at') or '—'} · Último Intervals: {sync.get('intervals_fetched_at') or '—'}",
        f"- [algoritmo propietario*] vo2Max*={dev.get('vo2max')}, trainingLoad*={dev.get('training_load_watch')}, recovery_h*={dev.get('recovery_hours')}, PAI*={dev.get('pai_total')}, batería={dev.get('battery')}%",
        f"- [medido] Media 7d: sueño={r7.get('sleep_avg_min')}m ({r7.get('sleep_nights')}n), rHR={r7.get('rhr_avg')} bpm, HRV={r7.get('hrv_avg')} ms ({r7.get('hrv_nights')}n), carga 7d={r7.get('load_total')}",
        "- [límite] Frecuencia respiratoria nocturna: null (no exportada por el reloj ni por Intervals.icu).",
        "- [límite] Este paquete no incluye los síntomas del diario: pregúntalos antes de interpretar el pulso o la HRV.",
        "",
        "## Serie diaria (últimos 10 días)",
        "| Fecha | Sueño neto | Fases* (D/R/L/W) | Horario | rHR | HRV | SpO2 med/p05 (pares <90) | Estrés* | PAI* | Carga | Diario |",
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
        sp_s = f"{sp['median']}%/{sp['p05']}% ({sp['lt90_clustered_pairs']})" if sp else "—"
        j = d.get("journal") or {}
        j_s = ", ".join(
            x
            for x in (
                f"ánimo {j['morning_feel']}/10" if j.get("morning_feel") else "",
                f"RPE {j['rpe']}/10" if j.get("rpe") else "",
                f"{j['preworkout']} {j.get('preworkout_time') or ''}".strip() if j.get("preworkout") else "",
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

    late_al = cross.get("late_exercise_alerts") or []
    if late_al:
        lines.extend(["", "## Alertas cronobiológicas (<4 h · Leota et al., Nat. Commun. abr 2025)"])
        for la in late_al:
            lines.append(
                f"- {la['date']} fin {la['act_end_hhmm']} → sueño {la['sleep_start_hhmm']} (brecha {la['gap_label']}): {la['measured_impact']}."
            )

    caf_al = cross.get("caffeine_alerts") or []
    if caf_al:
        lines.extend(["", "## Alertas cafeína / pre-entreno (Gardiner et al., Sleep Med. Rev. 2023)"])
        for ca in caf_al:
            lines.append(f"- {ca['summary']}")

    lines.extend(
        [
            "",
            "## Marco científico de referencia",
            "- Carga y PPG: Banister (1991), Friel/Coyle (Pa:Hr), Bent et al. (2020, npj Digital Med.), Zhang et al. (2020), INTERLIVE / Molina-Garcia et al. (2022, Sports Med.).",
            "- Autonómico y PAI: Plews et al. (2012, 2014), Buchheit (2014), Manresa-Rocamora et al. (2021, IJERPH), Nauman / HUNT.",
            "- Sueño, cronobiología y anti-ortosomnia: Depner et al. (2019, Curr. Biol.), Van Dongen et al. (2003, SLEEP), Lamon et al. (2021, Physiol. Rep.), Windred et al. (2024, Sleep), Wittmann (2006) / Roenneberg (2012), Leota et al. (2025, Nat. Commun.), Gardiner et al. (2023, Sleep Med. Rev.), Miller (2022, Sensors), Schyvens (2024/2025), Baron et al. (2017, JCSM), ISO 80601-2-61 / AASM.",
            "",
            "Nota de auditoría: separa estrictamente [medido en reloj/Intervals], [algoritmo validado], [heurística local no validada] y [límite de muestra/sensor].",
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
