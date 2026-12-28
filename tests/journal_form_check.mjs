// Ejecuta los manejadores reales del registro rapido y del Diario (app.js) contra un servidor simulado.
// Datos sinteticos. Uso: node tests/journal_form_check.mjs dashboard/static/app.js
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(process.argv[2], "utf8");
const DAY = "2025-05-04";
const pick = (name) => {
  const m = source.match(new RegExp(`^(?:async )?function ${name}\\([\\s\\S]*?^}`, "m"));
  assert.ok(m, `falta ${name} en app.js`);
  return m[0];
};
const loadSrc = pick("loadOverview");
// El unico render que se ejecuta de verdad es el que rellena el registro rapido.
const renders = [...new Set(loadSrc.match(/\brender\w+/g))].filter((n) => n !== "renderEnergyAndLoad");
const PRESETS = ["", "Café (~107 mg)", "Psychotic SAW (½ scoop)"];

// Como un <select> real: asignar un valor que no esta entre las opciones lo deja vacio.
function fakeSelect() {
  let value = "";
  const options = PRESETS.map((v) => ({ value: v }));
  return {
    options,
    get value() { return value; },
    set value(v) { value = options.some((o) => o.value === v) ? v : ""; },
    append(o) { options.push(o); },
    querySelector: () => {
      const i = options.findIndex((o) => o.custom);
      return i < 0 ? null : { remove: () => options.splice(i, 1) };
    },
  };
}

function build(initial) {
  const journal = { [DAY]: { ...initial } };
  const server = { today: DAY };
  const node = (extra = {}) => ({
    handlers: {}, value: "", textContent: "", classList: { add() {}, remove() {} }, focus() {},
    addEventListener(type, fn) { this.handlers[type] = fn; }, ...extra,
  });
  const form = (names) => node({
    elements: Object.fromEntries(names.map((n) => [n, node()])), reportValidity: () => true,
  });
  const nodes = {
    "journal-form": form(["date", "preworkout", "preworkout_time", "morning_feel", "rpe", "kcal_intake", "protein_g",
      "water_l", "last_meal_time", "notes"]),
    "quick-day-form": form(["pre_preset", "preworkout_time", "rpe", "creatine_taken"]),
    "journal-status": node(), "btn-save-journal": node(), "btn-save-quick": node(),
  };
  nodes["quick-day-form"].elements.pre_preset = fakeSelect();
  // Como un <input type="date"> real: una fecha posterior a max no es valida.
  const dateInput = nodes["journal-form"].elements.date;
  Object.defineProperty(dateInput, "validity", { get: () => ({ valid: !dateInput.max || dateInput.value <= dateInput.max }) });
  nodes["journal-form"].reportValidity = () => dateInput.validity.valid;
  nodes["journal-form"].querySelector = () => null;
  const shownDays = [];
  nodes["quick-day-form"].contains = () => false;
  const boxes = ["fever", "cough", "none"].map((value) => ({ value, checked: false }));
  const state = { overview: null, selectedDay: null, followToday: true, lastFormInput: 0, journalShown: null };
  const document = {
    getElementById: (id) => nodes[id] || null,
    querySelectorAll: (q) => (q.endsWith(":checked") ? boxes.filter((b) => b.checked) : boxes),
  };
  const fetchStub = async (url, options) => {
    if (url === "/api/journal") {
      const { date, ...entry } = JSON.parse(options.body);
      journal[date] = { ...entry, symptoms: "symptoms" in entry ? entry.symptoms : journal[date]?.symptoms ?? null };
      return { ok: true, json: async () => ({ ok: true, date }) };
    }
    return { ok: true, json: async () => structuredClone({ today: server.today, daily_series: [{ date: DAY }, { date: server.today }], journal, symptom_options: [{}],
      energy_and_load: { by_day: {} } }) };
  };
  const names = ["populateSymptoms", "readSymptoms", "populateJournalForm", "initJournalForm", "initQuickDayForm",
    "renderEnergyAndLoad", "showQuickPreworkout", "syncQuickForm"];
  // La version anterior no tiene estas piezas: la prueba debe fallar por el dato perdido, no por el nombre.
  const extra = ["readJournalForm", "syncJournalForm", "hasUnsavedJournal", "isEditingForm", "rollToToday"].filter((n) => source.includes(`function ${n}(`));
  const fields = source.match(/^const JOURNAL_FIELDS = \[[\s\S]*?^\];/m)?.[0] || "";
  const app = new Function("document", "fetch", "state", "setSelectedDay", `
    const CSRF_TOKEN = "", noop = () => {};
    const initAccessibleFormValidation = noop, showToast = noop, ensureSymptomFields = noop, selectActivity = noop;
    const el = (tag, attrs) => ({ value: attrs.value, custom: "data-custom" in attrs });
    const ${renders.map((n) => `${n} = noop`).join(", ")};
    ${fields}
    ${[...names, ...extra].map(pick).join("\n")}
    ${loadSrc}
    initJournalForm(); initQuickDayForm();
    return { loadOverview, rollToToday: typeof rollToToday === "function" ? rollToToday : noop };
  `)(document, fetchStub, state, (d) => shownDays.push(d));
  const submit = (id) => nodes[id].handlers.submit({ preventDefault() {} });
  return {
    journal, boxes, app, shownDays, state, document, server,
    diary: nodes["journal-form"].elements, saveDiary: () => submit("journal-form"),
    quick: nodes["quick-day-form"].elements, saveQuick: () => submit("quick-day-form"),
  };
}

// 1) Registro rapido y luego Diario, sin recargar: no se pierde nada de lo que guardo el rapido.
let t = build({ notes: "previa" });
await t.app.loadOverview(false);
Object.assign(t.quick.rpe, { value: "5" });
Object.assign(t.quick.pre_preset, { value: "Café (~107 mg)" });
Object.assign(t.quick.preworkout_time, { value: "09:30" });
await t.saveQuick();
t.diary.notes.value = "piernas cargadas";
await t.saveDiary();
assert.equal(t.journal[DAY].rpe, 5, "guardar el Diario borro el RPE");
assert.equal(t.journal[DAY].preworkout, "Café (~107 mg)");
assert.equal(t.journal[DAY].preworkout_time, "09:30");
assert.equal(t.journal[DAY].notes, "piernas cargadas");

// 2) Lo mismo despues de haber guardado ya el Diario una vez.
t.quick.rpe.value = "8";
await t.saveQuick();
await t.saveDiary();
assert.equal(t.journal[DAY].rpe, 8, "el segundo guardado del Diario borro el RPE");

// Y tambien si ese RPE se habia escrito y guardado antes en el propio Diario.
t.diary.rpe.value = "6";
await t.saveDiary();
t.quick.rpe.value = "4";
await t.saveQuick();
await t.saveDiary();
assert.equal(t.journal[DAY].rpe, 4, "el Diario repuso un RPE viejo ya guardado");

// 3) Una edicion sin guardar en el Diario no se pierde y manda al guardar.
t = build({ rpe: 3 });
await t.app.loadOverview(false);
t.diary.notes.value = "a medio escribir";
t.diary.rpe.value = "7";
t.boxes[0].checked = true;
await t.saveQuick();
await t.app.loadOverview(true);
assert.equal(t.diary.notes.value, "a medio escribir");
assert.equal(t.boxes[0].checked, true);
await t.saveDiary();
assert.equal(t.journal[DAY].rpe, 7);
assert.deepEqual(t.journal[DAY].symptoms, ["fever"]);

// 4) Vaciar un campo a proposito si lo borra.
t.diary.rpe.value = "";
await t.saveDiary();
assert.equal(t.journal[DAY].rpe, null);

// 5) Sintomas guardados desde otra pestana: el Diario abierto aqui no los borra.
t = build({ symptoms: null });
await t.app.loadOverview(false);
t.journal[DAY].symptoms = ["cough"];
await t.app.loadOverview(true);
await t.saveDiary();
assert.deepEqual(t.journal[DAY].symptoms, ["cough"]);

// 6) Un preentreno escrito a mano se muestra y se conserva exacto al guardar el registro rapido.
for (const text of ["té verde", "Café doble 200 mg", "saw medio + café"]) {
  t = build({ preworkout: text, preworkout_time: "17:00" });
  await t.app.loadOverview(false);
  assert.equal(t.quick.pre_preset.value, text, "el registro rapido no muestra lo guardado");
  t.quick.rpe.value = "7";
  await t.saveQuick();
  assert.equal(t.journal[DAY].preworkout, text, "el registro rapido cambio el preentreno");
  assert.equal(t.journal[DAY].preworkout_time, "17:00");
  assert.equal(t.journal[DAY].rpe, 7);
}

// 7) Cambiarlo a proposito si lo reemplaza, y la opcion escrita a mano no queda para otro dia.
t.quick.pre_preset.value = PRESETS[1];
await t.saveQuick();
assert.equal(t.journal[DAY].preworkout, PRESETS[1]);
assert.deepEqual(t.quick.pre_preset.options.map((o) => o.value), PRESETS);
t.quick.pre_preset.value = "";
await t.saveQuick();
assert.equal(t.journal[DAY].preworkout, "");

// 8) Sin hora: lo que el Diario guardo asi no impide guardar el RPE; borrar la hora o elegir otro si avisa.
t = build({ preworkout: "té verde", preworkout_time: "" });
await t.app.loadOverview(false);
t.quick.rpe.value = "6";
await t.saveQuick();
assert.deepEqual([t.journal[DAY].preworkout, t.journal[DAY].rpe], ["té verde", 6]);
t.quick.pre_preset.value = PRESETS[1];
await t.saveQuick();
assert.equal(t.journal[DAY].preworkout, "té verde", "acepto un preentreno nuevo sin hora");
t = build({ preworkout: "té verde", preworkout_time: "17:00" });
await t.app.loadOverview(false);
t.quick.preworkout_time.value = "";
await t.saveQuick();
assert.equal(t.journal[DAY].preworkout_time, "17:00", "borro la hora sin avisar");

// 9) Una fecha futura no se guarda ni cambia el dia que se ve; una pasada si.
t = build({});
await t.app.loadOverview(false);
t.diary.date.value = "2999-01-01";
t.diary.date.handlers.change();
t.diary.rpe.value = "5";
await t.saveDiary();
assert.deepEqual([t.shownDays, t.journal["2999-01-01"]], [[], undefined], "acepto una fecha futura");
t.diary.date.value = DAY;
t.diary.date.handlers.change();
assert.deepEqual(t.shownDays, [DAY]);
// La que se queda escrita sin salir del campo tambien se frena al guardar.
t = build({});
await t.app.loadOverview(false);
t.diary.date.value = "2999-01-01";
await t.saveDiary();
assert.equal(t.journal["2999-01-01"], undefined, "guardo una fecha futura");

// 10) Una pagina abierta desde ayer pasa a hoy: ni el consejo ni el Diario se quedan en ayer.
const NEXT = "2025-05-05";
t = build({ rpe: 3 });
await t.app.loadOverview(false);
t.server.today = NEXT;
t.document.hidden = true;
t.app.rollToToday();
await new Promise((ok) => setTimeout(ok, 5));
assert.equal(t.state.selectedDay, DAY, "recargo con la pagina oculta");
t.document.hidden = false;
t.app.rollToToday();
await new Promise((ok) => setTimeout(ok, 5));
assert.deepEqual([t.state.selectedDay, t.diary.date.value, t.diary.rpe.value], [NEXT, NEXT, ""], "se quedo en ayer");

// Lo que estaba a medio escribir en el Diario sigue siendo de ayer.
t = build({});
await t.app.loadOverview(false);
t.diary.notes.value = "de ayer";
t.server.today = NEXT;
await t.app.loadOverview(true);
assert.deepEqual([t.state.selectedDay, t.diary.date.value, t.diary.notes.value], [NEXT, DAY, "de ayer"]);

// Si se mira un dia anterior no se mueve; si se esta escribiendo, espera, pero no toda la noche.
t = build({});
await t.app.loadOverview(false);
t.state.followToday = false;
t.server.today = NEXT;
await t.app.loadOverview(true);
assert.equal(t.state.selectedDay, DAY, "saco al usuario del dia que miraba");
t.state.followToday = true;
let blurred = 0;
t.document.activeElement = { closest: () => ({}), blur: () => { blurred += 1; } };
t.state.lastFormInput = Date.now();
await t.app.loadOverview(true);
assert.equal(t.state.selectedDay, DAY, "cambio de dia mientras se escribia");
t.state.lastFormInput = Date.now() - 3600000;
await t.app.loadOverview(true);
assert.deepEqual([t.state.selectedDay, blurred], [NEXT, 1], "un foco olvidado dejo la pagina en ayer");

// Elegir hoy en el selector vuelve a seguir el dia; elegir otro lo deja fijo.
const choose = new Function("state", "day", `
  const ${[...new Set(pick("setSelectedDay").match(/\b(?:render|populate)\w+/g))].map((n) => `${n} = () => {}`).join(", ")};
  ${pick("setSelectedDay")}
  setSelectedDay(day); return state.followToday;`);
const seen = { overview: { today: NEXT, daily_series: [{ date: DAY }, { date: NEXT }] } };
assert.deepEqual([choose(seen, DAY), choose(seen, NEXT)], [false, true]);
console.log("ok");
