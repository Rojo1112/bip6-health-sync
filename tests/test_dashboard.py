#!/usr/bin/env python3
"""Pruebas unitarias y de seguridad HTTP con fixtures sinteticos (sin datos personales)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import http.client
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import GPS_BLOCKED_KEYS  # noqa: E402
from dashboard.algorithms import _calc_pahr_decoupling, _load_stream_map, watch_bias_text  # noqa: E402
from dashboard.metrics import (  # noqa: E402
    SYMPTOMS,
    _audit_hr_today,
    build_agent_brief_markdown,
    _classify_stimulant_formula,
    _hr_clock,
    _hr_time_anchors,
    _is_caffeine_intake,
    _merge_day_watch_payload,
    _sleep_message,
    _verdict_message,
    build_overview,
    compute_data_version,
    load_activity_detail,
    save_athlete_profile,
    save_journal_entry,
)
from dashboard.server import LocalDashboardServer, make_handler  # noqa: E402
from intervals.sync_intervals import merge_by_id  # noqa: E402


def _find_gps_keys(node: object, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            kl = str(k).lower()
            cur = f"{path}.{k}" if path else str(k)
            if kl in GPS_BLOCKED_KEYS:
                hits.append(cur)
            hits.extend(_find_gps_keys(v, cur))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            hits.extend(_find_gps_keys(item, f"{path}[{idx}]"))
    return hits


def _build_synthetic_data_dir(base: Path) -> None:
    """Genera un dataset sintetico completo (wellness, actividades, streams ~1 Hz y snapshots)."""
    (base / "intervals_streams").mkdir(parents=True, exist_ok=True)
    (base / "watch_snapshots").mkdir(parents=True, exist_ok=True)

    wellness = {
        "fetched_at": "2025-05-04T10:30:00-05:00",
        "items": [
            {
                "id": "2025-05-01",
                "sleepSecs": 27000,
                "sleepScore": 84,
                "restingHR": 52,
                "hrv": 90.0,
                "steps": 6200,
                "ctl": 12.0,
                "atl": 14.0,
                "respiration": None,
                "latlng": [[1.23, -4.56]],
            },
            {
                "id": "2025-05-02",
                "sleepSecs": 19800,
                "sleepScore": 68,
                "restingHR": 55,
                "hrv": 78.0,
                "steps": 7500,
                "ctl": 12.5,
                "atl": 18.0,
                "respiration": None,
            },
            {
                "id": "2025-05-03",
                "sleepSecs": 28800,
                "sleepScore": 86,
                "restingHR": 53,
                "hrv": 88.0,
                "steps": 8100,
                "ctl": 13.0,
                "atl": 17.5,
                "respiration": None,
            },
            {
                "id": "2025-05-04",
                "sleepSecs": 27000,
                "sleepScore": 82,
                "restingHR": 57,
                "hrv": None,
                "steps": 3100,
                "ctl": 14.2,
                "atl": 24.0,
                "respiration": None,
            },
        ],
    }
    (base / "intervals_wellness.json").write_text(json.dumps(wellness), encoding="utf-8")

    activities = {
        "fetched_at": "2025-05-04T10:30:00-05:00",
        "items": [
            {
                "id": "syn_run_01",
                "start_date_local": "2025-05-03T21:15:00",
                "type": "Run",
                "name": "Trote sintetico 5k",
                "moving_time": 1800,
                "elapsed_time": 1800,
                "distance": 5000.0,
                "average_speed": 2.78,
                "average_heartrate": 162,
                "max_heartrate": 190,
                "average_cadence": 84.0,
                "calories": 380,
                "icu_training_load": 54.0,
                "trimp": 92.0,
                "start_latlng": [10.0, -70.0],
            },
            {
                "id": "syn_swim_01",
                "start_date_local": "2025-05-02T17:00:00",
                "type": "Swim",
                "name": "Natacion sintetica",
                "moving_time": 600,
                "elapsed_time": 600,
                "distance": 400.0,
                "average_heartrate": 130,
                "max_heartrate": 155,
                "calories": 120,
                "icu_training_load": 10.0,
                "trimp": 12.0,
            },
            {
                "id": "syn_wt_01",
                "start_date_local": "2025-05-01T18:00:00",
                "type": "WeightTraining",
                "name": "Fuerza sintetica",
                "moving_time": 2400,
                "elapsed_time": 2400,
                "distance": 0.0,
                "average_heartrate": 115,
                "max_heartrate": 148,
                "calories": 210,
                "icu_training_load": 20.0,
                "trimp": 25.0,
            },
        ],
    }
    (base / "intervals_activities.json").write_text(json.dumps(activities), encoding="utf-8")

    # Stream ~1 Hz sintetico para carrera (con deriva, desacople Pa:Hr y >30% caminata no estacionaria)
    t_run = list(range(0, 1800))
    hr_run = [154 if i < 900 else 170 for i in t_run]
    hr_run[-1] = 190
    vel_run = [1.4 if i < 650 else (2.85 if i < 900 else 2.72) for i in t_run]
    cad_run = [84 for _ in t_run]
    (base / "intervals_streams" / "syn_run_01.json").write_text(
        json.dumps(
            {
                "streams": [
                    {"type": "time", "data": t_run},
                    {"type": "heartrate", "data": hr_run},
                    {"type": "velocity_smooth", "data": vel_run},
                    {"type": "cadence", "data": cad_run},
                    {"type": "latlng", "data": [[0, 0]]},
                ]
            }
        ),
        encoding="utf-8",
    )

    t_wt = list(range(0, 1200))
    hr_wt = [115 for _ in t_wt]
    (base / "intervals_streams" / "syn_wt_01.json").write_text(
        json.dumps(
            {
                "streams": [
                    {"type": "time", "data": t_wt},
                    {"type": "heartrate", "data": hr_wt},
                ]
            }
        ),
        encoding="utf-8",
    )

    # Timestamps locales exactos para SpO2 nocturno el 2025-05-04 (01:00..08:30)
    midnight_04 = datetime(2025, 5, 4, 0, 0).timestamp()
    spo2_pts = [
        {"time": int(midnight_04 + (70 + i * 30) * 60), "spo2": 96 + (i % 3)}
        for i in range(12)
    ]
    # Incluir un timestamp fuera de rango para verificar defensa _safe_fromtimestamp
    spo2_pts.append({"time": 99999999999999, "spo2": 95})

    stages_04 = [
        {"model": 4, "start": 1500, "stop": 1560},  # 01:00-02:00 light
        {"model": 5, "start": 1561, "stop": 1640},  # 02:01-03:20 deep
        {"model": 7, "start": 1641, "stop": 1710},  # 03:21-04:30 rem
        {"model": 4, "start": 1711, "stop": 1820},  # 04:31-06:20 light
        {"model": 8, "start": 1821, "stop": 1835},  # 06:21-06:35 wake
        {"model": 7, "start": 1836, "stop": 1950},  # 06:36-08:30 rem
    ]
    stage_consts = {"LIGHT_STAGE": 4, "DEEP_STAGE": 5, "REM_STAGE": 7, "WAKE_STAGE": 8}

    # Snapshot dia 03 (desfasado en heart_rate.today: faltan 20 min)
    snap_03 = {
        "received_at": "2025-05-03T09:00:00-05:00",
        "payload": {
            "app_version": "1.2.0",
            "device": {"deviceName": "Amazfit Bip 6"},
            "daily": {"steps": 1200, "steps_target": 8000, "calories": 120, "battery": 80},
            "heart_rate": {
                "last": 64,
                "resting": 53,
                "today": [55] * 520,  # esperado 540 -> faltan 20 min -> aligned False
            },
            "sleep": {
                "info": {"totalTime": 480, "deepTime": 90, "startTime": 1460, "endTime": 1940, "score": 86},
                "stage_constants": stage_consts,
                "stages": stages_04,
            },
            "spo2": {"last_few_hour": []},
            "stress": {"last_week": [0, 0, 0, 30, 32, 31, 35], "last_week_by_hour": [30] * 168},
            "pai": {"total": 85, "last_week": [15, 10, 0, 20, 10, 15, 15]},
            "workout": {
                "status": {"vo2Max": 45, "trainingLoad": 50, "fullRecoveryTime": 24},
                "hr_zones": {"rest": 65, "range": [120, 140, 160, 180, 199]},
            },
        },
    }
    (base / "watch_snapshots" / "2025-05-03_090000.json").write_text(json.dumps(snap_03), encoding="utf-8")

    # Snapshot dia 04 (alineado 1:1 -> 540 min exactos a las 09:00)
    snap_04 = {
        "received_at": "2025-05-04T09:00:00-05:00",
        "payload": {
            "app_version": "1.2.0",
            "device": {"deviceName": "Amazfit Bip 6"},
            "daily": {"steps": 3100, "steps_target": 8000, "calories": 240, "battery": 74},
            "heart_rate": {
                "last": 71,
                "resting": 57,
                "today": [58] * 540,
            },
            "sleep": {
                "info": {"totalTime": 465, "deepTime": 80, "startTime": 1500, "endTime": 1950, "score": 82},
                "stage_constants": stage_consts,
                "stages": stages_04,
            },
            "spo2": {"last_few_hour": spo2_pts},
            "stress": {"last_week": [0, 0, 30, 32, 31, 35, 42], "last_week_by_hour": [35] * 156 + [0] * 12},
            "pai": {"total": 110, "last_week": [25, 15, 10, 0, 20, 10, 15]},
            "workout": {
                "status": {"vo2Max": 45, "trainingLoad": 90, "fullRecoveryTime": 48},
                "hr_zones": {"rest": 65, "range": [120, 140, 160, 180, 199]},
            },
            "longitude": -73.0,
        },
    }
    (base / "watch_snapshots" / "2025-05-04_090000.json").write_text(json.dumps(snap_04), encoding="utf-8")
    (base / "watch_latest.json").write_text(json.dumps(snap_04), encoding="utf-8")

    # Diario sintetico con cafeina <8.8h antes de dormir (Gardiner 2023)
    journal = {
        "schema": "bip6-journal-v1",
        "entries": {
            "2025-05-03": {
                "date": "2025-05-03",
                "preworkout": "1 cafe",
                "preworkout_time": "18:00",
                "morning_feel": 7,
            }
        },
    }
    (base / "journal.json").write_text(json.dumps(journal), encoding="utf-8")


def _write_wellness(
    base: Path, nights: list[tuple[str, int, int | None, float | None]], loads: dict[str, float] | None = None
) -> None:
    """Escribe bienestar sintetico (fecha, minutos de sueno, rHR, HRV) y, si se pide, una sesion con carga por fecha."""
    (base / "intervals_streams").mkdir(parents=True, exist_ok=True)
    (base / "watch_snapshots").mkdir(parents=True, exist_ok=True)
    items = [
        {"id": day, "sleepSecs": mins * 60, "restingHR": rhr, "hrv": hrv, "steps": 5000}
        for day, mins, rhr, hrv in nights
    ]
    (base / "intervals_wellness.json").write_text(
        json.dumps({"fetched_at": f"{nights[-1][0]}T12:00:00-05:00", "items": items}), encoding="utf-8"
    )
    (base / "intervals_activities.json").write_text(
        json.dumps(
            {
                "fetched_at": f"{nights[-1][0]}T12:00:00-05:00",
                "items": [
                    {
                        "id": f"load_{day}", "start_date_local": f"{day}T10:00:00", "type": "WeightTraining",
                        "name": "Fuerza sintetica", "moving_time": 3600, "elapsed_time": 3600, "distance": 0.0,
                        "average_heartrate": 130, "max_heartrate": 160, "icu_training_load": load,
                    }
                    for day, load in sorted((loads or {}).items(), reverse=True)
                ],
            }
        ),
        encoding="utf-8",
    )


def _at(day: str, hour: int = 20) -> datetime:
    """Momento en que se abre el panel, para que las pruebas no dependan de la fecha real."""
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00").astimezone()


def _day_verdict(
    nights: list[tuple[str, int, int | None, float | None]], loads: dict[str, float] | None = None
) -> dict:
    """Veredicto de la ultima noche de la lista."""
    with tempfile.TemporaryDirectory() as tmp:
        _write_wellness(Path(tmp), nights, loads)
        return build_overview(Path(tmp))["executive_verdict"]["by_day"][nights[-1][0]]


def _steady_nights(count: int, minutes: int = 450) -> list[tuple[str, int, int | None, float | None]]:
    """Noches estables desde el 2025-05-01, con HRV que oscila un poco para tener banda propia."""
    return [(f"2025-05-{i + 1:02d}", minutes, 55, 80.0 + (i % 3) * 4) for i in range(count)]


class DashboardMetricsTests(unittest.TestCase):
    def test_synthetic_overview_algorithms_and_cross_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            _build_synthetic_data_dir(data_dir)
            ov = build_overview(data_dir)

            self.assertEqual(_find_gps_keys(ov), [])
            by_day = {d["date"]: d for d in ov["daily_series"]}
            self.assertIn("2025-05-04", by_day)
            d04 = by_day["2025-05-04"]
            self.assertEqual(d04["sleep_net_min"], 450)
            self.assertEqual(d04["rhr"], 57)
            self.assertTrue(d04["hr_aligned"])
            self.assertFalse(by_day["2025-05-03"]["hr_aligned"])
            self.assertEqual(d04["spo2_sleep"]["lt90"], 0)
            self.assertGreaterEqual(d04["spo2_sleep"]["count"], 10)

            # Vista nocturna multimodal + respiracion honesta (null) + asteriscos en fases PPG
            sd04 = ov["sleep_diagnostics"]["by_day"]["2025-05-04"]
            self.assertEqual(len(sd04["meters"]), 5)
            deep_m = next(m for m in sd04["meters"] if m["id"] == "deep")
            rem_m = next(m for m in sd04["meters"] if m["id"] == "rem")
            self.assertTrue(deep_m["label"].endswith("*"))
            self.assertTrue(rem_m["label"].endswith("*"))
            self.assertNotEqual(deep_m["status"], "alert")
            self.assertIn("Baron", ov["sleep_diagnostics"]["anti_orthosomnia_note"])
            self.assertGreater(len(sd04["night_hr_points"]), 50)
            self.assertGreater(len(sd04["night_spo2_points"]), 5)
            self.assertFalse(sd04["respiration"]["available"])

            # Auditoria de 4 algoritmos abiertos + reglas cientificas
            algos = {a["id"]: a for a in ov["algorithm_audit"]["algorithms"]}
            self.assertEqual(set(algos.keys()), {"load", "autonomic", "sleep_regularity", "signal_quality"})
            calib = algos["load"]["calibration"]
            self.assertEqual(calib["watch_rhr_cfg"], 65)
            self.assertLess(calib["rhr_real_mean"], calib["watch_rhr_cfg"])
            self.assertLess(calib["overall_bias_pct"], 0.0)
            run_cmp = next(a for a in algos["load"]["activities"] if a["id"] == "syn_run_01")
            self.assertGreater(run_cmp["banister_real_m"], run_cmp["banister_watch_cfg"])
            self.assertIsNotNone(run_cmp["pahr"])
            self.assertTrue(run_cmp["pahr"]["non_stationary"])
            self.assertGreater(run_cmp["pahr"]["walk_pct"], 25.0)
            self.assertIsNotNone(algos["autonomic"]["stats"]["swc_lo_ms"])
            self.assertNotIn("regularity_proxy", algos["sleep_regularity"]["stats"])
            self.assertIsNone(algos["sleep_regularity"]["stats"]["regularity_and_sjl"]["social_jetlag_min"])
            self.assertFalse(algos["signal_quality"]["stats"]["respiration_available"])
            self.assertIn("semaphore", ov["algorithm_audit"]["reliability_and_biases"])

            # Retroalimentacion cruzada T-1 -> Noche y Hoy + Swim PPG + Leota <4h + Gardiner cafeina
            cross = ov["cross_analysis"]
            types_map = {wt["type"]: wt for wt in cross["by_workout_type"]}
            self.assertIn("Run", types_map)
            self.assertIn("WeightTraining", types_map)
            self.assertIn("Swim", types_map)
            self.assertTrue(types_map["Run"]["is_running"])
            self.assertTrue(types_map["WeightTraining"]["ppg_caveat"])
            self.assertTrue(types_map["Swim"]["ppg_caveat"])
            self.assertNotIn("spo2_min_avg", types_map["WeightTraining"]["next_night"])
            self.assertIn("spo2_median_avg", types_map["WeightTraining"]["next_night"])

            # Regla Leota <4h (21:15 + 30m = 21:45 -> sueno 01:00 = 3h 15m < 4h)
            self.assertEqual(len(cross["late_exercise_alerts"]), 1)
            self.assertLess(cross["late_exercise_alerts"][0]["gap_hours"], 4.0)
            # Regla Gardiner cafeina (18:00 -> 01:00 = 7.0h < 8.8h)
            self.assertEqual(len(cross["caffeine_alerts"]), 1)
            self.assertEqual(cross["caffeine_alerts"][0]["level"], "warn")

            rf = cross["running_focus"]
            self.assertIsNotNone(rf)
            self.assertEqual(rf["activity_id"], "syn_run_01")
            self.assertEqual(rf["next_night"]["date"], "2025-05-04")
            # Con 3 dias previos no hay base: ni diferencia ni aviso de pulso alto.
            self.assertIsNone(rf["next_night"]["rhr_delta"])
            self.assertFalse(rf["next_night"]["rhr_high"])
            self.assertTrue(rf["next_night"]["was_running"])
            self.assertTrue(rf["pahr_non_stationary"])

            groups = {g["category"]: g for g in cross["groups_comparison"]}
            self.assertEqual(groups["run"]["n"], 1)
            self.assertEqual(groups["other"]["n"], 2)

            # Veredicto ejecutivo heuristico (sin bono +5 por SpO2 normal)
            ev = ov["executive_verdict"]
            self.assertTrue(ev["is_heuristic"])
            self.assertIn("no validados", ev["heuristic_label"])
            self.assertNotIn("+5", ev["formula_note"])
            # Solo hay 3 dias previos: no se emite puntaje ni permiso.
            self.assertIsNone(ev["readiness_score"])
            self.assertEqual(ev["status_level"], "info")
            self.assertEqual(len(ev["cards"]), 3)

            # Detalle de actividad y rechazo de path traversal
            detail = load_activity_detail(data_dir, "syn_run_01")
            self.assertIsNotNone(detail)
            assert detail is not None
            self.assertEqual(_find_gps_keys(detail), [])
            self.assertEqual(detail["hr_max"], 190)
            self.assertGreater(detail["drift"]["delta_hr"], 10.0)

            self.assertEqual(_load_stream_map(data_dir, "../intervals_wellness"), {})
            self.assertIsNone(load_activity_detail(data_dir, "../intervals_wellness"))

    def test_journal_validation_and_0600_perms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ddir = Path(td)
            res = save_journal_entry(
                ddir,
                {
                    "date": "2025-05-04",
                    "preworkout": "Ninguno",
                    "preworkout_time": "08:30",
                    "morning_feel": 7,
                    "rpe": 8,
                    "notes": "Piernas cargadas",
                },
            )
            self.assertEqual(res["total_entries"], 1)
            jpath = ddir / "journal.json"
            self.assertEqual(stat.S_IMODE(os.stat(jpath).st_mode), 0o600)

            with self.assertRaises(ValueError):
                save_journal_entry(ddir, {"date": "2025-13-40", "morning_feel": 5})
            with self.assertRaises(ValueError):
                save_journal_entry(ddir, {"date": "2025-05-04", "morning_feel": 11})
            with self.assertRaises(ValueError):
                save_journal_entry(ddir, {"date": "2025-05-04", "morning_feel": True})
            with self.assertRaises(ValueError):
                save_journal_entry(ddir, {"date": "2025-05-04", "rpe": False})
            with self.assertRaises(ValueError):
                save_journal_entry(ddir, {"date": "2025-05-04", "preworkout_time": "25:99"})

    def test_caffeine_filter_preventive_pahr_short_and_hrv_swc(self) -> None:
        # 1) Filtro de estimulantes: negaciones y suplementos no estimulantes no deben disparar alerta.
        for non_stim in (
            "Pre-entreno sin cafeína",
            "Pre-entreno sin cafeina",
            "Café descafeinado",
            "Pre-entreno stim-free",
            "1 scoop creatina",
            "1 scoop whey + sal",
            "Electrolitos y agua",
            "ninguno",
        ):
            self.assertFalse(_is_caffeine_intake(non_stim), f"Falso positivo para: {non_stim}")
        for stim in (
            "Pre-entreno (~1 scoop completo)",
            "Pre-entreno + creatina",
            "Café cargado",
            "Tinto doble",
            "Espresso",
        ):
            self.assertTrue(_is_caffeine_intake(stim), f"Falso negativo para: {stim}")

        # 2) Pa:Hr en sesiones <15 min (<900 muestras) devuelve pahr_pct = None.
        short_pahr = _calc_pahr_decoupling([2.5] * 240, [145] * 120 + [162] * 120)
        self.assertIsNotNone(short_pahr)
        assert short_pahr is not None
        self.assertIsNone(short_pahr["pahr_pct"])

        # 3) Alerta preventiva de cafeína (10:30 -> info, 15:00 -> warn con +1d) + running_focus + HRV sin bono.
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _build_synthetic_data_dir(ddir)

            # Inyectar un trote virtual corto mas reciente que no debe desplazar syn_run_01 (5 km)
            acts_p = ddir / "intervals_activities.json"
            acts = json.loads(acts_p.read_text(encoding="utf-8"))
            acts["items"].insert(
                0,
                {
                    "id": "syn_vrun_short",
                    "start_date_local": "2025-05-04T09:00:00",
                    "type": "VirtualRun",
                    "name": "Trote corto 3 min",
                    "moving_time": 200,
                    "elapsed_time": 200,
                    "distance": 230.0,
                    "average_heartrate": 140,
                    "max_heartrate": 160,
                    "icu_training_load": 3.0,
                },
            )
            acts_p.write_text(json.dumps(acts), encoding="utf-8")

            # Agregar HRV normal hoy (86 ms) para comprobar que no suma bono +4 ni produce data leakage
            well_p = ddir / "intervals_wellness.json"
            well = json.loads(well_p.read_text(encoding="utf-8"))
            well["items"][-1]["hrv"] = 86.0
            well_p.write_text(json.dumps(well), encoding="utf-8")

            # Toma a las 10:30 -> preventiva info (no se oculta)
            save_journal_entry(ddir, {"date": "2025-05-04", "preworkout": "Pre-entreno", "preworkout_time": "10:30"})
            ov_am = build_overview(ddir, _at("2025-05-04"))
            self.assertEqual(ov_am["cross_analysis"]["running_focus"]["activity_id"], "syn_run_01")
            caf_am = ov_am["cross_analysis"]["caffeine_alerts"]
            self.assertTrue(any(c.get("preventive") and c.get("level") == "info" for c in caf_am))
            self.assertIsNone(ov_am["executive_verdict"]["readiness_score"])
            self.assertNotIn("HRV 86", ov_am["executive_verdict"]["formula_note"])  # 3 noches no forman banda

            # Toma a las 15:00 -> preventiva warn con (+1d) en corte alto
            save_journal_entry(ddir, {"date": "2025-05-04", "preworkout": "Pre-entreno (~1 scoop)", "preworkout_time": "15:00"})
            ov_pm = build_overview(ddir, _at("2025-05-04"))
            caf_pm = [c for c in ov_pm["cross_analysis"]["caffeine_alerts"] if c.get("preventive")]
            self.assertEqual(len(caf_pm), 1)
            self.assertEqual(caf_pm[0]["level"], "warn")
            self.assertIn("(+1d)", caf_pm[0]["badge_label"])

    def test_daily_sync_merges_without_collisions_or_null_overwrite(self) -> None:
        # 1) Intervals merge_by_id conserva campos ya medidos si el re-sync trae None, "" o 0 temporal
        existing = [{"id": "2025-05-04", "hrv": 87.0, "restingHR": 57, "steps": 4500, "sleepSecs": 27000}]
        incoming = [{"id": "2025-05-04", "hrv": None, "restingHR": 56, "steps": 0, "sleepSecs": 0}]
        merged = merge_by_id(existing, incoming, sort_key="id")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["hrv"], 87.0)
        self.assertEqual(merged[0]["restingHR"], 56)
        self.assertEqual(merged[0]["steps"], 4500)
        self.assertEqual(merged[0]["sleepSecs"], 27000)

        # 2) _merge_day_watch_payload conserva sleep.stages, sleep.info y serie HR mas larga del mismo dia
        am_snap = {
            "sleep": {"info": {"totalTime": 450}, "stages": [{"model": 4, "start": 10, "stop": 90}]},
            "heart_rate": {"today": [60] * 400, "last": 64},
            "daily": {"steps": 1200, "calories": 150, "battery": 90},
        }
        pm_snap = {
            "sleep": {"info": None, "stages": [{"model": 4, "start": 10, "stop": 90}]},
            "heart_rate": {"today": [62] * 300, "last": 88},
            "daily": {"steps": 4600, "calories": 600, "battery": 85},
        }
        day_merged = _merge_day_watch_payload(am_snap, pm_snap)
        self.assertEqual(len(day_merged["sleep"]["stages"]), 1)
        self.assertEqual(day_merged["sleep"]["info"], {"totalTime": 450})
        self.assertEqual(len(day_merged["heart_rate"]["today"]), 400)
        self.assertEqual(day_merged["heart_rate"]["last"], 88)
        self.assertEqual(day_merged["daily"]["steps"], 4600)
        self.assertEqual(day_merged["daily"]["battery"], 85)

    def test_multi_stim_late_sleep_alert_and_daily_creatine(self) -> None:
        # Typos y clasificacion de Psychotic SAW vs generico
        self.assertTrue(_classify_stimulant_formula("Psycotich SAW 1/2 scoop")["is_psychotic_saw"])
        self.assertTrue(_classify_stimulant_formula("Psycotich SAW 1/2 scoop")["half_scoop"])
        self.assertFalse(_classify_stimulant_formula("Psychotic generico sin nombre")["is_psychotic_saw"])

        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _build_synthetic_data_dir(ddir)
            v_before = compute_data_version(ddir)
            save_athlete_profile(
                ddir,
                {
                    "weight_kg": 80.0,
                    "height_cm": 180.0,
                    "birth_date": "2000-01-01",
                    "sex": "male",
                    "creatine_daily_g": 5.0,
                },
            )
            self.assertNotEqual(v_before, compute_data_version(ddir))
            # Registrar formula multi-estimulante + RPE + creatina el 2025-05-03
            save_journal_entry(
                ddir,
                {
                    "date": "2025-05-03",
                    "preworkout": "Psychotic SAW (350mg cafeina + TeaCrine + yohimbina)",
                    "preworkout_time": "15:00",
                    "rpe": 8,
                    "creatine_taken": True,
                },
            )
            ov = build_overview(ddir)
            el = ov["energy_and_load"]
            self.assertEqual(el["athlete_profile"]["creatine_daily_g"], 5.0)
            self.assertGreaterEqual(el["athlete_profile"]["water_goal_l"], 3.0)
            self.assertEqual(el["athlete_profile"]["kcal_per_step"], round(0.00040 * 80.0, 4))
            d3 = el["by_day"]["2025-05-03"]
            d4 = el["by_day"]["2025-05-04"]
            self.assertEqual(d3["srpe_au"], 240)  # 30 min run * RPE 8
            self.assertIsNotNone(d3["eat_stim_warning"])
            self.assertEqual(d3["steps_in_workouts_est"], 5040)  # 30 min * (84*2 spm) usando cadence_spm real
            self.assertTrue(d4["stimulant_hr_confounder"])
            self.assertIn("ewma", d4["strain_plain_explanation"].lower())
            caf = ov["cross_analysis"]["caffeine_alerts"]
            self.assertEqual(len(caf), 1)
            self.assertEqual(caf[0]["level"], "warn")
            self.assertTrue(caf[0]["multi_stim"])
            self.assertIn("He et al. (2017", caf[0]["summary"])
            self.assertIn("proprietary blend", caf[0]["summary"].lower())
            # EWMA bias-corrected: dia de descanso tras sesiones previas no debe quedar clavado en Pico agudo (>1.5x)
            self.assertIsNotNone(d4["ewma_ratio"])
            self.assertLess(d4["ewma_ratio"], 1.5)
            # Sin formato "+None" y sin doble penalizacion -8 en dia posterior a multi-estimulante
            ev4 = ov["executive_verdict"]["by_day"]["2025-05-04"]
            self.assertNotIn("+None", ev4["formula_note"])
            self.assertNotIn("+-", ev4["formula_note"])
            self.assertIn("no restan", ev4["formula_note"])
            load_ins4 = next(x for x in ev4["insights"] if x["id"] == "load")
            self.assertIn("multi-estimulante", load_ins4["why"].lower())
            for ins in ev4["insights"]:
                self.assertNotIn("+None", ins["why"])

    def test_tdee_24h_budget_walk_filter_strength_cap_and_regime_detector(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            (ddir / "intervals_streams").mkdir(parents=True, exist_ok=True)
            (ddir / "watch_snapshots").mkdir(parents=True, exist_ok=True)

            save_athlete_profile(
                ddir,
                {
                    "weight_kg": 80.0,
                    "height_cm": 180.0,
                    "birth_date": "2000-01-01",
                    "sex": "male",
                    "creatine_daily_g": 5.0,
                },
            )
            wellness = {
                "fetched_at": "2025-04-05T20:00:00-05:00",
                "items": [
                    {"id": "2025-04-01", "sleepSecs": 28800, "restingHR": 58, "steps": 2000},
                    {"id": "2025-04-02", "sleepSecs": 27000, "restingHR": 56, "steps": 4000},
                    {"id": "2025-04-03", "sleepSecs": 27000, "restingHR": 57, "steps": 8000},
                    {"id": "2025-04-04", "sleepSecs": 21600, "restingHR": 56, "steps": 5000},
                    {"id": "2025-04-05", "sleepSecs": 18000, "restingHR": 64, "steps": 4500},
                ],
            }
            (ddir / "intervals_wellness.json").write_text(json.dumps(wellness), encoding="utf-8")

            # Actividades sinteticas cubriendo casos borde de auditoria energetica:
            # - 04-02: WeightTraining con calorias = 0.80*Keytel_MUJER -> mismatch alerta sin sobrescribir
            #          + Walk indoor (<50m) sin colapsar a 0 kcal + cadence >=120 sin duplicar
            # - 04-03: Walk ANTES de pre-entreno (14:30 vs toma 15:00 -> NO stim_affected) + WeightTraining post (15:05 -> met_mid)
            # - 04-04: WeightTraining duro sin estimulante sobre techo MET (760 -> cap) + Walk con 60% parado filtrado
            # - 04-05: WeightTraining suave bajo met_lo (90 -> NO sube a met_lo) + ingesta registrada (TEF = 10% ingesta)
            activities = {
                "fetched_at": "2025-04-05T20:00:00-05:00",
                "items": [
                    {
                        "id": "wt_era1_f",
                        "start_date_local": "2025-04-02T17:00:00",
                        "type": "WeightTraining",
                        "name": "Pesas perfil opuesto",
                        "moving_time": 1800,
                        "elapsed_time": 1800,
                        "icu_recording_time": 1800,
                        "average_heartrate": 115,
                        "calories": 131,  # 0.80 * Keytel_F(hr=115, w=80, age=25) ~ 131 vs Keytel_M ~ 225
                        "icu_weight": 80.0,
                        "trimp": 18.0,
                    },
                    {
                        "id": "walk_indoor",
                        "start_date_local": "2025-04-02T19:00:00",
                        "type": "Walk",
                        "name": "Caminata cinta sin dist",
                        "moving_time": 600,
                        "elapsed_time": 600,
                        "icu_recording_time": 600,
                        "distance": 10.0,  # < 50 m -> guardia MET split, NO colapsa a 0
                        "average_cadence": 122.0,  # >=120 -> no duplicar a 244
                        "average_heartrate": 100,
                        "calories": 60,
                        "trimp": 3.0,
                    },
                    {
                        "id": "walk_pre_stim",
                        "start_date_local": "2025-04-03T14:30:00",
                        "type": "Walk",
                        "name": "Caminata previa",
                        "moving_time": 360,
                        "elapsed_time": 600,
                        "icu_recording_time": 540,
                        "distance": 300.0,
                        "average_heartrate": 105,
                        "calories": 55,
                        "trimp": 2.5,
                    },
                    {
                        "id": "wt_post_stim",
                        "start_date_local": "2025-04-03T15:05:00",
                        "type": "WeightTraining",
                        "name": "Pesas con multi-estimulante",
                        "moving_time": 3000,
                        "elapsed_time": 3100,
                        "icu_recording_time": 3000,
                        "average_heartrate": 138,
                        "max_heartrate": 175,
                        "calories": 520,
                        "icu_training_load": 33.0,
                        "trimp": 56.0,
                    },
                    {
                        "id": "wt_heavy_cap",
                        "start_date_local": "2025-04-04T14:00:00",
                        "type": "WeightTraining",
                        "name": "Pesas largas",
                        "moving_time": 5400,
                        "elapsed_time": 5400,
                        "icu_recording_time": 5400,
                        "average_heartrate": 120,
                        "max_heartrate": 158,
                        "calories": 760,
                        "icu_training_load": 37.0,
                        "trimp": 65.0,
                    },
                    {
                        "id": "walk_stopped",
                        "start_date_local": "2025-04-04T16:00:00",
                        "type": "Walk",
                        "name": "Caminata con paradas",
                        "moving_time": 240,
                        "elapsed_time": 600,
                        "icu_recording_time": 600,
                        "distance": 260.0,
                        "average_heartrate": 95,
                        "calories": 52,
                        "trimp": 1.5,
                    },
                    {
                        "id": "wt_light_no_floor",
                        "start_date_local": "2025-04-05T14:00:00",
                        "type": "WeightTraining",
                        "name": "Pesas suaves",
                        "moving_time": 1800,
                        "elapsed_time": 2000,
                        "icu_recording_time": 1800,
                        "average_heartrate": 92,
                        "calories": 90,  # por debajo de met_lo (~100): Guardia 1 -> NO subir
                        "trimp": 6.0,
                    },
                ],
            }
            (ddir / "intervals_activities.json").write_text(json.dumps(activities), encoding="utf-8")

            # Stream 1 Hz para wt_era1_f (constante 115 bpm durante 1800s)
            (ddir / "intervals_streams" / "wt_era1_f.json").write_text(
                json.dumps({"streams": [{"type": "time", "data": list(range(1800))}, {"type": "heartrate", "data": [115] * 1800}]}),
                encoding="utf-8",
            )
            # Stream 1 Hz para walk_stopped (240s caminando 1.1 m/s + 360s quieto 0.0 m/s a 95 bpm)
            (ddir / "intervals_streams" / "walk_stopped.json").write_text(
                json.dumps(
                    {
                        "streams": [
                            {"type": "time", "data": list(range(600))},
                            {"type": "heartrate", "data": [95] * 600},
                            {"type": "velocity_smooth", "data": [1.1] * 240 + [0.0] * 360},
                        ]
                    }
                ),
                encoding="utf-8",
            )

            save_journal_entry(
                ddir,
                {
                    "date": "2025-04-03",
                    "preworkout": "Pre-entreno multi-estimulante (TeaCrine + yohimbina)",
                    "preworkout_time": "15:00",
                },
            )
            save_journal_entry(ddir, {"date": "2025-04-05", "kcal_intake": 2400})

            ov = build_overview(ddir)
            el = ov["energy_and_load"]["by_day"]

            # 1) Dia de descanso: presupuesto 24h + TEF -> PAL >= 1.20 (no 1.03)
            d01 = el["2025-04-01"]
            self.assertGreaterEqual(d01["pal_est"], 1.20)
            self.assertGreater(d01["neat_postural_kcal"], 100)
            self.assertGreater(d01["tef_kcal"], 150)
            self.assertGreaterEqual(d01["tdee_err_pct"], 10)

            # 2) Perfil opuesto en origen: alerta Opcion A SIN sobrescribir eat_kcal + walk_indoor > 0 + cadence sin duplicar
            d02 = el["2025-04-02"]
            self.assertTrue(d02["sex_profile_mismatch"])
            s_era1 = next(s for s in d02["eat_sessions"] if s["id"] == "wt_era1_f")
            self.assertTrue(s_era1["sex_profile_mismatch"])
            self.assertEqual(s_era1["calories"], 131)
            s_in = next(s for s in d02["eat_sessions"] if s["id"] == "walk_indoor")
            self.assertGreater(s_in["calories"], 15)
            walk_act = next(a for a in ov["activities"] if a["id"] == "walk_indoor")
            self.assertEqual(walk_act["cadence_spm"], 122.0)

            # 3) Guardia preworkout_time (14:30 antes de 15:00 -> NO stim_affected; 15:05 -> SI stim_affected -> met_mid)
            d03 = el["2025-04-03"]
            s_pre = next(s for s in d03["eat_sessions"] if s["id"] == "walk_pre_stim")
            s_post = next(s for s in d03["eat_sessions"] if s["id"] == "wt_post_stim")
            self.assertFalse(s_pre["stim_affected"])
            self.assertTrue(s_post["stim_affected"])
            self.assertEqual(s_post["audit_reason"], "stim_met_mid")
            self.assertLess(s_post["calories"], 350)

            # 4) 04/04: sin estimulante hoy -> texto no culpa al estimulante por kcal de hoy (Taylor 2016),
            #    pesas 760 acotado al techo MET y walk_stopped filtrado de 52 a <30 kcal
            d04 = el["2025-04-04"]
            self.assertIsNone(d04["eat_stim_warning"])
            self.assertIn("Taylor 2016", d04["strain_plain_explanation"])
            s_wt4 = next(s for s in d04["eat_sessions"] if s["id"] == "wt_heavy_cap")
            self.assertEqual(s_wt4["audit_reason"], "met_ceiling_cap")
            self.assertEqual(s_wt4["calories"], s_wt4["met_high"])
            self.assertLess(s_wt4["calories"], 760)
            s_wk4 = next(s for s in d04["eat_sessions"] if s["id"] == "walk_stopped")
            self.assertEqual(s_wk4["audit_reason"], "walk_stopped_filtered")
            self.assertLess(s_wk4["calories"], 30)

            # 5) 05/04: Guardia 1 (sesion suave 90 kcal NO sube hacia met_lo) + TEF = 10% de 2400 = 240 kcal
            d05 = el["2025-04-05"]
            s_wt5 = next(s for s in d05["eat_sessions"] if s["id"] == "wt_light_no_floor")
            self.assertEqual(s_wt5["calories"], 90)
            self.assertEqual(d05["tef_source"], "intake")
            self.assertEqual(d05["tef_kcal"], 240)

    def test_verdict_message_says_what_moved_and_what_may_explain_it(self) -> None:
        bits = ["tu pulso en reposo está 5 bpm sobre tu base", "tu HRV bajó a 50 ms"]
        loaded = _verdict_message("alert", bits, load_label="alta", had_session_yesterday=True, recovery_hours=20)
        self.assertIn("sobre tu base y tu HRV bajó", loaded["action"])
        self.assertIn("carga alta, que puede explicarlo", loaded["action"])
        self.assertIn("20 h", loaded["action"])
        self.assertNotIn("enfermando", loaded["action"])
        self.assertIn("prioriza descanso", loaded["label"])
        # Sin entreno que lo explique, pregunta por otras causas en vez de culpar a la carga.
        rested = _verdict_message("warn", bits[:1])
        self.assertIn("fue de descanso", rested["action"])
        self.assertIn("enfermando", rested["action"])
        self.assertIn("entrena suave", rested["label"])

    def test_sleep_message_is_separate_and_weekly(self) -> None:
        self.assertEqual(_sleep_message(None, None)["level"], "info")
        self.assertEqual(_sleep_message(230, None)["label"], "Dormiste poco")
        self.assertIn("3h 50m", _sleep_message(230, None)["text"])
        self.assertEqual(_sleep_message(400, None)["level"], "warn")
        self.assertEqual(_sleep_message(450, 40)["level"], "ok")
        self.assertEqual(_sleep_message(600, None)["label"], "Dormiste más de 9 h")
        irregular = _sleep_message(450, 120)
        self.assertEqual(irregular["level"], "warn")
        self.assertIn("±120 min", irregular["text"])
        self.assertIn("oxígeno", _sleep_message(450, 40, spo2_pairs=1)["text"])

    def test_short_sleep_does_not_block_training(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            # 4 h 30 min: fuera del margen de 4 h, una sola noche corta no mueve el indice.
            _write_wellness(ddir, [*_steady_nights(10), ("2025-05-11", 270, 55, 84.0)])
            ov = build_overview(ddir, _at("2025-05-11"))
            by_day = ov["executive_verdict"]["by_day"]
            normal, short = _day_verdict([*_steady_nights(10), ("2025-05-11", 450, 55, 84.0)]), by_day["2025-05-11"]
            self.assertEqual(short["readiness_score"], normal["readiness_score"])  # el sueno no mueve el indice
            self.assertEqual(short["status_level"], "ok")
            self.assertIn("sesión más corta", short["status_label"])
            self.assertEqual(short["sleep"]["level"], "alert")
            self.assertNotIn("sueño corto", short["formula_note"])
            self.assertEqual(normal["status_label"], "Puedes entrenar")
            # Lab repite el mismo consejo, no uno propio.
            self.assertIn("Puedes entrenar", ov["local_synthesis"]["headline"])
            self.assertEqual(ov["local_synthesis"]["status_level"], "ok")

    def test_high_pulse_with_low_hrv_always_means_rest(self) -> None:
        for count in (10, 16):
            day = _day_verdict([*_steady_nights(count), (f"2025-05-{count + 1}", 480, 64, 50.0)])
            self.assertEqual((day["status_level"], day["main_cause"]), ("alert", "recovery"))
            self.assertLessEqual(day["readiness_score"], 54)
            self.assertIn("9 bpm sobre tu base, tu HRV bajó a 50 ms", day["action_text"])
            self.assertEqual(day["sleep"]["level"], "ok")
        # Pulso +4 con la HRV baja: descansa aunque la desviacion combinada no llegue al limite.
        noisy = [(f"2025-05-{i + 1:02d}", 450, 55 + (i % 3 - 1) * 4, (70.0, 84.0, 98.0)[i % 3]) for i in range(12)]
        self.assertEqual(_day_verdict([*noisy, ("2025-05-13", 450, 59, 66.0)])["status_level"], "alert")

    def test_one_signal_alone_asks_for_an_easy_day_not_rest(self) -> None:
        for pulse, hrv in ((62, 84.0), (55, 40.0)):
            day = _day_verdict([*_steady_nights(16), ("2025-05-17", 450, pulse, hrv)])
            self.assertEqual(day["status_level"], "warn", (pulse, hrv))
            self.assertGreaterEqual(day["readiness_score"], 55)

    def test_two_mild_signals_add_up(self) -> None:
        # Pulso +3 siempre; lo que cambia el consejo es cuanto lo acompana la HRV.
        for hrv, level in ((84.0, "ok"), (75.0, "warn"), (64.0, "alert")):
            day = _day_verdict([*_steady_nights(16), ("2025-05-17", 450, 58, hrv)])
            self.assertEqual(day["status_level"], level, hrv)

    def test_yesterdays_load_explains_but_does_not_brake(self) -> None:
        nights = [*_steady_nights(10), ("2025-05-11", 480, 56, 84.0)]
        rested, loaded = _day_verdict(nights), _day_verdict(nights, {"2025-05-10": 60.0})
        self.assertEqual(loaded["readiness_score"], rested["readiness_score"])
        self.assertEqual(loaded["status_level"], "ok")
        self.assertIn("alterna la carga", loaded["status_label"])
        self.assertIn("carga fue alta", loaded["action_text"])
        self.assertEqual(rested["status_label"], "Puedes entrenar")
        # Si el cuerpo si se aparta, la carga se nombra como explicacion.
        tired = _day_verdict([*_steady_nights(10), ("2025-05-11", 480, 64, 50.0)], {"2025-05-10": 60.0})
        self.assertIn("carga alta, que puede explicarlo", tired["action_text"])

    def test_sustained_low_hrv_asks_for_an_easy_day_until_it_recovers(self) -> None:
        base = [(f"2025-05-{i + 1:02d}", 450, 55, (76.0, 84.0, 92.0)[i % 3]) for i in range(18)]
        low = [*base, *[(f"2025-05-{d}", 450, 55, 73.0) for d in range(19, 24)]]
        day = _day_verdict(low)
        self.assertEqual(day["status_level"], "warn")
        self.assertIn("73 ms", day["action_text"])
        self.assertIn("su media de 7 días (77 ms) está bajo tu rango", day["action_text"])
        # Una sola noche asi no frena, y tras recuperarse vuelve el verde aunque la media siga baja.
        self.assertEqual(_day_verdict([*base, ("2025-05-19", 450, 55, 73.0)])["status_level"], "ok")
        back = _day_verdict([*low, ("2025-05-24", 450, 55, 86.0)])
        self.assertEqual(back["status_level"], "ok")
        self.assertIn("baja la intensidad", back["status_label"])

    def _hrv_ranges(self, nights: list, answers: dict[str, list[str]]) -> tuple[tuple, str]:
        """Rango de HRV en Lab y el texto de la tarjeta de Hoy, para la ultima noche."""
        ov = self._symptom_days(nights, answers)
        stats = next(a for a in ov["algorithm_audit"]["algorithms"] if a["id"] == "autonomic")["stats"]
        card = next(i for i in ov["executive_verdict"]["by_day"][nights[-1][0]]["insights"] if i["id"] == "hrv")
        return (stats["swc_lo_ms"], stats["swc_hi_ms"]), card["delta"]

    def test_sick_days_stay_out_of_your_range(self) -> None:
        healthy = [(f"2025-05-{i + 1:02d}", 450, 55, (76.0, 84.0, 92.0)[i % 3]) for i in range(12)]
        sick = [(f"2025-05-{d}", 450, 66, 50.0) for d in range(13, 18)]
        today = ("2025-05-18", 450, 55, 84.0)
        clean, _ = self._hrv_ranges([*healthy, today], {})
        noted, card = self._hrv_ranges([*healthy, *sick, today], {"2025-05-13": ["fever"], "2025-05-18": []})
        self.assertEqual(noted, clean)
        self.assertIn(f"{clean[0]:g}–{clean[1]:g}", card)  # Hoy y Lab usan el mismo rango
        # Al curarte, las noches de enfermo tampoco pesan en la media de 7 dias.
        after = [("2025-05-19", 450, 55, 84.0), ("2025-05-20", 450, 55, 84.0)]
        back = self._symptom_days([*healthy, *sick, today, *after], {"2025-05-13": ["fever"], "2025-05-18": []})
        self.assertEqual(back["executive_verdict"]["status_label"], "Puedes entrenar")
        # Sin anotarlos el rango baja; la mediana solo lo amortigua (con media y desviacion daria 63,5).
        unnoted, _ = self._hrv_ranges([*healthy, *sick, today], {})
        self.assertLess(unnoted[0], clean[0])
        self.assertGreater(unnoted[0], 65)

    def test_verdict_after_long_illness_says_there_are_few_healthy_days(self) -> None:
        nights = _steady_nights(20)
        day = self._symptom_days(nights, {"2025-05-04": ["fever"], "2025-05-20": []})["executive_verdict"]
        self.assertIsNone(day["readiness_score"])
        self.assertIn("pocos días sanos", day["status_label"])

    @staticmethod
    def _watch_minutes(skipped: range) -> tuple[list[int], dict[int, float]]:
        """Dia hasta las 18:00: dormido 01:00-08:00 a 55, despierto a 90 y entreno de 09:00 a 09:30."""
        workout = {m: 110.0 + 40 * math.sin((m - 540) / 5) for m in range(540, 570)}
        truth = [55 if 60 <= m < 480 else round(workout.get(m, 90)) for m in range(1080)]
        return [hr for m, hr in enumerate(truth) if m not in skipped], workout

    def test_workout_fixes_the_hour_of_the_pulse_curve(self) -> None:
        now, night = datetime(2025, 5, 4, 18, 0), {"start_rel_min": 60, "end_rel_min": 480, "raw_stages": []}
        # 40 minutos omitidos despues del entreno: la noche queda fiable solo si el entreno la ancla.
        arr, workout = self._watch_minutes(range(700, 740))
        free = _audit_hr_today({"today": arr}, now, night)
        fixed = _audit_hr_today({"today": arr}, now, night, [workout])
        self.assertFalse(free["sleep_hr"]["reliable_alignment"])
        self.assertTrue(fixed["sleep_hr"]["reliable_alignment"])
        self.assertEqual((fixed["sleep_hr"]["mean"], fixed["sleep_hr"]["time_error_min"]), (55.0, 0))
        self.assertFalse(fixed["aligned"])
        # Omitidos durante la noche: el entreno vuelve a su hora, pero la noche no se da por fiable.
        arr, workout = self._watch_minutes(range(200, 240))
        clock, error = _hr_clock(arr, 40, [workout])
        first = arr.index(round(workout[540]), 480)
        self.assertEqual((clock[first], error[first]), (540, 0))
        self.assertGreater(error[300], 5)
        peak = max(_audit_hr_today({"today": arr}, now, night, [workout])["binned_5m"], key=lambda b: b["max"])
        self.assertEqual(peak["min_idx"], max(workout, key=workout.get) // 5 * 5)

    def test_doubtful_references_do_not_move_the_hour(self) -> None:
        arr, workout = self._watch_minutes(range(200, 240))
        noise = {m: 200.0 - hr for m, hr in workout.items()}
        self.assertEqual(_hr_time_anchors(arr, 40, [noise], None), [(0, 0), (len(arr), 40)])
        top = max(arr)
        self.assertEqual(len(_hr_time_anchors(arr, 40, [], (top, arr.index(top) + 40))), 4)
        self.assertEqual(len(_hr_time_anchors(arr, 40, [], (55, 70))), 2)  # 55 se repite: no sirve
        self.assertEqual(len(_hr_time_anchors(arr, 40, [], (top, arr.index(top) + 90))), 2)  # imposible

    def test_night_pulse_ignores_awake_minutes_and_impossible_series(self) -> None:
        now = datetime(2025, 5, 4, 9, 0)
        arr = [110 if 200 <= m < 230 else 55 for m in range(540)]
        night = {"start_rel_min": 60, "end_rel_min": 480, "raw_stages": [{"stage": "wake", "start_rel": 200, "stop_rel": 229}]}
        audit = _audit_hr_today({"today": arr}, now, night)
        self.assertEqual((audit["sleep_hr"]["mean"], audit["sleep_hr"]["max"]), (55.0, 55))
        self.assertTrue(audit["aligned"] and audit["sleep_hr"]["reliable_alignment"])
        self.assertIn([200, 110.0], audit["night_hr_points"])  # en la grafica si se ven
        # Mas lecturas que minutos: la serie no corresponde a este envio.
        late = _audit_hr_today({"today": arr + [90] * 60}, now, night)
        self.assertFalse(late["sleep_hr"]["reliable_alignment"])
        self.assertIsNone(late["time_error_min"])

    def test_workout_stream_reaches_the_pulse_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(ddir, [("2025-05-04", 450, 55, 84.0)], {"2025-05-04": 20.0})
            acts = json.loads((ddir / "intervals_activities.json").read_text(encoding="utf-8"))
            acts["items"][0]["start_date_local"] = "2025-05-04T09:00:00"
            (ddir / "intervals_activities.json").write_text(json.dumps(acts), encoding="utf-8")
            arr, workout = self._watch_minutes(range(700, 740))
            secs = list(range(30 * 60))
            streams = [{"type": "time", "data": secs}, {"type": "heartrate", "data": [workout[540 + s // 60] for s in secs]}]
            (ddir / "intervals_streams" / "load_2025-05-04.json").write_text(json.dumps({"streams": streams}), encoding="utf-8")
            snap = {
                "received_at": datetime(2025, 5, 4, 18, 0).astimezone().isoformat(),
                "payload": {"heart_rate": {"today": arr}, "sleep": {"info": {"totalTime": 420, "startTime": 1500, "endTime": 1920}}},
            }
            (ddir / "watch_snapshots" / "2025-05-04_180000.json").write_text(json.dumps(snap), encoding="utf-8")
            day = build_overview(ddir, _at("2025-05-04"))["daily_series"][-1]
            self.assertEqual((day["hr_aligned"], day["hr_missing_min"]), (False, 40))
            self.assertTrue(day["sleep_hr"]["reliable_alignment"])

    def test_under_four_hours_never_turns_green(self) -> None:
        for minutes in (90, 239):
            day = _day_verdict([*_steady_nights(10), ("2025-05-11", minutes, 55, 84.0)])
            self.assertEqual((day["readiness_score"], day["status_level"]), (73, "warn"))
            self.assertIn("solo algo suave", day["status_label"])
            self.assertNotIn("Puedes entrenar", day["status_label"] + day["action_text"])
        # Si ademas hay fatiga, el consejo sigue siendo el de la fatiga y nombra la noche.
        tired = _day_verdict([*_steady_nights(10), ("2025-05-11", 90, 64, 50.0)])
        self.assertEqual(tired["status_level"], "alert")
        self.assertIn("dormiste solo 1h 30m", tired["action_text"])

    def test_three_short_nights_in_a_week_turn_amber(self) -> None:
        two = [*_steady_nights(9), ("2025-05-10", 330, 55, 84.0), ("2025-05-11", 330, 55, 84.0)]
        self.assertEqual(_day_verdict(two)["status_level"], "ok")
        three = [*_steady_nights(8), *[(f"2025-05-{d:02d}", 330, 55, 84.0) for d in (9, 10, 11)]]
        day = _day_verdict(three)
        self.assertEqual((day["status_level"], day["main_cause"]), ("warn", "sleep"))
        self.assertIn("3 noches de menos de 6 h", day["action_text"])
        # Tras una noche suficiente vuelve el verde: el aviso es por la noche corta de hoy.
        self.assertEqual(_day_verdict([*three, ("2025-05-12", 450, 55, 84.0)])["status_level"], "ok")

    def test_a_few_minutes_of_sleep_never_flip_the_index(self) -> None:
        weeks = {
            360: [*_steady_nights(8), ("2025-05-09", 330, 55, 84.0), ("2025-05-10", 330, 55, 84.0)],  # otras 2 cortas
            240: _steady_nights(10),
        }
        for limit, before in weeks.items():
            days = {m: _day_verdict([*before, ("2025-05-11", m, 55, 84.0)]) for m in range(limit - 3, limit + 34)}
            scores = [days[m]["readiness_score"] for m in sorted(days)]
            self.assertLessEqual(max(b - a for a, b in zip(scores, scores[1:])), 1, limit)
            self.assertEqual(scores, sorted(scores), limit)
            # Los limites decididos no se mueven: el ambar sigue siendo por debajo de 6 h (o de 4 h).
            self.assertEqual((days[limit - 1]["readiness_score"], days[limit - 1]["status_level"]), (73, "warn"))
            self.assertEqual((days[limit]["readiness_score"], days[limit]["status_level"]), (74, "ok"))
            normal = _day_verdict([*_steady_nights(10), ("2025-05-11", 450, 55, 84.0)])["readiness_score"]
            self.assertEqual(days[limit + 30]["readiness_score"], normal)
            # El consejo es casi el mismo a los dos lados y dice lo cerca que estuvo.
            self.assertIn("a 1 min del límite de 4 h" if limit == 240 else "a 1 min de las 6 h", days[limit - 1]["action_text"])
            self.assertIn("justo en el límite", days[limit]["action_text"])
            self.assertIn(f"solo 8 min sobre el límite de {limit // 60} h", days[limit + 8]["action_text"])
            self.assertIn("sesión más corta", days[limit + 8]["status_label"])
        # Lejos del limite no se habla de minutos.
        far = _day_verdict([*weeks[360], ("2025-05-11", 300, 55, 84.0)])
        self.assertNotIn("se quedó a", far["action_text"])

    def _nap_day(self, naps: object, minutes: int = 296, snapshots: tuple = ()) -> tuple[dict, dict]:
        """(fila del dia, veredicto) de una noche de `minutes` con las siestas que envio el reloj."""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(ddir, [*_steady_nights(10), ("2025-05-11", minutes, 55, 84.0)])
            for hour, value in (*snapshots, ("21", naps)):
                if value is None:
                    continue
                sleep = {"info": {"totalTime": minutes, "startTime": 1550, "endTime": 1550 + minutes}, "naps": value}
                snap = {"received_at": f"2025-05-11T{hour}:00:00-05:00", "payload": {"sleep": sleep}}
                (ddir / "watch_snapshots" / f"2025-05-11_{hour}0000.json").write_text(json.dumps(snap), encoding="utf-8")
            ov = build_overview(ddir, _at("2025-05-11", 22))
        return ov["daily_series"][-1], ov["executive_verdict"]["by_day"]["2025-05-11"]

    def test_naps_count_as_sleep_but_stay_apart_from_the_night(self) -> None:
        nap = {"length": 97, "start": 2561, "stop": 2661}
        row, day = self._nap_day([nap])
        self.assertEqual((row["sleep_net_min"], row["nap_min"], row["sleep_with_naps_min"]), (296, 97, 393))
        self.assertEqual(day["sleep"]["level"], "warn")
        self.assertIn("6h 33m de sueño: 4h 56m de noche y 1h 37m de siesta", day["sleep"]["text"])
        self.assertIn("siesta 1h 37m", next(i for i in day["insights"] if i["id"] == "sleep")["delta"])
        # La siesta tambien vale para el limite de 4 h.
        self.assertEqual(self._nap_day([], 200)[1]["status_level"], "warn")
        self.assertEqual(self._nap_day([nap], 200)[1]["status_level"], "ok")
        # Un envio posterior sin la siesta no la borra.
        self.assertEqual(self._nap_day([], snapshots=(("19", [nap]),))[0]["nap_min"], 97)
        # No cuentan: la del dia anterior, la que pisa la noche ni las imposibles.
        for bad in (
            {"length": 60, "start": 1200, "stop": 1260},
            {"length": 60, "start": 1700, "stop": 1760},
            {"length": 600, "start": 2561, "stop": 2661},
            {"length": 60},
            "x",
        ):
            self.assertEqual(self._nap_day([bad])[0]["nap_min"], 0, bad)
        # Sin envio del reloj no se sabe si hubo siesta, y se dice.
        row, day = self._nap_day(None)
        self.assertEqual((row["nap_min"], row["sleep_with_naps_min"]), (None, 296))
        self.assertIn("no se sabe si hubo siesta", next(i for i in day["insights"] if i["id"] == "sleep")["why"])

    def test_every_day_has_its_own_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(
                ddir, [*_steady_nights(10), ("2025-05-11", 0, None, None), ("2025-05-12", 450, 55, 84.0)], {"2025-05-10": 60.0}
            )
            ov = build_overview(ddir, _at("2025-05-12"))
        by_day = ov["executive_verdict"]["by_day"]
        self.assertEqual(set(by_day), {d["date"] for d in ov["daily_series"]})
        empty = by_day["2025-05-11"]
        self.assertEqual((empty["readiness_score"], empty["status_tag"]), (None, "SIN DATOS"))
        self.assertEqual(empty["sleep"]["label"], "Sin dato de sueño")
        # Sin noche que comparar, pero la sesion de la vispera si existio.
        self.assertIn("Fuerza sintetica", next(i for i in empty["insights"] if i["id"] == "load")["delta"])
        self.assertNotIn("2025-05-11", [r["date"] for r in ov["cross_analysis"]["t_minus_1_matrix"]])

    def test_weekly_average_belongs_to_each_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            low = [(f"2025-05-{d:02d}", 300, 50, 60.0) for d in range(1, 8)]
            # Falta el 10/05: la ventana es de 7 dias de calendario, no de 7 filas.
            high = [(f"2025-05-{d:02d}", 480, 60, 90.0) for d in (8, 9, 11, 12, 13, 14)]
            _write_wellness(ddir, [*low, *high])
            ov = build_overview(ddir, _at("2025-05-14"))
        by_day = ov["rolling_7d_by_day"]
        self.assertEqual((by_day["2025-05-07"]["sleep_avg_min"], by_day["2025-05-07"]["rhr_avg"]), (300, 50.0))
        self.assertEqual((by_day["2025-05-14"]["sleep_avg_min"], by_day["2025-05-14"]["sleep_nights"]), (480, 6))
        self.assertEqual(ov["rolling_7d"], by_day["2025-05-14"])

    def test_high_resting_pulse_needs_a_base_and_your_own_variation(self) -> None:
        def row(nights: list) -> dict:
            with tempfile.TemporaryDirectory() as tmp:
                _write_wellness(Path(tmp), nights)
                return build_overview(Path(tmp))["cross_analysis"]["t_minus_1_matrix"][0]

        first = row([("2025-05-01", 450, 55, 84.0), ("2025-05-02", 450, 64, 84.0)])
        self.assertEqual((first["rhr_delta"], first["rhr_high"]), (None, False))
        self.assertIn("aún sin base", first["takeaway"])
        high = row([*_steady_nights(10), ("2025-05-11", 450, 64, 84.0)])
        self.assertEqual((high["rhr_delta"], high["rhr_high"]), (9, True))
        self.assertIn("+9 bpm sobre tu base", high["takeaway"])
        self.assertNotIn("fatiga", high["takeaway"])  # el pulso no dice por que subio
        # Quien varia 6 bpm de un dia a otro no tiene el pulso alto por 3.
        noisy = [(f"2025-05-{i + 1:02d}", 450, 55 + (i % 3 - 1) * 6, 84.0) for i in range(12)]
        calm = row([*noisy, ("2025-05-13", 450, 58, 84.0)])
        self.assertEqual((calm["rhr_delta"], calm["rhr_high"]), (3, False))

    def test_night_pulse_averages_only_reliable_nights(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _build_synthetic_data_dir(ddir)
            good = build_overview(ddir)["cross_analysis"]
            snap_p = ddir / "watch_snapshots" / "2025-05-04_090000.json"
            snap = json.loads(snap_p.read_text(encoding="utf-8"))
            # Faltan 20 min y el pulso sube a mitad de la noche: la media depende de que hora se suponga.
            snap["payload"]["heart_rate"]["today"] = [58] * 300 + [100] * 220
            snap_p.write_text(json.dumps(snap), encoding="utf-8")
            ov = build_overview(ddir)
        run = lambda c: next(g for g in c["groups_comparison"] if g["category"] == "run")  # noqa: E731
        self.assertEqual((run(good)["sleep_hr_avg"], run(good)["sleep_hr_n"]), (58.0, 1))
        self.assertIn("FC sueño 58.0 bpm (+3.0 vs la noche fiable anterior)", good["late_exercise_alerts"][0]["measured_impact"])
        cross = ov["cross_analysis"]
        self.assertEqual((run(cross)["sleep_hr_avg"], run(cross)["sleep_hr_n"]), (None, 0))
        alert = cross["late_exercise_alerts"][0]
        self.assertEqual((alert["sleep_hr_reliable"], alert["sleep_hr_delta"]), (False, None))
        self.assertIn("FC sueño ≈", alert["measured_impact"])

    def test_watch_bias_is_a_range_because_max_pulse_is_not_measured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _build_synthetic_data_dir(Path(tmp))
            ov = build_overview(Path(tmp))
        load = next(a for a in ov["algorithm_audit"]["algorithms"] if a["id"] == "load")
        c = load["calibration"]
        self.assertEqual((c["hrmax_obs"], c["hrmax_hi"]), (190, 199))
        self.assertLess(c["overall_bias_pct"], c["overall_bias_hi_pct"])
        self.assertLess(c["overall_bias_hi_pct"], 0)  # el error por el reposo queda en los dos casos
        for text in (load["watch_side"]["problem"], load["open_side"]["feedback"]):
            self.assertIn(f"entre {-c['overall_bias_hi_pct']} % y {-c['overall_bias_pct']} %", text)
        self.assertIn("tu máximo no está medido", load["watch_side"]["problem"])
        self.assertNotIn("HRmax observad", json.dumps(ov, ensure_ascii=False))
        run = next(w for w in ov["cross_analysis"]["by_workout_type"] if w["type"] == "Run")
        self.assertLess(run["watch_bias_pct"], run["watch_bias_hi_pct"])
        self.assertIn("watch_bias_hi_pct", ov["cross_analysis"]["running_focus"])
        self.assertEqual(watch_bias_text(-12.0, -12.0), "el reloj subestima la carga un 12.0 %")
        self.assertEqual(watch_bias_text(4.0, 9.0), "el reloj sobrestima la carga entre 4.0 % y 9.0 %")
        self.assertEqual(watch_bias_text(-3.0, 2.0), "el error del reloj va de -3.0 % a +2.0 %")
        self.assertEqual(watch_bias_text(None, None), "sin comparación con el reloj")

    def test_notes_name_real_buttons_and_real_sample_size(self) -> None:
        for count, short in ((10, True), (16, False)):
            with tempfile.TemporaryDirectory() as tmp:
                nights = _steady_nights(count)
                _write_wellness(Path(tmp), nights)
                ov = build_overview(Path(tmp), _at("2025-05-20"))
            biases = " ".join(ov["algorithm_audit"]["reliability_and_biases"]["active_biases"])
            self.assertEqual("Muestra corta" in biases, short, count)
            alert = next(a["text"] for a in ov["sync_status"]["alerts"] if a["code"] == "hrv_pending")
            page = (ROOT / "dashboard" / "static" / "index.html").read_text(encoding="utf-8")
            button = alert.split("'")[1]
            self.assertRegex(page, rf"<button[^>]*>\s*{button}\s*</button>")

    def test_low_hrv_today_is_always_mentioned(self) -> None:
        day = _day_verdict([*_steady_nights(16), ("2025-05-17", 450, 55, 73.0)])
        self.assertEqual(day["status_level"], "ok")
        self.assertIn("73 ms", day["action_text"])
        self.assertIn("baja la intensidad", day["status_label"])
        self.assertNotIn("Entrena normal", day["action_text"])
        self.assertNotIn("tu HRV están en tu rango", day["action_text"])

    def test_small_pulse_rises_do_not_stop_training(self) -> None:
        for pulse, level in ((57, "ok"), (58, "ok"), (59, "warn")):
            day = _day_verdict([*_steady_nights(10), ("2025-05-11", 450, pulse, 84.0)])
            self.assertEqual(day["status_level"], level, pulse)

    def test_old_history_does_not_count(self) -> None:
        day = _day_verdict([*_steady_nights(10), ("2025-09-20", 450, 55, 84.0)])
        self.assertIsNone(day["readiness_score"])
        self.assertIn("0 de 7", day["status_label"])

    def _symptom_days(self, nights: list, answers: dict[str, list[str] | None]) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            _write_wellness(Path(tmp), nights)
            for day, keys in answers.items():
                save_journal_entry(Path(tmp), {"date": day, "symptoms": keys})
            return build_overview(Path(tmp), _at(max([nights[-1][0], *answers])))

    def test_symptoms_never_allow_green(self) -> None:
        nights = [*_steady_nights(10), ("2025-05-11", 480, 55, 88.0)]
        self.assertEqual(_day_verdict(nights)["status_level"], "ok")
        expected = {
            "chest_pain": ("alert", "ve a urgencias"),
            "breathless": ("alert", "ve a urgencias"),
            "faint": ("alert", "ve a urgencias"),
            "palpitations": ("alert", "pide revisión médica"),
            "fever": ("alert", "descansa"),
            "body_aches": ("alert", "descansa"),
            "cough": ("alert", "descansa"),
            "sore_throat": ("warn", "solo algo suave"),
            "congestion": ("warn", "solo algo suave"),
            "headache": ("warn", "solo algo suave"),
        }
        self.assertEqual(set(expected), set(SYMPTOMS))
        for key, (level, label) in expected.items():
            with self.subTest(key):
                overview = self._symptom_days(nights, {"2025-05-11": [key]})
                verdict = overview["executive_verdict"]
                day = verdict["by_day"]["2025-05-11"]
                self.assertEqual((day["status_level"], day["readiness_score"], day["main_cause"]), (level, None, "symptoms"))
                self.assertIn(label, day["status_label"])
                self.assertNotIn("Puedes entrenar", day["status_label"] + day["action_text"])
                self.assertIn("urgencias", day["action_text"])
                self.assertEqual((verdict["status_level"], verdict["readiness_score"]), (level, None))
                self.assertEqual(overview["local_synthesis"]["status_level"], level)
                self.assertNotIn("puedes entrenar", " ".join(i["recommendation"] for i in day["insights"]).lower())

    def test_most_serious_symptom_decides(self) -> None:
        nights = [*_steady_nights(10), ("2025-05-11", 480, 55, 88.0)]
        for keys, label in (
            (["headache", "palpitations", "fever"], "pide revisión médica"),
            (["palpitations", "breathless"], "ve a urgencias"),
            (["congestion", "fever"], "descansa"),
        ):
            day = self._symptom_days(nights, {"2025-05-11": keys})["executive_verdict"]["by_day"]["2025-05-11"]
            self.assertIn(label, day["status_label"])

    def test_no_card_suggests_training_with_symptoms(self) -> None:
        nights = [*_steady_nights(10), ("2025-05-11", 480, 55, 88.0)]
        day = self._symptom_days(nights, {"2025-05-11": ["fever"]})["executive_verdict"]["by_day"]["2025-05-11"]
        advice = {i["id"]: i["recommendation"] for i in day["insights"]}
        for card in ("rhr", "hrv", "load"):
            self.assertIn("no te guíes por este dato", advice[card], card)

    def test_diary_rejects_future_days_and_shows_a_wrong_year(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write_wellness(Path(tmp), _steady_nights(12))
            tomorrow = (date.today() + timedelta(days=1)).isoformat()
            for extra in ({"symptoms": ["fever"]}, {"rpe": 5}):
                with self.assertRaisesRegex(ValueError, "future_date"):
                    save_journal_entry(Path(tmp), {"date": tomorrow, **extra})
            self.assertFalse((Path(tmp) / "journal.json").exists())
            save_journal_entry(Path(tmp), {"date": date.today().isoformat(), "rpe": 5})  # hoy si se puede
        # Un sintoma anotado con el ano pasado sigue activo: el texto debe dejar ver ese ano.
        old = self._symptom_days(_steady_nights(12), {"2024-05-10": ["fever"]})["executive_verdict"]["by_day"]
        self.assertIn("desde el 10/05/2024:", old["2025-05-12"]["action_text"])

    def test_symptoms_stay_active_until_cleared(self) -> None:
        nights = _steady_nights(20)
        by_day = self._symptom_days(
            nights, {"2025-05-10": ["fever", "sore_throat"], "2025-05-13": ["sore_throat"], "2025-05-19": []}
        )["executive_verdict"]["by_day"]
        self.assertEqual(by_day["2025-05-09"]["status_level"], "ok")
        self.assertEqual(by_day["2025-05-12"]["status_level"], "alert")
        self.assertTrue(by_day["2025-05-12"]["symptoms"]["carried"])
        self.assertIn("desde el 10/05:", by_day["2025-05-12"]["action_text"])
        self.assertEqual(by_day["2025-05-13"]["status_level"], "warn")
        # Mas de 7 dias con garganta: consulta. Cuenta desde que empezo ese sintoma.
        self.assertNotIn("consulta al médico", by_day["2025-05-16"]["action_text"])
        self.assertIn("8 días con dolor de garganta", by_day["2025-05-17"]["action_text"])
        self.assertEqual((by_day["2025-05-19"]["status_level"], by_day["2025-05-19"]["symptoms"]), ("ok", None))
        self.assertEqual(by_day["2025-05-20"]["status_level"], "ok")

    def test_symptoms_count_without_watch_data_or_history(self) -> None:
        overview = self._symptom_days(_steady_nights(2), {"2025-05-05": ["palpitations"]})
        verdict = overview["executive_verdict"]
        self.assertEqual((verdict["date"], verdict["status_level"]), ("2025-05-05", "alert"))
        self.assertNotIn("Sin veredicto", verdict["formula_note"])
        only_journal = self._symptom_days([("2025-05-01", 0, None, None)], {"2025-05-01": ["fever"]})
        self.assertEqual(only_journal["executive_verdict"]["status_level"], "alert")

    def test_symptoms_saved_validated_and_kept_out_of_brief(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(ddir, _steady_nights(3))
            for bad in (["gripa"], "fever", [1], {"fever": True}):
                with self.assertRaises(ValueError):
                    save_journal_entry(ddir, {"date": "2025-05-03", "symptoms": bad})
            save_journal_entry(ddir, {"date": "2025-05-03", "symptoms": ["cough", "fever", "fever"]})
            # El registro rapido no envia sintomas: no los borra.
            res = save_journal_entry(ddir, {"date": "2025-05-03", "rpe": 6})
            self.assertEqual(res["entry"]["symptoms"], ["fever", "cough"])
            overview = build_overview(ddir)
            self.assertEqual({o["key"] for o in overview["symptom_options"]}, set(SYMPTOMS))
            brief = build_agent_brief_markdown(overview)
            for word in ("Fiebre", "fiebre", "Tos", "Estás enfermo"):
                self.assertNotIn(word, brief)
            self.assertIn("no incluye los síntomas", brief)
            # Lista vacia: respuesta valida que se guarda. null: borra la respuesta.
            self.assertEqual(save_journal_entry(ddir, {"date": "2025-05-03", "symptoms": []})["entry"]["symptoms"], [])
            self.assertIsNone(save_journal_entry(ddir, {"date": "2025-05-03", "symptoms": None})["entry"])

    def _run_page_check(self, script: str) -> None:
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            ["node", str(root / "tests" / script), str(root / "dashboard" / "static" / "app.js")],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "ok"), proc.stderr)

    @unittest.skipUnless(shutil.which("node"), "requiere node")
    def test_diary_and_quick_form_keep_each_others_data(self) -> None:
        self._run_page_check("journal_form_check.mjs")

    @unittest.skipUnless(shutil.which("node"), "requiere node")
    def test_night_text_belongs_to_the_selected_night(self) -> None:
        self._run_page_check("night_text_check.mjs")

    @unittest.skipUnless(shutil.which("node"), "requiere node")
    def test_each_day_shows_only_its_own_data(self) -> None:
        self._run_page_check("verdict_day_check.mjs")

    def test_empty_data_dir_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(build_overview(Path(tmp))["executive_verdict"]["readiness_score"])

    def test_verdict_needs_seven_previous_days_and_todays_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(ddir, [*_steady_nights(8), ("2025-05-09", 450, None, None)])
            by_day = build_overview(ddir)["executive_verdict"]["by_day"]
            self.assertIsNone(by_day["2025-05-07"]["readiness_score"])  # 6 dias previos
            self.assertIn("6 de 7", by_day["2025-05-07"]["status_label"])
            self.assertIsInstance(by_day["2025-05-08"]["readiness_score"], int)  # 7 dias previos
            # Con historial pero sin pulso ni HRV de hoy tampoco hay permiso.
            self.assertIsNone(by_day["2025-05-09"]["readiness_score"])
            self.assertEqual(by_day["2025-05-09"]["status_tag"], "SIN DATOS")

    def test_missing_readings_are_not_blamed_on_symptoms(self) -> None:
        # Diez dias con pulso pero solo tres con HRV; hoy llega solo la HRV.
        nights = [(d, m, r, h if i < 3 else None) for i, (d, m, r, h) in enumerate(_steady_nights(10))]
        day = _day_verdict([*nights, ("2025-05-11", 450, None, 84.0)])
        self.assertEqual(day["status_label"], "Sin veredicto · 3 de 7 días")
        self.assertIn("7 días con HRV en los últimos 14", day["action_text"])
        self.assertIn("(3 días con dato", day["formula_note"])
        self.assertNotIn("síntomas no sirven", day["action_text"])

    def test_formula_never_shows_minus_zero(self) -> None:
        nights = [(f"2025-05-{i + 1:02d}", 450, 55, 84.0) for i in range(10)]
        day = _day_verdict([*nights, ("2025-05-11", 450, 55, 84.5)])
        self.assertIn("Este día: 0,0.", day["formula_note"])

    def test_green_day_names_what_is_off_or_missing(self) -> None:
        # Pulso algo alto: no frena, pero no se dice que este en el rango habitual.
        day = _day_verdict([*_steady_nights(10), ("2025-05-11", 450, 57, 84.0)])
        self.assertEqual(day["status_level"], "ok")
        self.assertIn("Tu HRV está en tu rango habitual.", day["action_text"])
        self.assertIn("2 bpm sobre tu base. Por sí solo no basta", day["action_text"])
        # Sin dato de sueno se avisa: el tope de 4 h no se pudo comprobar.
        day = _day_verdict([*_steady_nights(10), ("2025-05-11", 0, 55, 84.0)])
        self.assertEqual(day["status_level"], "ok")
        self.assertIn("No llegó el sueño de esta noche", day["action_text"])

    @staticmethod
    def _write_snapshot(base: Path, day: str, sleep_start: int, recovery_hours: int = 0) -> None:
        """Envio del reloj a las 12:00. sleep_start: minutos desde las 00:00 del dia anterior."""
        snap = {
            "received_at": f"{day}T12:00:00-05:00",
            "payload": {
                "sleep": {"info": {"totalTime": 450, "startTime": sleep_start, "endTime": sleep_start + 450}},
                "workout": {"status": {"fullRecoveryTime": recovery_hours}},
            },
        }
        (base / "watch_snapshots" / f"{day}_120000.json").write_text(json.dumps(snap), encoding="utf-8")
        (base / "watch_latest.json").write_text(json.dumps(snap), encoding="utf-8")

    def test_late_stimulant_is_named_on_a_green_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(ddir, [*_steady_nights(10), ("2025-05-11", 450, 55, 84.0)])
            self._write_snapshot(ddir, "2025-05-11", 1440 + 200)
            before = build_overview(ddir)["executive_verdict"]["by_day"]["2025-05-11"]
            save_journal_entry(
                ddir, {"date": "2025-05-10", "preworkout": "Psychotic SAW (1 scoop)", "preworkout_time": "18:00"}
            )
            after = build_overview(ddir)["executive_verdict"]["by_day"]["2025-05-11"]
        self.assertEqual((before["status_level"], after["status_level"]), ("ok", "ok"))
        self.assertNotIn("estimulante", before["action_text"])
        self.assertIn("Tomaste un estimulante y te dormiste tarde", after["action_text"])

    def test_live_notes_belong_only_to_the_latest_day(self) -> None:
        # Las horas de recuperacion y la HRV pendiente son de ahora: no describen un dia pasado.
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            tired = [("2025-05-11", 450, 64, 50.0), ("2025-05-12", 450, 64, None)]
            _write_wellness(ddir, [*_steady_nights(10), *tired], {"2025-05-10": 60.0, "2025-05-11": 60.0})
            self._write_snapshot(ddir, "2025-05-12", 1440, recovery_hours=31)
            by_day = build_overview(ddir, _at("2025-05-12"))["executive_verdict"]["by_day"]
            # Un envio de hace mas de un dia ya no dice cuanto falta para recuperarse.
            self._write_snapshot(ddir, "2025-05-11", 1440, recovery_hours=31)
            stale = build_overview(ddir, _at("2025-05-12"))["executive_verdict"]
        for note in ("El reloj estima 31 h", "Provisional hasta confirmar HRV de hoy"):
            self.assertIn(note, by_day["2025-05-12"]["action_text"])
            self.assertNotIn(note, by_day["2025-05-11"]["action_text"])
        self.assertEqual(stale["status_level"], by_day["2025-05-12"]["status_level"])
        self.assertNotIn("El reloj estima", stale["by_day"]["2025-05-12"]["action_text"])

    def test_old_data_never_gives_todays_advice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(ddir, _steady_nights(12))
            fresh = build_overview(ddir, _at("2025-05-12"))["executive_verdict"]
            self.assertEqual((fresh["status_level"], fresh["date"]), ("ok", "2025-05-12"))
            # Ayer, hace diez dias o hace meses: el ultimo verde no vale para hoy, y sigue en su dia.
            for now, age in (("2025-05-13", "de ayer (12/05)"), ("2025-05-22", "hace 10 días (12/05)"), ("2025-09-12", "hace 123 días")):
                ov = build_overview(ddir, _at(now, 0))
                v = ov["executive_verdict"]
                self.assertEqual((v["date"], v["status_level"], v["readiness_score"]), (now, "info", None))
                self.assertIn("faltan los datos de hoy", v["status_label"])
                self.assertIn(age, v["cards"][0]["text"])
                self.assertIsNone(v["hrv_pending_badge"])
                self.assertEqual(ov["daily_series"][-1]["date"], now)
                self.assertEqual(ov["local_synthesis"]["status_level"], "info")
                self.assertIn("el 2025-05-12", next(c["text"] for c in ov["local_synthesis"]["cards"] if "cardíaca" in c["title"]))
                self.assertEqual(v["by_day"]["2025-05-12"], fresh["by_day"]["2025-05-12"])
                self.assertIn(now, v["by_day"])  # la pagina lee el consejo de hoy de aqui
            # Un registro con fecha futura, guardado antes de que el Diario las rechazara, tampoco es hoy.
            (ddir / "journal.json").write_text(json.dumps({"entries": {"2025-12-01": {"symptoms": ["fever"]}}}), encoding="utf-8")
            v = build_overview(ddir, _at("2025-05-12"))["executive_verdict"]
            self.assertEqual((v["date"], v["status_level"]), ("2025-05-12", "ok"))

    def test_today_with_only_steps_waits_for_pulse_or_hrv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _write_wellness(ddir, [*_steady_nights(12), ("2025-05-13", 0, None, None)])
            v = build_overview(ddir, _at("2025-05-13", 7))["executive_verdict"]
            self.assertEqual((v["date"], v["readiness_score"]), ("2025-05-13", None))
            _write_wellness(ddir, [*_steady_nights(12), ("2025-05-13", 450, 55, None)])
            v = build_overview(ddir, _at("2025-05-13", 7))["executive_verdict"]
            self.assertEqual((v["status_level"], v["hrv_pending_badge"]), ("ok", "Provisional: HRV de hoy pendiente"))

    def test_symptoms_reach_today_without_new_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _write_wellness(Path(tmp), _steady_nights(12))
            save_journal_entry(Path(tmp), {"date": "2025-05-12", "symptoms": ["palpitations"]})
            v = build_overview(Path(tmp), _at("2025-05-14"))["executive_verdict"]
        self.assertEqual((v["date"], v["status_level"], v["readiness_score"]), ("2025-05-14", "alert", None))
        self.assertIn("revisión médica", v["status_label"])

    def test_bedtime_limits(self) -> None:
        for start, label in ((29, "Alineado"), (30, "Algo tarde"), (119, "Algo tarde"), (120, "Muy tarde")):
            with tempfile.TemporaryDirectory() as tmp:
                ddir = Path(tmp)
                _write_wellness(ddir, [("2025-05-01", 450, 55, 84.0)])
                self._write_snapshot(ddir, "2025-05-01", 1440 + start)
                day = build_overview(ddir)["executive_verdict"]["by_day"]["2025-05-01"]
            self.assertEqual(next(i for i in day["insights"] if i["id"] == "chrono")["status_label"], label, start)

    def test_sleep_irregularity_uses_only_last_seven_days(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            chaotic = [(f"2025-05-{i + 1:02d}", 240 if i % 2 else 600, 55, 80.0 + i) for i in range(7)]
            regular = [(f"2025-05-{i:02d}", 450, 55, 84.0) for i in range(8, 15)]
            _write_wellness(ddir, [*chaotic, *regular])
            by_day = build_overview(ddir)["executive_verdict"]["by_day"]
            self.assertIsNone(by_day["2025-05-04"]["sleep"]["week_sd_min"])  # menos de 5 noches
            self.assertGreater(by_day["2025-05-07"]["sleep"]["week_sd_min"], 90)
            self.assertEqual(by_day["2025-05-14"]["sleep"]["week_sd_min"], 0)  # lo viejo ya no pesa
            self.assertEqual(by_day["2025-05-14"]["sleep"]["level"], "ok")

    def test_walks_on_treadmill_and_invalid_recordings_do_not_count_as_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _build_synthetic_data_dir(ddir)
            acts_p = ddir / "intervals_activities.json"
            acts = json.loads(acts_p.read_text(encoding="utf-8"))

            def add(aid: str, start: str, kind: str, secs: int, dist: float, **extra: object) -> None:
                acts["items"].insert(
                    0,
                    {
                        "id": aid, "start_date_local": start, "type": kind, "name": aid,
                        "moving_time": secs, "elapsed_time": secs, "distance": dist,
                        "average_heartrate": 120, "max_heartrate": 135, "icu_training_load": 5.0, **extra,
                    },
                )

            def add_cadence(aid: str, cadence: list[int]) -> None:
                streams = [{"type": "time", "data": list(range(len(cadence)))}, {"type": "cadence", "data": cadence}]
                (ddir / "intervals_streams" / f"{aid}.json").write_text(json.dumps({"streams": streams}), encoding="utf-8")

            # Cadencia por pierna: 47 -> 94 pasos/min (caminar); 80 -> 160 (trotar) un tercio del tiempo.
            add("walk_belt", "2025-05-04T08:00:00", "VirtualRun", 700, 1200.0, average_cadence=47.0)
            add_cadence("walk_belt", [47] * 700)
            add("mixed_belt", "2025-05-02T08:00:00", "VirtualRun", 600, 1100.0, average_cadence=58.0)
            add_cadence("mixed_belt", [47] * 400 + [80] * 200)
            add("tap_belt", "2025-05-01T08:00:00", "VirtualRun", 1, 0.0)
            add("ghost_walk", "2025-05-02T14:00:00", "Walk", 7200, 750.0)
            acts["items"].sort(key=lambda a: a["start_date_local"], reverse=True)  # orden real de la sincronizacion
            acts_p.write_text(json.dumps(acts), encoding="utf-8")

            ov = build_overview(ddir)
            by_id = {a["id"]: a for a in ov["activities"]}
            self.assertEqual(by_id["walk_belt"]["cross_type"], "VirtualWalk")
            self.assertEqual(by_id["walk_belt"]["type"], "VirtualRun")  # se conserva el dato del reloj
            self.assertEqual(by_id["mixed_belt"]["cross_type"], "VirtualRun")
            self.assertEqual(by_id["syn_run_01"]["cross_type"], "Run")
            self.assertEqual(by_id["tap_belt"]["artifact"], "accidental_start")
            self.assertEqual(by_id["ghost_walk"]["artifact"], "walk_paused_artifact")

            cross = ov["cross_analysis"]
            self.assertEqual(cross["running_focus"]["activity_id"], "syn_run_01")
            types = {wt["type"]: wt for wt in cross["by_workout_type"]}
            self.assertEqual(types["VirtualWalk"]["label_es"], "Caminata en banda")
            self.assertFalse(types["VirtualWalk"]["is_running"])
            self.assertEqual(types["VirtualRun"]["sessions"], 1)
            self.assertEqual(types["VirtualRun"]["excluded_sessions"], 1)
            self.assertNotIn("Walk", types)  # la unica caminata era una grabacion en pausa

            row_03 = next(r for r in cross["t_minus_1_matrix"] if r["date"] == "2025-05-03")
            self.assertNotIn("ghost_walk", json.dumps(row_03))
            audited = {a["id"] for a in ov["algorithm_audit"]["algorithms"][0]["activities"]}
            self.assertNotIn("ghost_walk", audited)

    def test_day_view_only_carries_its_own_alerts_and_honest_bedtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            _build_synthetic_data_dir(ddir)
            # Un dia posterior sin sesiones ni tomas: no debe heredar los avisos anteriores.
            well_p = ddir / "intervals_wellness.json"
            well = json.loads(well_p.read_text(encoding="utf-8"))
            well["items"].append({"id": "2025-05-06", "sleepSecs": 27000, "restingHR": 54, "steps": 4000})
            well_p.write_text(json.dumps(well), encoding="utf-8")

            ev = build_overview(ddir)["executive_verdict"]
            self.assertEqual(len(ev["late_exercise_alerts"]), 1)  # el historial se conserva
            self.assertEqual(len(ev["by_day"]["2025-05-03"]["late_exercise_alerts"]), 1)
            self.assertEqual(len(ev["by_day"]["2025-05-04"]["late_exercise_alerts"]), 1)
            self.assertEqual(ev["by_day"]["2025-05-06"]["late_exercise_alerts"], [])
            self.assertEqual(ev["by_day"]["2025-05-06"]["caffeine_alerts"], [])

            chrono = next(i for i in ev["by_day"]["2025-05-06"]["insights"] if i["id"] == "chrono")
            self.assertEqual(chrono["status_label"], "Sin dato")  # sin hora de dormir no se afirma "Alineado"

            # Dormirse a las 03:20 sin sesion tardia ni cafeina tampoco es "Alineado".
            snap = json.loads((ddir / "watch_latest.json").read_text(encoding="utf-8"))
            snap["received_at"] = "2025-05-06T12:00:00-05:00"
            snap["payload"]["sleep"] = {
                "info": {"totalTime": 400, "deepTime": 70, "startTime": 1640, "endTime": 2040, "score": 70}
            }
            (ddir / "watch_snapshots" / "2025-05-06_120000.json").write_text(json.dumps(snap), encoding="utf-8")
            ev = build_overview(ddir)["executive_verdict"]
            chrono = next(i for i in ev["by_day"]["2025-05-06"]["insights"] if i["id"] == "chrono")
            self.assertEqual(chrono["status_label"], "Muy tarde")
            self.assertIn("03:20", chrono["value"])

    def test_walk_sleep_phantom_paused_artifact_and_ride_met(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = Path(tmp)
            (ddir / "intervals_streams").mkdir(parents=True, exist_ok=True)
            (ddir / "watch_snapshots").mkdir(parents=True, exist_ok=True)
            save_athlete_profile(
                ddir,
                {"weight_kg": 80.0, "height_cm": 180.0, "birth_date": "2000-01-01", "sex": "male"},
            )
            wellness = {
                "fetched_at": "2025-05-06T12:00:00-05:00",
                "items": [
                    {"id": "2025-05-05", "sleepSecs": 23400, "restingHR": 58, "steps": 6000},
                    {"id": "2025-05-06", "sleepSecs": 28800, "restingHR": 56, "steps": 5000},
                ],
            }
            (ddir / "intervals_wellness.json").write_text(json.dumps(wellness), encoding="utf-8")
            activities = {
                "fetched_at": "2025-05-06T12:00:00-05:00",
                "items": [
                    {
                        "id": "walk_sleep_ghost",
                        "start_date_local": "2025-05-05T00:30:00",
                        "type": "Walk",
                        "name": "Caminata dormido",
                        "moving_time": 21600,
                        "elapsed_time": 21600,
                        "icu_recording_time": 21600,
                        "distance": 800.0,
                        "average_heartrate": 64,
                        "calories": 600,
                        "trimp": 20.0,
                    },
                    {
                        "id": "walk_long_paused",
                        "start_date_local": "2025-05-05T15:00:00",
                        "type": "Walk",
                        "name": "Caminata pausada larga",
                        "moving_time": 7200,
                        "elapsed_time": 7200,
                        "icu_recording_time": 7200,
                        "distance": 750.0,
                        "average_heartrate": 92,
                        "calories": 500,
                        "trimp": 40.0,
                    },
                    {
                        "id": "ride_session",
                        "start_date_local": "2025-05-06T11:00:00",
                        "type": "Ride",
                        "name": "Ciclismo suave",
                        "moving_time": 1800,
                        "elapsed_time": 1800,
                        "icu_recording_time": 1800,
                        "distance": 9000.0,
                        "average_heartrate": 110,
                        "calories": 180,
                        "trimp": 14.0,
                    },
                ],
            }
            (ddir / "intervals_activities.json").write_text(json.dumps(activities), encoding="utf-8")
            ov = build_overview(ddir)
            el = ov["energy_and_load"]["by_day"]
            d5 = el["2025-05-05"]
            s_ghost = next(s for s in d5["eat_sessions"] if s["id"] == "walk_sleep_ghost")
            s_paused = next(s for s in d5["eat_sessions"] if s["id"] == "walk_long_paused")
            self.assertEqual(s_ghost["audit_reason"], "sleep_overlap_phantom")
            self.assertEqual(s_ghost["calories"], 0)
            self.assertEqual(s_paused["audit_reason"], "walk_paused_artifact")
            self.assertLess(s_paused["calories"], 80)
            self.assertEqual(d5["trimp_day"], 0.0)
            self.assertGreater(d5["neat_kcal"], 100)  # pasos fantasma no borran el NEAT del dia

            d6 = el["2025-05-06"]
            s_ride = next(s for s in d6["eat_sessions"] if s["id"] == "ride_session")
            self.assertEqual(s_ride["met_low"], int(round((4.0 - 1.0) * 80.0 * 0.5)))
            self.assertEqual(s_ride["met_high"], int(round((8.0 - 1.0) * 80.0 * 0.5)))


@unittest.skipUnless(shutil.which("git"), "requiere git")
class BackupToolTests(unittest.TestCase):
    """Respaldo contra repositorios Git temporales: nunca toca los datos ni el repositorio reales."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.data, self.vault, self.remote = self.base / "data", self.base / "vault", self.base / "remote.git"
        self._git("init", "-q", "--bare", "-b", "main", str(self.remote))
        self._git("init", "-q", "-b", "main", str(self.vault))
        for args in (("config", "user.name", "Prueba"), ("config", "user.email", "prueba@example.com"),
                     ("config", "commit.gpgsign", "false"), ("remote", "add", "origin", str(self.remote))):
            self._git("-C", str(self.vault), *args)
        self.data.mkdir()
        self._put("journal.json", {"updated_at": "2025-05-01T08:00:00-05:00", "entries": {"2025-05-01": {"rpe": 3}}})
        self._put("athlete_profile.json", {"updated_at": "2025-05-01T08:00:00-05:00", "weight_kg": 70})
        self._put("intervals_wellness.json", {"items": [{"id": "2025-05-01", "hrv": 80}, {"id": "2025-05-02", "hrv": 81}]})
        self._put("intervals_activities.json", {"items": [{"id": "a1", "start_date_local": "2025-05-01T09:00:00", "latlng": [1, 2]}]})
        self._put("watch_latest.json", {"received_at": "2025-05-01T08:00:00-05:00"})
        self._put("watch_snapshots/s1.json", {"payload": {"hr": 60}})
        (self.data / "watch_history.jsonl").write_text('{"received_at": "2025-05-01"}\n', encoding="utf-8")

    def _git(self, *args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()

    def _put(self, name: str, doc: object) -> None:
        path = self.data / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(doc), encoding="utf-8")

    def _get(self, name: str, root: Path | None = None) -> dict:
        return json.loads(((root or self.data) / name).read_text(encoding="utf-8"))

    def _tool(self, *args: str) -> subprocess.CompletedProcess[str]:
        script = Path(__file__).resolve().parents[1] / "tools" / "sync_cloud_data.py"
        return subprocess.run(
            [sys.executable, str(script), "--data-dir", str(self.data), "--vault-dir", str(self.vault), *args],
            capture_output=True, text=True, timeout=60,
        )

    def test_backup_and_restore_on_a_new_computer(self) -> None:
        self.assertEqual(self._tool("--push").returncode, 0)
        self.assertEqual(self._git("-C", str(self.remote), "rev-list", "--count", "main"), "1")
        self.assertNotIn("latlng", (self.vault / "data" / "intervals_activities.json").read_text(encoding="utf-8"))
        before = {p.relative_to(self.data): p for p in self.data.rglob("*") if p.is_file()}
        old = self.data.rename(self.base / "old")
        self.assertEqual(self._tool("--pull").returncode, 0)
        self.assertEqual({p.relative_to(self.data) for p in self.data.rglob("*") if p.is_file()}, set(before))
        self.assertEqual(self._get("athlete_profile.json"), self._get("athlete_profile.json", old))
        self.assertEqual(stat.S_IMODE((self.data / "journal.json").stat().st_mode), 0o600)
        self.assertIn("Sin cambios", self._tool("--push").stdout)

    def test_restore_adds_what_is_missing_and_keeps_newer_local_data(self) -> None:
        self._tool("--push")
        later = "2025-05-03T08:00:00-05:00"
        self._put("journal.json", {"updated_at": later, "entries": {"2025-05-01": {"rpe": 9}, "2025-05-03": {"symptoms": ["fever"]}}})
        self._put("athlete_profile.json", {"updated_at": later, "weight_kg": 72})
        self._put("intervals_wellness.json", {"items": [{"id": "2025-05-02", "hrv": 90}, {"id": "2025-05-03", "hrv": 70}]})
        self._put("intervals_activities.json", {"items": [{"id": "a2", "start_date_local": "2025-05-03T09:00:00"}]})
        self._put("watch_latest.json", {"received_at": later})
        self._put("watch_snapshots/s1.json", {"payload": {"hr": 99}})
        self._put("watch_snapshots/s2.json", {"payload": {"hr": 61}})
        self._tool("--pull")
        self.assertEqual(self._get("watch_snapshots/s1.json")["payload"]["hr"], 99)
        (self.data / "watch_snapshots" / "s1.json").unlink()
        (self.data / "watch_history.jsonl").write_text('{"received_at": "2025-05-03"}\n', encoding="utf-8")
        self.assertEqual(self._tool("--pull").returncode, 0)
        self.assertEqual(self._get("journal.json")["entries"], {"2025-05-01": {"rpe": 9}, "2025-05-03": {"symptoms": ["fever"]}})
        self.assertEqual(self._get("athlete_profile.json")["weight_kg"], 72)
        self.assertEqual(
            [(w["id"], w["hrv"]) for w in self._get("intervals_wellness.json")["items"]],
            [("2025-05-01", 80), ("2025-05-02", 90), ("2025-05-03", 70)],
        )
        self.assertEqual([a["id"] for a in self._get("intervals_activities.json")["items"]], ["a2", "a1"])
        self.assertEqual(self._get("watch_latest.json")["received_at"], later)
        self.assertEqual({p.name for p in (self.data / "watch_snapshots").iterdir()}, {"s1.json", "s2.json"})
        self.assertEqual(len((self.data / "watch_history.jsonl").read_text(encoding="utf-8").splitlines()), 2)
        # Repetirlo no cambia nada, y un dia borrado del diario vuelve solo si estaba en el respaldo.
        self.assertIn("Restaurados 0 archivos", self._tool("--pull").stdout)
        self._put("journal.json", {"updated_at": later, "entries": {}})
        self._tool("--pull")
        self.assertEqual(self._get("journal.json")["entries"], {"2025-05-01": {"rpe": 3}})
        # Si el perfil del respaldo es mas reciente (otro equipo), ese es el que vale.
        self._put("athlete_profile.json", {"updated_at": "2025-04-01T08:00:00-05:00", "weight_kg": 60})
        self._tool("--pull")
        self.assertEqual(self._get("athlete_profile.json")["weight_kg"], 70)

    def test_failed_upload_is_reported_and_retried(self) -> None:
        self._tool("--push")
        self._put("journal.json", {"entries": {"2025-05-04": {"rpe": 5}}})
        self._git("-C", str(self.vault), "remote", "set-url", "origin", str(self.base / "no-existe.git"))
        failed = self._tool("--push")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("SIN SUBIR", failed.stderr)
        self._git("-C", str(self.vault), "remote", "set-url", "origin", str(self.remote))
        self.assertIn("subido correctamente", self._tool("--push").stdout)
        self.assertEqual(self._git("-C", str(self.remote), "rev-list", "--count", "main"), "2")

    def test_damaged_files_are_named_and_never_replace_a_good_copy(self) -> None:
        self._tool("--push")
        (self.data / "journal.json").write_text("{roto", encoding="utf-8")
        self._put("athlete_profile.json", {"updated_at": "2025-05-03T08:00:00-05:00", "weight_kg": 72})
        (self.data / "watch_history.jsonl").write_text('{"received_at": "2025-05-01"}\n{roto\n', encoding="utf-8")
        res = self._tool("--push")
        self.assertEqual(res.returncode, 1)
        self.assertIn("journal.json", res.stderr)
        self.assertIn("watch_history.jsonl (1 linea(s))", res.stderr)
        self.assertIn("subido correctamente", res.stdout)  # lo sano si se respalda
        self.assertEqual(self._get("journal.json", self.vault / "data")["entries"], {"2025-05-01": {"rpe": 3}})
        self.assertEqual(self._tool("--pull").returncode, 0)  # y el danado se recupera del respaldo
        self.assertEqual(self._get("journal.json")["entries"], {"2025-05-01": {"rpe": 3}})


class DashboardServerSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.csrf = "test-csrf-token-1234567890"
        self.stop_event = threading.Event()
        self.server = LocalDashboardServer(("127.0.0.1", 0), make_handler(self.data_dir, 0, self.csrf, self.stop_event))
        self.port = self.server.server_address[1]
        self.server.RequestHandlerClass = make_handler(self.data_dir, self.port, self.csrf, self.stop_event)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.stop_event.set()
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if headers:
            hdrs.update(headers)
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, resp_hdrs, data

    def test_index_security_headers_and_placeholders(self) -> None:
        status, hdrs, body = self._req("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertNotIn("__CSP_NONCE__", html)
        self.assertNotIn("__CSRF_TOKEN__", html)
        self.assertIn(self.csrf, html)
        csp = hdrs.get("content-security-policy", "")
        self.assertIn("require-trusted-types-for 'script'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(hdrs.get("x-frame-options"), "DENY")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(hdrs.get("cross-origin-resource-policy"), "same-origin")

    def test_host_rebinding_ipv6_and_fetch_metadata(self) -> None:
        status, _, _ = self._req("GET", "/api/overview", headers={"Host": f"evil.example:{self.port}"})
        self.assertEqual(status, 403)

        status_v6, _, _ = self._req("GET", "/api/health", headers={"Host": f"[::1]:{self.port}"})
        self.assertEqual(status_v6, 200)

        status, _, _ = self._req("GET", "/api/overview", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)

        status, _, _ = self._req("GET", "/static/../server.py")
        self.assertEqual(status, 404)

    def test_csrf_and_origin_enforced_on_post(self) -> None:
        payload = json.dumps({"date": "2025-05-04", "morning_feel": 8}).encode("utf-8")
        st1, _, _ = self._req("POST", "/api/journal", body=payload)
        self.assertEqual(st1, 403)

        st2, _, _ = self._req(
            "POST",
            "/api/journal",
            headers={"Origin": "https://attacker.example", "X-CSRF-Token": self.csrf},
            body=payload,
        )
        self.assertEqual(st2, 403)

        st3, _, data = self._req(
            "POST",
            "/api/journal",
            headers={
                "Origin": f"http://127.0.0.1:{self.port}",
                "X-CSRF-Token": self.csrf,
                "Content-Type": "application/json",
            },
            body=payload,
        )
        self.assertEqual(st3, 200)
        self.assertTrue(json.loads(data.decode("utf-8"))["ok"])

        st4, _, _ = self._req("POST", "/api/agent-brief")
        self.assertEqual(st4, 403)
        st5, _, bdata = self._req(
            "POST",
            "/api/agent-brief",
            headers={"Origin": f"http://127.0.0.1:{self.port}", "X-CSRF-Token": self.csrf},
        )
        self.assertEqual(st5, 200)
        bres = json.loads(bdata.decode("utf-8"))
        self.assertTrue(bres["ok"])
        self.assertEqual(stat.S_IMODE(os.stat(self.data_dir / "latest_brief.md").st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
