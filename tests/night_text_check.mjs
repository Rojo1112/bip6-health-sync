// Comprueba que el texto de Noche corresponda a la noche elegida. Ejecuta el renderSleepDeepSection real de app.js.
// Datos sinteticos. Uso: node tests/night_text_check.mjs dashboard/static/app.js
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(process.argv[2], "utf8");
const pick = (name) => source.match(new RegExp(`^function ${name}\\([\\s\\S]*?^}`, "m"))?.[0] || "";
const AUDIT = "Hoy suman 500 min netos.";

const night = (date, minutes, reliable) => ({
  date, net_min: minutes, start_hhmm: "01:00", end_hhmm: "08:00", efficiency_pct: 97, rhr: 55, hrv_rmssd: 80,
  sleep_hr: { mean: 58.1, min: 50, max: 70, reliable_alignment: reliable }, spo2_sleep: null, raw_stages: [], meters: [],
});
const byDay = {
  "2025-05-01": night("2025-05-01", 500, true),
  "2025-05-02": night("2025-05-02", 420, true),
  "2025-05-09": night("2025-05-09", 200, false),
};

// Texto que queda en la vista al elegir un dia, con la auditoria indicada.
function shown(selectedDay, audit) {
  const nodes = {};
  const node = () => ({ textContent: "", replaceChildren() {}, append() {} });
  const document = { getElementById: (id) => (nodes[id] ||= node()) };
  new Function("document", "state", "data", `
    const el = () => ({}), emptyChart = () => {}, fmtShortDate = (d) => d, getSelectedDayRow = () => null;
    ${pick("fmtMin")}
    ${pick("nightText")}
    ${pick("renderSleepDeepSection")}
    renderSleepDeepSection(data);
  `)(document, { selectedDay }, {
    sleep_diagnostics: { by_day: byDay }, daily_series: Object.keys(byDay).map((date) => ({ date })), agent_audit: audit,
  });
  return nodes["sleep-agent-interp"].textContent;
}

const audit = { audited_at: "2025-05-01T11:41:59-05:00", sleep_interpretation: AUDIT };
assert.equal(shown("2025-05-01", audit), AUDIT, "la auditoria no sale en su propio dia");

// En cualquier otra noche, tambien en la ultima con lectura del reloj, salen los datos de esa noche.
for (const [day, minutes] of [["2025-05-02", "7h 00m"], ["2025-05-09", "3h 20m"]]) {
  const text = shown(day, audit);
  assert.ok(!text.includes("500"), `texto de otra noche el ${day}: ${text}`);
  assert.ok(text.startsWith(`Noche ${day}: ${minutes}`), text);
}

// Sin fecha no se sabe de que noche habla: no se muestra. Sin auditoria, los datos de la noche.
assert.ok(shown("2025-05-09", { sleep_interpretation: AUDIT }).startsWith("Noche 2025-05-09"));
assert.ok(shown("2025-05-01", null).startsWith("Noche 2025-05-01"));

// Si la hora del pulso no es fiable, la media va marcada como aproximada.
assert.ok(shown("2025-05-09", audit).includes("medio ≈58.1 bpm"));
assert.ok(shown("2025-05-02", audit).includes("medio 58.1 bpm"));
console.log("ok");
