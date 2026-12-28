"""Algoritmos abiertos basados en literatura revisada por pares vs algoritmos cerrados del Amazfit Bip 6.

Separa estrictamente en cada salida:
- [medido]: valores directos del reloj o Intervals.icu (sin GPS).
- [algoritmo validado]: formulas publicadas reproducibles sobre series crudas locales.
- [limite]: sesgos de muestra (n), sensor optico PPG y hardware del Amazfit Bip 6.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
from typing import Any, Callable

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _mean(vals: list[float]) -> float | None:
    return (sum(vals) / len(vals)) if vals else None


def _sample_sd(vals: list[float]) -> float | None:
    if len(vals) < 2:
        return None
    mu = sum(vals) / len(vals)
    var = sum((x - mu) ** 2 for x in vals) / (len(vals) - 1)
    return math.sqrt(var)


def _banister_trimp_from_stream(
    times: list[Any],
    hrs: list[Any],
    hr_rest: float,
    hr_max: float,
    y_coef: float,
    k_coef: float,
) -> float:
    """Integra TRIMP exponencial de Banister (1991) segundo a segundo."""
    denom = max(1.0, hr_max - hr_rest)
    total = 0.0
    limit = min(len(times), len(hrs))
    for i in range(1, limit):
        h = hrs[i]
        t0, t1 = times[i - 1], times[i]
        if isinstance(h, bool) or not isinstance(h, (int, float)) or h <= 0:
            continue
        if isinstance(t0, bool) or isinstance(t1, bool):
            continue
        if not isinstance(t0, (int, float)) or not isinstance(t1, (int, float)):
            continue
        dt = float(t1) - float(t0)
        if dt <= 0 or dt > 30:
            continue
        hrr = max(0.0, min(1.0, (float(h) - hr_rest) / denom))
        total += (dt / 60.0) * hrr * y_coef * math.exp(k_coef * hrr)
    return round(total, 1)


def _calc_pahr_decoupling(
    vels: list[Any],
    hrs: list[Any],
    min_pairs: int = 60,
) -> dict[str, Any] | None:
    """Calcula desacople aerobico Pa:Hr (%) con control de estacionariedad (caminar-trotar) y aviso sin barometro."""
    pairs = [
        (float(v), float(h))
        for v, h in zip(vels, hrs)
        if not isinstance(v, bool)
        and not isinstance(h, bool)
        and isinstance(v, (int, float))
        and isinstance(h, (int, float))
        and v > 0.5
        and h > 80
    ]
    if len(pairs) < min_pairs:
        return None
    half = len(pairs) // 2
    p1, p2 = pairs[:half], pairs[half:]
    v1 = sum(x[0] for x in p1) / len(p1)
    h1 = sum(x[1] for x in p1) / len(p1)
    v2 = sum(x[0] for x in p2) / len(p2)
    h2 = sum(x[1] for x in p2) / len(p2)
    ef1 = v1 / h1 if h1 > 0 else 0.0
    ef2 = v2 / h2 if h2 > 0 else 0.0
    if ef1 <= 0:
        return None
    pahr = round((ef1 - ef2) / ef1 * 100.0, 1)

    walk_cnt = sum(1 for v, _ in pairs if 0.5 < v < 1.8)
    walk_pct = round(walk_cnt * 100.0 / len(pairs), 1)
    non_stationary = walk_pct > 25.0
    duration_adequate = len(pairs) >= 1800
    too_short = len(pairs) < 900  # < 15 min: cinetica de arranque, Pa:Hr no valido fisiologicamente
    caveat_parts: list[str] = []
    if too_short:
        caveat_parts.append(f"Duración insuficiente ({len(pairs)//60}m {len(pairs)%60:02d}s < 15 min; Pa:Hr clásico exige ≥30 min)")
    elif not duration_adequate:
        caveat_parts.append(f"Duración corta ({len(pairs)//60}m < 30 min: Pa:Hr preliminar)")
    if non_stationary:
        caveat_parts.append(f"No estacionario: caminar–trotar ({walk_pct} % en 0,5–1,8 m/s)")
    caveat_parts.append("sin barómetro ni GPS (pendientes sesgan Pa:Hr)")

    return {
        "pahr_pct": None if too_short else pahr,
        "ef_first": round(ef1 * 1000, 2),
        "ef_second": round(ef2 * 1000, 2),
        "samples": len(pairs),
        "duration_adequate": duration_adequate,
        "walk_pct": walk_pct,
        "non_stationary": non_stationary,
        "non_stationary_label": (
            "Duración insuficiente (<15 min)"
            if too_short
            else ("No estacionario: caminar–trotar" if non_stationary else "Ritmo relativamente continuo")
        ),
        "barometer_caveat": "El Bip 6 carece de barómetro y el GPS se descarta por privacidad; desniveles sesgan Pa:Hr.",
        "caveat_short": " · ".join(caveat_parts),
    }


BASE_WINDOW_DAYS = 28
TREND_WINDOW_DAYS = 7
MIN_TREND_NIGHTS = 3
# Pisos de variacion: con pocos dias muy parecidos, la dispersion medida saldria irrealmente pequena.
RHR_MIN_SD = 2.0
LN_HRV_MIN_SD = 0.10


def personal_base(
    daily_series: list[dict[str, Any]],
    day_str: str,
    key: str,
    sick_days: set[str],
    *,
    min_sd: float,
    transform: Callable[[float], float] = float,
) -> tuple[float, float, int] | None:
    """(mediana, variacion normal, dias) de los 28 dias previos a day_str, sin los dias con sintomas.

    Mediana y MAD en lugar de media y SD: unos pocos dias raros que nadie anoto casi no mueven el rango.
    """
    start = (date.fromisoformat(day_str) - timedelta(days=BASE_WINDOW_DAYS)).isoformat()
    vals = sorted(
        transform(float(d[key]))
        for d in daily_series
        if start <= d["date"] < day_str and d["date"] not in sick_days and (d.get(key) or 0) > 0
    )
    if not vals:
        return None
    med = _median(vals)
    return med, max(min_sd, 1.4826 * _median(sorted(abs(v - med) for v in vals))), len(vals)


def hrv_trend(daily_series: list[dict[str, Any]], day_str: str, sick_days: set[str]) -> float | None:
    """Media de ln(rMSSD) de los ultimos 7 dias, incluido day_str. Con menos de 3 noches no hay tendencia."""
    start = (date.fromisoformat(day_str) - timedelta(days=TREND_WINDOW_DAYS - 1)).isoformat()
    lns = [
        math.log(float(d["hrv_rmssd"]))
        for d in daily_series
        if start <= d["date"] <= day_str and d["date"] not in sick_days and (d.get("hrv_rmssd") or 0) > 0
    ]
    return sum(lns) / len(lns) if len(lns) >= MIN_TREND_NIGHTS else None


def _pct_off(value: float, reference: float) -> float | None:
    return round((value - reference) / reference * 100.0, 1) if reference > 0 else None


def watch_bias_text(with_peak: float | None, with_watch_max: float | None) -> str:
    """Error de la carga del reloj como rango: la HRmax real no esta medida, solo se conoce el pico visto."""
    vals = sorted(v for v in (with_peak, with_watch_max) if v is not None)
    if not vals:
        return "sin comparación con el reloj"
    lo, hi = vals[0], vals[-1]
    if lo < 0 < hi:
        return f"el error del reloj va de {lo} % a +{hi} %"
    verb = "subestima" if lo < 0 else "sobrestima"
    small, big = sorted((abs(lo), abs(hi)))
    return f"el reloj {verb} la carga " + (f"un {big} %" if small == big else f"entre {small} % y {big} %")


def _median(ordered: list[float]) -> float:
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2.0


def _load_stream_map(data_dir: Path, activity_id: str) -> dict[str, list[Any]]:
    if not SAFE_ID_RE.match(activity_id):
        return {}
    streams_root = (data_dir / "intervals_streams").resolve()
    sp = (streams_root / f"{activity_id}.json").resolve()
    if sp.parent != streams_root or not sp.is_file():
        return {}
    try:
        doc = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    st_list = doc.get("streams") if isinstance(doc, dict) else None
    st_map: dict[str, list[Any]] = {}
    if isinstance(st_list, list):
        for item in st_list:
            if isinstance(item, dict) and isinstance(item.get("type"), str) and isinstance(item.get("data"), list):
                st_map[item["type"]] = item["data"]
    elif isinstance(st_list, dict):
        for k, v in st_list.items():
            if isinstance(v, list):
                st_map[str(k)] = v
    return st_map


def _fmt_hhmm_rel(minutes: float) -> str:
    rem = int(round(minutes)) % 1440
    return f"{rem // 60:02d}:{rem % 60:02d}"


def build_algorithm_audit(
    data_dir: Path,
    daily_series: list[dict[str, Any]],
    activities: list[dict[str, Any]],
    device: dict[str, Any],
    latest_watch_payload: dict[str, Any],
    spo2_series: list[dict[str, Any]],
    sick_days: set[str],
) -> dict[str, Any]:
    """Ejecuta y audita 4 algoritmos abiertos contra los algoritmos cerrados del Amazfit Bip 6."""
    # 1) RECUPERACION AUTONOMICA: Plews (2012/2014) + Buchheit (2014) + Manresa-Rocamora (2021) + PAI (Nauman/HUNT)
    hrv_rows = [d for d in daily_series if isinstance(d.get("hrv_rmssd"), (int, float)) and d["hrv_rmssd"] > 0]
    hrv_timeline: list[dict[str, Any]] = []
    base = None
    for d in hrv_rows:
        hv = float(d["hrv_rmssd"])
        lnv = math.log(hv)
        rhr = d.get("rhr")
        rr_s = (60.0 / float(rhr)) if (isinstance(rhr, (int, float)) and rhr > 0) else None
        ratio = round(lnv / rr_s, 2) if rr_s else None
        # La banda de ±0,5 desviaciones es para la media de 7 dias, no para una noche suelta.
        base = personal_base(daily_series, d["date"], "hrv_rmssd", sick_days, min_sd=LN_HRV_MIN_SD, transform=math.log)
        trend = hrv_trend(daily_series, d["date"], sick_days)
        zone = "no_base"
        if base and base[2] >= 7 and trend is not None:
            zone = (
                "below_swc"
                if trend < base[0] - 0.5 * base[1]
                else "above_swc" if trend > base[0] + 0.5 * base[1] else "in_swc"
            )
        hrv_timeline.append(
            {
                "date": d["date"],
                "hrv_ms": round(hv, 1),
                "ln_rmssd": round(lnv, 3),
                "rhr": rhr,
                "ln_over_rr": ratio,
                "trend_ms": round(math.exp(trend), 1) if trend is not None else None,
                "zone": zone,
            }
        )
    ln_med, ln_sd, base_n = base or (None, None, 0)
    swc_lo_ms = round(math.exp(ln_med - 0.5 * ln_sd), 1) if ln_med is not None else None
    swc_hi_ms = round(math.exp(ln_med + 0.5 * ln_sd), 1) if ln_med is not None else None
    cv_pct = round(ln_sd / ln_med * 100.0, 2) if ln_med else None

    latest_hrv_row = hrv_timeline[-1] if hrv_timeline else None
    below_days = [r["date"] for r in hrv_timeline if r["zone"] == "below_swc"]
    above_days = [r["date"] for r in hrv_timeline if r["zone"] == "above_swc"]
    ratios = [r["ln_over_rr"] for r in hrv_timeline if r.get("ln_over_rr") is not None]
    ratio_rng = f"{min(ratios)}–{max(ratios)}" if ratios else "—"

    rhr_vals = [float(d["rhr"]) for d in daily_series if isinstance(d.get("rhr"), (int, float)) and d["rhr"] > 0]
    rhr_real_mean = round(_mean(rhr_vals) or 56.0, 1)
    rhr_real_min = int(min(rhr_vals)) if rhr_vals else 51
    last_sleep_score = daily_series[-1].get("sleep_score") if daily_series else None

    autonomic_algo = {
        "id": "autonomic",
        "title": "Recuperación autonómica (ln rMSSD + SWC)",
        "verdict_vs_watch": "Mejor en transparencia y señal/ruido",
        "verdict_level": "ok",
        "paper": "Plews et al. (2012, EJAP; 2014, IJSPP) · Buchheit (2014, Front. Physiol.) · Manresa-Rocamora et al. (2021, IJERPH) · Nauman / HUNT (PAI*)",
        "formula": "Media de 7 días de ln(rMSSD) contra tu banda: mediana ±0,5·variación (MAD) de los 28 días previos, sin días con síntomas",
        "watch_side": {
            "name": "Amazfit Bip 6 (Zepp*)",
            "value": f"Rec. {device.get('recovery_hours') or '—'} h* · PAI 7d {device.get('pai_total') or '—'}* · Pts sueño {last_sleep_score or '—'}*",
            "problem": "Caja negra cerrada sin bandas de ruido diario (~10–12 % en rMSSD). Además, PAI ≥ 100 es referencia cardiovascular poblacional (HUNT), no marcador de fatiga aguda ni muscular.",
        },
        "open_side": {
            "name": "Algoritmo validado (Plews/Buchheit)",
            "value": f"Banda {swc_lo_ms or '—'}–{swc_hi_ms or '—'} ms · CV {cv_pct or '—'} % (n={base_n} noches{'' if base_n >= 14 else ', provisional'})",
            "feedback": (
                f"[algoritmo publicado] Con n={base_n} noches previas (mínimo ≥3/sem de Plews 2014; línea base sólida desde n≥14–30), "
                f"la banda para tu media de 7 días es {swc_lo_ms or '—'}–{swc_hi_ms or '—'} ms. "
                f"Media bajo la banda: {', '.join(below_days) or 'ninguna'}. Sobre la banda: {', '.join(above_days) or 'ninguna'}. "
                f"Ratio ln(rMSSD)/RR_s en {ratio_rng}. No decidas por 1 sola noche (ruido diario ~10–12 % en rMSSD)."
            ),
        },
        "audit_checks": [
            f"[medido] n={len(hrv_rows)} noches con HRV rMSSD (≥3 noches/sem recomendado para media móvil).",
            "[límite] Ruido diario ~10–12 % en rMSSD: nunca tomar decisiones fuertes por 1 noche aislada; base estable desde n ≥ 14–30.",
            "[límite] Transferencia parcial: la evidencia HRV-guided (Manresa-Rocamora et al., 2021, IJERPH) proviene sobre todo de resistencia pura con ECG/banda, no de entrenamiento mixto con PRV óptica de muñeca.",
            "[límite] PAI* ≥ 100 (Nauman / cohorte HUNT) mide dosis cardiovascular poblacional a 7 días, NO fatiga muscular ni recuperación aguda.",
        ],
        "stats": {
            "n": len(hrv_rows),
            "ln_median": round(ln_med, 3) if ln_med is not None else None,
            "ln_sd": round(ln_sd, 3) if ln_sd is not None else None,
            "cv_pct": cv_pct,
            "swc_lo_ms": swc_lo_ms,
            "swc_hi_ms": swc_hi_ms,
            "latest": latest_hrv_row,
            "timeline": hrv_timeline,
        },
    }

    # 2) CARGA INTERNA CALIBRADA: Banister TRIMPexp (1991) + Pa:Hr + Sesgos PPG (Bent 2020, Zhang 2020, Agua, INTERLIVE 2022)
    wk_zones = (
        latest_watch_payload.get("workout", {}).get("hr_zones")
        if isinstance(latest_watch_payload.get("workout"), dict)
        else {}
    )
    watch_rhr_cfg = int(wk_zones.get("rest") or 65) if isinstance(wk_zones, dict) else 65
    wk_range = wk_zones.get("range") if isinstance(wk_zones, dict) and isinstance(wk_zones.get("range"), list) else []
    watch_hrmax_cfg = int(wk_range[-1]) if wk_range else 199
    # El pico observado es un minimo: la HRmax real puede ser mayor y ninguna prueba la ha medido.
    hrmax_obs = max([int(a["hr_max"]) for a in activities if a.get("hr_max")] or [190])
    hrmax_hi = max(hrmax_obs, watch_hrmax_cfg)
    outdoor_runs_n = sum(1 for a in activities if a.get("cross_type", a.get("type")) == "Run")

    act_comparisons: list[dict[str, Any]] = []
    total_real_m = 0.0
    total_real_f = 0.0
    total_watch_cfg = 0.0
    total_real_hi = 0.0
    total_iv_trimp = 0.0

    for a in activities:
        aid = str(a.get("id") or "")
        st_map = _load_stream_map(data_dir, aid)
        times = st_map.get("time") or []
        hrs = st_map.get("heartrate") or []
        vels = st_map.get("velocity_smooth") or []

        tr_real_m = _banister_trimp_from_stream(times, hrs, rhr_real_mean, float(hrmax_obs), 0.64, 1.92)
        tr_real_f = _banister_trimp_from_stream(times, hrs, rhr_real_mean, float(hrmax_obs), 0.86, 1.67)
        tr_watch = _banister_trimp_from_stream(times, hrs, float(watch_rhr_cfg), float(watch_hrmax_cfg), 0.64, 1.92)
        # Misma sesion con el maximo del reloj: deja solo el error por el reposo, que si esta medido.
        tr_real_hi = _banister_trimp_from_stream(times, hrs, rhr_real_mean, float(hrmax_hi), 0.64, 1.92)
        bias_pct = _pct_off(tr_watch, tr_real_m)

        pahr = _calc_pahr_decoupling(vels, hrs) if a.get("cross_type", a.get("type")) in ("Run", "VirtualRun") else None
        is_strength = a.get("type") == "WeightTraining"
        is_swim = a.get("type") == "Swim"

        total_real_m += tr_real_m
        total_real_f += tr_real_f
        total_watch_cfg += tr_watch
        total_real_hi += tr_real_hi
        if a.get("trimp"):
            total_iv_trimp += float(a["trimp"])

        act_comparisons.append(
            {
                "id": aid,
                "date": a.get("date"),
                "name": a.get("name"),
                "type": a.get("type"),
                "duration_s": a.get("duration_s"),
                "distance_m": a.get("distance_m") or 0.0,
                "hr_avg": a.get("hr_avg"),
                "hr_max": a.get("hr_max"),
                "intervals_load": a.get("load"),
                "intervals_trimp": a.get("trimp"),
                "banister_real_m": tr_real_m,
                "banister_real_f": tr_real_f,
                "banister_real_hi": tr_real_hi,
                "banister_watch_cfg": tr_watch,
                "watch_bias_pct": bias_pct,
                "watch_bias_hi_pct": _pct_off(tr_watch, tr_real_hi),
                "pahr": pahr,
                "ppg_strength_caveat": is_strength,
                "ppg_water_caveat": is_swim,
                "ppg_caveat": is_strength or is_swim,
            }
        )

    overall_bias = _pct_off(total_watch_cfg, total_real_m)
    overall_bias_hi = _pct_off(total_watch_cfg, total_real_hi)
    bias_txt = watch_bias_text(overall_bias, overall_bias_hi)
    hrmax_txt = (
        f"tu máximo no está medido: {hrmax_obs} bpm es el pico más alto visto y el real puede ser mayor"
    )
    run_cmps_with_pahr = [x for x in act_comparisons if x["type"] in ("Run", "VirtualRun") and x.get("pahr")]
    latest_run_cmp = next(
        (x for x in run_cmps_with_pahr if x["pahr"].get("pahr_pct") is not None),
        run_cmps_with_pahr[0] if run_cmps_with_pahr else None,
    )
    pahr_txt = ""
    if latest_run_cmp and latest_run_cmp.get("pahr"):
        po = latest_run_cmp["pahr"]
        dist_km = round((latest_run_cmp.get("distance_m") or 0.0) / 1000.0, 2)
        pv = po.get("pahr_pct")
        p_str = f"{'+' if pv >= 0 else ''}{pv} %" if isinstance(pv, (int, float)) else "N/A (<15 min)"
        pahr_txt = f" Pa:Hr en tu carrera sustancial más reciente ({dist_km} km): {p_str} [{po['caveat_short']}]."

    vo2_val = device.get("vo2max")
    vo2_note = (
        f"[límite] VO₂Max* ({vo2_val}): según consenso INTERLIVE (Molina-Garcia et al., 2022, Sports Medicine), los wearables presentan error individual frecuente >10 % MAPE"
        + (f", aquí agravado por provenir de solo n={outdoor_runs_n} carrera exterior sin HRmax de laboratorio." if outdoor_runs_n <= 1 else ".")
    )

    load_algo = {
        "id": "load",
        "title": "Carga interna Banister TRIMPexp + Pa:Hr",
        "verdict_vs_watch": "Corrige el reposo del reloj; HRmáx sin medir",
        "verdict_level": "ok",
        "paper": "Banister (1991, TRIMPexp) · Friel/Coyle (Pa:Hr) · Bent et al. (2020, npj Digital Medicine) · Zhang et al. (2020) · INTERLIVE / Molina-Garcia et al. (2022, Sports Medicine)",
        "formula": "Σ (Δt/60) · ΔHR · Y · exp(k·ΔHR) a ~1 Hz con rHR real y pico de FC observado; Pa:Hr = (EF₁ − EF₂)/EF₁",
        "watch_side": {
            "name": "Amazfit Bip 6 (zonas por defecto*)",
            "value": f"Rest {watch_rhr_cfg} / Max {watch_hrmax_cfg} bpm · Carga* {device.get('training_load_watch') or '—'} · VO₂Max* {vo2_val or '—'}",
            "problem": (
                f"El reloj usa reposo={watch_rhr_cfg} y máx={watch_hrmax_cfg} bpm. Tu reposo medido es {rhr_real_mean} bpm; "
                f"{hrmax_txt}. En {len(act_comparisons)} sesiones, {bias_txt}."
            ),
        },
        "open_side": {
            "name": "Banister TRIMPexp calibrado (1 Hz)",
            "value": f"Total {round(total_real_m,1)} (k=1,92) / {round(total_real_f,1)} (k=1,67) vs {round(total_watch_cfg,1)} sin calibrar",
            "feedback": (
                f"[algoritmo validado] Con tu rHR real ({rhr_real_mean} bpm) la carga pasa de {round(total_watch_cfg,1)} a "
                f"{round(total_real_hi,1)} si tu máximo fuera {hrmax_hi} bpm"
                + (f", o a {round(total_real_m,1)} si fuera el pico observado ({hrmax_obs} bpm)" if hrmax_hi > hrmax_obs else "")
                + f": {bias_txt}.{pahr_txt}"
            ),
        },
        "audit_checks": [
            f"[medido] Descalibración en zonas del reloj: hr_zones.rest={watch_rhr_cfg} vs rHR real media {rhr_real_mean} bpm (mín {rhr_real_min}).",
            "[límite] Movimiento PPG (Bent et al., 2020, npj Digital Medicine): el error óptico de muñeca crece ~+30 % en actividad física frente a reposo.",
            "[límite] Fuerza (Zhang et al., 2020): el PPG óptico subestima el pulso en pesas (~−7 a −10+ bpm); en natación el error acuático alcanza 13 a >50 bpm (agua, brazada, vasoconstricción).",
            "[límite] Pa:Hr exige esfuerzo continuo y terreno llano; el Bip 6 no tiene barómetro (y el GPS se elimina por privacidad), por lo que pendientes y tramos caminando sesgan la deriva.",
            vo2_note,
        ],
        "calibration": {
            "rhr_real_mean": rhr_real_mean,
            "rhr_real_min": rhr_real_min,
            "hrmax_obs": hrmax_obs,
            "watch_rhr_cfg": watch_rhr_cfg,
            "watch_hrmax_cfg": watch_hrmax_cfg,
            "hrmax_hi": hrmax_hi,
            "overall_bias_pct": overall_bias,
            "overall_bias_hi_pct": overall_bias_hi,
            "total_real_m": round(total_real_m, 1),
            "total_real_f": round(total_real_f, 1),
            "total_real_hi": round(total_real_hi, 1),
            "total_watch_cfg": round(total_watch_cfg, 1),
            "total_intervals_trimp": round(total_iv_trimp, 1),
            "outdoor_runs_n": outdoor_runs_n,
        },
        "activities": act_comparisons,
    }

    # 3) SUEÑO: SEMANA VS FIN DE SEMANA (Depner 2019; Van Dongen 2003; Lamon 2021) + REGULARIDAD / SJL (Windred 2024; Wittmann 2006)
    sleep_rows = [d for d in daily_series if isinstance(d.get("sleep_net_min"), (int, float)) and d["sleep_net_min"] > 0]
    sleep_mins = [float(d["sleep_net_min"]) for d in sleep_rows]
    sl_mean = _mean(sleep_mins)
    sl_sd = _sample_sd(sleep_mins)
    sl_min = min(sleep_mins) if sleep_mins else None
    sl_max = max(sleep_mins) if sleep_mins else None
    sl_range = (sl_max - sl_min) if (sl_min is not None and sl_max is not None) else None
    sl_scores = [float(d["sleep_score"]) for d in sleep_rows if isinstance(d.get("sleep_score"), (int, float))]
    sl_score_last3 = _mean(sl_scores[-3:]) if sl_scores else None

    jumps = [abs(sleep_mins[i] - sleep_mins[i - 1]) for i in range(1, len(sleep_mins))]
    avg_jump = round(_mean(jumps) or 0.0) if jumps else None
    short_nights = sum(1 for m in sleep_mins if m < 420)
    late_beds = [
        d["sleep_start"]
        for d in sleep_rows
        if isinstance(d.get("sleep_start"), str) and "00:00" <= d["sleep_start"] < "06:00"
    ]

    # 3a) Separacion Semana (lun-vie) vs Fin de semana (sab-dom) — Depner et al. (2019)
    wk_mins: list[float] = []
    we_mins: list[float] = []
    missing_wk_dates: list[str] = []
    missing_we_dates: list[str] = []
    for d in daily_series:
        try:
            iso_wd = date.fromisoformat(d["date"]).isoweekday()
        except ValueError:
            continue
        sm = d.get("sleep_net_min")
        if iso_wd <= 5:
            if isinstance(sm, (int, float)) and sm > 0:
                wk_mins.append(float(sm))
            else:
                missing_wk_dates.append(d["date"])
        else:
            if isinstance(sm, (int, float)) and sm > 0:
                we_mins.append(float(sm))
            else:
                missing_we_dates.append(d["date"])

    wk_mean = _mean(wk_mins)
    we_mean = _mean(we_mins)
    rebound_delta = round(we_mean - wk_mean) if (wk_mean is not None and we_mean is not None) else None
    wk_deficit_vs_7h = round(sum(max(0.0, 420.0 - m) for m in wk_mins)) if wk_mins else 0

    # 3b) Regularidad horaria y Social Jetlag (solo sobre noches con horarios BioSync)
    wk_mids: list[float] = []
    we_mids: list[float] = []
    wk_durs_bio: list[float] = []
    we_durs_bio: list[float] = []
    for d in sleep_rows:
        s_rel = d.get("sleep_start_rel_min")
        e_rel = d.get("sleep_end_rel_min")
        if not isinstance(s_rel, (int, float)) or not isinstance(e_rel, (int, float)):
            continue
        try:
            iso_wd = date.fromisoformat(d["date"]).isoweekday()
        except ValueError:
            continue
        mid = (float(s_rel) + float(e_rel)) / 2.0
        dur = float(e_rel) - float(s_rel)
        if iso_wd <= 5:
            wk_mids.append(mid)
            wk_durs_bio.append(dur)
        else:
            we_mids.append(mid)
            we_durs_bio.append(dur)

    n_wk_bio = len(wk_mids)
    n_we_bio = len(we_mids)
    sjl_min: int | None = None
    msf_sc_hhmm: str | None = None
    msw_hhmm: str | None = None
    msf_hhmm: str | None = None
    if n_wk_bio >= 3 and n_we_bio >= 2:
        msw = _mean(wk_mids)
        msf = _mean(we_mids)
        sd_w = _mean(wk_durs_bio) or 0.0
        sd_f = _mean(we_durs_bio) or 0.0
        sd_week = (5.0 * sd_w + 2.0 * sd_f) / 7.0
        assert msw is not None and msf is not None
        msf_sc = msf - 0.5 * (sd_f - sd_week) if sd_f > sd_w else msf
        sjl_min = round(abs(msf - msw))
        msw_hhmm = _fmt_hhmm_rel(msw)
        msf_hhmm = _fmt_hhmm_rel(msf)
        msf_sc_hhmm = _fmt_hhmm_rel(msf_sc)
        sjl_status = f"SJL {sjl_min // 60}h {sjl_min % 60:02d}m (MSW {msw_hhmm} · MSF {msf_hhmm} · MSFsc {msf_sc_hhmm})"
    else:
        sjl_status = f"Pendiente (se requieren ≥3 noches lun–vie y ≥2 sáb–dom con BioSync; actual: {n_wk_bio} lun–vie, {n_we_bio} sáb–dom)"

    wk_txt = f"{int(wk_mean)//60}h {int(wk_mean)%60:02d}m (n={len(wk_mins)})" if wk_mean is not None else "—"
    we_txt = f"{int(we_mean)//60}h {int(we_mean)%60:02d}m (n={len(we_mins)})" if we_mean is not None else "—"
    reb_txt = (
        f"{'+' if rebound_delta >= 0 else '−'}{abs(rebound_delta)//60}h {abs(rebound_delta)%60:02d}m"
        if rebound_delta is not None
        else "—"
    )

    sleep_algo = {
        "id": "sleep_regularity",
        "title": "Sueño: Rebote semanal y Regularidad (Depner 2019 · Windred 2024)",
        "verdict_vs_watch": "Expone déficit lun–vie y desfase que Zepp* oculta",
        "verdict_level": "warn" if (sl_sd and sl_sd > 75) or (rebound_delta and rebound_delta > 90) else "ok",
        "paper": "Depner et al. (2019, Current Biology) · Van Dongen et al. (2003, SLEEP) · Lamon et al. (2021, Physiol. Rep.) · Windred et al. (2024, Sleep) · Wittmann (2006) / Roenneberg (2012, SJL)",
        "formula": "Media lun–vie vs sáb–dom, déficit acumulado <7 h, SD/amplitud de duración y SJL = |MSF − MSW| (solo si n_wk≥3 y n_we≥2 BioSync)",
        "watch_side": {
            "name": "Zepp sleepScore* (noche aislada)",
            "value": f"Últimas {min(3, len(sl_scores))} noches: {round(sl_score_last3, 1) if sl_score_last3 else '—'}* / 100",
            "problem": "Puntúa cada noche de forma aislada: dormir largo el fin de semana eleva el puntaje aunque exista fuerte déficit entre semana e irregularidad horaria.",
        },
        "open_side": {
            "name": "Análisis semanal separado (sin proxy /100)",
            "value": f"Lun–vie {wk_txt} vs Sáb–dom {we_txt} (rebote {reb_txt}) · SD ±{round(sl_sd or 0)} min",
            "feedback": (
                f"[medido] Lun–vie: {wk_txt} (déficit acumulado vs 7 h: {wk_deficit_vs_7h//60}h {wk_deficit_vs_7h%60:02d}m"
                + (f"; falta noche MNAR: {', '.join(missing_wk_dates)}" if missing_wk_dates else "")
                + f"). Sáb–dom: {we_txt} (rebote {reb_txt}). "
                f"Amplitud total: {int(sl_min or 0)//60}h {int(sl_min or 0)%60:02d}m–{int(sl_max or 0)//60}h {int(sl_max or 0)%60:02d}m (SD ±{round(sl_sd or 0)} min, {short_nights} noches <7 h). "
                f"Social Jetlag: {sjl_status}."
            ),
        },
        "audit_checks": [
            f"[medido] Separación Depner (2019): lun–vie n={len(wk_mins)} ({wk_txt}) vs sáb–dom n={len(we_mins)} ({we_txt}), rebote {reb_txt}; recuperar el fin de semana no revierte del todo la pérdida de sensibilidad a la insulina ni el desfase metabólico.",
            "[límite percepción] Van Dongen et al. (2003, SLEEP): tras varias noches de 4–6 h, la somnolencia subjetiva se estanca aunque el rendimiento cognitivo sigue cayendo — contrasta siempre con tu sensación matutina en el diario.",
            "[límite anabólico] Lamon et al. (2021, Physiol. Rep.): midió privación TOTAL de 1 noche (−18 % síntesis proteica muscular, +21 % cortisol, −24 % testosterona); úsalo como señal de dirección anabólica, no como magnitud exacta para noches de ~5 h.",
            f"[límite SJL/SRI] Social Jetlag (Wittmann 2006 / Roenneberg 2012): {sjl_status}. El SRI estricto de Windred (2024, UK Biobank n=60.977, edad media ~62 años) requiere matriz minuto a minuto ≥14 noches.",
            "[límite hardware] Las fases Profundo*/REM*/Ligero* son estimaciones PPG+acelerómetro sin validación PSG publicada del Bip 6.",
        ],
        "stats": {
            "nights": len(sleep_mins),
            "mean_min": round(sl_mean) if sl_mean is not None else None,
            "sd_min": round(sl_sd) if sl_sd is not None else None,
            "range_min": round(sl_range) if sl_range is not None else None,
            "avg_jump_min": avg_jump,
            "short_nights": short_nights,
            "late_bedtimes": late_beds,
            "weekday_vs_weekend": {
                "n_wk": len(wk_mins),
                "wk_mean_min": round(wk_mean) if wk_mean is not None else None,
                "wk_deficit_vs_7h_min": wk_deficit_vs_7h,
                "missing_wk_dates": missing_wk_dates,
                "n_we": len(we_mins),
                "we_mean_min": round(we_mean) if we_mean is not None else None,
                "missing_we_dates": missing_we_dates,
                "rebound_delta_min": rebound_delta,
            },
            "regularity_and_sjl": {
                "n_wk_biosync": n_wk_bio,
                "n_we_biosync": n_we_bio,
                "msw_hhmm": msw_hhmm,
                "msf_hhmm": msf_hhmm,
                "msf_sc_hhmm": msf_sc_hhmm,
                "social_jetlag_min": sjl_min,
                "social_jetlag_status": sjl_status,
            },
        },
    }

    # 4) AUDITORIA DE CALIDAD DE SENAL, HARDWARE REAL Y SEMAFORO DE FIABILIDAD
    partial_stress_days = [
        f"{d['date']} ({d['stress_avg']}* en {d['stress_valid_hours']}h)"
        for d in daily_series
        if d.get("stress_avg") and d.get("stress_valid_hours") is not None and d["stress_valid_hours"] < 16
    ]
    lt90_pts = [p for p in spo2_series if p["spo2"] < 90]
    clustered_lt90 = 0
    for i in range(1, len(lt90_pts)):
        if lt90_pts[i]["ts"] - lt90_pts[i - 1]["ts"] <= 900:
            clustered_lt90 += 1
    spo2_sleep_days = [d for d in daily_series if d.get("spo2_sleep")]
    clean_recent_spo2 = sum(1 for d in spo2_sleep_days[-2:] if (d["spo2_sleep"].get("lt90_clustered_pairs") or 0) == 0)

    aligned_days = sum(1 for d in daily_series if d.get("hr_aligned") is True)
    shifted_days = sum(1 for d in daily_series if d.get("hr_aligned") is False)
    total_bio_days = aligned_days + shifted_days

    missing_sleep_dates = [d["date"] for d in daily_series if not d.get("sleep_net_min")]
    few_nights = [f"n={n} {name}" for n, name in ((len(hrv_rows), "HRV"), (len(sleep_mins), "sueño")) if n < 14]
    active_biases = [
        *(
            [f"Muestra corta ({', '.join(few_nights)}; menos de 14 noches): SWC y tendencias aún en calibración."]
            if few_nights
            else []
        ),
        "Arranque en frío de CTL/ATL en Intervals.icu: los primeros 14–42 días subestiman fitness crónico real.",
        f"Datos faltantes no aleatorios (MNAR): {len(missing_sleep_dates)} día(s) sin sueño ({', '.join(missing_sleep_dates) or 'ninguno'}) y {len(partial_stress_days)} día(s) con estrés parcial <16 h.",
        "Extrapolación de estudios: UK Biobank (Windred, edad media ~62 años), cohorte observacional WHOOP (Leota), laboratorio corto (Depner/Lamon) y ausencia de validación PSG publicada para Amazfit Bip 6.",
        "Factores no medidos automáticamente: cena tardía, hidratación, estrés mental, temperatura ambiente y cafeína/pre-entreno si no se anotan en el diario.",
        "Anti-ortosomnia (Baron et al., JCSM 2017): evitar obsesionarse con porcentajes diarios de fases ópticas estimadas; prioriza regularidad horaria y bienestar subjetivo.",
    ]

    reliability_and_biases = {
        "hardware_spec": "Amazfit Bip 6 · Sensor óptico BioTracker 6.0 PPG (5PD+2LED) · Sin ECG, sin barómetro, sin temperatura cutánea y sin EDA.",
        "oximetry_standard": "ISO 80601-2-61 / AASM (Arms ≤ 3,5–4 %, promediado ≤ 3 s en PSG frente a suavizado de muñeca): la SpO₂ del reloj sirve solo como tendencia basal, nunca para diagnosticar o descartar apnea.",
        "semaphore": {
            "alta": [
                "Duración total de sueño",
                "Horarios de inicio/fin en noches BioSync",
                "FC reposo nocturna (rHR)",
                "Media móvil 7d de HRV (con n ≥ 14)",
                "FC en carrera continua estacionaria",
                "PAI 7d* (como dosis cardiovascular poblacional)",
            ],
            "media": [
                "Fases ópticas estimadas* (Profundo*/REM*/Ligero*)",
                "VO₂Max* (error individual >10 % MAPE)",
                "Pa:Hr sin barómetro ni altimetría GPS",
            ],
            "baja": [
                "FC óptica en pesas (−7 a −10+ bpm)",
                "FC óptica en natación (13 a >50 bpm)",
                "SpO₂ puntual aislada <95 % sin clúster",
                "HRV de 1 sola noche (ruido ~10–12 %)",
                "Estrés* en días parciales (<16 h, sesgo MNAR)",
            ],
        },
        "active_biases": active_biases,
    }

    quality_algo = {
        "id": "signal_quality",
        "title": "Auditoría de señal, hardware Bip 6 y sesgos",
        "verdict_vs_watch": "Evita falsas alarmas y delimita el hardware",
        "verdict_level": "info",
        "paper": "Hardware BioTracker 6.0 (5PD+2LED) · ISO 80601-2-61 / AASM (SpO₂) · Baron et al. (2017, JCSM) · Auditoría MNAR y 1:1",
        "formula": "Filtro MNAR (<16 h), clústeres SpO₂ (<90 % en ≤15 min), alineación 1:1 heart_rate.today y semáforo de fiabilidad",
        "watch_side": {
            "name": "Resumen estándar de Zepp*",
            "value": f"Estrés parcial sin aviso: {len(partial_stress_days)} · Días HR corridos: {shifted_days}",
            "problem": "No advierte horas faltantes en estrés (MNAR), omite minutos en heart_rate.today sin timestamp y presenta fases/SpO₂ sin declarar incertidumbre del PPG de muñeca.",
        },
        "open_side": {
            "name": "Control de calidad local",
            "value": f"HR 1:1 en {aligned_days}/{total_bio_days} snaps · SpO₂ <90 %: {len(lt90_pts)} pts ({clustered_lt90} par consecutivo)",
            "feedback": (
                f"[medido] Estrés parcial (<16 h): {', '.join(partial_stress_days) or 'ninguno'}. "
                f"En SpO₂ nocturno, {clean_recent_spo2}/{min(2, len(spo2_sleep_days))} últimas noches tuvieron 0 pares consecutivos <90 %. "
                "Hardware Bip 6: BioTracker 6.0 PPG (5PD+2LED), sin ECG, sin barómetro, sin temperatura cutánea, sin EDA y sin frecuencia respiratoria exportada (null)."
            ),
        },
        "audit_checks": [
            "[hardware] Amazfit Bip 6: BioTracker 6.0 PPG (5PD+2LED); sin ECG, sin barómetro, sin temperatura cutánea y sin EDA.",
            "[estándar] Oximetría ISO 80601-2-61 / AASM (Arms ≤ 3,5–4 %, promediado ≤ 3 s en PSG vs suavizado de muñeca): SpO₂ es solo tendencia basal, nunca diagnóstico de apnea.",
            "[honestidad] Sí mejoramos al reloj en: Banister calibrado, control de estacionariedad Pa:Hr, SWC de HRV, separación lun–vie vs sáb–dom y detección de sesgos MNAR.",
            "[honestidad] NO podemos mejorar sin hardware externo: fases EEG, FC precisa en fuerza/agua (requiere banda de pecho), altimetría ni frecuencia respiratoria (null).",
        ],
        "stats": {
            "partial_stress_days": partial_stress_days,
            "spo2_lt90_total": len(lt90_pts),
            "spo2_lt90_clustered_pairs": clustered_lt90,
            "hr_aligned_days": aligned_days,
            "hr_shifted_days": shifted_days,
            "respiration_available": False,
        },
        "reliability_and_biases": reliability_and_biases,
    }

    return {
        "methodology": "Separa [medido], [algoritmo validado], [heurística local no validada] y [límite de muestra/sensor] sobre tus JSON locales sin GPS.",
        "reliability_and_biases": reliability_and_biases,
        "algorithms": [load_algo, autonomic_algo, sleep_algo, quality_algo],
    }
