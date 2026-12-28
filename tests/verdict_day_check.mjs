// Comprueba que cada dia muestre solo lo suyo: veredicto, media de 7 dias, siesta y auditoria. Ejecuta las
// funciones reales de app.js con un DOM simulado. Datos sinteticos.
// Uso: node tests/verdict_day_check.mjs dashboard/static/app.js
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(process.argv[2], "utf8");
const pick = (name) => source.match(new RegExp(`^function ${name}\\([\\s\\S]*?^}`, "m"))?.[0] || "";
const HELPERS = ["fmtMin", "fmtShortDate", "fmtClockFromIso", "fmtWatchBias", "fmtDelta", "fmtNightHr", "statusBadgeInfo", "getSelectedDayRow"];
const TODAY = "2025-05-09";
const GAP = "2025-05-04";

// Elemento minimo: guarda texto e hijos, y acepta cualquier otra propiedad que toque la pagina.
function fakeNode() {
  const node = {
    textContent: "", className: "", hidden: false, dataset: {}, children: [],
    style: { setProperty() {} }, setAttribute() {}, append(...c) { this.children.push(...c); },
    replaceChildren(...c) { this.children = c; },
  };
  node.text = () => [node.textContent, ...node.children.map((c) => c?.text?.() ?? c?.nodeValue ?? "")].join(" ");
  return node;
}

function run(fn, data, selectedDay) {
  const nodes = {};
  const document = {
    getElementById: (id) => (nodes[id] ||= fakeNode()),
    createTextNode: (value) => ({ nodeValue: value }),
  };
  const el = (_tag, props = {}, kids = []) => {
    const n = fakeNode();
    n.textContent = props?.text ?? "";
    n.append(...kids.map((k) => (typeof k === "string" ? { nodeValue: k } : k)));
    return n;
  };
  new Function("document", "state", "data", "el", "svgEl", `
    const isMotionPaused = () => true, buildMiniSparkSvg = () => null, fmtSec = String;
    ${HELPERS.map(pick).join("\n")}
    ${pick(fn)}
    ${fn}(data);
  `)(document, { selectedDay, overview: data }, data, el, el);
  return Object.fromEntries(Object.entries(nodes).map(([id, n]) => [id, n]));
}

const row = (date, extra = {}) => ({
  date, sleep_net_min: 420, nap_min: 0, rhr: 55, hrv_rmssd: 80, steps: 1000, deep_min: null, spo2_sleep: null, ...extra,
});
const verdictToday = {
  date: TODAY, readiness_score: 88, status_level: "ok", status_tag: "ENTRENA", status_label: "Puedes entrenar",
  action_text: "Consejo de hoy.", sleep: { level: "ok", label: "Dormiste suficiente", text: "7h 00m de sueño." },
};
const data = {
  today: TODAY, device: {}, sync_status: {}, activities: [], symptom_options: [], journal: {},
  daily_series: [row("2025-05-03"), row(GAP, { sleep_net_min: null, rhr: null, hrv_rmssd: null }), row(TODAY, { nap_min: 97 })],
  rolling_7d: { sleep_avg_min: 480, rhr_avg: 50 },
  rolling_7d_by_day: { "2025-05-03": { sleep_avg_min: 300, rhr_avg: 61.5 }, [TODAY]: { sleep_avg_min: 480, rhr_avg: 50 } },
  executive_verdict: {
    ...verdictToday, hrv_pending_badge: "Provisional", cards: [{ text: "Consejo de hoy." }], by_day: { [TODAY]: verdictToday },
  },
};

// 1. Un dia sin veredicto propio no toma prestado nada del de hoy.
let page = run("renderExecutiveVerdict", data, GAP);
assert.ok(page["verdict-gauge"].text().includes("—"), page["verdict-gauge"].text());
assert.ok(!page["verdict-gauge"].text().includes("88"), "indice de hoy en otro dia");
assert.equal(page["verdict-status-label"].textContent, "Sin veredicto de este día");
assert.equal(page["verdict-short-line"].textContent, "");
assert.ok(page["verdict-status-badge"].textContent.endsWith("04/05"));
assert.equal(page["verdict-provisional-badge"].hidden, true);
assert.equal(page["sleep-verdict"].hidden, true);
// Hoy si, tambien si el servidor solo manda el veredicto general.
for (const by_day of [data.executive_verdict.by_day, {}]) {
  page = run("renderExecutiveVerdict", { ...data, executive_verdict: { ...data.executive_verdict, by_day } }, TODAY);
  assert.ok(page["verdict-gauge"].text().includes("88%"));
  assert.equal(page["verdict-short-line"].textContent, "Consejo de hoy.");
  assert.equal(page["verdict-provisional-badge"].hidden, false);
  assert.equal(page["sleep-verdict"].hidden, false);
}

// 2. La media de 7 dias es la del dia elegido; si no la hay, no sale la de hoy.
for (const [day, avg] of [["2025-05-03", "61.5"], [GAP, "—"], [TODAY, "50"]]) {
  assert.ok(run("renderKpis", data, day)["p-rhr-meta"].textContent.startsWith(`Media 7d: ${avg} bpm`), day);
}
// Sin pulso no puede decir "Medido", y la siesta sale aparte de la noche.
page = run("renderKpis", data, GAP);
assert.equal(page["p-rhr-delta"].textContent, "Sin dato");
assert.ok(!page["p-rhr-meta"].textContent.includes("Fuente"), "fuente de un dato que no hay");
page = run("renderKpis", data, TODAY);
assert.equal(page["p-sleep-val"].textContent, "7h 00m");
assert.ok(page["p-spo2-mini"].textContent.includes("siesta 1h 37m"));

// 3. Una auditoria de otro dia sale vencida y sin sus consejos.
const audit = { audited_at: "2025-05-07T10:00:00-05:00", status_level: "ok", headline: "Todo bien", recommendations_today: ["Trota hoy"] };
page = run("renderContrastSection", { ...data, agent_audit: audit }, TODAY);
assert.equal(page["agent-status-badge"].textContent, "Vencida");
assert.ok(page["agent-headline"].textContent.includes("07/05"));
assert.ok(!page["agent-recs"].text().includes("Trota hoy"), "consejo vencido a la vista");
page = run("renderContrastSection", { ...data, agent_audit: { ...audit, audited_at: `${TODAY}T10:00:00-05:00` } }, TODAY);
assert.ok(page["agent-recs"].text().includes("Trota hoy"));
assert.equal(page["agent-headline"].textContent, "Todo bien");

// 4. El error del reloj es un rango; sin base no hay diferencia de pulso; la hora dudosa se marca.
const f = new Function(`${HELPERS.map(pick).join("\n")}; return { fmtWatchBias, fmtDelta, fmtNightHr };`)();
assert.equal(f.fmtWatchBias(-20.9, -12.2), "reloj ↓12–21%");
assert.equal(f.fmtWatchBias(-20.9, -12.2, true), "reloj subestimó 12.2–20.9 %");
assert.equal(f.fmtWatchBias(-12, -12), "reloj ↓12%");
assert.equal(f.fmtWatchBias(-3, 2), "reloj entre −3 y +2%");
assert.equal(f.fmtWatchBias(0.1, -0.2), "sin sesgo");
assert.equal(f.fmtWatchBias(null, undefined), "—");
assert.deepEqual([f.fmtDelta(null), f.fmtDelta(0), f.fmtDelta(4), f.fmtDelta(-2)], ["sin base", "0", "+4", "-2"]);
assert.equal(f.fmtNightHr({ sleep_hr_mean: 58.4, sleep_hr_aligned: false }), "≈58.4 bpm");
assert.equal(f.fmtNightHr({ sleep_hr_mean: 58.4, sleep_hr_aligned: true }), "58.4 bpm");
assert.equal(f.fmtNightHr({ sleep_hr_mean: null }), "—");
console.log("ok");
