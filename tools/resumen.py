#!/usr/bin/env python3
"""Muestra un resumen rapido de los datos locales del reloj y de Intervals.icu."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def fmt_min(minutes: Any) -> str:
    if not isinstance(minutes, (int, float)) or minutes <= 0:
        return "-"
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m"


def fmt_sec(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return "-"
    return fmt_min(seconds / 60)


def read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"Aviso: no se pudo leer {path.name}: {exc}")
        return None


def main() -> int:
    data_dir = Path(__file__).resolve().parent.parent / "data"

    watch_file = data_dir / "watch_latest.json"
    print("=== MINI-APP RELOJ (LOCAL, SIN GPS) ===")
    if watch_file.is_file():
        doc = read_json_safe(watch_file)
        if doc is not None:
            p = doc.get("payload") if isinstance(doc.get("payload"), dict) else {}
            sleep = (p.get("sleep") or {}).get("info") if isinstance(p.get("sleep"), dict) else {}
            sleep = sleep if isinstance(sleep, dict) else {}
            hr = p.get("heart_rate") if isinstance(p.get("heart_rate"), dict) else {}
            stress = p.get("stress") if isinstance(p.get("stress"), dict) else {}
            spo2 = p.get("spo2") if isinstance(p.get("spo2"), dict) else {}
            workout = (p.get("workout") or {}).get("status") if isinstance(p.get("workout"), dict) else {}
            workout = workout if isinstance(workout, dict) else {}
            daily = p.get("daily") if isinstance(p.get("daily"), dict) else {}

            print(f"Recibido: {doc.get('received_at')}")
            print(f"Bateria: {daily.get('battery')}% | Pasos: {daily.get('steps')} | Kcal: {daily.get('calories')}")
            hr_last = hr.get("last")
            hr_show = hr_last if isinstance(hr_last, (int, float)) and hr_last > 0 else hr.get("current")
            print(f"Ultimo pulso: {hr_show} bpm | Reposo: {hr.get('resting')} bpm")
            print(
                f"Sueno: {fmt_min(sleep.get('totalTime'))} "
                f"(profundo: {fmt_min(sleep.get('deepTime'))}, puntaje: {sleep.get('score')})"
            )
            st_cur = stress.get("current")
            st_val = st_cur.get("value") if isinstance(st_cur, dict) else st_cur
            ox_cur = spo2.get("current")
            ox_val = ox_cur.get("value") if isinstance(ox_cur, dict) else ox_cur
            ox_raw = spo2.get("last_few_hour")
            ox_hist = ox_raw if isinstance(ox_raw, list) else []
            if not ox_val and ox_hist:
                last_ox = ox_hist[-1]
                ox_val = last_ox.get("spo2") if isinstance(last_ox, dict) else last_ox
            ox_txt = f"{ox_val}% ({len(ox_hist)} lect. 24h)" if ox_val else f"sin dato ({len(ox_hist)} lect. 24h)"
            print(f"Estres actual: {st_val} | SpO2: {ox_txt}")
            print(
                f"VO2Max: {workout.get('vo2Max')} | Carga: {workout.get('trainingLoad')} | "
                f"Recuperacion: {workout.get('fullRecoveryTime')}"
            )
    else:
        print("Sin snapshots aun (data/watch_latest.json no existe).")

    print("\n=== INTERVALS.ICU (SIN GPS) ===")
    w_file = data_dir / "intervals_wellness.json"
    if w_file.is_file():
        w_doc = read_json_safe(w_file)
        if w_doc is not None:
            raw_items = w_doc.get("items")
            items = [x for x in raw_items if isinstance(x, dict)] if isinstance(raw_items, list) else []
            print(f"Sincronizado: {w_doc.get('fetched_at')} ({len(items)} dias)")
            for row in items[-5:]:
                print(
                    f"  {row.get('id')}: sueno={fmt_sec(row.get('sleepSecs'))} "
                    f"score={row.get('sleepScore')} rHR={row.get('restingHR')} "
                    f"HRV={row.get('hrv')} spO2={row.get('spO2')} pasos={row.get('steps')}"
                )
    else:
        print("Sin datos de wellness aun (data/intervals_wellness.json no existe).")

    a_file = data_dir / "intervals_activities.json"
    if a_file.is_file():
        a_doc = read_json_safe(a_file)
        if a_doc is not None:
            raw_acts = a_doc.get("items")
            acts = [x for x in raw_acts if isinstance(x, dict)] if isinstance(raw_acts, list) else []
            print(f"Entrenamientos recientes ({len(acts)} total):")
            for act in acts[:5]:
                dist_raw = act.get("distance")
                dist_km = (dist_raw / 1000) if isinstance(dist_raw, (int, float)) else 0.0
                print(
                    f"  {(act.get('start_date_local') or '')[:16]} | {act.get('type')} | "
                    f"{fmt_sec(act.get('moving_time'))} | {dist_km:.2f} km | "
                    f"avgHR={act.get('average_heartrate')} maxHR={act.get('max_heartrate')} | load={act.get('icu_training_load')}"
                )
    else:
        print("Sin entrenamientos aun (data/intervals_activities.json no existe).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
