#!/usr/bin/env python3
"""Pruebas unitarias y de seguridad HTTP con fixtures sinteticos (sin datos personales)."""

from __future__ import annotations

from datetime import datetime
import http.client
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import GPS_BLOCKED_KEYS  # noqa: E402
from dashboard.algorithms import _calc_pahr_decoupling, _load_stream_map  # noqa: E402
from dashboard.metrics import (  # noqa: E402
    _classify_stimulant_formula,
    _is_caffeine_intake,
    _merge_day_watch_payload,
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
            self.assertEqual(rf["next_night"]["rhr_delta"], 4)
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
            self.assertTrue(15 <= ev["readiness_score"] <= 98)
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
            ov_am = build_overview(ddir)
            self.assertEqual(ov_am["cross_analysis"]["running_focus"]["activity_id"], "syn_run_01")
            caf_am = ov_am["cross_analysis"]["caffeine_alerts"]
            self.assertTrue(any(c.get("preventive") and c.get("level") == "info" for c in caf_am))
            self.assertIn("sin bono", ov_am["executive_verdict"]["formula_note"])
            self.assertNotIn("(+4)", ov_am["executive_verdict"]["formula_note"])

            # Toma a las 15:00 -> preventiva warn con (+1d) en corte alto
            save_journal_entry(ddir, {"date": "2025-05-04", "preworkout": "Pre-entreno (~1 scoop)", "preworkout_time": "15:00"})
            ov_pm = build_overview(ddir)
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
            self.assertIn("inflado por multi-estimulante (−4)", ev4["formula_note"])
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
