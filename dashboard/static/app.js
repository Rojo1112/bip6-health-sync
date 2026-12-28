// BioSync Local · Laboratorio biométrico interactivo (Negro OLED, curvas suaves, auditoría abierta)
// Cero dependencias externas, cero innerHTML, cero atributos style inline (CSP + Trusted Types 100%).

const SVG_NS = "http://www.w3.org/2000/svg";
const CSRF_TOKEN =
  document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";

const state = {
  overview: null,
  activeTabId: "main-panel-verdict",
  selectedDay: null,
  followToday: true,       // false mientras se mira un día anterior elegido a mano
  lastFormInput: 0,        // hora de la última edición en un formulario
  selectedActivityId: null,
  selectedActivityDetail: null,
  selectedAlgoId: "load",
  banisterCoef: "m",       // "m" (k=1.92, Y=0.64) | "f" (k=1.67, Y=0.86)
  compareWatchCfg: true,
  showCadence: true,
  nightShowStages: true,
  nightShowHr: true,
  nightShowSpo2: true,
  motionPaused: false,
  toastTimer: null,
  journalShown: null,      // valores guardados que muestra el Diario; si un campo difiere, es una edición sin guardar
};

function isMotionPaused() {
  return state.motionPaused || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// -------------------- Utilidades DOM / SVG seguras --------------------

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = String(v);
    else if (k === "text") node.textContent = String(v);
    else if (k === "dataset" && typeof v === "object") {
      for (const [dk, dv] of Object.entries(v)) {
        if (dv !== null && dv !== undefined) node.dataset[dk] = String(dv);
      }
    } else if (k.startsWith("on") && typeof v === "function") {
      node.addEventListener(k.slice(2), v);
    } else {
      node.setAttribute(k, String(v));
    }
  }
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === null || child === undefined || child === false) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function svgEl(tag, attrs = {}, children = []) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    if (k === "delayMs") {
      node.style.animationDelay = `${v}ms`;
    } else {
      node.setAttribute(k, String(v));
    }
  }
  for (const child of children) {
    if (child) node.append(child);
  }
  return node;
}

/** Convierte puntos [{x, y}] en una curva Catmull-Rom suavizada (cubic Bezier SVG). */
function smoothPath(coords, tension = 0.22) {
  if (!coords.length) return "";
  if (coords.length === 1) return `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)}`;
  let d = `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)}`;
  for (let i = 0; i < coords.length - 1; i++) {
    const p0 = coords[Math.max(0, i - 1)];
    const p1 = coords[i];
    const p2 = coords[i + 1];
    const p3 = coords[Math.min(coords.length - 1, i + 2)];
    const c1x = p1.x + (p2.x - p0.x) * tension;
    const c1y = p1.y + (p2.y - p0.y) * tension;
    const c2x = p2.x - (p3.x - p1.x) * tension;
    const c2y = p2.y - (p3.y - p1.y) * tension;
    d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }
  return d;
}

function animateSvgPath(pathNode, durationMs = 660) {
  if (isMotionPaused() || typeof pathNode.getTotalLength !== "function") return;
  requestAnimationFrame(() => {
    try {
      const len = pathNode.getTotalLength();
      if (!Number.isFinite(len) || len <= 0) return;
      pathNode.style.strokeDasharray = `${len}`;
      pathNode.style.strokeDashoffset = `${len}`;
      const anim = pathNode.animate(
        [{ strokeDashoffset: len }, { strokeDashoffset: 0 }],
        { duration: durationMs, easing: "cubic-bezier(0.22, 1, 0.36, 1)", fill: "forwards" }
      );
      anim.onfinish = () => {
        pathNode.style.strokeDasharray = "";
        pathNode.style.strokeDashoffset = "";
      };
    } catch (_err) {
      // ignorar si el SVG fue sustituido
    }
  });
}

/** Agrega crosshair vertical interactivo que sigue el puntero sobre una curva SVG. */
function attachScrubber(svg, plot, items, xOf, yOf, colorVar, onPick, onLeave) {
  if (!items.length) return;
  const line = svgEl("line", {
    x1: plot.l,
    y1: plot.t,
    x2: plot.l,
    y2: plot.t + plot.ih,
    class: "chart-crosshair",
    opacity: "0",
  });
  const dot = svgEl("circle", {
    cx: plot.l,
    cy: plot.t,
    r: 5,
    fill: colorVar,
    stroke: "var(--surface)",
    "stroke-width": "2",
    opacity: "0",
    "pointer-events": "none",
  });
  const overlay = svgEl("rect", {
    x: plot.l,
    y: plot.t,
    width: plot.iw,
    height: plot.ih,
    fill: "transparent",
    class: "chart-hit",
  });

  const handleMove = (ev) => {
    const rect = svg.getBoundingClientRect();
    if (!rect.width) return;
    const vb = svg.viewBox.baseVal;
    const sx = ((ev.clientX - rect.left) / rect.width) * vb.width;
    let best = items[0];
    let bestDist = Infinity;
    for (const it of items) {
      const d = Math.abs(xOf(it) - sx);
      if (d < bestDist) {
        bestDist = d;
        best = it;
      }
    }
    const cx = xOf(best);
    const cy = yOf(best);
    line.setAttribute("x1", cx.toFixed(1));
    line.setAttribute("x2", cx.toFixed(1));
    line.setAttribute("opacity", "0.85");
    dot.setAttribute("cx", cx.toFixed(1));
    dot.setAttribute("cy", cy.toFixed(1));
    dot.setAttribute("opacity", "1");
    onPick(best, ev.clientX, ev.clientY);
  };

  overlay.addEventListener("pointerenter", handleMove);
  overlay.addEventListener("pointermove", handleMove);
  overlay.addEventListener("pointerleave", () => {
    line.setAttribute("opacity", "0");
    dot.setAttribute("opacity", "0");
    hideTooltip();
    if (onLeave) onLeave();
  });

  svg.append(line, dot, overlay);
}

// -------------------- Formateo --------------------

function fmtMin(m) {
  if (typeof m !== "number" || !Number.isFinite(m) || m <= 0) return "—";
  const h = Math.floor(m / 60);
  const rm = Math.round(m % 60);
  return `${h}h ${String(rm).padStart(2, "0")}m`;
}

function fmtSec(s) {
  if (typeof s !== "number" || !Number.isFinite(s) || s <= 0) return "—";
  const m = Math.floor(s / 60);
  const rs = Math.round(s % 60);
  if (m >= 60) {
    const h = Math.floor(m / 60);
    return `${h}h ${String(m % 60).padStart(2, "0")}m`;
  }
  return `${m}m ${String(rs).padStart(2, "0")}s`;
}

function fmtPace(secPerKm) {
  if (typeof secPerKm !== "number" || !Number.isFinite(secPerKm) || secPerKm <= 0) return "—";
  const m = Math.floor(secPerKm / 60);
  const s = Math.round(secPerKm % 60);
  return `${m}:${String(s).padStart(2, "0")}/km`;
}

function fmtShortDate(iso) {
  if (!iso || iso.length < 10) return iso || "—";
  const parts = iso.slice(0, 10).split("-");
  return `${parts[2]}/${parts[1]}`;
}

function fmtClockFromIso(iso) {
  if (!iso) return "—";
  return `${iso.slice(5, 10)} ${iso.slice(11, 16)}`;
}

function fmtRelMinToClock(relMin) {
  const m = ((Math.round(relMin) % 1440) + 1440) % 1440;
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

function fmtMinOfDay(minIdx) {
  const m = Math.max(0, Math.round(minIdx));
  return `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

// -------------------- Tooltip & Toast --------------------

const tooltipNode = document.getElementById("chart-tooltip");
const toastNode = document.getElementById("toast");

function showTooltip(text, clientX, clientY) {
  if (!tooltipNode) return;
  tooltipNode.textContent = text;
  tooltipNode.hidden = false;
  const pad = 14;
  const rect = tooltipNode.getBoundingClientRect();
  let x = clientX + pad;
  let y = clientY - rect.height - 10;
  if (x + rect.width > window.innerWidth - 10) x = clientX - rect.width - pad;
  if (y < 10) y = clientY + pad;
  tooltipNode.style.left = `${Math.max(8, x)}px`;
  tooltipNode.style.top = `${Math.max(8, y)}px`;
}

function hideTooltip() {
  if (tooltipNode) tooltipNode.hidden = true;
}

function bindHoverTooltip(target, getText) {
  target.classList.add("chart-hit");
  target.setAttribute("tabindex", "0");
  target.addEventListener("pointerenter", (ev) => showTooltip(getText(), ev.clientX, ev.clientY));
  target.addEventListener("pointermove", (ev) => showTooltip(getText(), ev.clientX, ev.clientY));
  target.addEventListener("pointerleave", hideTooltip);
  target.addEventListener("focus", () => {
    const r = target.getBoundingClientRect();
    showTooltip(getText(), r.left + r.width / 2, r.top);
  });
  target.addEventListener("blur", hideTooltip);
}

function showToast(msg, durationMs = 4500) {
  if (!toastNode) return;
  toastNode.textContent = msg;
  toastNode.hidden = false;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    toastNode.hidden = true;
  }, durationMs);
}

// -------------------- Tema (Negro OLED por defecto) & Control de Animación --------------------

function initThemeAndMotion() {
  const sel = document.getElementById("theme-select");
  const saved = localStorage.getItem("biosync-theme") || "oled";

  const applyTheme = (mode) => {
    if (mode === "light" || mode === "system") {
      document.documentElement.dataset.theme = mode;
    } else {
      document.documentElement.dataset.theme = "oled";
    }
    if (sel) sel.value = mode;
  };

  applyTheme(saved);
  sel?.addEventListener("change", () => {
    localStorage.setItem("biosync-theme", sel.value);
    applyTheme(sel.value);
  });

  const motionBtn = document.getElementById("btn-motion-toggle");
  const applyMotion = () => {
    if (state.motionPaused) {
      document.documentElement.dataset.motion = "paused";
      if (motionBtn) motionBtn.textContent = "Reanudar animación";
    } else {
      delete document.documentElement.dataset.motion;
      if (motionBtn) motionBtn.textContent = "Pausar animación";
    }
  };
  applyMotion();
  motionBtn?.addEventListener("click", () => {
    state.motionPaused = !state.motionPaused;
    applyMotion();
  });
}

// -------------------- Validación accesible de formulario --------------------

function initAccessibleFormValidation(form) {
  if (!form) return;
  const supportsUserInvalid = CSS.supports("selector(:user-invalid)");
  const dirtyState = new WeakMap();
  const flagged = new WeakSet();
  const announced = new WeakSet();

  const announcer = el("div", { "aria-live": "polite", class: "visually-hidden" });
  document.body.append(announcer);
  let announceTimer = null;
  let announcedField = null;

  const linkError = (input, shown) => {
    const errorId = input.dataset.error;
    if (!errorId) return;
    const ids = (input.getAttribute("aria-describedby") || "")
      .split(/\s+/)
      .filter((id) => id && id !== errorId);
    if (shown) ids.push(errorId);
    if (ids.length) input.setAttribute("aria-describedby", ids.join(" "));
    else input.removeAttribute("aria-describedby");
  };

  const announceError = (input) => {
    const errNode = document.getElementById(input.dataset.error || "");
    if (!errNode) return;
    const lbl = input.labels?.[0]?.textContent?.trim();
    clearTimeout(announceTimer);
    announcer.textContent = "";
    announcedField = input;
    announceTimer = setTimeout(() => {
      announcer.textContent = `${lbl ? `${lbl}: ` : ""}${errNode.textContent.trim()}`;
    }, 350);
  };

  const syncField = (input, announce = false) => {
    if (!input?.matches?.("input, select, textarea")) return;
    let isInvalid;
    if (supportsUserInvalid) {
      isInvalid = input.matches(":user-invalid");
    } else {
      const st = dirtyState.get(input);
      isInvalid = Boolean(st?.hasInteracted && st?.hasBlurred && !input.validity.valid);
      input.classList.toggle("user-invalid-fallback", isInvalid);
      input.classList.toggle("user-valid-fallback", Boolean(st?.hasBlurred && input.validity.valid));
    }

    if (isInvalid) {
      if (announce && !announced.has(input)) {
        announceError(input);
        announced.add(input);
      }
      input.setAttribute("aria-invalid", "true");
      linkError(input, true);
      flagged.add(input);
    } else if (flagged.has(input) || input.getAttribute("aria-invalid") !== "true") {
      input.setAttribute("aria-invalid", "false");
      linkError(input, false);
      flagged.delete(input);
      announced.delete(input);
      if (announcedField === input) {
        clearTimeout(announceTimer);
        announcer.textContent = "";
      }
    }
  };

  form.querySelectorAll("input, select, textarea").forEach((ctrl) => {
    ctrl.setAttribute("aria-invalid", "false");
  });

  form.addEventListener("blur", (e) => {
    const t = e.target;
    const st = dirtyState.get(t) || { hasInteracted: false, hasBlurred: false };
    st.hasBlurred = true;
    dirtyState.set(t, st);
    syncField(t, true);
  }, true);

  form.addEventListener("input", (e) => {
    const t = e.target;
    const st = dirtyState.get(t) || { hasInteracted: false, hasBlurred: false };
    st.hasInteracted = true;
    dirtyState.set(t, st);
    if (t.hasAttribute("aria-invalid")) syncField(t, false);
  });

  form.addEventListener("invalid", (e) => {
    const t = e.target;
    dirtyState.set(t, { hasInteracted: true, hasBlurred: true });
    announced.add(t);
    syncField(t, false);
  }, true);
}

function moveMainTabIndicator(targetTab) {
  const ind = document.getElementById("main-tab-indicator");
  if (!ind || !targetTab) return;
  ind.style.width = `${targetTab.offsetWidth}px`;
  ind.style.transform = `translateX(${Math.max(0, targetTab.offsetLeft - 3)}px)`;
}

function activateMainTab(panelId, focusTab = false) {
  const tablist = document.getElementById("main-tablist");
  if (!tablist) return;
  const tabs = [...tablist.querySelectorAll('[role="tab"]')];
  const targetTab = tabs.find((t) => t.dataset.panel === panelId) || tabs[0];
  if (!targetTab) return;

  state.activeTabId = targetTab.dataset.panel;
  tabs.forEach((tab) => {
    const isSel = tab === targetTab;
    tab.setAttribute("aria-selected", isSel ? "true" : "false");
    tab.setAttribute("tabindex", isSel ? "0" : "-1");
    const panel = document.getElementById(tab.dataset.panel);
    if (panel) {
      if (isSel) panel.removeAttribute("hidden");
      else panel.setAttribute("hidden", "until-found");
    }
  });
  requestAnimationFrame(() => moveMainTabIndicator(targetTab));
  if (focusTab) targetTab.focus();
}

function initMainTabs() {
  const tablist = document.getElementById("main-tablist");
  if (!tablist) return;
  const tabs = [...tablist.querySelectorAll('[role="tab"]')];

  tabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => {
      activateMainTab(tab.dataset.panel, false);
    });
    tab.addEventListener("keydown", (ev) => {
      let nextIdx = null;
      if (ev.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
      else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (ev.key === "Home") nextIdx = 0;
      else if (ev.key === "End") nextIdx = tabs.length - 1;
      if (nextIdx !== null) {
        ev.preventDefault();
        activateMainTab(tabs[nextIdx].dataset.panel, true);
      }
    });
    const panel = document.getElementById(tab.dataset.panel);
    panel?.addEventListener("beforematch", () => {
      activateMainTab(tab.dataset.panel, false);
    });
  });

  activateMainTab(state.activeTabId, false);
  window.addEventListener("resize", () => {
    const active = tablist.querySelector('[role="tab"][aria-selected="true"]');
    if (active) moveMainTabIndicator(active);
  });
}

// -------------------- Navegación global de días + Monitor Cardíaco --------------------

// Error del reloj como rango: con tu pico observado y con el máximo configurado en el reloj. Tu HRmáx real no está medida.
function fmtWatchBias(pct, hiPct, verbose = false) {
  const vals = [pct, hiPct].filter((v) => v !== null && v !== undefined && !Number.isNaN(Number(v))).map(Number);
  if (!vals.length) return "—";
  if (vals.every((v) => Math.abs(v) < 0.5)) return verbose ? "sin sesgo frente al reloj" : "sin sesgo";
  const num = (v) => (verbose ? v.toFixed(1) : String(Math.round(v)));
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  if (lo < 0 && hi > 0) return `reloj entre −${num(-lo)} y +${num(hi)}${verbose ? " " : ""}%`;
  const [small, big] = vals.map(Math.abs).sort((a, b) => a - b).map(num).filter((v, i, all) => all.indexOf(v) === i);
  const range = big === undefined ? small : `${small}–${big}`;
  if (verbose) return `reloj ${lo < 0 ? "subestimó" : "sobrestimó"} ${range} %`;
  return `reloj ${lo < 0 ? "↓" : "↑"}${range}%`;
}

// Diferencia con tu base personal. Sin base suficiente no hay diferencia: un 0 diría que estás igual que siempre.
function fmtDelta(delta) {
  if (delta === null || delta === undefined) return "sin base";
  return `${delta > 0 ? "+" : ""}${delta}`;
}

// Media del pulso dormido; "≈" cuando la hora de la curva es dudosa y pudo entrar algún minuto despierto.
function fmtNightHr(row) {
  if (row?.sleep_hr_mean === null || row?.sleep_hr_mean === undefined) return "—";
  return `${row.sleep_hr_aligned ? "" : "≈"}${row.sleep_hr_mean} bpm`;
}

function getSelectedDayRow() {
  const series = state.overview?.daily_series || [];
  return series.find((d) => d.date === state.selectedDay) || series[series.length - 1] || null;
}

function setSelectedDay(dateStr) {
  const series = state.overview?.daily_series || [];
  if (!series.length) return;
  const exists = series.some((d) => d.date === dateStr);
  state.selectedDay = exists ? dateStr : series[series.length - 1].date;
  state.followToday = state.selectedDay === state.overview.today;

  renderDayNavigator(state.overview);
  renderExecutiveVerdict(state.overview);
  renderSourcesFeedback(state.overview);
  renderEnergyAndLoad(state.overview);
  renderKpis(state.overview);
  renderCrossAnalysis(state.overview);
  renderSleepDeepSection(state.overview);
  renderDayHrChart(state.overview);
  renderRecoveryChart(state.overview);
  renderSleepChart(state.overview);
  renderDailyTable(state.overview);
  populateJournalForm(state.selectedDay);
}

function renderDayNavigator(data) {
  const series = data.daily_series || [];
  const sel = document.getElementById("global-day-select");
  const prevBtn = document.getElementById("btn-day-prev");
  const nextBtn = document.getElementById("btn-day-next");
  const badge = document.getElementById("selected-day-badge");

  if (!series.length) return;
  if (!state.selectedDay || !series.some((d) => d.date === state.selectedDay)) {
    state.selectedDay = series[series.length - 1].date;
  }

  sel.replaceChildren(
    ...[...series].reverse().map((d) => {
      const tag = d.has_watch_snapshot ? "BioSync" : d.sleep_net_min ? "Intervals" : "Parcial";
      return el("option", {
        value: d.date,
        text: `${fmtShortDate(d.date)} · ${tag}`,
        selected: d.date === state.selectedDay ? "selected" : null,
      });
    })
  );
  sel.value = state.selectedDay;

  const idx = series.findIndex((d) => d.date === state.selectedDay);
  prevBtn.disabled = idx <= 0;
  nextBtn.disabled = idx < 0 || idx >= series.length - 1;

  const row = series[idx];
  if (badge) {
    if (row?.has_watch_snapshot) {
      badge.textContent = row.hr_aligned ? `${row.date} · BioSync 1:1` : `${row.date} · BioSync`;
      badge.className = "obs-chip obs-chip-ok";
    } else if (row?.sleep_net_min) {
      badge.textContent = `${row.date} · Intervals`;
      badge.className = "obs-chip obs-chip-muted";
    } else {
      badge.textContent = `${row?.date || "—"} · Parcial`;
      badge.className = "obs-chip obs-chip-warn";
    }
  }

  // Monitor cardíaco animado al ritmo real medido
  const dev = data.device || {};
  // Hoy: última lectura del reloj. Días pasados: solo datos de ese día, nunca la lectura actual.
  const isToday = state.selectedDay === data.today;
  const sleepBpm = row?.sleep_hr?.mean ? Math.round(row.sleep_hr.mean) : null;
  const shownBpm = isToday ? dev.hr_last || row?.rhr || dev.hr_resting || null : sleepBpm || row?.rhr || null;
  const bpm = shownBpm || 60;
  const period = Math.max(0.38, Math.min(1.5, 60 / Math.max(40, bpm)));
  document.documentElement.style.setProperty("--hb-period", `${period.toFixed(2)}s`);

  const topHr = document.getElementById("topbar-hr-bpm");
  if (topHr) topHr.textContent = `${shownBpm ?? "—"}`;
  const liveHr = document.getElementById("live-hr-bpm");
  if (liveHr) liveHr.textContent = `${shownBpm ?? "—"}`;
  const pulseKicker = document.getElementById("pulse-kicker");
  if (pulseKicker) {
    pulseKicker.textContent = isToday ? "♥ PULSO · ÚLTIMA LECTURA" : sleepBpm ? "♥ PULSO · MEDIA DORMIDO" : "♥ PULSO · EN REPOSO";
  }
  const liveCap = document.getElementById("live-hr-caption");
  if (liveCap) {
    liveCap.textContent =
      isToday
        ? `Último reloj · rHR ${row?.rhr ?? dev.hr_resting ?? "—"} bpm`
        : `${sleepBpm ? "Pulso medio sueño" : "Sin pulso nocturno"} ${fmtShortDate(state.selectedDay)} · rHR ${row?.rhr ?? "—"}`;
  }
}

// -------------------- Estado técnico discreto y Pilares Performance Obsidian --------------------

function renderSyncStrip(data) {
  const meta = document.getElementById("sync-meta");
  const alertsBox = document.getElementById("alerts-container");
  const s = data.sync_status;
  const dev = data.device;

  const devNode = document.getElementById("device-name");
  if (devNode) devNode.textContent = dev.app_version ? `Bip 6 · v${dev.app_version}` : "Bip 6";

  const watchAgo =
    s.hours_since_watch !== null
      ? `${fmtClockFromIso(s.watch_received_at)} (${s.hours_since_watch.toFixed(1)}h)`
      : "sin envíos";
  const ivAgo =
    s.hours_since_intervals !== null
      ? `${fmtClockFromIso(s.intervals_fetched_at)} (${s.hours_since_intervals.toFixed(1)}h)`
      : "sin datos";

  meta.replaceChildren(
    el("span", { text: `BioSync ${watchAgo}` }),
    el("span", { text: `Intervals ${ivAgo}` }),
    el("span", { text: `${s.wellness_days_count}d · ${s.watch_snapshots_count} snaps · ${s.activities_count} entrenos · 0 GPS` })
  );

  if (!s.alerts.length) {
    alertsBox.replaceChildren();
    return;
  }

  alertsBox.replaceChildren(
    ...s.alerts.map((a) =>
      el("span", { class: `obs-alert-pill ${a.level === "warn" ? "warn" : ""}`, text: a.text })
    )
  );
}

function buildMiniSparkSvg(values, colorVar) {
  if (!values.length) {
    return el("span", { class: "obs-muted", text: "Sin serie para este día" });
  }
  const W = 200;
  const H = 44;
  const minV = Math.min(...values) - 3;
  const maxV = Math.max(...values) + 3;
  const step = values.length > 1 ? W / (values.length - 1) : W;
  const coords = values.map((v, i) => ({
    x: i * step,
    y: H - 5 - ((v - minV) / Math.max(1, maxV - minV)) * (H - 10),
  }));
  const d = smoothPath(coords, 0.22);
  const last = coords[coords.length - 1];
  const area = `${d} L ${last.x.toFixed(1)} ${H} L 0 ${H} Z`;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "obs-spark-svg", "aria-hidden": "true" }, [
    svgEl("path", { d: area, fill: colorVar, "fill-opacity": "0.14" }),
    svgEl("path", { d, fill: "none", stroke: colorVar, "stroke-width": "2.2", "stroke-linecap": "round" }),
    svgEl("circle", { cx: last.x.toFixed(1), cy: last.y.toFixed(1), r: 3.4, fill: colorVar }),
  ]);
  return svg;
}

function renderKpis(data) {
  const series = data.daily_series || [];
  const dev = data.device || {};
  const row = getSelectedDayRow();
  if (!row) return;
  // Media de los 7 días que terminan en el día elegido; si falta, "—", nunca la de hoy.
  const r7 = (data.rolling_7d_by_day || {})[row.date] || {};

  const idx = series.findIndex((d) => d.date === row.date);
  const prevWithRhr = [...series.slice(0, idx)].reverse().find((d) => d.rhr !== null);

  const kpiDateLbl = document.getElementById("kpi-date-label");
  if (kpiDateLbl) {
    kpiDateLbl.textContent = `Seleccionado: ${row.date}${row.date === data.today ? " (hoy)" : ""}`;
  }

  // Pilar 1: FC Reposo + Sparkline
  const rhrDelta = row.rhr !== null && prevWithRhr ? row.rhr - prevWithRhr.rhr : null;
  const pRhrVal = document.getElementById("p-rhr-val");
  const pRhrDelta = document.getElementById("p-rhr-delta");
  const pRhrSpark = document.getElementById("p-rhr-spark");
  const pRhrMeta = document.getElementById("p-rhr-meta");

  if (pRhrVal) pRhrVal.textContent = row.rhr !== null ? `${row.rhr}` : "—";
  if (pRhrDelta) {
    pRhrDelta.textContent = rhrDelta !== null ? `${rhrDelta > 0 ? "+" : ""}${rhrDelta} bpm` : row.rhr !== null ? "Medido" : "Sin dato";
    pRhrDelta.className = `obs-chip ${
      rhrDelta === null ? "obs-chip-muted" : rhrDelta <= 0 ? "obs-chip-ok" : rhrDelta >= 3 ? "obs-chip-warn" : "obs-chip-muted"
    }`;
  }
  if (pRhrMeta) {
    pRhrMeta.textContent = `Media 7d: ${r7.rhr_avg ?? "—"} bpm${
      row.rhr !== null ? ` · Fuente: ${row.rhr_source === "watch" ? "reloj" : "Intervals"}` : ""
    }`;
  }
  if (pRhrSpark) {
    const wd = (data.watch_days_detail || {})[row.date];
    const binned = wd?.hr_audit?.binned_5m || [];
    let sparkVals = [];
    if (binned.length >= 6) {
      const stride = Math.max(1, Math.floor(binned.length / 26));
      for (let i = 0; i < binned.length; i += stride) sparkVals.push(binned[i].mean);
    } else {
      sparkVals = series.map((d) => d.rhr).filter((v) => typeof v === "number");
    }
    pRhrSpark.replaceChildren(buildMiniSparkSvg(sparkVals, "var(--coral)"));
  }

  // Pilar 2: Sueño + Barra de fases + SpO2 + Resp null
  const pSleepVal = document.getElementById("p-sleep-val");
  const pSleepEff = document.getElementById("p-sleep-eff");
  const pSleepBar = document.getElementById("p-sleep-bar");
  const pSpo2Mini = document.getElementById("p-spo2-mini");
  const sdNight = (data.sleep_diagnostics?.by_day || {})[row.date];

  if (pSleepVal) pSleepVal.textContent = row.sleep_net_min ? fmtMin(row.sleep_net_min) : "—";
  if (pSleepEff) {
    if (sdNight) {
      pSleepEff.textContent = `${sdNight.efficiency_pct}% ef.`;
      pSleepEff.className = `obs-chip ${sdNight.efficiency_pct >= 90 ? "obs-chip-ok" : "obs-chip-warn"}`;
    } else if (row.sleep_score) {
      pSleepEff.textContent = `Pts ${row.sleep_score}*`;
      pSleepEff.className = "obs-chip obs-chip-muted";
    } else {
      pSleepEff.textContent = "Sin dato";
      pSleepEff.className = "obs-chip obs-chip-muted";
    }
  }
  if (pSleepBar) {
    if (row.sleep_net_min && row.deep_min !== null) {
      const tot = Math.max(1, (row.deep_min || 0) + (row.rem_min || 0) + (row.light_min || 0));
      const dPct = ((row.deep_min || 0) * 100) / tot;
      const rPct = ((row.rem_min || 0) * 100) / tot;
      const lPct = ((row.light_min || 0) * 100) / tot;
      const sDeep = el("div", { class: "obs-phase-seg", title: `Profundo ${dPct.toFixed(0)}%` });
      sDeep.style.width = `${dPct.toFixed(1)}%`;
      sDeep.style.backgroundColor = "var(--indigo)";
      const sRem = el("div", { class: "obs-phase-seg", title: `REM ${rPct.toFixed(0)}%` });
      sRem.style.width = `${rPct.toFixed(1)}%`;
      sRem.style.backgroundColor = "var(--violet)";
      const sLight = el("div", { class: "obs-phase-seg", title: `Ligero ${lPct.toFixed(0)}%` });
      sLight.style.width = `${lPct.toFixed(1)}%`;
      sLight.style.backgroundColor = "var(--sky)";
      pSleepBar.replaceChildren(sDeep, sRem, sLight);
    } else {
      const sPlain = el("div", { class: "obs-phase-seg" });
      sPlain.style.width = row.sleep_net_min ? `${Math.min(100, (row.sleep_net_min / 480) * 100).toFixed(0)}%` : "0%";
      sPlain.style.backgroundColor = "var(--slate)";
      pSleepBar.replaceChildren(sPlain);
    }
  }
  if (pSpo2Mini) {
    const sp = row.spo2_sleep;
    pSpo2Mini.textContent = sp
      ? sp.lt90_clustered_pairs > 0
        ? `SpO₂ ${sp.median}% · ${sp.lt90_clustered_pairs} par <90%`
        : `SpO₂ ${sp.median}%`
      : `Media 7d: ${fmtMin(r7.sleep_avg_min)}`;
    if (row.nap_min) pSpo2Mini.textContent += ` · siesta ${fmtMin(row.nap_min)}`;
  }

  // Pilar 3: Pulso (última lectura óptica) + HRV + Pasos/Batería
  const pHrvBadge = document.getElementById("p-hrv-badge");
  const pStepsMini = document.getElementById("p-steps-mini");
  const hrvPendingToday = row.date === data.today && data.sync_status?.today_hrv_pending;
  if (pHrvBadge) {
    if (row.hrv_rmssd) {
      pHrvBadge.textContent = `HRV ${row.hrv_rmssd} ms`;
      pHrvBadge.className = "obs-chip obs-chip-ok";
    } else if (hrvPendingToday) {
      pHrvBadge.textContent = "HRV hoy pendiente";
      pHrvBadge.className = "obs-chip obs-chip-warn";
    } else {
      pHrvBadge.textContent = "HRV sin dato";
      pHrvBadge.className = "obs-chip obs-chip-muted";
    }
  }
  if (pStepsMini) {
    const stStr = row.steps !== null ? `${row.steps.toLocaleString("es-CO")} pasos` : "— pasos";
    const batStr = row.date === data.today && dev.battery !== null ? ` · Bat ${dev.battery}%` : "";
    pStepsMini.textContent = `${stStr}${batStr}`;
  }

  // Pilar 4: Actividad del día seleccionado (prioriza las sesiones reales de ese día; fallback al último trote)
  const rf = data.cross_analysis?.running_focus;
  const dayActs = (data.activities || []).filter((a) => a.date === row.date && !a.artifact);
  const dayEnergy = data.energy_and_load?.by_day?.[row.date] || null;
  const tKicker = document.getElementById("p-trote-kicker");
  const tHead = document.getElementById("p-trote-headline");
  const tSub = document.getElementById("p-trote-sub");
  const tStats = document.getElementById("p-trote-stats");
  if (dayActs.length && tHead && tStats) {
    const totalDur = dayActs.reduce((acc, a) => acc + (a.recording_s || a.duration_s || 0), 0);
    const rawCals = dayActs.reduce((acc, a) => acc + (a.calories || 0), 0);
    const auditedCals = dayEnergy ? dayEnergy.eat_kcal : rawCals;
    const calTxt =
      dayEnergy && dayEnergy.eat_raw_kcal != null && dayEnergy.eat_raw_kcal !== auditedCals
        ? `${auditedCals} kcal (reloj ${dayEnergy.eat_raw_kcal}*)`
        : `${auditedCals} kcal*`;
    const topPeak = Math.max(...dayActs.map((a) => a.hr_max || 0));
    const names = dayActs.map((a) => a.name).slice(0, 3).join(" · ");
    if (tKicker) tKicker.textContent = `ACTIVIDAD DEL DÍA · ${fmtShortDate(row.date)}`;
    tHead.textContent = `${dayActs.length} ${dayActs.length > 1 ? "sesiones" : "sesión"} · ${fmtSec(totalDur)} · ${calTxt}`;
    if (tSub) {
      const tdeeNote = dayEnergy ? ` · TDEE est. ${dayEnergy.tdee_kcal.toLocaleString("es-CO")} kcal` : "";
      tSub.textContent = `${names}${tdeeNote}`;
    }
    tStats.replaceChildren(
      el("div", { class: "obs-mini-stat" }, [
        el("span", { text: "TRIMP hoy" }),
        el("strong", { text: dayEnergy ? `${dayEnergy.trimp_day}` : "—" }),
      ]),
      el("div", { class: "obs-mini-stat" }, [
        el("span", { text: "FC pico" }),
        el("strong", { text: topPeak > 0 ? `${topPeak} bpm` : "—" }),
      ]),
      el("div", { class: "obs-mini-stat" }, [
        el("span", { text: "Desgaste 48h" }),
        el("strong", { text: dayEnergy ? `${dayEnergy.trimp_2d}` : "—" }),
      ])
    );
  } else if (rf && tHead && tStats) {
    const nn = rf.next_night;
    const lateAl = rf.late_exercise_alert;
    if (tKicker) {
      tKicker.textContent = lateAl
        ? `SIN SESIONES EL ${fmtShortDate(row.date)} · ÚLTIMO TROTE (${fmtShortDate(rf.date)})`
        : `ÚLTIMO TROTE SUSTANCIAL (${fmtShortDate(rf.date)})`;
    }
    tHead.textContent = `${rf.distance_km} km · TRIMP ${rf.banister_real_m ?? "—"} (${fmtWatchBias(rf.watch_bias_pct, rf.watch_bias_hi_pct)})`;
    if (tSub) {
      tSub.textContent = nn
        ? `Noche siguiente (${fmtShortDate(nn.date)}): ${fmtMin(nn.sleep_net_min)} · rHR ${nn.rhr ?? "—"} bpm (${fmtDelta(nn.rhr_delta)})`
        : `${rf.name} · FC ${rf.hr_avg ?? "—"}/${rf.hr_max ?? "—"} bpm`;
    }
    tStats.replaceChildren(
      el("div", { class: "obs-mini-stat" }, [
        el("span", { text: "Pa:Hr" }),
        el("strong", { text: rf.pahr_pct !== null ? `${rf.pahr_pct >= 0 ? "+" : ""}${rf.pahr_pct}%` : "N/A" }),
      ]),
      el("div", { class: "obs-mini-stat" }, [
        el("span", { text: "FC pico" }),
        el("strong", { text: `${rf.hr_max ?? "—"} bpm` }),
      ]),
      el("div", { class: "obs-mini-stat" }, [
        el("span", { text: lateAl ? "Brecha sueño" : "Rec. reloj*" }),
        el("strong", { text: lateAl ? lateAl.gap_label : dev.recovery_hours ? `${dev.recovery_hours} h` : "—" }),
      ])
    );
  } else if (tHead) {
    tHead.textContent = `Sin sesiones registradas el ${fmtShortDate(row.date)}`;
    if (tSub) tSub.textContent = "Día de descanso o sin actividades sincronizadas.";
    if (tStats) tStats.replaceChildren();
  }
}

// -------------------- Laboratorio y Auditoría de Algoritmos --------------------

function emptyChart(container, msg) {
  container.replaceChildren(el("div", { class: "chart-empty", text: msg }));
}

function renderAlgorithmLab(data) {
  const audit = data.algorithm_audit;
  if (!audit || !Array.isArray(audit.algorithms) || !audit.algorithms.length) return;

  const tabsBox = document.getElementById("algo-tabs");
  if (!audit.algorithms.some((a) => a.id === state.selectedAlgoId)) {
    state.selectedAlgoId = audit.algorithms[0].id;
  }

  tabsBox.replaceChildren(
    ...audit.algorithms.map((algo, idx) => {
      const selected = algo.id === state.selectedAlgoId;
      return el("button", {
        type: "button",
        role: "tab",
        class: "algo-tab",
        "aria-selected": selected ? "true" : "false",
        tabindex: selected ? "0" : "-1",
        text: algo.title,
        onclick: () => {
          state.selectedAlgoId = algo.id;
          renderAlgorithmLab(state.overview);
        },
        onkeydown: (ev) => {
          const total = audit.algorithms.length;
          let nextIdx = null;
          if (ev.key === "ArrowRight") nextIdx = (idx + 1) % total;
          else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + total) % total;
          else if (ev.key === "Home") nextIdx = 0;
          else if (ev.key === "End") nextIdx = total - 1;
          if (nextIdx !== null) {
            ev.preventDefault();
            state.selectedAlgoId = audit.algorithms[nextIdx].id;
            renderAlgorithmLab(state.overview);
            tabsBox.querySelectorAll('[role="tab"]')[nextIdx]?.focus();
          }
        },
      });
    })
  );

  const algo = audit.algorithms.find((a) => a.id === state.selectedAlgoId) || audit.algorithms[0];
  document.getElementById("algo-title").textContent = algo.title;
  document.getElementById("algo-paper").textContent = `Fuente primaria: ${algo.paper}`;
  document.getElementById("algo-formula").textContent = algo.formula;

  const vBadge = document.getElementById("algo-verdict-badge");
  vBadge.textContent = algo.verdict_vs_watch;
  vBadge.className = `badge ${algo.verdict_level === "ok" ? "badge-ok" : algo.verdict_level === "warn" ? "badge-warn" : "badge-info"}`;

  const calibBar = document.getElementById("algo-calibration-bar");
  calibBar.hidden = algo.id !== "load";

  document.getElementById("algo-watch-name").textContent = algo.watch_side.name;
  document.getElementById("algo-watch-val").textContent = algo.watch_side.value;
  document.getElementById("algo-watch-problem").textContent = algo.watch_side.problem;

  document.getElementById("algo-open-name").textContent = algo.open_side.name;

  // Retroalimentación dinámica cuando el usuario cambia la calibración Banister
  if (algo.id === "load" && algo.calibration) {
    const c = algo.calibration;
    const realTotal = state.banisterCoef === "f" ? c.total_real_f : c.total_real_m;
    const coefLbl = state.banisterCoef === "f" ? "k=1,67 / Y=0,86" : "k=1,92 / Y=0,64";
    document.getElementById("algo-open-val").textContent =
      `TRIMPexp total: ${realTotal} (${coefLbl}) vs ${c.total_watch_cfg} sin calibrar`;
    document.getElementById("algo-open-feedback").textContent =
      `Retroalimentación calibrada: tu reposo medido es ${c.rhr_real_mean} bpm y el reloj usa ${c.watch_rhr_cfg}. Tu máximo no está medido: ${c.hrmax_obs} bpm es el pico más alto visto y el real puede ser mayor (el reloj supone ${c.watch_hrmax_cfg}). En el total de tus ${algo.activities.length} sesiones: ${fmtWatchBias(c.overall_bias_pct, c.overall_bias_hi_pct, true)}. ${
        state.compareWatchCfg ? "Las barras ámbar muestran ese sesgo sesión por sesión." : "Mostrando solo TRIMPexp calibrado vs Intervals."
      }`;
  } else {
    document.getElementById("algo-open-val").textContent = algo.open_side.value;
    document.getElementById("algo-open-feedback").textContent = algo.open_side.feedback;
  }

  document.getElementById("algo-audit-list").replaceChildren(
    ...(algo.audit_checks || []).map((line) => el("li", { text: line }))
  );

  // Semáforo de fiabilidad + hardware + sesgos activos
  const relBox = document.getElementById("reliability-content");
  const rb = audit.reliability_and_biases;
  if (relBox && rb) {
    const sem = rb.semaphore || {};
    relBox.replaceChildren(
      el("p", { class: "obs-muted", text: `${rb.hardware_spec} · ${rb.oximetry_standard}` }),
      el("div", { class: "obs-semaphore-grid" }, [
        el("div", { class: "obs-sem-col" }, [
          el("strong", { text: "Fiabilidad alta" }),
          el("ul", { class: "clean-list" }, (sem.alta || []).map((x) => el("li", { text: x }))),
        ]),
        el("div", { class: "obs-sem-col sem-med" }, [
          el("strong", { text: "Fiabilidad media" }),
          el("ul", { class: "clean-list" }, (sem.media || []).map((x) => el("li", { text: x }))),
        ]),
        el("div", { class: "obs-sem-col sem-low" }, [
          el("strong", { text: "Fiabilidad baja" }),
          el("ul", { class: "clean-list" }, (sem.baja || []).map((x) => el("li", { text: x }))),
        ]),
      ]),
      el("div", {}, [
        el("strong", { class: "obs-kicker", text: "Sesgos activos en tus datos" }),
        el("ul", { class: "clean-list" }, (rb.active_biases || []).map((x) => el("li", { text: x }))),
      ])
    );
  }

  renderAlgorithmComparisonChart(algo, data);
}

function renderAlgorithmComparisonChart(algo, data) {
  const box = document.getElementById("chart-algo-compare");

  // 1) Banister TRIMPexp calibrado vs Reloj (65/199) vs Intervals
  if (algo.id === "load") {
    const acts = [...(algo.activities || [])].slice(0, 8).reverse();
    if (!acts.length) {
      emptyChart(box, "Sin actividades con series ~1 Hz para comparar.");
      return;
    }
    const W = 780;
    const H = 220;
    const m = { t: 22, r: 20, b: 36, l: 46 };
    const iw = W - m.l - m.r;
    const ih = H - m.t - m.b;
    const getReal = (a) => (state.banisterCoef === "f" ? a.banister_real_f : a.banister_real_m);
    const maxV = Math.max(
      20,
      ...acts.map((a) => Math.max(getReal(a), a.banister_watch_cfg || 0, a.intervals_trimp || 0))
    );
    const yAt = (v) => m.t + ih - (v / maxV) * ih;

    const svg = svgEl("svg", {
      viewBox: `0 0 ${W} ${H}`,
      class: "chart-svg",
      role: "img",
      "aria-label": "Comparativa de TRIMP calibrado vs zonas por defecto del reloj",
    });

    for (let k = 0; k <= 4; k++) {
      const y = m.t + (k / 4) * ih;
      svg.append(
        svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
        svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
          document.createTextNode(`${Math.round(maxV - (k / 4) * maxV)}`),
        ])
      );
    }

    const slot = iw / acts.length;
    const bw = Math.min(20, Math.max(8, slot * 0.24));

    acts.forEach((a, i) => {
      const cx = m.l + slot * i + slot / 2;
      const realV = getReal(a);
      const watchV = a.banister_watch_cfg || 0;
      const ivV = a.intervals_trimp || 0;

      svg.append(
        svgEl("text", { x: cx, y: H - 10, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode(`${fmtShortDate(a.date)} ${a.type.slice(0, 4)}`),
        ])
      );

      const bars = [{ val: realV, fill: "var(--emerald)", label: "Banister calibrado" }];
      if (state.compareWatchCfg) {
        bars.push({ val: watchV, fill: "var(--amber)", label: "Bip 6 sin calibrar (65/199)" });
      }
      bars.push({ val: ivV, fill: "var(--cyan)", label: "Intervals TRIMP" });

      const groupW = bars.length * (bw + 3);
      bars.forEach((b, bi) => {
        const y = yAt(b.val);
        const rect = svgEl("rect", {
          x: cx - groupW / 2 + bi * (bw + 3),
          y,
          width: bw,
          height: Math.max(2, m.t + ih - y),
          rx: 3,
          fill: b.fill,
          class: "svg-bar-anim",
          delayMs: i * 45 + bi * 25,
        });
        bindHoverTooltip(
          rect,
          () =>
            `${a.date} · ${a.name}\n${b.label}: ${b.val}\nCalibrado: ${realV} · Sin calibrar: ${watchV} (${fmtWatchBias(a.watch_bias_pct, a.watch_bias_hi_pct, true)})\nIntervals TRIMP: ${ivV}${
              a.pahr
                ? `\nPa:Hr: ${a.pahr.pahr_pct !== null && a.pahr.pahr_pct !== undefined ? `${a.pahr.pahr_pct >= 0 ? "+" : ""}${a.pahr.pahr_pct} %` : "N/A"} (${a.pahr.caveat_short})`
                : ""
            }${a.ppg_strength_caveat ? "\n⚠ Pesas: PPG subestima −7 a −10+ bpm (Zhang 2020)" : ""}${
              a.ppg_water_caveat ? "\n⚠ Natación: error PPG en agua 13 a >50 bpm" : ""
            }`
        );
        svg.append(rect);
      });
    });

    box.replaceChildren(svg);
    return;
  }

  // 2) Plews / Buchheit ln(rMSSD) + banda SWC sombreada
  if (algo.id === "autonomic") {
    const tl = algo.stats?.timeline || [];
    if (tl.length < 2) {
      emptyChart(box, "Se necesitan al menos 2 noches con HRV para graficar tu rango.");
      return;
    }
    const W = 780;
    const H = 215;
    const m = { t: 20, r: 24, b: 30, l: 48 };
    const iw = W - m.l - m.r;
    const ih = H - m.t - m.b;

    const vals = tl.map((r) => r.hrv_ms);
    const yMin = Math.max(30, Math.floor(Math.min(...vals, algo.stats.swc_lo_ms || 50) - 10));
    const yMax = Math.ceil(Math.max(...vals, algo.stats.swc_hi_ms || 100) + 10);
    const xAt = (i) => m.l + (i / (tl.length - 1)) * iw;
    const yAt = (v) => m.t + ih - ((v - yMin) / Math.max(1, yMax - yMin)) * ih;

    const svg = svgEl("svg", {
      viewBox: `0 0 ${W} ${H}`,
      class: "chart-svg",
      role: "img",
      "aria-label": "HRV por noche y media de 7 días frente a tu rango",
    });

    // Banda SWC sombreada
    if (algo.stats.swc_lo_ms && algo.stats.swc_hi_ms) {
      const yTop = yAt(algo.stats.swc_hi_ms);
      const yBot = yAt(algo.stats.swc_lo_ms);
      svg.append(
        svgEl("rect", {
          x: m.l,
          y: yTop,
          width: iw,
          height: Math.max(4, yBot - yTop),
          fill: "var(--cyan)",
          opacity: "0.14",
        }),
        svgEl("text", { x: W - m.r - 4, y: yTop + 12, "text-anchor": "end", class: "chart-axis-text" }, [
          document.createTextNode(`Rango de tu media de 7 días (${algo.stats.swc_lo_ms}–${algo.stats.swc_hi_ms} ms)`),
        ])
      );
    }

    for (let k = 0; k <= 4; k++) {
      const y = m.t + (k / 4) * ih;
      svg.append(
        svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
        svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
          document.createTextNode(`${Math.round(yMax - (k / 4) * (yMax - yMin))} ms`),
        ])
      );
    }

    const coords = tl.map((r, i) => ({ x: xAt(i), y: yAt(r.hrv_ms) }));
    const path = svgEl("path", {
      d: smoothPath(coords),
      fill: "none",
      stroke: "var(--cyan)",
      "stroke-width": "2.6",
    });
    svg.append(path);
    animateSvgPath(path, 650);
    // La banda se compara con esta linea (media de 7 dias), no con cada noche.
    const zoneColor = { below_swc: "var(--coral)", above_swc: "var(--emerald)" };
    const trend = tl
      .map((r, i) => ({ x: xAt(i), ms: r.trend_ms, color: zoneColor[r.zone] || "var(--amber)" }))
      .filter((c) => Number.isFinite(c.ms))
      .map((c) => ({ ...c, y: yAt(c.ms) }));
    if (trend.length > 1) {
      svg.append(
        svgEl("path", {
          d: smoothPath(trend),
          fill: "none",
          stroke: "var(--amber)",
          "stroke-width": "2",
          "stroke-dasharray": "6 4",
        }),
        ...trend.map((c) => svgEl("circle", { cx: c.x, cy: c.y, r: 3.5, fill: c.color }))
      );
    }

    tl.forEach((r, i) => {
      const c = svgEl("circle", { cx: xAt(i), cy: yAt(r.hrv_ms), r: 5.5, fill: "var(--cyan)", class: "svg-dot-anim" });
      bindHoverTooltip(
        c,
        () =>
          `${r.date}\nHRV rMSSD: ${r.hrv_ms} ms (ln ${r.ln_rmssd})\nMedia de 7 días: ${r.trend_ms ?? "—"} ms · ${
            { below_swc: "bajo tu rango", above_swc: "sobre tu rango", in_swc: "en tu rango" }[r.zone] || "aún sin rango propio"
          }\nrHR: ${r.rhr ?? "—"} bpm · ln/RR_s: ${r.ln_over_rr ?? "—"}`
      );
      svg.append(
        c,
        svgEl("text", { x: xAt(i), y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode(fmtShortDate(r.date)),
        ])
      );
    });

    box.replaceChildren(svg);
    return;
  }

  // 3) Regularidad de sueño vs banda ±SD
  if (algo.id === "sleep_regularity") {
    const rows = (data.daily_series || []).filter((d) => d.sleep_net_min);
    if (!rows.length) {
      emptyChart(box, "Sin noches medidas.");
      return;
    }
    const W = 780;
    const H = 215;
    const m = { t: 20, r: 20, b: 30, l: 44 };
    const iw = W - m.l - m.r;
    const ih = H - m.t - m.b;
    const maxM = Math.max(600, ...rows.map((d) => d.sleep_net_min)) + 40;
    const yAt = (mins) => m.t + ih - (mins / maxM) * ih;

    const svg = svgEl("svg", {
      viewBox: `0 0 ${W} ${H}`,
      class: "chart-svg",
      role: "img",
      "aria-label": "Regularidad de duración del sueño frente al rango 7 a 9 horas",
    });

    // Zona recomendada 7-9h
    svg.append(
      svgEl("rect", {
        x: m.l,
        y: yAt(540),
        width: iw,
        height: yAt(420) - yAt(540),
        fill: "var(--emerald)",
        opacity: "0.14",
      })
    );

    for (let h = 2; h <= Math.ceil(maxM / 60); h += 2) {
      const y = yAt(h * 60);
      svg.append(
        svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
        svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
          document.createTextNode(`${h}h`),
        ])
      );
    }

    const slot = iw / rows.length;
    const bw = Math.min(38, slot * 0.56);
    rows.forEach((d, i) => {
      const cx = m.l + slot * i + slot / 2;
      const y = yAt(d.sleep_net_min);
      const col = d.sleep_net_min < 420 ? "var(--coral)" : d.sleep_net_min > 540 ? "var(--amber)" : "var(--emerald)";
      const r = svgEl("rect", {
        x: cx - bw / 2,
        y,
        width: bw,
        height: m.t + ih - y,
        rx: 4,
        fill: col,
        class: "svg-bar-anim",
        delayMs: i * 45,
      });
      bindHoverTooltip(
        r,
        () =>
          `${d.date}\nSueño neto: ${fmtMin(d.sleep_net_min)} · Puntaje Zepp*: ${d.sleep_score ?? "—"}${
            d.sleep_start ? `\nHorario: ${d.sleep_start}–${d.sleep_end}` : ""
          }`
      );
      svg.append(
        r,
        svgEl("text", { x: cx, y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode(fmtShortDate(d.date)),
        ])
      );
    });

    box.replaceChildren(svg);
    return;
  }

  // 4) Auditoría de calidad de señal (horas válidas de estrés MNAR + alineación HR)
  const rows = (data.daily_series || []).slice(-10);
  const W = 780;
  const H = 210;
  const m = { t: 20, r: 20, b: 30, l: 44 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;
  const yAt = (h) => m.t + ih - (h / 24) * ih;
  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "chart-svg",
    role: "img",
    "aria-label": "Horas válidas de medición diaria y detección de días parciales",
  });

  for (const hrTick of [24, 16, 8, 0]) {
    const y = yAt(hrTick);
    svg.append(
      svgEl("line", {
        x1: m.l,
        y1: y,
        x2: W - m.r,
        y2: y,
        class: hrTick === 16 ? "chart-ref-line" : "chart-grid-line",
        stroke: hrTick === 16 ? "var(--amber)" : null,
      }),
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${hrTick}h`),
      ])
    );
  }

  const slot = iw / Math.max(1, rows.length);
  const bw = Math.min(34, slot * 0.56);
  rows.forEach((d, i) => {
    const cx = m.l + slot * i + slot / 2;
    const vh = d.stress_valid_hours || 0;
    const y = yAt(vh);
    const col = vh < 16 ? "var(--amber)" : "var(--teal)";
    const r = svgEl("rect", {
      x: cx - bw / 2,
      y,
      width: bw,
      height: Math.max(2, m.t + ih - y),
      rx: 4,
      fill: col,
      class: "svg-bar-anim",
      delayMs: i * 40,
    });
    bindHoverTooltip(
      r,
      () =>
        `${d.date}\nHoras válidas de estrés: ${vh}/24 h${vh < 16 ? " (día parcial — sesgo MNAR)" : " (completo)"}\nEstrés*: ${d.stress_avg ?? "—"}\nHR 1:1 BioSync: ${
          d.hr_aligned === true ? "Alineado 1:1" : d.hr_aligned === false ? hrTimeLabel(false, d.hr_time_error_min) : "Sin BioSync"
        }`
    );
    svg.append(
      r,
      svgEl("text", { x: cx, y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
        document.createTextNode(fmtShortDate(d.date)),
      ])
    );
  });

  box.replaceChildren(svg);
}

// -------------------- Veredicto Ejecutivo y Cruce T-1 -> Hoy --------------------

function renderExecutiveVerdict(data) {
  const v = data.executive_verdict;
  const gaugeBox = document.getElementById("verdict-gauge");
  const stBadge = document.getElementById("verdict-status-badge");
  const stLabel = document.getElementById("verdict-status-label");
  const shortLine = document.getElementById("verdict-short-line");
  const noteEl = document.getElementById("verdict-formula-note");
  const stage = document.getElementById("obs-ring-stage");
  if (!v || !gaugeBox) return;

  // Lo de hoy (v) solo vale para hoy: si otro día no trae veredicto, se dice, no se le presta el de hoy.
  const dayKey = state.selectedDay || v.date;
  const dayEval =
    (v.by_day && dayKey && v.by_day[dayKey]) ||
    (dayKey === v.date
      ? { ...v, action_text: (v.cards || [])[0]?.text }
      : { status_level: "info", status_tag: "SIN DATOS", status_label: "Sin veredicto de este día" });
  const activeDate = dayKey;
  const activeLevel = dayEval.status_level;
  const activeLabel = dayEval.status_label;
  const activeAction = dayEval.action_text || "";
  const activeFormula = dayEval.formula_note || "";

  // Sin historial o sin datos no hay puntaje: se muestra "—", nunca un 0 %.
  const rawScore = dayEval.readiness_score;
  const hasScore = typeof rawScore === "number";
  const score = hasScore ? Math.max(0, Math.min(100, rawScore)) : 0;
  const strokeColor =
    activeLevel === "ok"
      ? "var(--emerald)"
      : activeLevel === "warn"
      ? "var(--amber)"
      : activeLevel === "alert"
      ? "var(--coral)"
      : "var(--slate)";
  if (stage) stage.style.setProperty("--verdict-glow", strokeColor);

  const r = 68;
  const circ = 2 * Math.PI * r;
  const targetOffset = circ * (1 - score / 100);
  const prevScore = typeof state.lastVerdictScore === "number" ? state.lastVerdictScore : 0;
  const startOffset = !hasScore || isMotionPaused() ? targetOffset : circ * (1 - prevScore / 100);

  const arc = svgEl("circle", {
    cx: 85,
    cy: 85,
    r,
    class: "gauge-arc",
    stroke: strokeColor,
  });
  arc.style.strokeDasharray = `${circ.toFixed(1)}`;
  arc.style.strokeDashoffset = `${startOffset.toFixed(1)}`;

  const statusTag = dayEval.status_tag || "SIN VEREDICTO";
  const animate = hasScore && !isMotionPaused();
  const scoreTextNode = document.createTextNode(hasScore ? `${animate ? prevScore : score}%` : "—");

  const svg = svgEl(
    "svg",
    {
      viewBox: "0 0 170 170",
      class: "gauge-svg",
      role: "img",
      "aria-label": `Índice de entreno (${activeDate || "hoy"}): ${hasScore ? `${score} por ciento` : "sin veredicto"}`,
    },
    [
      svgEl("circle", { cx: 85, cy: 85, r, class: "gauge-track" }),
      arc,
      svgEl("text", { x: 85, y: 90, "text-anchor": "middle", class: "gauge-score-text" }, [scoreTextNode]),
      svgEl("text", { x: 85, y: 112, "text-anchor": "middle", class: "gauge-sub-text" }, [
        document.createTextNode(statusTag),
      ]),
    ]
  );
  gaugeBox.replaceChildren(svg);
  if (animate) {
    const t0 = performance.now();
    const dur = 480;
    requestAnimationFrame(() => {
      arc.style.strokeDashoffset = `${targetOffset.toFixed(1)}`;
    });
    const tickNum = (now) => {
      const p = Math.min(1, (now - t0) / dur);
      const ease = 1 - Math.pow(1 - p, 3);
      scoreTextNode.nodeValue = `${Math.round(prevScore + (score - prevScore) * ease)}%`;
      if (p < 1) requestAnimationFrame(tickNum);
    };
    requestAnimationFrame(tickNum);
  }
  state.lastVerdictScore = score;

  const sb = statusBadgeInfo(activeLevel);
  if (stBadge) {
    stBadge.textContent = activeDate ? `${sb.label} · ${fmtShortDate(activeDate)}` : sb.label;
    stBadge.className = `obs-chip ${activeLevel === "ok" ? "obs-chip-ok" : activeLevel === "warn" ? "obs-chip-warn" : activeLevel === "alert" ? "obs-chip-alert" : "obs-chip-muted"}`;
  }
  const provBadge = document.getElementById("verdict-provisional-badge");
  if (provBadge) {
    if (v.hrv_pending_badge && activeDate === v.date) {
      provBadge.textContent = v.hrv_pending_badge;
      provBadge.hidden = false;
    } else {
      provBadge.hidden = true;
    }
  }
  const heurNote = document.getElementById("verdict-heuristic-note");
  if (heurNote && v.heuristic_label) heurNote.textContent = v.heuristic_label;
  if (stLabel) stLabel.textContent = activeLabel || "";
  if (shortLine) shortLine.textContent = activeAction;
  if (noteEl) noteEl.textContent = activeFormula;

  // Cómo dormiste: mensaje aparte, no cambia el índice de entreno.
  const sleepBox = document.getElementById("sleep-verdict");
  const sleep = dayEval.sleep;
  if (sleepBox) {
    sleepBox.hidden = !sleep;
    if (sleep) {
      sleepBox.dataset.level = sleep.level;
      document.getElementById("sleep-verdict-label").textContent = sleep.label;
      document.getElementById("sleep-verdict-text").textContent = sleep.text;
    }
  }

  // Síntomas del diario: con alguno activo el índice no se aplica y nunca sale verde.
  const symBox = document.getElementById("symptom-verdict");
  if (symBox) {
    symBox.hidden = !data.symptom_options;
    const sym = dayEval?.symptoms || null;
    const cleared = Array.isArray((data.journal || {})[dayKey]?.symptoms);
    symBox.dataset.level = sym ? activeLevel : cleared ? "ok" : "info";
    document.getElementById("symptom-verdict-label").textContent = sym
      ? sym.labels.join(" · ")
      : cleared
      ? "Sin síntomas"
      : "Sin síntomas registrados";
    document.getElementById("symptom-verdict-text").textContent = sym
      ? sym.carried
        ? `Activo desde el ${sym.since.slice(0, 4) === dayKey.slice(0, 4) ? fmtShortDate(sym.since) : sym.since}. Márcalo en el Diario cuando ya no tengas ninguno.`
        : "Registrado en el Diario de este día."
      : cleared
      ? "Lo marcaste en el Diario de este día."
      : "El reloj no sabe si estás enfermo. Si te sientes mal, regístralo antes de guiarte por el índice.";
    document.getElementById("btn-open-symptoms").textContent = sym ? "Actualizar síntomas" : "Registrar síntomas";
  }

  // Radiografía interactiva del día seleccionado (6 métricas con qué significa, por qué y recomendación)
  const insightsGrid = document.getElementById("day-insights-grid");
  const insightsSub = document.getElementById("day-insights-subtitle");
  if (insightsGrid) {
    const insList = dayEval?.insights || [];
    if (insightsSub && activeDate) {
      insightsSub.textContent = `${fmtShortDate(activeDate)} · Haz clic en cada métrica para ver qué significa, por qué está así y qué hacer`;
    }
    if (insList.length) {
      insightsGrid.replaceChildren(
        ...insList.map((item) => {
          const chipCls =
            item.status === "ok"
              ? "obs-chip-ok"
              : item.status === "warn"
              ? "obs-chip-warn"
              : item.status === "alert"
              ? "obs-chip-alert"
              : "obs-chip-muted";
          const card = el(
            "details",
            {
              class: "obs-insight-card",
            },
            [
              el("summary", { class: "obs-insight-summary" }, [
                el("div", { class: "obs-insight-top" }, [
                  el("span", { class: "obs-insight-title", text: item.title }),
                  el("span", { class: `obs-chip ${chipCls}`, text: item.status_label }),
                ]),
                el("div", { class: "obs-insight-val-row" }, [
                  el("strong", { class: "obs-insight-val", text: item.value }),
                  el("span", { class: "obs-insight-chevron", "aria-hidden": "true", text: "▾" }),
                ]),
                el("span", { class: "obs-insight-delta", text: item.delta || "" }),
              ]),
              el("div", { class: "obs-insight-body" }, [
                el("span", { class: "obs-insight-evidence", text: item.evidence }),
                el("p", {}, [el("strong", { text: "Qué significa: " }), item.meaning]),
                el("p", {}, [el("strong", { text: "Por qué está así: " }), item.why]),
                el("p", {}, [el("strong", { text: "Recomendación: " }), item.recommendation]),
                el("span", { class: "obs-insight-source", text: `Base científica: ${item.source}` }),
              ]),
            ]
          );
          return card;
        })
      );
    } else {
      insightsGrid.replaceChildren();
    }
  }

  // Alertas cronobiológicas activas (Leota 2025 <4 h · Gardiner 2023 cafeína)
  const timingBox = document.getElementById("cross-timing-alerts");
  if (timingBox) {
    const items = [];
    // Solo los avisos del día seleccionado; al elegir otra fecha aparecen los suyos.
    for (const la of dayEval?.late_exercise_alerts || []) {
      items.push(
        el("div", { class: "obs-timing-card" }, [
          el("div", { class: "obs-timing-head" }, [
            el("strong", { text: `Regla <4 h (${la.study_ref}) · Brecha ${la.gap_label}` }),
            el("span", { class: "obs-chip obs-chip-warn", text: `${fmtShortDate(la.date)} fin ${la.act_end_hhmm} → sueño ${la.sleep_start_hhmm}` }),
          ]),
          el("p", { text: `[medido] ${la.measured_impact}.` }),
          el("p", { text: `[límite] ${la.study_bias}` }),
        ])
      );
    }
    for (const ca of dayEval?.caffeine_alerts || []) {
      if (ca.level === "ok") continue;
      const chipLabel =
        ca.badge_label ||
        (typeof ca.gap_hours === "number" ? `${ca.gap_hours.toFixed(1)} h antes de dormir` : "Preventivo hoy");
      items.push(
        el("div", { class: `obs-timing-card ${ca.level === "info" ? "is-info" : ""}` }, [
          el("div", { class: "obs-timing-head" }, [
            el("strong", { text: "Cruce cafeína / pre-entreno (Gardiner et al., Sleep Med. Rev. 2023)" }),
            el("span", { class: `obs-chip ${ca.level === "warn" ? "obs-chip-warn" : "obs-chip-muted"}`, text: chipLabel }),
          ]),
          el("p", { text: ca.summary }),
        ])
      );
    }
    if (items.length) {
      timingBox.hidden = false;
      timingBox.replaceChildren(...items);
    } else {
      timingBox.hidden = true;
      timingBox.replaceChildren();
    }
  }
}

function renderSourcesFeedback(data) {
  const grid = document.getElementById("sources-feedback-grid");
  const crossLine = document.getElementById("sources-cross-line");
  if (!grid) return;

  const sync = data.sync_status || {};
  const dev = data.device || {};
  const dayRow = getSelectedDayRow();
  const dayDate = dayRow?.date || data.today || "—";

  const fmtAge = (h) => {
    if (typeof h !== "number" || !Number.isFinite(h)) return "sin fecha";
    if (h < 1) return `hace ${Math.max(1, Math.round(h * 60))} min`;
    return `hace ${h.toFixed(1)} h`;
  };

  const watchOk = typeof sync.hours_since_watch === "number" && sync.hours_since_watch <= 12;
  const ivOk = typeof sync.hours_since_intervals === "number" && sync.hours_since_intervals <= 12 && !sync.today_hrv_pending;

  const watchAlerts = (sync.alerts || []).filter(
    (a) => a.code === "hr_today_shifted" || String(a.text || "").toLowerCase().includes("snapshot") || String(a.text || "").toLowerCase().includes("biosync")
  );
  const ivAlerts = (sync.alerts || []).filter((a) => !watchAlerts.includes(a));

  const dayHasSnap = Boolean(dayRow?.has_watch_snapshot);
  const dayHasHrv = dayRow?.hrv_rmssd !== null && dayRow?.hrv_rmssd !== undefined;
  const daySpo2 = dayRow?.spo2_sleep;

  if (crossLine) {
    crossLine.textContent =
      dayHasSnap && dayHasHrv
        ? `${fmtShortDate(dayDate)}: BioSync e Intervals.icu completos y cruzados (sueño + pulso + SpO₂ + HRV + streams 1 Hz).`
        : `${fmtShortDate(dayDate)}: ${dayHasSnap ? "BioSync presente" : "sin snapshot BioSync"} · ${
            dayHasHrv ? "HRV Intervals presente" : "HRV Intervals pendiente"
          }.`;
  }

  const watchCard = el("details", { class: "obs-source-card" }, [
    el("summary", { class: "obs-source-summary" }, [
      el("div", {}, [
        el("span", { class: "obs-kicker", text: `BIOSYNC · ${dev.name || "RELOJ"}` }),
        el("div", {
          class: "obs-source-title",
          text: `${fmtAge(sync.hours_since_watch)} · Bat ${dev.battery ?? "—"}% · ${sync.watch_snapshots_count ?? 0} paquetes`,
        }),
      ]),
      el("span", {
        class: `obs-chip ${watchOk ? "obs-chip-ok" : "obs-chip-warn"}`,
        text: watchOk ? "Al día ▾" : "Revisar ▾",
      }),
    ]),
    el("div", { class: "obs-source-detail" }, [
      el("div", { class: "obs-source-metrics" }, [
        el("span", { class: "obs-source-pill", text: `Últ. pulso ${dev.hr_last ?? "—"} bpm` }),
        el("span", { class: "obs-source-pill", text: `PAI* ${dev.pai_total ?? "—"}` }),
        el("span", { class: "obs-source-pill", text: `Rec.* ${dev.recovery_hours ?? "—"} h` }),
      ]),
      el("p", {
        class: "obs-source-body",
        text: dayHasSnap
          ? `Aporta en ${fmtShortDate(dayDate)}: fases ópticas*, pulso nocturno, SpO₂ ${
              daySpo2 ? `(med ${daySpo2.median}% / p05 ${daySpo2.p05}%)` : "(sin serie)"
            } y estrés*. Límite: respiración nocturna null.`
          : `En ${fmtShortDate(dayDate)} no hay snapshot BioSync (cubierto con Intervals.icu).`,
      }),
      ...watchAlerts.map((a) => el("p", { class: "obs-source-alert", text: `⚠ ${a.text}` })),
    ]),
  ]);

  const ivCard = el("details", { class: "obs-source-card" }, [
    el("summary", { class: "obs-source-summary" }, [
      el("div", {}, [
        el("span", { class: "obs-kicker", text: "INTERVALS.ICU · SYNC CADA 4 H" }),
        el("div", {
          class: "obs-source-title",
          text: `${fmtAge(sync.hours_since_intervals)} · ${dayHasHrv ? `HRV ${dayRow.hrv_rmssd} ms` : "HRV pendiente"} · ${sync.activities_count ?? 0} sesiones`,
        }),
      ]),
      el("span", {
        class: `obs-chip ${ivOk ? "obs-chip-ok" : "obs-chip-warn"}`,
        text: sync.today_hrv_pending ? "HRV pendiente ▾" : ivOk ? "Sincronizado ▾" : "Actualizar ▾",
      }),
    ]),
    el("div", { class: "obs-source-detail" }, [
      el("div", { class: "obs-source-metrics" }, [
        el("span", { class: "obs-source-pill", text: `${sync.wellness_days_count ?? 0} días wellness` }),
        el("span", { class: "obs-source-pill", text: `${sync.streams_count ?? 0} streams 1 Hz` }),
        el("span", { class: "obs-source-pill", text: "0 GPS" }),
      ]),
      el("p", {
        class: "obs-source-body",
        text: `Aporta en ${fmtShortDate(dayDate)}: HRV rMSSD nocturna, streams 1 Hz para Banister calibrado y Pa:Hr, y CTL/ATL (arranque en frío mientras n<42). Fusión incremental diaria sin sobrescribir datos previos.`,
      }),
      ...ivAlerts.map((a) => el("p", { class: "obs-source-alert", text: `⚠ ${a.text}` })),
    ]),
  ]);

  grid.replaceChildren(watchCard, ivCard);
}

// El registro rápido reenvía todo lo que muestra. Un preentreno escrito a mano en el Diario se muestra
// tal cual, como una opción más: si se cambia por la opción más parecida, guardar aquí lo borra.
function showQuickPreworkout(select, saved) {
  select.querySelector("option[data-custom]")?.remove();
  if (![...select.options].some((o) => o.value === saved)) {
    select.append(el("option", { value: saved, text: saved, "data-custom": "" }));
  }
  select.value = saved;
}

function syncQuickForm(entry, creatineByDefault) {
  const form = document.getElementById("quick-day-form");
  if (!form || form.contains(document.activeElement)) return;
  showQuickPreworkout(form.elements.pre_preset, entry?.preworkout || "");
  form.elements.preworkout_time.value = entry?.preworkout_time || "";
  form.elements.rpe.value = entry?.rpe ?? "";
  form.elements.creatine_taken.checked =
    typeof entry?.creatine_taken === "boolean" ? entry.creatine_taken : creatineByDefault;
}

function renderEnergyAndLoad(data) {
  const block = data.energy_and_load;
  if (!block) return;
  const prof = block.athlete_profile || {};
  const dayKey = state.selectedDay || data.today;
  const d = (block.by_day && dayKey && block.by_day[dayKey]) || null;

  const baseSum = document.getElementById("athlete-base-summary");
  if (baseSum) {
    const bmiTxt = prof.bmi ? ` · IMC ${prof.bmi}` : "";
    const crTxt = prof.creatine_daily_g >= 1 ? ` · Creatina ${prof.creatine_daily_g} g/día` : "";
    const wTxt = prof.water_goal_l ? ` · Agua ≥${prof.water_goal_l} L` : "";
    baseSum.textContent = `Biometría base local: ${prof.weight_kg ?? "—"} kg · ${prof.height_cm ?? "—"} cm · ${
      d?.age_years ?? prof.age_years ?? "—"
    } años${bmiTxt}${crTxt} · Proteína ${prof.protein_goal_lo_g ?? "—"}–${prof.protein_goal_hi_g ?? "—"} g${wTxt}`;
  }

  // Sincronizar inputs del editor local de biometria base (solo si no tiene foco)
  const apForm = document.getElementById("athlete-profile-form");
  if (apForm && !apForm.contains(document.activeElement)) {
    if (prof.weight_kg != null) apForm.elements.weight_kg.value = prof.weight_kg;
    if (prof.height_cm != null) apForm.elements.height_cm.value = prof.height_cm;
    if (prof.birth_date) apForm.elements.birth_date.value = prof.birth_date;
    if (prof.sex) apForm.elements.sex.value = prof.sex;
    if (apForm.elements.creatine_daily_g) apForm.elements.creatine_daily_g.value = prof.creatine_daily_g ?? 0;
  }

  const caveatEl = document.getElementById("tdee-caveat-text");
  if (caveatEl && block.caveat) caveatEl.textContent = block.caveat;
  syncQuickForm((data.journal || {})[dayKey] || null, (prof.creatine_daily_g || 0) >= 3);
  if (!d) return;

  // 1) Perilla semicircular animada de Carga EWMA 7d/28d (Williams 2017) + sRPE
  const dialArc = document.getElementById("dial-arc");
  const dialNeedle = document.getElementById("dial-needle");
  const dialVal = document.getElementById("dial-trimp-val");
  const dialUnit = document.getElementById("dial-trimp-unit");
  const dialSub = document.getElementById("dial-trimp-sub");
  const dialChip = document.getElementById("dial-zone-chip");
  const dialLen = 345.6;
  const pct = Math.max(0, Math.min(100, Number(d.strain_pct) || 0)) / 100;
  const dialColor =
    d.strain_level === "alert"
      ? "var(--coral)"
      : d.strain_level === "warn"
      ? "var(--amber)"
      : d.strain_level === "ok"
      ? "var(--emerald)"
      : "var(--sky)";

  if (dialArc) {
    dialArc.style.stroke = dialColor;
    dialArc.style.strokeDashoffset = `${(dialLen * (1 - pct)).toFixed(1)}`;
  }
  if (dialNeedle) {
    const deg = -90 + pct * 180;
    dialNeedle.style.transform = `rotate(${deg.toFixed(1)}deg)`;
  }
  if (dialVal) {
    dialVal.textContent = d.ewma_ratio !== null && d.ewma_ratio !== undefined ? `${d.ewma_ratio}×` : `${d.ewma_acute}`;
  }
  if (dialUnit) {
    dialUnit.textContent = d.ewma_ratio !== null && d.ewma_ratio !== undefined ? "EWMA 7d/28d" : "TRIMP agudo";
  }
  if (dialSub) {
    const srpeBit = d.srpe_au != null ? ` · sRPE ${d.srpe_au} UA` : "";
    dialSub.textContent = `Aguda ${d.ewma_acute} / Crónica ${d.ewma_chronic} · Hoy ${d.trimp_day} + ayer ${d.trimp_prev} TRIMP${srpeBit}`;
  }
  const dialPlain = document.getElementById("dial-plain-note");
  if (dialPlain) dialPlain.textContent = d.strain_plain_explanation || "";

  if (dialChip) {
    dialChip.textContent = d.strain_zone || "—";
    dialChip.className = `obs-chip ${
      d.strain_level === "alert"
        ? "obs-chip-alert"
        : d.strain_level === "warn"
        ? "obs-chip-warn"
        : d.strain_level === "ok"
        ? "obs-chip-ok"
        : "obs-chip-muted"
    }`;
  }

  // Bloque de alimentación y retroalimentación del día
  const nutriBox = document.getElementById("dial-nutri-box");
  if (nutriBox && d.nutrition) {
    const n = d.nutrition;
    const parts = [];
    if (n.kcal_intake != null) parts.push(`Ingesta: ${n.kcal_intake.toLocaleString("es-CO")} kcal`);
    if (n.protein_g != null) parts.push(`Proteína: ${n.protein_g} g`);
    if (n.water_l != null) parts.push(`Agua: ${n.water_l} L`);
    if (n.last_meal_time) parts.push(`Última comida: ${n.last_meal_time}`);
    nutriBox.replaceChildren(
      el("strong", { text: "Alimentación y retroalimentación: " }),
      parts.length ? `${parts.join(" · ")}. ` : "",
      n.feedback || ""
    );
  }

  // 2) Desglose transparente de Gasto Calórico Diario (TDEE presupuesto 24 h)
  const totalEl = document.getElementById("tdee-total-val");
  const bandEl = document.getElementById("tdee-band-line");
  const chipEl = document.getElementById("tdee-model-chip");
  const partialEl = document.getElementById("tdee-partial-chip");
  const errPct = d.tdee_err_pct ?? 15;
  const palTxt = d.pal_est != null ? `PAL ${d.pal_est.toFixed(2).replace(".", ",")}×` : "";
  if (totalEl) totalEl.textContent = d.tdee_kcal.toLocaleString("es-CO");
  if (bandEl) {
    const partialNote = d.is_partial_day
      ? ` · BMR 24 h + actividad parcial${d.partial_cutoff_hhmm ? ` hasta ${d.partial_cutoff_hhmm}` : ""}`
      : "";
    bandEl.textContent = `${fmtShortDate(d.date)} · Rango RSS ±${errPct} %: ${d.tdee_low_kcal.toLocaleString(
      "es-CO"
    )} – ${d.tdee_high_kcal.toLocaleString("es-CO")} kcal${partialNote}`;
  }
  if (chipEl) {
    chipEl.textContent = palTxt ? `${palTxt} · ±${errPct} % RSS` : "Presupuesto 24 h";
  }
  if (partialEl) {
    if (d.is_partial_day) {
      partialEl.textContent = d.partial_cutoff_hhmm
        ? `Día en curso (hasta ${d.partial_cutoff_hhmm})`
        : "Día en curso";
      partialEl.hidden = false;
    } else {
      partialEl.hidden = true;
    }
  }

  const postKcal = d.neat_postural_kcal ?? 0;
  const tefKcal = d.tef_kcal ?? 0;
  const tot = Math.max(1, d.tdee_kcal);
  const bBmr = document.getElementById("tdee-bar-bmr");
  const bPost = document.getElementById("tdee-bar-post");
  const bNeat = document.getElementById("tdee-bar-neat");
  const bEat = document.getElementById("tdee-bar-eat");
  const bTef = document.getElementById("tdee-bar-tef");
  if (bBmr) bBmr.style.width = `${((d.bmr_kcal / tot) * 100).toFixed(1)}%`;
  if (bPost) bPost.style.width = `${((postKcal / tot) * 100).toFixed(1)}%`;
  if (bNeat) bNeat.style.width = `${((d.neat_kcal / tot) * 100).toFixed(1)}%`;
  if (bEat) bEat.style.width = `${((d.eat_kcal / tot) * 100).toFixed(1)}%`;
  if (bTef) bTef.style.width = `${((tefKcal / tot) * 100).toFixed(1)}%`;

  const setTxt = (id, txt) => {
    const n = document.getElementById(id);
    if (n) n.textContent = txt;
  };
  setTxt("tdee-bmr-val", `${d.bmr_kcal.toLocaleString("es-CO")} kcal`);
  setTxt("tdee-bmr-meta", `Mifflin-St Jeor (${d.age_years} años)`);
  setTxt("tdee-post-val", `${postKcal.toLocaleString("es-CO")} kcal`);
  setTxt(
    "tdee-post-meta",
    `${(d.awake_nonamb_h ?? 0).toFixed(1)}h desp. no-amb. · sueño ${(d.sleep_h_used ?? 7.5).toFixed(1)}h${
      d.sleep_assumed ? " (est.)" : ""
    }`
  );
  setTxt("tdee-neat-val", `${d.neat_kcal.toLocaleString("es-CO")} kcal`);
  setTxt(
    "tdee-neat-meta",
    d.steps_in_workouts_est > 0
      ? `${d.steps_total.toLocaleString("es-CO")} − ${d.steps_in_workouts_est.toLocaleString(
          "es-CO"
        )} entreno = ${d.steps_neat_net.toLocaleString("es-CO")} × ${d.kcal_per_step}`
      : `${d.steps_total.toLocaleString("es-CO")} pasos × ${d.kcal_per_step}`
  );
  const eatSuffix = d.eat_raw_kcal != null && d.eat_raw_kcal !== d.eat_kcal ? " kcal" : " kcal*";
  setTxt("tdee-eat-val", `${d.eat_kcal.toLocaleString("es-CO")}${eatSuffix}`);
  if (d.eat_sessions.length) {
    const metBit =
      d.eat_met_ref_low != null && d.eat_met_ref_high != null
        ? ` · Ref. MET ${d.eat_met_ref_low}–${d.eat_met_ref_high}`
        : "";
    setTxt("tdee-eat-meta", `${d.eat_sessions.length} sesión(es)${metBit}`);
  } else {
    setTxt("tdee-eat-meta", "Sin sesiones registradas");
  }
  setTxt("tdee-tef-val", `${tefKcal.toLocaleString("es-CO")} kcal`);
  setTxt(
    "tdee-tef-meta",
    d.tef_source === "intake" ? "10 % de ingesta registrada" : "~10 % equilibrio (Westerterp)"
  );

  // Lista sesión por sesión (muestra saneamiento, duración grabada vs movimiento y perfil de origen)
  const sessBox = document.getElementById("tdee-sessions-list");
  if (sessBox) {
    if (d.eat_sessions.length) {
      sessBox.replaceChildren(
        ...d.eat_sessions.map((s) => {
          const recS = s.recording_s || s.duration_s || 0;
          const movS = s.moving_s || s.duration_s || 0;
          const durTxt =
            recS > 0 && movS > 0 && Math.abs(recS - movS) / recS > 0.15
              ? `${fmtSec(movS)} mov / ${fmtSec(recS)} grab.`
              : fmtSec(recS || movS);
          const calLabel =
            s.calories_raw != null && s.calories_raw !== s.calories
              ? `${s.calories} kcal (reloj ${s.calories_raw}*)`
              : `${s.calories} kcal*`;
          const mismatchTag = s.sex_profile_mismatch ? " · ⚠ perfil origen" : "";
          const artTag =
            s.audit_reason === "sleep_overlap_phantom"
              ? " · artefacto sueño"
              : s.audit_reason === "walk_paused_artifact"
              ? " · pausa larga"
              : "";
          return el("span", { class: "obs-eat-pill" }, [
            el("strong", { text: calLabel }),
            ` ${s.name} (${durTxt}${artTag}${mismatchTag})`,
          ]);
        })
      );
    } else {
      sessBox.replaceChildren(
        el("span", { class: "obs-muted", text: "Sin sesiones de ejercicio ese día (BMR + base 24 h + pasos + TEF)." })
      );
    }
  }

  const stimWarnEl = document.getElementById("tdee-stim-warn");
  if (stimWarnEl) {
    const notes = Array.isArray(d.eat_audit_notes) && d.eat_audit_notes.length
      ? d.eat_audit_notes
      : d.eat_stim_warning
      ? [d.eat_stim_warning]
      : [];
    if (notes.length) {
      stimWarnEl.textContent = notes.join(" · ");
      stimWarnEl.hidden = false;
    } else {
      stimWarnEl.hidden = true;
      stimWarnEl.textContent = "";
    }
  }

  const watchCmpEl = document.getElementById("tdee-watch-compare");
  if (watchCmpEl) {
    if (d.watch_active_cal != null) {
      const modelActive = d.neat_kcal + d.eat_kcal;
      const diff = d.watch_active_cal - modelActive;
      watchCmpEl.textContent = `[contraste reloj · error wearable 27–93 %, Shcherbina 2017 / O'Driscoll 2020] Amazfit Bip 6 reportó ${d.watch_active_cal.toLocaleString(
        "es-CO"
      )} kcal activas diarias frente a ${modelActive.toLocaleString("es-CO")} kcal (pasos netos + EAT auditado; Δ ${
        diff >= 0 ? "+" : ""
      }${diff} kcal).`;
      watchCmpEl.hidden = false;
    } else {
      watchCmpEl.hidden = true;
      watchCmpEl.textContent = "";
    }
  }
}

function initQuickDayForm() {
  const form = document.getElementById("quick-day-form");
  const btn = document.getElementById("btn-save-quick");
  if (!form) return;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const dateStr = state.selectedDay || state.overview?.today;
    if (!dateStr) return;
    const prev = (state.overview?.journal || {})[dateStr] || {};
    const preVal = form.elements.pre_preset.value.trim();
    const timeVal = form.elements.preworkout_time.value.trim();
    const rpeRaw = form.elements.rpe.value;
    // Lo que el Diario ya guardó sin hora se respeta: no debe impedir guardar el RPE.
    const savedWithoutTime = preVal === prev.preworkout && !prev.preworkout_time;
    if (preVal && !timeVal && !savedWithoutTime) {
      showToast("Indica la hora de toma del estimulante para cruzarla con tu sueño.", 4500);
      form.elements.preworkout_time.focus();
      return;
    }
    let rpeNum = null;
    if (rpeRaw !== "") {
      rpeNum = Number(rpeRaw);
      if (!Number.isInteger(rpeNum) || rpeNum < 1 || rpeNum > 10) {
        showToast("El RPE debe ser un entero entre 1 y 10.", 4000);
        form.elements.rpe.focus();
        return;
      }
    }
    const payload = {
      date: dateStr,
      morning_feel: prev.morning_feel ?? null,
      rpe: rpeNum,
      preworkout: preVal,
      preworkout_time: preVal ? timeVal : "",
      kcal_intake: prev.kcal_intake ?? null,
      protein_g: prev.protein_g ?? null,
      water_l: prev.water_l ?? null,
      last_meal_time: prev.last_meal_time || "",
      creatine_taken: Boolean(form.elements.creatine_taken.checked),
      notes: prev.notes || "",
    };
    if (btn) btn.disabled = true;
    try {
      const resp = await fetch("/api/journal", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
        body: JSON.stringify(payload),
      });
      const res = await resp.json();
      if (!resp.ok || !res.ok) throw new Error(res.error || `HTTP ${resp.status}`);
      showToast(`Registro rápido guardado para ${dateStr}.`);
      await loadOverview(false);
    } catch (err) {
      showToast(`Error al guardar: ${err.message}`, 5000);
    } finally {
      if (btn) btn.disabled = false;
    }
  });
}

function initAthleteProfileForm() {
  const form = document.getElementById("athlete-profile-form");
  const statusEl = document.getElementById("athlete-status");
  const btn = document.getElementById("btn-save-athlete");
  if (!form) return;
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!form.reportValidity()) return;
    if (btn) btn.disabled = true;
    if (statusEl) {
      statusEl.textContent = "Guardando…";
      statusEl.classList.remove("is-error");
    }
    try {
      const payload = {
        weight_kg: Number(form.elements.weight_kg.value),
        height_cm: Number(form.elements.height_cm.value),
        birth_date: form.elements.birth_date.value.trim(),
        sex: form.elements.sex.value,
        creatine_daily_g:
          form.elements.creatine_daily_g?.value === "" ? 0 : Number(form.elements.creatine_daily_g?.value || 0),
      };
      const resp = await fetch("/api/athlete-profile", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
        body: JSON.stringify(payload),
      });
      const res = await resp.json();
      if (!resp.ok || !res.ok) throw new Error(res.error || `HTTP ${resp.status}`);
      if (statusEl) statusEl.textContent = "Biometría local guardada ✓";
      showToast("Biometría base actualizada (guardada solo en local 0600).");
      await loadOverview(false);
    } catch (err) {
      if (statusEl) {
        statusEl.textContent = `Error: ${err.message}`;
        statusEl.classList.add("is-error");
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  });
}

function renderCrossAnalysis(data) {
  const cross = data.cross_analysis;
  const groupsBox = document.getElementById("cross-groups-grid");
  const tbody = document.getElementById("cross-tbody");
  if (!cross || !groupsBox || !tbody) return;

  const groups = cross.groups_comparison || [];
  groupsBox.replaceChildren(
    ...groups.map((g) => {
      const cls = g.category === "run" ? "cat-run" : g.category === "other" ? "cat-other" : "cat-rest";
      const badgeCls = g.category === "run" ? "obs-chip-alert" : g.category === "other" ? "obs-chip-warn" : "obs-chip-ok";
      const rhrDeltaStr =
        g.rhr_delta_avg !== null && g.rhr_delta_avg !== undefined ? `${fmtDelta(g.rhr_delta_avg)}, n=${g.rhr_delta_n}` : "sin base";
      const spo2Str =
        g.spo2_median_avg !== null && g.spo2_median_avg !== undefined
          ? `${g.spo2_median_avg}/${g.spo2_p05_avg ?? "—"}% (${g.spo2_lt90_clustered_total} par<90)`
          : "—";

      return el("article", { class: `obs-card obs-group-card ${cls}` }, [
        el("header", { class: "obs-card-header" }, [
          el("div", {}, [
            el("h3", { text: g.label }),
            el("p", {
              class: "obs-muted",
              text: g.dates?.length
                ? `Días: ${g.dates.map(fmtShortDate).join(", ")}${g.low_sample ? " · n<5 (provisional)" : ""}`
                : "Sin muestras",
            }),
          ]),
          el("span", { class: `obs-chip ${badgeCls}`, text: `n = ${g.n}` }),
        ]),
        el("div", { class: "cross-group-metrics" }, [
          el("div", { class: "cg-stat" }, [
            el("span", { text: "Sueño" }),
            el("strong", { text: g.sleep_avg_min ? fmtMin(g.sleep_avg_min) : "—" }),
          ]),
          el("div", { class: "cg-stat" }, [
            el("span", { text: "rHR (Δ)" }),
            el("strong", { text: g.rhr_avg !== null ? `${g.rhr_avg} (${rhrDeltaStr})` : "—" }),
          ]),
          el("div", { class: "cg-stat" }, [
            el("span", { text: "HRV" }),
            el("strong", { text: g.hrv_avg !== null ? `${g.hrv_avg} ms` : "—" }),
          ]),
          el("div", { class: "cg-stat" }, [
            el("span", { text: "Pulso noche" }),
            el("strong", {
              title: "Solo noches con la hora del pulso fiable",
              text: g.sleep_hr_avg !== null ? `${g.sleep_hr_avg} bpm (n=${g.sleep_hr_n})` : "—",
            }),
          ]),
          el("div", { class: "cg-stat" }, [
            el("span", { text: "SpO₂ med/p05" }),
            el("strong", { text: spo2Str }),
          ]),
          el("div", { class: "cg-stat" }, [
            el("span", { text: "Resp." }),
            el("strong", { text: "null" }),
          ]),
        ]),
      ]);
    })
  );

  const matrix = cross.t_minus_1_matrix || [];
  if (!matrix.length) {
    tbody.replaceChildren(
      el("tr", {}, [el("td", { colspan: 9, text: "Aún no hay noches suficientes para cruzar contra el día anterior." })])
    );
    return;
  }

  tbody.replaceChildren(
    ...matrix.map((row) => {
      const selected = row.date === state.selectedDay;
      const catCls = row.prev_category === "run" ? "cat-run" : row.prev_category === "other" ? "cat-other" : "cat-rest";
      const actNames = (row.prev_activities || []).map((a) => a.label_es);
      const uniqueTypes = [...new Set(actNames)];
      const prevSummary = row.prev_activities?.length
        ? `${uniqueTypes.join(" + ")}${row.prev_distance_m >= 50 ? ` · ${(row.prev_distance_m / 1000).toFixed(2)} km` : ""} (TR ${row.prev_banister_m})`
        : "Descanso";

      const rhrTxt =
        row.rhr !== null
          ? `${row.rhr} bpm${row.rhr_delta !== null ? ` (${fmtDelta(row.rhr_delta)})` : ""}`
          : "—";
      const spTxt =
        row.spo2_median !== null && row.spo2_median !== undefined
          ? `${row.spo2_median}/${row.spo2_p05 ?? "—"}% (${row.spo2_lt90_clustered || 0} par<90)`
          : "—";

      const dateBtn = el("button", {
        type: "button",
        class: "row-btn",
        text: row.date,
        title: "Seleccionar esta fecha",
        onclick: () => setSelectedDay(row.date),
      });

      return el("tr", { class: selected ? "is-selected" : null }, [
        el("th", { scope: "row" }, [dateBtn]),
        el("td", {}, [
          el("span", { class: `cat-pill ${catCls}`, text: row.prev_category_label }),
          document.createTextNode(` ${prevSummary}`),
        ]),
        el("td", { text: row.sleep_net_min ? fmtMin(row.sleep_net_min) : "—" }),
        el("td", { text: rhrTxt }),
        el("td", { text: fmtNightHr(row) }),
        el("td", { text: row.hrv_rmssd !== null ? `${row.hrv_rmssd} ms` : "—" }),
        el("td", { text: spTxt }),
        el("td", { text: "null" }),
        el("td", { class: "cell-takeaway", text: row.takeaway || "—" }),
      ]);
    })
  );
}

function renderWorkoutsCross(data) {
  const cross = data.cross_analysis || {};
  const rf = cross.running_focus;
  const rfBody = document.getElementById("run-focus-body");
  const rfBadge = document.getElementById("run-focus-badge");
  const rfSub = document.getElementById("run-focus-sub");
  const typesGrid = document.getElementById("workout-types-grid");
  if (!rfBody || !typesGrid) return;

  if (!rf) {
    rfBadge.textContent = "Sin trote";
    rfBadge.className = "obs-chip obs-chip-muted";
    rfBody.replaceChildren(
      el("div", { class: "chart-empty", text: "Aún no hay trotes en la ventana cargada (las caminatas en banda no cuentan)." })
    );
  } else {
    const rhrBad = Boolean(rf.next_night?.rhr_high);
    const lateAl = rf.late_exercise_alert;
    rfBadge.textContent = lateAl ? `Regla <4 h (${lateAl.gap_label})` : rhrBad ? "rHR alta al día siguiente" : "Respuesta controlada";
    rfBadge.className = `obs-chip ${lateAl || rhrBad ? "obs-chip-warn" : "obs-chip-ok"}`;
    rfSub.textContent = `${rf.date} ${rf.time_hhmm || ""} · ${rf.name} (${rf.label_es})`;

    const nn = rf.next_night;
    const inspectBtn = el("button", {
      type: "button",
      class: "obs-btn obs-btn-subtle",
      text: "Abrir curva ~1 Hz de este trote",
      onclick: () => selectActivity(rf.activity_id),
    });
    const nightBtn = nn
      ? el("button", {
          type: "button",
          class: "obs-btn obs-btn-subtle",
          text: `Ver noche ${fmtShortDate(nn.date)} en Noche`,
          onclick: () => {
            setSelectedDay(nn.date);
            activateMainTab("main-panel-sleep", false);
          },
        })
      : null;

    rfBody.replaceChildren(
      el("div", { class: "run-focus-split" }, [
        el("div", { class: "run-focus-pane" }, [
          el("span", { class: "obs-kicker obs-kicker-coral", text: "Sesión de trote medida" }),
          el("div", { class: "run-focus-metrics" }, [
            el("span", { text: `Distancia: ${rf.distance_km} km` }),
            el("span", { text: `Duración: ${fmtSec(rf.duration_s)}` }),
            el("span", { text: `Ritmo: ${fmtPace(rf.pace_s_km)}` }),
            el("span", { text: `FC: ${rf.hr_avg ?? "—"} / ${rf.hr_max ?? "—"} bpm` }),
            el("span", {
              text: `TRIMP cal.: ${rf.banister_real_m ?? "—"} (${fmtWatchBias(rf.watch_bias_pct, rf.watch_bias_hi_pct, true)})`,
            }),
            el("span", {
              text: `Pa:Hr: ${rf.pahr_pct !== null ? `${rf.pahr_pct >= 0 ? "+" : ""}${rf.pahr_pct}%` : "—"} [${rf.pahr_caveat || "sin barómetro"}]`,
            }),
          ]),
          inspectBtn,
        ]),
        el("div", { class: "run-focus-pane" }, [
          el("span", { class: "obs-kicker", text: nn ? `Huella noche siguiente (${nn.date})` : "Noche siguiente" }),
          nn
            ? el("div", { class: "run-focus-metrics" }, [
                el("span", { text: `Sueño neto: ${fmtMin(nn.sleep_net_min)}` }),
                el("span", { text: `Fases*: Prof. ${nn.deep_pct ?? "—"}% · REM ${nn.rem_pct ?? "—"}%` }),
                el("span", { text: `rHR: ${nn.rhr ?? "—"} bpm (${fmtDelta(nn.rhr_delta)})` }),
                el("span", { text: `Pulso nocturno: ${fmtNightHr(nn)}` }),
                el("span", { text: `SpO₂: med ${nn.spo2_median ?? "—"}% / p05 ${nn.spo2_p05 ?? "—"}% (${nn.spo2_lt90_clustered ?? 0} par<90)` }),
                el("span", { text: lateAl ? `Leota <4 h: fin ${lateAl.act_end_hhmm} → sueño ${lateAl.sleep_start_hhmm} (${lateAl.gap_label})` : "Respiración: null" }),
              ])
            : el("p", { class: "obs-muted", text: "Sin noche posterior registrada tras este trote." }),
          nightBtn,
        ]),
      ])
    );
  }

  const byType = cross.by_workout_type || [];
  typesGrid.replaceChildren(
    ...byType.map((wt) => {
      const nn = wt.next_night || {};
      const badgeText = wt.ppg_caveat_reason
        ? wt.ppg_caveat_reason
        : wt.is_running
        ? wt.pahr_avg !== null
          ? `Pa:Hr ${wt.pahr_avg >= 0 ? "+" : ""}${wt.pahr_avg}%${wt.pahr_non_stationary ? " (no estac.)" : ""}`
          : "Trote"
        : `${wt.sessions} ses.`;
      const badgeCls = wt.ppg_caveat ? "obs-chip-warn" : wt.is_running ? "obs-chip-alert" : "obs-chip-muted";

      const nnLine =
        nn.n_nights > 0
          ? `Noche sig. (n=${nn.n_nights}${nn.n_nights < 5 ? "<5" : ""}): ${nn.sleep_avg_min ? fmtMin(nn.sleep_avg_min) : "—"} · rHR ${
              nn.rhr_avg ?? "—"
            } (${fmtDelta(nn.rhr_delta_avg)}${nn.rhr_delta_n ? `, n=${nn.rhr_delta_n}` : ""}) · SpO₂ med ${
              nn.spo2_median_avg ?? "—"
            }% (p05 ${nn.spo2_p05_avg ?? "—"}%)`
          : "Sin noche posterior en ventana.";

      const openType = () => {
        const match = (data.activities || []).find((a) => a.cross_type === wt.type && !a.artifact);
        if (match) selectActivity(match.id);
      };

      return el(
        "article",
        {
          role: "button",
          tabindex: "0",
          "aria-label": `Inspeccionar sesiones de ${wt.label_es}`,
          class: `obs-card workout-type-card ${wt.is_running ? "is-running" : ""}`,
          onclick: openType,
          onkeydown: (ev) => {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              openType();
            }
          },
        },
        [
          el("div", { class: "obs-card-header" }, [
            el("div", {}, [
              el("h3", { text: wt.label_es }),
              el("p", {
                class: "obs-muted",
                text: `${wt.sessions} ses. · ${fmtSec(wt.total_duration_s)}${
                  wt.total_distance_m >= 50 ? ` · ${(wt.total_distance_m / 1000).toFixed(2)} km` : ""
                }${wt.excluded_sessions ? ` · ${wt.excluded_sessions} no ${wt.excluded_sessions > 1 ? "cuentan" : "cuenta"}` : ""}`,
              }),
            ]),
            el("span", { class: `obs-chip ${badgeCls}`, text: badgeText }),
          ]),
          el("div", { class: "wt-metrics" }, [
            el("div", { class: "cg-stat" }, [
              el("span", { text: "FC med / pico" }),
              el("strong", { text: `${wt.hr_avg_mean ?? "—"} / ${wt.hr_max_peak ?? "—"}` }),
            ]),
            el("div", { class: "cg-stat" }, [
              el("span", { text: "TRIMP cal." }),
              el("strong", {
                text: `${wt.banister_real_m_total} · ${fmtWatchBias(wt.watch_bias_pct, wt.watch_bias_hi_pct)}`,
              }),
            ]),
          ]),
          el("div", { class: "wt-next-night", text: nnLine }),
          el("p", { class: "wt-takeaway", text: wt.takeaway }),
          wt.collinearity_warning
            ? el("p", { class: "obs-muted wt-caveat", text: `[sesgo colinealidad] ${wt.collinearity_warning}` })
            : null,
        ]
      );
    })
  );
}

// -------------------- Contraste Biométrico Integral --------------------

function statusBadgeInfo(level) {
  if (level === "good" || level === "ok") return { label: "Recuperación estable", cls: "badge-ok" };
  if (level === "caution" || level === "warn") return { label: "Precaución", cls: "badge-warn" };
  if (level === "alert") return { label: "Atención", cls: "badge-alert" };
  return { label: "En observación", cls: "badge-info" };
}

function renderContrastSection(data) {
  const local = data.local_synthesis;
  const lBadge = document.getElementById("local-status-badge");
  const lHead = document.getElementById("local-headline");
  const lCards = document.getElementById("local-cards");

  if (local) {
    const sb = statusBadgeInfo(local.status_level);
    lBadge.textContent = sb.label;
    lBadge.className = `badge ${sb.cls}`;
    lHead.textContent = local.headline || "";
    lCards.replaceChildren(
      ...(local.cards || []).map((c) =>
        el("div", { class: `signal-item ${c.level || "info"}` }, [
          el("span", { class: "signal-item-title", text: c.title }),
          el("span", { class: "signal-item-text", text: c.text }),
        ])
      )
    );
  }

  const audit = data.agent_audit;
  const aMeta = document.getElementById("agent-meta");
  const aSt = document.getElementById("agent-status-badge");
  const aConf = document.getElementById("agent-conf-badge");
  const aHead = document.getElementById("agent-headline");
  const aSum = document.getElementById("agent-summary");
  const aFindings = document.getElementById("agent-findings");
  const aRecs = document.getElementById("agent-recs");
  const aRisks = document.getElementById("agent-risks");

  if (!audit) {
    aMeta.textContent = "Aún no existe data/agent_audit.json";
    aSt.textContent = "Sin auditar";
    aHead.textContent = "Pulsa 'Exportar paquete' arriba para generar el resumen estructurado sin GPS.";
    aSum.textContent = "";
    return;
  }

  // La auditoría describe el día en que se hizo: pasado ese día, sus consejos "de hoy" ya no aplican.
  const auditDay = String(audit.audited_at || "").slice(0, 10);
  const stale = auditDay !== data.today;
  const sb = statusBadgeInfo(audit.status_level);
  aSt.textContent = stale ? "Vencida" : sb.label;
  aSt.className = `badge ${stale ? "badge-warn" : sb.cls}`;
  aConf.textContent = `Confianza: ${audit.confidence || "media"}`;
  aConf.className = `badge ${audit.confidence === "baja" ? "badge-warn" : "badge-info"}`;
  aMeta.textContent = `${audit.auditor || "Auditoría biométrica"} · ${fmtClockFromIso(audit.audited_at)} (${audit.data_range || ""})`;
  aHead.textContent = stale
    ? `Auditoría vencida: describe el ${auditDay ? fmtShortDate(auditDay) : "día en que se hizo (sin fecha)"}, no hoy.`
    : audit.headline || "";
  aSum.textContent = `${stale && audit.headline ? `Decía: ${audit.headline} ` : ""}${audit.summary || ""}`;

  aFindings.replaceChildren(
    ...(audit.cross_signal_findings || []).map((f) =>
      el("div", { class: `finding-card ${f.level || "info"}` }, [
        el("strong", { text: f.title || "" }),
        el("span", { class: "finding-ev", text: f.evidence || "" }),
        el("span", { class: "finding-interp", text: f.interpretation || "" }),
      ])
    )
  );
  aRecs.replaceChildren(
    ...(stale
      ? ["Los consejos de esa auditoría eran para su día y no se muestran. Para hoy, guíate por la vista Hoy."]
      : audit.recommendations_today || []
    ).map((r) => el("li", { text: r }))
  );
  aRisks.replaceChildren(...(audit.risks_and_biases || []).map((r) => el("li", { text: r })));
}

// -------------------- Vista Nocturna Multimodal (Fases + Pulso + SpO2 + Respiración) --------------------

// La auditoria guardada describe una sola noche, la del dia en que se hizo. En las demas se resumen sus propios datos.
function nightText(night, audit) {
  if (audit?.sleep_interpretation && String(audit.audited_at || "").slice(0, 10) === night.date) {
    return audit.sleep_interpretation;
  }
  const shr = night.sleep_hr;
  const sp = night.spo2_sleep;
  return `Noche ${night.date}: ${fmtMin(night.net_min)} netos (${night.start_hhmm}–${night.end_hhmm}), eficiencia ${night.efficiency_pct} %, rHR ${night.rhr ?? "—"} bpm${
    shr ? `, pulso nocturno medio ${shr.reliable_alignment ? "" : "≈"}${shr.mean} bpm` : ""
  }${night.hrv_rmssd ? `, HRV ${night.hrv_rmssd} ms` : ""}${sp ? `, SpO₂ ${sp.min}–${sp.max} %` : ""}.`;
}

function renderSleepDeepSection(data) {
  const diag = data.sleep_diagnostics || {};
  const byDay = diag.by_day || {};
  const multiBox = document.getElementById("chart-night-multimodal");
  const readoutEl = document.getElementById("multimodal-readout");
  const hypnoPills = document.getElementById("hypno-pills");
  const metersBox = document.getElementById("sleep-meters");
  const interpEl = document.getElementById("sleep-agent-interp");
  const caveatEl = document.getElementById("sleep-caveat");
  const respEl = document.getElementById("respiration-honest-text");

  caveatEl.textContent = diag.caveat || "";
  const selDay = state.selectedDay;
  const night = byDay[selDay];
  const row = getSelectedDayRow();
  const bioDays = Object.keys(byDay).sort();
  const bioDaysHint = bioDays.length ? bioDays.map(fmtShortDate).join(", ") : "ninguna sincronizada aún";

  if (respEl) {
    respEl.textContent =
      night?.respiration?.note ||
      "Sin dato exportado (null en reloj/puente actual; no se inventa ni se interpola).";
  }

  if (!night) {
    readoutEl.textContent = `${selDay} · Sin fases nocturnas de BioSync (noches detalladas: ${bioDaysHint})`;
    hypnoPills.replaceChildren(
      row?.sleep_net_min
        ? el("span", { class: "badge badge-info", text: `Intervals: ${fmtMin(row.sleep_net_min)}` })
        : el("span", { class: "badge badge-warn", text: "Sin sueño" })
    );
    emptyChart(
      multiBox,
      row?.sleep_net_min
        ? `El ${selDay} solo cuenta con resumen de Intervals.icu (${fmtMin(row.sleep_net_min)}, puntaje ${row.sleep_score ?? "—"}*). Navega a una noche con BioSync (${bioDaysHint}) para ver la vista multimodal.`
        : `No hubo registro nocturno de sueño el ${selDay}.`
    );
    interpEl.textContent = row?.sleep_net_min
      ? `Noche ${selDay} (Intervals.icu): ${fmtMin(row.sleep_net_min)} netas, rHR ${row.rhr ?? "—"} bpm, HRV ${row.hrv_rmssd ?? "—"} ms.`
      : `Sin sueño nocturno medido el ${selDay}.`;
    metersBox.replaceChildren(
      el("div", {
        class: "chart-empty",
        text: `Selecciona una noche con BioSync (${bioDaysHint}) para ver los 5 medidores de fases.`,
      })
    );
    return;
  }

  const sp = night.spo2_sleep;
  const shr = night.sleep_hr;
  const defaultReadout = `${night.date} · ${night.start_hhmm || "?"}–${night.end_hhmm || "?"} · Desliza el puntero sobre la gráfica para cruzar fase, pulso y SpO₂ minuto a minuto`;
  readoutEl.textContent = defaultReadout;

  hypnoPills.replaceChildren(
    el("span", { class: "badge badge-info", text: `Neto ${fmtMin(night.net_min)}` }),
    el("span", { class: "badge badge-ok", text: `Eficiencia ${night.efficiency_pct} %` }),
    shr
      ? el("span", {
          class: shr.reliable_alignment ? "badge badge-ok" : "badge badge-warn",
          text: `Pulso dormido ${shr.reliable_alignment ? "" : "≈"}${shr.mean} bpm (${shr.min}–${shr.max})`,
        })
      : null,
    sp
      ? el("span", {
          class: sp.lt90 > 0 ? "badge badge-alert" : "badge badge-ok",
          text: `SpO₂ ${sp.min}–${sp.max} % (${sp.lt90} <90 %)`,
        })
      : null,
    night.score ? el("span", { class: "badge badge-info", text: `Pts ${night.score}*` }) : null
  );

  interpEl.textContent = nightText(night, data.agent_audit);

  // ---- Gráfica Multimodal Unificada SVG (Fases + Pulso nocturno + SpO2 nocturno) ----
  const stages = night.raw_stages || [];
  const hrPts = night.night_hr_points || [];
  const spo2Pts = night.night_spo2_points || [];

  if (!stages.length) {
    emptyChart(multiBox, "Esta noche no contiene bloques de fases para graficar.");
  } else {
    const W = 840;
    const H = 310;
    const m = { t: 22, r: 52, b: 56, l: 52 };
    const iw = W - m.l - m.r;
    const ih = H - m.t - m.b;
    const stripY = m.t + ih + 8;
    const stripH = 18;

    const minT = stages[0].start_rel;
    const maxT = stages[stages.length - 1].stop_rel + 1;
    const xAt = (t) => m.l + ((t - minT) / Math.max(1, maxT - minT)) * iw;

    // Rango izquierdo (FC nocturna)
    const hrVals = hrPts.map((p) => p[1]);
    const hrMin = hrVals.length ? Math.max(35, Math.floor(Math.min(...hrVals) - 5)) : 45;
    const hrMax = hrVals.length ? Math.ceil(Math.max(...hrVals) + 6) : 95;
    const yHr = (v) => m.t + ih - ((v - hrMin) / Math.max(1, hrMax - hrMin)) * ih;

    // Rango derecho (SpO2: 82..100%)
    const spVals = spo2Pts.map((p) => p.spo2);
    const spMin = spVals.length ? Math.min(86, Math.floor(Math.min(...spVals) - 2)) : 86;
    const spMax = 100;
    const ySp = (v) => m.t + ih - ((v - spMin) / Math.max(1, spMax - spMin)) * ih;

    const stageMeta = {
      deep: { label: "Profundo", color: "var(--indigo)", opacity: "0.24" },
      rem: { label: "REM", color: "var(--violet)", opacity: "0.22" },
      light: { label: "Ligero", color: "var(--sky)", opacity: "0.11" },
      wake: { label: "Despierto", color: "var(--amber)", opacity: "0.26" },
    };

    const svg = svgEl("svg", {
      viewBox: `0 0 ${W} ${H}`,
      class: "chart-svg",
      role: "img",
      "aria-label": `Gráfica nocturna multimodal de fases, pulso y SpO₂ para ${night.date}`,
    });

    // Gradiente sutil para área de pulso
    const gradId = `night-hr-grad-${night.date}`;
    const defs = svgEl("defs", {}, [
      svgEl("linearGradient", { id: gradId, x1: "0", y1: "0", x2: "0", y2: "1" }, [
        svgEl("stop", { offset: "0%", "stop-color": "var(--coral)", "stop-opacity": "0.28" }),
        svgEl("stop", { offset: "100%", "stop-color": "var(--coral)", "stop-opacity": "0.02" }),
      ]),
    ]);
    svg.append(defs);

    // 1) Capa de Fases del sueño (bandas verticales traslúcidas + cinta inferior nítida)
    if (state.nightShowStages) {
      stages.forEach((seg, idx) => {
        const sm = stageMeta[seg.stage] || stageMeta.light;
        const x1 = xAt(seg.start_rel);
        const x2 = xAt(seg.stop_rel + 1);
        const w = Math.max(1.5, x2 - x1);
        svg.append(
          svgEl("rect", {
            x: x1,
            y: m.t,
            width: w,
            height: ih,
            fill: sm.color,
            opacity: sm.opacity,
          }),
          svgEl("rect", {
            x: x1,
            y: stripY,
            width: w,
            height: stripH,
            rx: 2,
            fill: sm.color,
            class: "svg-seg-anim",
            delayMs: Math.min(idx * 10, 320),
          })
        );
      });
    }

    // Rejilla horizontal + ejes Y (Izquierda = bpm, Derecha = SpO2 %)
    for (let k = 0; k <= 4; k++) {
      const y = m.t + (k / 4) * ih;
      const hVal = Math.round(hrMax - (k / 4) * (hrMax - hrMin));
      const sVal = Math.round(spMax - (k / 4) * (spMax - spMin));
      svg.append(
        svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
        svgEl("text", { x: m.l - 7, y: y + 4, "text-anchor": "end", class: "chart-axis-text", fill: "var(--coral)" }, [
          document.createTextNode(`${hVal}`),
        ]),
        svgEl("text", { x: W - m.r + 7, y: y + 4, "text-anchor": "start", class: "chart-axis-text", fill: "var(--emerald)" }, [
          document.createTextNode(`${sVal}%`),
        ])
      );
    }

    // Títulos de ejes Y
    svg.append(
      svgEl("text", { x: m.l - 6, y: m.t - 8, "text-anchor": "end", class: "chart-axis-text", fill: "var(--coral)" }, [
        document.createTextNode("FC bpm"),
      ]),
      svgEl("text", { x: W - m.r + 6, y: m.t - 8, "text-anchor": "start", class: "chart-axis-text", fill: "var(--emerald)" }, [
        document.createTextNode("SpO₂ %"),
      ])
    );

    // 2) Capa de Pulso nocturno (curva Catmull-Rom)
    if (state.nightShowHr && hrPts.length >= 2) {
      const coords = hrPts
        .filter((p) => p[0] >= minT && p[0] <= maxT)
        .map((p) => ({ x: xAt(p[0]), y: yHr(p[1]), rel: p[0], hr: p[1] }));
      if (coords.length >= 2) {
        const lineD = smoothPath(coords, 0.22);
        const areaD = `${lineD} L ${coords[coords.length - 1].x.toFixed(1)} ${(m.t + ih).toFixed(1)} L ${coords[0].x.toFixed(1)} ${(m.t + ih).toFixed(1)} Z`;
        svg.append(svgEl("path", { d: areaD, fill: `url(#${gradId})` }));
        const hrPath = svgEl("path", {
          d: lineD,
          fill: "none",
          stroke: "var(--coral)",
          "stroke-width": "2.3",
          "stroke-linecap": "round",
        });
        svg.append(hrPath);
        animateSvgPath(hrPath, 760);
        svg.append(
          svgEl("path", {
            d: lineD,
            stroke: "var(--text)",
            "stroke-width": "2.2",
            opacity: "0.42",
            class: "svg-pulse-sweep",
          })
        );
      }
    }

    // 3) Capa de SpO2 nocturno (línea 90% + puntos discretos coloreados)
    if (state.nightShowSpo2 && spo2Pts.length) {
      if (spMin <= 90) {
        const y90 = ySp(90);
        svg.append(
          svgEl("line", {
            x1: m.l,
            y1: y90,
            x2: W - m.r,
            y2: y90,
            stroke: "var(--coral)",
            opacity: "0.5",
            class: "chart-ref-line",
          })
        );
      }
      spo2Pts.forEach((pt) => {
        if (pt.rel_min < minT - 5 || pt.rel_min > maxT + 5) return;
        const cx = Math.max(m.l, Math.min(W - m.r, xAt(pt.rel_min)));
        const cy = ySp(pt.spo2);
        const col = pt.spo2 < 90 ? "var(--coral)" : pt.spo2 < 94 ? "var(--amber)" : "var(--emerald)";
        svg.append(
          svgEl("circle", {
            cx,
            cy,
            r: pt.spo2 < 90 ? 5.2 : 3.6,
            fill: col,
            stroke: "var(--surface)",
            "stroke-width": "1.2",
            class: "svg-dot-anim",
          })
        );
      });
    }

    // Etiquetas de reloj cada 1–2 horas en el eje X
    const spanMin = maxT - minT;
    const tickStep = spanMin > 420 ? 120 : 60;
    const firstTick = Math.ceil(minT / 60) * 60;
    for (let t = firstTick; t <= maxT; t += tickStep) {
      svg.append(
        svgEl("text", { x: xAt(t), y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode(fmtRelMinToClock(t)),
        ])
      );
    }

    // Scrubber multimodal 60fps: cruza hora + fase + pulso + SpO2 más cercano
    const scrubSamples = [];
    for (let t = minT; t <= maxT; t += 2) {
      scrubSamples.push({ rel: t });
    }
    const findStageAt = (rel) => {
      const seg = stages.find((s) => rel >= s.start_rel && rel <= s.stop_rel + 1);
      return seg ? (stageMeta[seg.stage]?.label || seg.stage) : "—";
    };
    const findNearestHr = (rel) => {
      if (!hrPts.length) return null;
      let best = hrPts[0];
      let bd = Math.abs(best[0] - rel);
      for (const p of hrPts) {
        const d = Math.abs(p[0] - rel);
        if (d < bd) {
          bd = d;
          best = p;
        }
      }
      return bd <= 6 ? best[1] : null;
    };
    const findNearestSpo2 = (rel) => {
      if (!spo2Pts.length) return null;
      let best = spo2Pts[0];
      let bd = Math.abs(best.rel_min - rel);
      for (const p of spo2Pts) {
        const d = Math.abs(p.rel_min - rel);
        if (d < bd) {
          bd = d;
          best = p;
        }
      }
      return bd <= 12 ? best.spo2 : null;
    };

    attachScrubber(
      svg,
      { l: m.l, t: m.t, iw, ih },
      scrubSamples,
      (it) => xAt(it.rel),
      (it) => {
        const hv = findNearestHr(it.rel);
        return hv !== null ? yHr(hv) : m.t + ih * 0.5;
      },
      "var(--cyan)",
      (it, cx, cy) => {
        const clock = fmtRelMinToClock(it.rel);
        const stg = findStageAt(it.rel);
        const hv = findNearestHr(it.rel);
        const sv = findNearestSpo2(it.rel);
        const hrTxt = hv !== null ? `${hv} bpm` : "sin lectura";
        const spTxt = sv !== null ? `${sv} %` : "sin lectura cercana";
        readoutEl.textContent = `${night.date} · ${clock} · Fase: ${stg} · Pulso: ${hrTxt} · SpO₂: ${spTxt} · Respiración: null`;
        showTooltip(
          `${night.date} ${clock}\nFase: ${stg}\nPulso: ${hrTxt}\nSpO₂: ${spTxt}\nRespiración: sin dato exportado`,
          cx,
          cy
        );
      },
      () => {
        readoutEl.textContent = defaultReadout;
      }
    );

    multiBox.replaceChildren(svg);
  }

  // Medidores visuales de rangos (5 filas)
  // Medidores visuales de rangos (5 filas; fases PPG nunca disparan alerta roja)
  const antiOrthoEl = document.getElementById("sleep-anti-ortho");
  if (antiOrthoEl) antiOrthoEl.textContent = diag.anti_orthosomnia_note || "";

  const statusMap = {
    ok: { txt: "En rango", cls: "badge-ok" },
    low: { txt: "Bajo ref.", cls: "badge-warn" },
    warn: { txt: "Orientativo", cls: "badge-warn" },
    info: { txt: "Sobre ref.", cls: "badge-info" },
    high: { txt: "Sobre ref.", cls: "badge-info" },
  };
  const colorVar = {
    cyan: "var(--cyan)",
    indigo: "var(--indigo)",
    violet: "var(--violet)",
    sky: "var(--sky)",
    emerald: "var(--emerald)",
  };

  metersBox.replaceChildren(
    ...(night.meters || []).map((mt) => {
      const span = Math.max(0.1, mt.scale_max - mt.scale_min);
      const clampPct = (v) => Math.max(0, Math.min(100, ((v - mt.scale_min) / span) * 100));
      const refLeft = clampPct(mt.ref_min);
      const refWidth = Math.max(3, clampPct(mt.ref_max) - refLeft);
      const valPct = clampPct(mt.value);
      const st = statusMap[mt.status] || statusMap.ok;
      const badgeCls = st.cls;
      const dotCol = colorVar[mt.color] || "var(--cyan)";

      const refZone = el("div", { class: "meter-ref-zone" });
      refZone.style.left = `${refLeft}%`;
      refZone.style.width = `${refWidth}%`;

      const pin = el("div", { class: "meter-pin" });
      pin.style.left = `${valPct}%`;
      pin.style.backgroundColor = dotCol;
      pin.style.color = dotCol;

      return el("div", { class: "meter-row" }, [
        el("div", { class: "meter-top" }, [
          el("span", { class: "meter-title" }, [
            el("i", { class: `swatch sw-${mt.color}`, "aria-hidden": "true" }),
            mt.label,
          ]),
          el("span", { class: "meter-val" }, [
            mt.display,
            el("span", { class: `badge ${badgeCls}`, text: st.txt }),
          ]),
        ]),
        el("div", { class: "meter-track", role: "presentation" }, [refZone, pin]),
        el("div", { class: "meter-meta" }, [
          el("span", { text: `Ref.: ${mt.ref_label}` }),
          el("span", { text: `Escala ${mt.scale_min}–${mt.scale_max} ${mt.unit}` }),
        ]),
        el("p", { class: "meter-meaning", text: mt.meaning }),
      ]);
    })
  );
}

// -------------------- Curva de Pulso del Día (animada + scrubber en vivo) --------------------

function hrTimeLabel(aligned, errorMin) {
  if (aligned) return "Alineado 1:1";
  if (errorMin === null || errorMin === undefined) return "Hora desconocida";
  return errorMin <= 5 ? "Hora corregida" : `Hora aproximada (±${errorMin} min)`;
}

function renderDayHrChart(data) {
  const box = document.getElementById("chart-day-hr");
  const note = document.getElementById("chart-day-hr-note");
  const readout = document.getElementById("day-hr-readout");
  const alignBadge = document.getElementById("day-hr-align-badge");
  const details = data.watch_days_detail || {};
  const dayObj = details[state.selectedDay];

  if (!dayObj || !dayObj.hr_audit?.binned_5m?.length) {
    const bioDays = Object.keys(details).sort().map(fmtShortDate).join(", ");
    alignBadge.textContent = "Sin BioSync";
    alignBadge.className = "badge badge-info";
    readout.textContent = `${state.selectedDay} · Sin serie minuto a minuto`;
    emptyChart(
      box,
      `El ${state.selectedDay} no tiene snapshot de BioSync.${bioDays ? ` Usa ← / → arriba para ver: ${bioDays}.` : ""}`
    );
    note.textContent = "";
    return;
  }

  const hr = dayObj.hr_audit;
  const sl = dayObj.sleep;
  const pts = hr.binned_5m;

  alignBadge.textContent = hrTimeLabel(hr.aligned, hr.time_error_min);
  // El reloj omite minutos sin avisar: si la hora no se pudo fijar, se marca como aproximada.
  const approx = hr.aligned || (hr.time_error_min !== null && hr.time_error_min <= 5) ? "" : "≈";
  alignBadge.className = `badge ${hr.aligned ? "badge-ok" : "badge-warn"}`;
  const defaultReadout = `${state.selectedDay} · Desliza el puntero para leer cualquier bloque de 5 min`;
  readout.textContent = defaultReadout;

  const W = 560;
  const H = 235;
  const m = { t: 18, r: 16, b: 30, l: 42 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;

  const maxIdx = Math.max(pts[pts.length - 1].min_idx + 5, 60);
  const allVals = pts.flatMap((p) => [p.min, p.max]);
  const yMinVal = Math.max(35, Math.floor(Math.min(...allVals) - 6));
  const yMaxVal = Math.ceil(Math.max(...allVals) + 8);
  const xAt = (idx) => m.l + (idx / maxIdx) * iw;
  const yAt = (v) => m.t + ih - ((v - yMinVal) / Math.max(1, yMaxVal - yMinVal)) * ih;

  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "chart-svg",
    role: "img",
    "aria-label": `Curva de pulso diario del ${state.selectedDay}`,
  });

  if (sl && sl.start_rel_min !== null && sl.end_rel_min !== null) {
    const s0 = Math.max(0, sl.start_rel_min);
    const e0 = Math.min(maxIdx, sl.end_rel_min);
    if (e0 > s0) {
      svg.append(
        svgEl("rect", {
          x: xAt(s0),
          y: m.t,
          width: xAt(e0) - xAt(s0),
          height: ih,
          fill: "var(--indigo)",
          opacity: hr.aligned ? "0.18" : "0.09",
        })
      );
    }
  }

  for (let k = 0; k <= 4; k++) {
    const y = m.t + (k / 4) * ih;
    const val = Math.round(yMaxVal - (k / 4) * (yMaxVal - yMinVal));
    svg.append(
      svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${val}`),
      ])
    );
  }

  // Banda min-max
  const upper = pts.map((p) => `${xAt(p.min_idx).toFixed(1)},${yAt(p.max).toFixed(1)}`);
  const lower = [...pts].reverse().map((p) => `${xAt(p.min_idx).toFixed(1)},${yAt(p.min).toFixed(1)}`);
  svg.append(svgEl("polygon", { points: [...upper, ...lower].join(" "), fill: "var(--coral)", opacity: "0.15" }));

  // Curva suave + pulso animado viajero
  const coords = pts.map((p) => ({ x: xAt(p.min_idx), y: yAt(p.mean) }));
  const dPath = smoothPath(coords);
  const basePath = svgEl("path", { d: dPath, fill: "none", stroke: "var(--coral)", "stroke-width": "2" });
  const glowSweep = svgEl("path", {
    d: dPath,
    stroke: "#ffffff",
    "stroke-width": "2.4",
    opacity: "0.7",
    class: "svg-pulse-sweep",
  });
  svg.append(basePath, glowSweep);
  animateSvgPath(basePath, 650);

  for (let h = 0; h * 60 <= maxIdx; h += 3) {
    svg.append(
      svgEl("text", { x: xAt(h * 60), y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
        document.createTextNode(`${approx}${String(h).padStart(2, "0")}:00`),
      ])
    );
  }

  attachScrubber(
    svg,
    { l: m.l, t: m.t, iw, ih },
    pts,
    (p) => xAt(p.min_idx),
    (p) => yAt(p.mean),
    "var(--coral)",
    (p, cx, cy) => {
      const tLbl = `${approx}${fmtMinOfDay(p.min_idx)}`;
      const inSleep =
        sl && sl.start_rel_min !== null && p.min_idx >= sl.start_rel_min && p.min_idx <= sl.end_rel_min ? " · Sueño" : "";
      readout.textContent = `${state.selectedDay} · ${tLbl}${inSleep} → ${p.mean} bpm (mín ${p.min} / máx ${p.max})`;
      showTooltip(`${state.selectedDay} · ${tLbl}${inSleep}\nMedia 5m: ${p.mean} bpm\nRango: ${p.min}–${p.max} bpm`, cx, cy);
    },
    () => {
      readout.textContent = defaultReadout;
    }
  );

  box.replaceChildren(svg);
  const slHr = hr.sleep_hr
    ? `Dormido: media ${hr.sleep_hr.reliable_alignment ? "" : "≈"}${hr.sleep_hr.mean} bpm (mín ${hr.sleep_hr.min}, máx ${hr.sleep_hr.max})`
    : "";
  note.textContent = `${hr.len}/${hr.expected_min ?? "?"} min registrados${slHr ? ` · ${slHr}` : ""}`;
}

// -------------------- Curvas de Tendencias --------------------

function renderRecoveryChart(data) {
  const box = document.getElementById("chart-recovery");
  const note = document.getElementById("chart-recovery-note");
  const series = (data.daily_series || []).slice(-14);
  if (!series.length) {
    emptyChart(box, "Sin datos suficientes.");
    return;
  }

  const W = 560;
  const H = 235;
  const m = { t: 18, r: 44, b: 30, l: 42 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;
  const n = series.length;
  const xAt = (i) => m.l + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);

  const hrvs = series.map((d) => d.hrv_rmssd).filter((v) => v !== null);
  const rhrs = series.map((d) => d.rhr).filter((v) => v !== null);
  const loads = series.map((d) => d.training_load || 0);

  const hrvMin = hrvs.length ? Math.max(20, Math.floor(Math.min(...hrvs) - 10)) : 40;
  const hrvMax = hrvs.length ? Math.ceil(Math.max(...hrvs) + 10) : 110;
  const rhrMin = rhrs.length ? Math.max(35, Math.floor(Math.min(...rhrs) - 6)) : 45;
  const rhrMax = rhrs.length ? Math.ceil(Math.max(...rhrs) + 6) : 75;
  const loadMax = Math.max(30, ...loads);

  const yHrv = (v) => m.t + ih - ((v - hrvMin) / Math.max(1, hrvMax - hrvMin)) * ih;
  const yRhr = (v) => m.t + ih - ((v - rhrMin) / Math.max(1, rhrMax - rhrMin)) * ih;
  const hLoad = (v) => (v / loadMax) * (ih * 0.55);

  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "chart-svg",
    role: "img",
    "aria-label": "Gráfica de HRV, FC en reposo y carga diaria",
  });

  // Banda SWC de fondo si existe
  const autoAlgo = data.algorithm_audit?.algorithms?.find((a) => a.id === "autonomic");
  if (autoAlgo?.stats?.swc_lo_ms && autoAlgo?.stats?.swc_hi_ms) {
    const yT = yHrv(autoAlgo.stats.swc_hi_ms);
    const yB = yHrv(autoAlgo.stats.swc_lo_ms);
    svg.append(
      svgEl("rect", {
        x: m.l,
        y: yT,
        width: iw,
        height: Math.max(3, yB - yT),
        fill: "var(--cyan)",
        opacity: "0.11",
      })
    );
  }

  for (let k = 0; k <= 4; k++) {
    const y = m.t + (k / 4) * ih;
    svg.append(svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }));
    svg.append(
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${Math.round(hrvMax - (k / 4) * (hrvMax - hrvMin))}`),
      ]),
      svgEl("text", { x: W - m.r + 6, y: y + 4, "text-anchor": "start", class: "chart-axis-text" }, [
        document.createTextNode(`${Math.round(rhrMax - (k / 4) * (rhrMax - rhrMin))}`),
      ])
    );
  }

  // Línea guía vertical del día seleccionado
  const selIdx = series.findIndex((d) => d.date === state.selectedDay);
  if (selIdx >= 0) {
    svg.append(
      svgEl("line", {
        x1: xAt(selIdx),
        y1: m.t,
        x2: xAt(selIdx),
        y2: m.t + ih,
        stroke: "var(--violet)",
        "stroke-width": "1.4",
        "stroke-dasharray": "3 3",
      })
    );
  }

  const barW = Math.min(24, Math.max(8, iw / Math.max(n * 2.1, 1)));
  series.forEach((d, i) => {
    if (d.training_load > 0) {
      const bh = hLoad(d.training_load);
      const rect = svgEl("rect", {
        x: xAt(i) - barW / 2,
        y: m.t + ih - bh,
        width: barW,
        height: bh,
        rx: 3,
        fill: "var(--amber)",
        opacity: "0.28",
        class: "svg-bar-anim",
        delayMs: i * 35,
      });
      rect.addEventListener("click", () => setSelectedDay(d.date));
      bindHoverTooltip(rect, () => `${d.date}\nCarga diaria: ${d.training_load}\n(Clic para seleccionar día)`);
      svg.append(rect);
    }
  });

  const hrvCoords = series
    .map((d, i) => (d.hrv_rmssd !== null ? { x: xAt(i), y: yHrv(d.hrv_rmssd) } : null))
    .filter(Boolean);
  if (hrvCoords.length >= 2) {
    const p = svgEl("path", { d: smoothPath(hrvCoords), fill: "none", stroke: "var(--cyan)", "stroke-width": "2.5" });
    svg.append(p);
    animateSvgPath(p, 640);
  }

  const rhrCoords = series
    .map((d, i) => (d.rhr !== null ? { x: xAt(i), y: yRhr(d.rhr) } : null))
    .filter(Boolean);
  if (rhrCoords.length >= 2) {
    svg.append(
      svgEl("path", {
        d: smoothPath(rhrCoords),
        fill: "none",
        stroke: "var(--coral)",
        "stroke-width": "2.2",
        "stroke-dasharray": "5 3",
      })
    );
  }

  const stepX = n > 10 ? 2 : 1;
  series.forEach((d, i) => {
    const cx = xAt(i);
    if (i % stepX === 0 || i === n - 1) {
      svg.append(
        svgEl("text", { x: cx, y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode(fmtShortDate(d.date)),
        ])
      );
    }
    if (d.hrv_rmssd !== null) {
      const c = svgEl("circle", { cx, cy: yHrv(d.hrv_rmssd), r: 4.5, fill: "var(--cyan)", class: "svg-dot-anim" });
      c.addEventListener("click", () => setSelectedDay(d.date));
      bindHoverTooltip(c, () => `${d.date}\nHRV rMSSD: ${d.hrv_rmssd} ms (ln ${d.ln_hrv})\nrHR: ${d.rhr ?? "—"} bpm\nCarga: ${d.training_load}`);
      svg.append(c);
    }
    if (d.rhr !== null) {
      const c = svgEl("circle", { cx, cy: yRhr(d.rhr), r: 4.1, fill: "var(--coral)", class: "svg-dot-anim" });
      c.addEventListener("click", () => setSelectedDay(d.date));
      bindHoverTooltip(c, () => `${d.date}\nrHR: ${d.rhr} bpm\nHRV: ${d.hrv_rmssd ?? "—"} ms\nCarga: ${d.training_load}`);
      svg.append(c);
    }
  });

  box.replaceChildren(svg);
  note.textContent = `Eje izq.: HRV (${hrvMin}–${hrvMax} ms) · Eje der.: rHR (${rhrMin}–${rhrMax} bpm) · Línea morada: día seleccionado (${state.selectedDay}).`;
}

function renderSleepChart(data) {
  const box = document.getElementById("chart-sleep");
  const note = document.getElementById("chart-sleep-note");
  const series = (data.daily_series || []).slice(-14);
  if (!series.length) {
    emptyChart(box, "Sin datos de sueño.");
    return;
  }

  const W = 560;
  const H = 235;
  const m = { t: 18, r: 16, b: 30, l: 42 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;
  const n = series.length;
  const maxMin = Math.max(540, ...series.map((d) => d.sleep_total_min || 0)) + 30;
  const maxH = Math.ceil(maxMin / 120) * 2;
  const yMin = (mins) => m.t + ih - (mins / (maxH * 60)) * ih;

  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "chart-svg",
    role: "img",
    "aria-label": "Gráfica de horas de sueño y fases nocturnas",
  });

  for (let h = 0; h <= maxH; h += 2) {
    const y = yMin(h * 60);
    svg.append(
      svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${h}h`),
      ])
    );
  }

  svg.append(
    svgEl("line", {
      x1: m.l,
      y1: yMin(420),
      x2: W - m.r,
      y2: yMin(420),
      stroke: "var(--emerald)",
      class: "chart-ref-line",
    })
  );

  const slot = iw / n;
  const barW = Math.min(34, Math.max(10, slot * 0.62));
  const stepX = n > 10 ? 2 : 1;

  series.forEach((d, i) => {
    const cx = m.l + slot * i + slot / 2;
    const x = cx - barW / 2;
    if (d.date === state.selectedDay) {
      svg.append(
        svgEl("rect", {
          x: x - 4,
          y: m.t,
          width: barW + 8,
          height: ih,
          rx: 5,
          fill: "var(--violet)",
          opacity: "0.14",
        })
      );
    }
    if (i % stepX === 0 || i === n - 1) {
      svg.append(
        svgEl("text", { x: cx, y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
          document.createTextNode(fmtShortDate(d.date)),
        ])
      );
    }
    if (!d.sleep_net_min) return;

    const g = svgEl("g", { class: "svg-bar-anim", delayMs: i * 40 });
    const hasStages = d.deep_min !== null && d.rem_min !== null && d.light_min !== null;

    if (hasStages) {
      let acc = 0;
      for (const p of [
        { mins: d.deep_min, fill: "var(--indigo)" },
        { mins: d.rem_min, fill: "var(--violet)" },
        { mins: d.light_min, fill: "var(--sky)" },
      ]) {
        if (!p.mins) continue;
        g.append(
          svgEl("rect", {
            x,
            y: yMin(acc + p.mins),
            width: barW,
            height: Math.max(1, yMin(acc) - yMin(acc + p.mins)),
            fill: p.fill,
          })
        );
        acc += p.mins;
      }
    } else {
      g.append(
        svgEl("rect", {
          x,
          y: yMin(d.sleep_net_min),
          width: barW,
          height: Math.max(1, yMin(0) - yMin(d.sleep_net_min)),
          rx: 3,
          fill: "var(--slate)",
          opacity: "0.75",
        })
      );
    }
    g.addEventListener("click", () => setSelectedDay(d.date));
    bindHoverTooltip(
      g,
      () =>
        `${d.date}${d.sleep_start ? ` (${d.sleep_start}–${d.sleep_end})` : ""}\nSueño neto: ${fmtMin(d.sleep_net_min)}${d.nap_min ? ` + siesta ${fmtMin(d.nap_min)}` : ""} · Pts*: ${d.sleep_score ?? "—"}${
          hasStages ? `\nProfundo: ${d.deep_min}m · REM: ${d.rem_min}m · Ligero: ${d.light_min}m` : "\n(Solo total Intervals.icu)"
        }\n(Clic para seleccionar día)`
    );
    svg.append(g);
  });

  box.replaceChildren(svg);
  note.textContent = `Línea verde: referencia 7 h · Media 7 días hasta el ${fmtShortDate(state.selectedDay)}: ${fmtMin((data.rolling_7d_by_day || {})[state.selectedDay]?.sleep_avg_min)} · Clic en cualquier barra para navegar a ese día.`;
}

function renderSpo2Chart(data) {
  const box = document.getElementById("chart-spo2");
  const note = document.getElementById("chart-spo2-note");
  const readout = document.getElementById("spo2-readout");
  const pts = data.spo2_series || [];
  if (pts.length < 2) {
    emptyChart(box, "Aún no hay suficientes muestras de SpO₂.");
    return;
  }

  const defaultReadout = "Lecturas deduplicadas · desliza para inspeccionar hora y valor exacto";
  readout.textContent = defaultReadout;

  const W = 560;
  const H = 235;
  const m = { t: 18, r: 16, b: 30, l: 42 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;

  const tMin = pts[0].ts;
  const tMax = pts[pts.length - 1].ts;
  const yMinVal = Math.min(84, Math.min(...pts.map((p) => p.spo2)) - 2);
  const yMaxVal = 100;
  const xAt = (ts) => m.l + ((ts - tMin) / Math.max(1, tMax - tMin)) * iw;
  const yAt = (v) => m.t + ih - ((v - yMinVal) / Math.max(1, yMaxVal - yMinVal)) * ih;

  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart-svg", role: "img", "aria-label": "Serie temporal de SpO2" });

  for (const tick of [100, 94, 90, 85]) {
    if (tick < yMinVal) continue;
    const y = yAt(tick);
    svg.append(
      svgEl("line", {
        x1: m.l,
        y1: y,
        x2: W - m.r,
        y2: y,
        class: tick === 94 || tick === 90 ? "chart-ref-line" : "chart-grid-line",
        stroke: tick === 90 ? "var(--coral)" : tick === 94 ? "var(--amber)" : null,
      }),
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${tick}%`),
      ])
    );
  }

  let seg = [];
  const flushSeg = () => {
    if (seg.length >= 2) {
      const p = svgEl("path", { d: smoothPath(seg, 0.16), fill: "none", stroke: "var(--emerald)", "stroke-width": "1.7", opacity: "0.75" });
      svg.append(p);
      animateSvgPath(p, 560);
    }
    seg = [];
  };
  pts.forEach((p, idx) => {
    if (idx > 0 && p.ts - pts[idx - 1].ts > 5400) flushSeg();
    seg.push({ x: xAt(p.ts), y: yAt(p.spo2) });
  });
  flushSeg();

  pts.forEach((p) => {
    const color = p.spo2 < 90 ? "var(--coral)" : p.spo2 < 94 ? "var(--amber)" : "var(--emerald)";
    svg.append(svgEl("circle", { cx: xAt(p.ts), cy: yAt(p.spo2), r: p.spo2 < 90 ? 4.2 : p.spo2 < 94 ? 3.2 : 2.1, fill: color }));
  });

  for (let k = 0; k <= 3; k++) {
    const ts = tMin + (k / 3) * (tMax - tMin);
    const dt = new Date(ts * 1000);
    const lbl = `${String(dt.getDate()).padStart(2, "0")}/${String(dt.getMonth() + 1).padStart(2, "0")} ${String(dt.getHours()).padStart(2, "0")}h`;
    svg.append(
      svgEl("text", { x: xAt(ts), y: H - 8, "text-anchor": k === 0 ? "start" : k === 3 ? "end" : "middle", class: "chart-axis-text" }, [
        document.createTextNode(lbl),
      ])
    );
  }

  attachScrubber(
    svg,
    { l: m.l, t: m.t, iw, ih },
    pts,
    (p) => xAt(p.ts),
    (p) => yAt(p.spo2),
    "var(--emerald)",
    (p, cx, cy) => {
      readout.textContent = `${p.iso} → SpO₂ ${p.spo2} %`;
      showTooltip(`${p.iso}\nSpO₂: ${p.spo2} %`, cx, cy);
    },
    () => {
      readout.textContent = defaultReadout;
    }
  );

  box.replaceChildren(svg);
  const lt90 = pts.filter((p) => p.spo2 < 90).length;
  const lt94 = pts.filter((p) => p.spo2 < 94).length;
  note.textContent = `${pts.length} lecturas (${pts[0].iso} → ${pts[pts.length - 1].iso}) · <94 %: ${lt94} · <90 %: ${lt90}.`;
}

function renderStressPaiChart(data) {
  const box = document.getElementById("chart-stress-pai");
  const note = document.getElementById("chart-stress-pai-note");
  const series = (data.daily_series || []).slice(-10);
  if (!series.length) {
    emptyChart(box, "Sin datos de estrés ni PAI.");
    return;
  }

  const W = 560;
  const H = 225;
  const m = { t: 18, r: 16, b: 30, l: 38 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;
  const n = series.length;
  const maxVal = Math.max(60, ...series.map((d) => Math.max(d.stress_avg || 0, d.pai_daily || 0)));
  const yAt = (v) => m.t + ih - (v / maxVal) * ih;

  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart-svg", role: "img", "aria-label": "Estrés diario y PAI" });

  for (let k = 0; k <= 4; k++) {
    const y = m.t + (k / 4) * ih;
    svg.append(
      svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${Math.round(maxVal - (k / 4) * maxVal)}`),
      ])
    );
  }

  const slot = iw / n;
  const bw = Math.min(16, Math.max(6, slot * 0.34));
  series.forEach((d, i) => {
    const cx = m.l + slot * i + slot / 2;
    svg.append(
      svgEl("text", { x: cx, y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
        document.createTextNode(fmtShortDate(d.date)),
      ])
    );
    if (d.stress_avg) {
      const y = yAt(d.stress_avg);
      const r = svgEl("rect", {
        x: cx - bw - 1.5,
        y,
        width: bw,
        height: m.t + ih - y,
        rx: 2,
        fill: "var(--teal)",
        opacity: d.stress_valid_hours && d.stress_valid_hours < 16 ? "0.42" : "0.9",
        class: "svg-bar-anim",
        delayMs: i * 35,
      });
      r.addEventListener("click", () => setSelectedDay(d.date));
      bindHoverTooltip(r, () => `${d.date}\nEstrés*: ${d.stress_avg}\nHoras válidas: ${d.stress_valid_hours ?? "?"}/24 h`);
      svg.append(r);
    }
    if (d.pai_daily) {
      const y = yAt(d.pai_daily);
      const r = svgEl("rect", {
        x: cx + 1.5,
        y,
        width: bw,
        height: m.t + ih - y,
        rx: 2,
        fill: "var(--amber)",
        class: "svg-bar-anim",
        delayMs: i * 35 + 55,
      });
      r.addEventListener("click", () => setSelectedDay(d.date));
      bindHoverTooltip(r, () => `${d.date}\nPAI ganado*: +${d.pai_daily}`);
      svg.append(r);
    }
  });

  box.replaceChildren(svg);
  note.textContent = `Barras semitransparentes = <16 h válidas (sesgo MNAR). PAI 7d acumulado: ${data.device?.pai_total ?? "—"}*.`;
}

// -------------------- Entrenamientos: Navegador + Curva ~1 Hz + Banister --------------------

function getAlgoActivityMap() {
  const loadAlgo = state.overview?.algorithm_audit?.algorithms?.find((a) => a.id === "load");
  const map = new Map();
  for (const item of loadAlgo?.activities || []) map.set(item.id, item);
  return map;
}

const ARTIFACT_LABELS = {
  sleep_overlap_phantom: "grabada mientras dormías",
  walk_paused_artifact: "quedó grabando en pausa",
  accidental_start: "inicio accidental",
};

function activityTypeLabel(act) {
  if (act.cross_type === "VirtualWalk") return "caminata en banda";
  if (act.walk_like) return "caminata";
  return "";
}

function renderWorkoutsSection(data) {
  const tbody = document.getElementById("workouts-tbody");
  const sel = document.getElementById("activity-select");
  const prevBtn = document.getElementById("btn-act-prev");
  const nextBtn = document.getElementById("btn-act-next");
  const acts = data.activities || [];
  const algoMap = getAlgoActivityMap();

  if (!acts.length) {
    sel.replaceChildren();
    tbody.replaceChildren(el("tr", {}, [el("td", { colspan: 6, text: "Sin entrenamientos registrados." })]));
    return;
  }

  if (!state.selectedActivityId || !acts.some((a) => a.id === state.selectedActivityId)) {
    state.selectedActivityId = acts[0].id;
  }

  sel.replaceChildren(
    ...acts.map((a) =>
      el("option", {
        value: a.id,
        text: `${a.date} ${a.time_hhmm} · ${a.name}`,
        selected: a.id === state.selectedActivityId ? "selected" : null,
      })
    )
  );
  sel.value = state.selectedActivityId;

  // acts[0] es el mas reciente, acts[last] es el mas antiguo
  const idx = acts.findIndex((a) => a.id === state.selectedActivityId);
  nextBtn.disabled = idx <= 0;
  prevBtn.disabled = idx < 0 || idx >= acts.length - 1;

  tbody.replaceChildren(
    ...acts.map((a) => {
      const selected = a.id === state.selectedActivityId;
      const cmp = algoMap.get(a.id);
      const trimpVal = cmp ? (state.banisterCoef === "f" ? cmp.banister_real_f : cmp.banister_real_m) : a.load;
      const btn = el("button", {
        type: "button",
        class: "row-btn",
        text: `${a.name}`,
        title: a.name,
        "aria-pressed": selected ? "true" : "false",
        onclick: () => selectActivity(a.id),
      });
      const note = a.artifact
        ? `No cuenta: ${ARTIFACT_LABELS[a.artifact] || "grabación inválida"}`
        : activityTypeLabel(a);
      return el("tr", { class: selected ? "is-selected" : null }, [
        el("th", { scope: "row", text: `${fmtShortDate(a.date)} ${a.time_hhmm}` }),
        el("td", {}, [el("div", {}, [btn, note ? el("span", { class: "obs-muted act-note", text: note }) : null])]),
        el("td", { text: fmtSec(a.duration_s) }),
        el("td", { text: a.distance_m >= 50 ? `${(a.distance_m / 1000).toFixed(2)} km` : "—" }),
        el("td", { text: `${a.hr_avg ?? "—"} / ${a.hr_max ?? "—"}` }),
        el("td", { text: a.artifact ? "—" : `${trimpVal}` }),
      ]);
    })
  );
}

async function selectActivity(activityId) {
  state.selectedActivityId = activityId;
  if (state.overview) renderWorkoutsSection(state.overview);
  try {
    const resp = await fetch(`/api/activity/${encodeURIComponent(activityId)}`, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    state.selectedActivityDetail = await resp.json();
    renderActivityInspector(state.selectedActivityDetail);
  } catch (err) {
    emptyChart(document.getElementById("chart-activity"), `No se pudo cargar la sesión (${err.message}).`);
  }
}

function renderActivityInspector(act) {
  const title = document.getElementById("act-detail-title");
  const sub = document.getElementById("act-detail-sub");
  const metrics = document.getElementById("act-detail-metrics");
  const box = document.getElementById("chart-activity");
  const buckets = document.getElementById("act-detail-buckets");

  if (!act) {
    emptyChart(box, "Selecciona una sesión.");
    return;
  }

  const cmp = getAlgoActivityMap().get(act.id);
  const listed = (state.overview?.activities || []).find((a) => a.id === act.id) || act;
  title.textContent = `${act.name} (${activityTypeLabel(listed) || act.type})`;
  const defaultSub = `${act.start_local.replace("T", " ")} · ${fmtSec(act.duration_s)}${
    act.distance_m >= 50 ? ` · ${(act.distance_m / 1000).toFixed(2)} km (${fmtPace(act.pace_s_km)})` : ""
  }`;
  sub.textContent = listed.artifact
    ? `${defaultSub} · No cuenta: ${ARTIFACT_LABELS[listed.artifact] || "grabación inválida"}`
    : defaultSub;

  const driftTxt = act.drift
    ? `${act.drift.first_half_hr} → ${act.drift.second_half_hr} bpm (${act.drift.delta_hr >= 0 ? "+" : ""}${act.drift.delta_hr})`
    : "—";
  const banVal = cmp ? (state.banisterCoef === "f" ? cmp.banister_real_f : cmp.banister_real_m) : null;

  const metricNodes = [
    el("span", {}, [el("strong", { text: "FC med/máx: " }), `${act.hr_avg ?? "—"} / ${act.hr_max ?? "—"} bpm`]),
    el("span", {}, [el("strong", { text: "Deriva: " }), driftTxt]),
    banVal !== null
      ? el("span", {}, [
          el("strong", { text: "Banister cal.: " }),
          `${banVal} (${fmtWatchBias(cmp.watch_bias_pct, cmp.watch_bias_hi_pct)})`,
        ])
      : null,
    cmp?.pahr
      ? el("span", {}, [
          el("strong", { text: "Pa:Hr: " }),
          cmp.pahr.pahr_pct !== null && cmp.pahr.pahr_pct !== undefined
            ? `${cmp.pahr.pahr_pct >= 0 ? "+" : ""}${cmp.pahr.pahr_pct} %`
            : "N/A (<15 min)",
        ])
      : null,
    el("span", {}, [el("strong", { text: "Calorías: " }), `${act.calories ?? "—"} kcal`]),
  ];
  // replaceChildren(null) escribe el texto "null"; se quitan los bloques que no aplican.
  metrics.replaceChildren(...metricNodes.filter(Boolean));

  const pts = (act.points || []).filter((p) => p.hr !== null);
  if (pts.length < 2) {
    emptyChart(box, "Esta actividad no tiene serie de pulso guardada.");
    buckets.replaceChildren();
    return;
  }

  const W = 580;
  const H = 235;
  const m = { t: 18, r: 58, b: 30, l: 42 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;

  const tMax = Math.max(pts[pts.length - 1].t, 1);
  const hrVals = pts.map((p) => p.hr);
  const yMin = Math.max(50, Math.floor(Math.min(...hrVals) - 8));
  const yMax = Math.ceil(Math.max(...hrVals, act.hr_max || 0) + 6);
  const xAt = (t) => m.l + (t / tMax) * iw;
  const yAt = (v) => m.t + ih - ((v - yMin) / Math.max(1, yMax - yMin)) * ih;

  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart-svg", role: "img", "aria-label": `Curva de FC de ${act.name}` });

  for (let k = 0; k <= 4; k++) {
    const y = m.t + (k / 4) * ih;
    svg.append(
      svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${Math.round(yMax - (k / 4) * (yMax - yMin))}`),
      ])
    );
  }

  const cadPts = pts.filter((p) => p.cad_spm !== null && p.cad_spm > 0);
  if (state.showCadence && cadPts.length >= 2) {
    const cMax = Math.max(180, Math.ceil(Math.max(...cadPts.map((p) => p.cad_spm))));
    const yCad = (v) => m.t + ih - (v / cMax) * ih;
    svg.append(
      svgEl("path", {
        d: smoothPath(cadPts.map((p) => ({ x: xAt(p.t), y: yCad(p.cad_spm) })), 0.16),
        fill: "none",
        stroke: "var(--teal)",
        "stroke-width": "1.5",
        opacity: "0.55",
      }),
      svgEl("text", { x: W - m.r + 6, y: m.t + 6, "text-anchor": "start", class: "chart-axis-text" }, [
        document.createTextNode(`${cMax} spm`),
      ])
    );
  }

  const hrCoords = pts.map((p) => ({ x: xAt(p.t), y: yAt(p.hr) }));
  const dPath = smoothPath(hrCoords, 0.18);
  const areaD = `${dPath} L ${hrCoords[hrCoords.length - 1].x.toFixed(1)} ${(m.t + ih).toFixed(1)} L ${hrCoords[0].x.toFixed(1)} ${(m.t + ih).toFixed(1)} Z`;
  const hrLine = svgEl("path", { d: dPath, fill: "none", stroke: "var(--coral)", "stroke-width": "2.3" });
  const pulseSweep = svgEl("path", { d: dPath, stroke: "#ffffff", "stroke-width": "2.4", opacity: "0.72", class: "svg-pulse-sweep" });
  svg.append(svgEl("path", { d: areaD, fill: "var(--coral)", opacity: "0.14" }), hrLine, pulseSweep);
  animateSvgPath(hrLine, 680);

  for (let k = 0; k <= 4; k++) {
    const t = Math.round((k / 4) * tMax);
    svg.append(
      svgEl("text", { x: xAt(t), y: H - 8, "text-anchor": "middle", class: "chart-axis-text" }, [
        document.createTextNode(`${Math.round(t / 60)}m`),
      ])
    );
  }

  attachScrubber(
    svg,
    { l: m.l, t: m.t, iw, ih },
    pts,
    (p) => xAt(p.t),
    (p) => yAt(p.hr),
    "var(--coral)",
    (p, cx, cy) => {
      sub.textContent = `Min ${fmtSec(p.t)} → FC ${p.hr} bpm${p.cad_spm ? ` · ${p.cad_spm} spm` : ""}${p.vel ? ` · ${p.vel} m/s` : ""}`;
      showTooltip(
        `Min ${fmtSec(p.t)}\nFC: ${p.hr} bpm (pico ${p.hr_max ?? p.hr})${p.cad_spm ? `\nCadencia: ${p.cad_spm} spm` : ""}${
          p.vel ? `\nVelocidad: ${p.vel} m/s` : ""
        }`,
        cx,
        cy
      );
    },
    () => {
      sub.textContent = defaultSub;
    }
  );

  box.replaceChildren(svg);
  buckets.replaceChildren(
    ...(act.hr_buckets || []).map((b) =>
      el("div", { class: "bucket-pill" }, [
        el("span", { class: "muted", text: `${b.label} bpm` }),
        el("strong", { text: `${b.pct} %` }),
        el("span", { class: "muted", text: fmtSec(b.seconds) }),
      ])
    )
  );
}

// -------------------- Curva subjetiva del Diario + Formulario --------------------

function renderJournalCurve(data) {
  const box = document.getElementById("chart-journal");
  const rows = (data.daily_series || []).filter(
    (d) => d.journal && (d.journal.morning_feel !== null || d.journal.rpe !== null)
  );
  if (!rows.length) {
    emptyChart(
      box,
      "Aún no hay entradas en el diario. Guarda tu sensación al despertar (1–10) o RPE abajo para ver la curva subjetiva aquí."
    );
    return;
  }

  const W = 520;
  const H = 148;
  const m = { t: 14, r: 16, b: 26, l: 34 };
  const iw = W - m.l - m.r;
  const ih = H - m.t - m.b;
  const n = rows.length;
  const xAt = (i) => m.l + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
  const yAt = (v) => m.t + ih - ((v - 1) / 9) * ih;

  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart-svg", role: "img", "aria-label": "Curva subjetiva del diario" });

  for (const tick of [10, 7, 4, 1]) {
    const y = yAt(tick);
    svg.append(
      svgEl("line", { x1: m.l, y1: y, x2: W - m.r, y2: y, class: "chart-grid-line" }),
      svgEl("text", { x: m.l - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, [
        document.createTextNode(`${tick}`),
      ])
    );
  }

  const feelCoords = rows.map((d, i) => (d.journal.morning_feel ? { x: xAt(i), y: yAt(d.journal.morning_feel) } : null)).filter(Boolean);
  const rpeCoords = rows.map((d, i) => (d.journal.rpe ? { x: xAt(i), y: yAt(d.journal.rpe) } : null)).filter(Boolean);
  if (feelCoords.length >= 2) {
    const p = svgEl("path", { d: smoothPath(feelCoords), fill: "none", stroke: "var(--emerald)", "stroke-width": "2.3" });
    svg.append(p);
    animateSvgPath(p, 520);
  }
  if (rpeCoords.length >= 2) {
    const p = svgEl("path", { d: smoothPath(rpeCoords), fill: "none", stroke: "var(--coral)", "stroke-width": "2.1", "stroke-dasharray": "4 3" });
    svg.append(p);
  }

  rows.forEach((d, i) => {
    const cx = xAt(i);
    svg.append(
      svgEl("text", { x: cx, y: H - 6, "text-anchor": "middle", class: "chart-axis-text" }, [
        document.createTextNode(fmtShortDate(d.date)),
      ])
    );
    if (d.journal.morning_feel) {
      const c = svgEl("circle", { cx, cy: yAt(d.journal.morning_feel), r: 4.5, fill: "var(--emerald)", class: "svg-dot-anim" });
      c.addEventListener("click", () => setSelectedDay(d.date));
      bindHoverTooltip(c, () => `${d.date}\nÁnimo despertar: ${d.journal.morning_feel}/10\nRPE: ${d.journal.rpe ?? "—"}/10\n${d.journal.preworkout || ""}`);
      svg.append(c);
    }
    if (d.journal.rpe) {
      const c = svgEl("circle", { cx, cy: yAt(d.journal.rpe), r: 4.1, fill: "var(--coral)", class: "svg-dot-anim" });
      c.addEventListener("click", () => setSelectedDay(d.date));
      bindHoverTooltip(c, () => `${d.date}\nRPE entreno: ${d.journal.rpe}/10\nÁnimo: ${d.journal.morning_feel ?? "—"}/10`);
      svg.append(c);
    }
  });

  box.replaceChildren(svg);
}

// Las opciones llegan del servidor. Si no las envía, el campo sigue oculto y no se manda nada que se pierda.
function ensureSymptomFields(data) {
  const field = document.getElementById("j-symptoms");
  const box = document.getElementById("j-symptoms-options");
  if (!field || !box || !data.symptom_options || box.childElementCount) return;
  const option = (value, label, cls) =>
    el("label", { class: cls || null }, [el("input", { type: "checkbox", name: "symptom", value }), el("span", { text: label })]);
  box.replaceChildren(
    ...data.symptom_options.map((o) => option(o.key, o.label)),
    option("none", "No tengo síntomas", "symptom-none")
  );
  // "No tengo síntomas" y cualquier síntoma se excluyen.
  box.addEventListener("change", (ev) => {
    if (!ev.target.checked) return;
    const isNone = ev.target.value === "none";
    box.querySelectorAll("input").forEach((i) => {
      if (i !== ev.target && (isNone || i.value === "none")) i.checked = false;
    });
  });
  field.hidden = false;
  populateSymptoms(document.getElementById("journal-form").elements.date.value || state.selectedDay);
}

function populateSymptoms(dateStr) {
  const saved = state.overview?.journal?.[dateStr]?.symptoms;
  document.querySelectorAll("#j-symptoms-options input").forEach((i) => {
    i.checked = Array.isArray(saved) && (i.value === "none" ? saved.length === 0 : saved.includes(i.value));
  });
  if (state.journalShown) state.journalShown.symptoms = JSON.stringify(readSymptoms());
}

// null: sin respuesta (lo activo sigue activo). []: ya no hay síntomas.
function readSymptoms() {
  const picked = [...document.querySelectorAll("#j-symptoms-options input:checked")].map((i) => i.value);
  if (!picked.length) return null;
  return picked.filter((v) => v !== "none");
}

const JOURNAL_FIELDS = [
  "preworkout", "preworkout_time", "morning_feel", "rpe", "kcal_intake", "protein_g", "water_l", "last_meal_time", "notes",
];

function readJournalForm(form) {
  const values = Object.fromEntries(JOURNAL_FIELDS.map((k) => [k, form.elements[k].value]));
  return { ...values, symptoms: JSON.stringify(readSymptoms()) };
}

// Trae lo guardado desde otro formulario o pestaña, sin tocar los campos que se estén editando.
// Sin esto, guardar el Diario pisaría con valores viejos lo que cambió el registro rápido.
function syncJournalForm() {
  const form = document.getElementById("journal-form");
  const shown = state.journalShown;
  if (!form || !shown) return;
  const dateStr = form.elements.date.value;
  const entry = state.overview?.journal?.[dateStr];
  const current = readJournalForm(form);
  JOURNAL_FIELDS.forEach((k) => {
    if (current[k] !== shown[k]) return;
    form.elements[k].value = entry?.[k] ?? "";
    shown[k] = form.elements[k].value;
  });
  if (current.symptoms === shown.symptoms) populateSymptoms(dateStr);
}

function hasUnsavedJournal() {
  const form = document.getElementById("journal-form");
  const shown = state.journalShown;
  if (!form || !shown) return false;
  const current = readJournalForm(form);
  return Object.keys(shown).some((k) => current[k] !== shown[k]);
}

function populateJournalForm(dateStr) {
  const form = document.getElementById("journal-form");
  if (!form) return;
  const entry = state.overview?.journal?.[dateStr] || null;
  form.elements.date.value = dateStr;
  JOURNAL_FIELDS.forEach((k) => {
    form.elements[k].value = entry?.[k] ?? "";
  });
  populateSymptoms(dateStr);
  state.journalShown = readJournalForm(form);
  const st = document.getElementById("journal-status");
  if (st) {
    st.textContent = entry ? `Registro cargado (${dateStr})` : "";
    st.classList.remove("is-error");
  }
}

function initJournalForm() {
  const form = document.getElementById("journal-form");
  const statusEl = document.getElementById("journal-status");
  const saveBtn = document.getElementById("btn-save-journal");
  initAccessibleFormValidation(form);
  document.getElementById("btn-open-symptoms")?.addEventListener("click", () => {
    activateMainTab("main-panel-audit");
    document.getElementById("j-symptoms").scrollIntoView({ block: "center" });
    document.querySelector("#j-symptoms-options input")?.focus({ preventScroll: true });
  });

  // El Diario no admite días que no han llegado. El formato sueco es AAAA-MM-DD.
  const limitDate = () => {
    form.elements.date.max = new Date().toLocaleDateString("sv-SE");
  };
  form.elements.date.addEventListener("focus", limitDate);
  form.elements.date.addEventListener("change", () => {
    limitDate();
    if (form.elements.date.value && form.elements.date.validity.valid) setSelectedDay(form.elements.date.value);
  });

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    limitDate();
    if (!form.reportValidity()) {
      form.querySelector(":invalid")?.focus();
      return;
    }

    saveBtn.disabled = true;
    statusEl.textContent = "Guardando…";
    statusEl.classList.remove("is-error");

    const prevEntry = (state.overview?.journal || {})[form.elements.date.value] || {};
    const payload = {
      date: form.elements.date.value,
      preworkout: form.elements.preworkout.value.trim(),
      preworkout_time: form.elements.preworkout_time.value.trim(),
      morning_feel: form.elements.morning_feel.value === "" ? null : Number(form.elements.morning_feel.value),
      rpe: form.elements.rpe.value === "" ? null : Number(form.elements.rpe.value),
      kcal_intake: form.elements.kcal_intake?.value === "" ? null : Number(form.elements.kcal_intake?.value),
      protein_g: form.elements.protein_g?.value === "" ? null : Number(form.elements.protein_g?.value),
      water_l: form.elements.water_l?.value === "" ? null : Number(form.elements.water_l?.value),
      last_meal_time: (form.elements.last_meal_time?.value || "").trim(),
      creatine_taken: prevEntry.creatine_taken ?? null,
      notes: form.elements.notes.value.trim(),
    };
    if (state.overview?.symptom_options) payload.symptoms = readSymptoms();
    const sent = readJournalForm(form);

    try {
      const resp = await fetch("/api/journal", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
        body: JSON.stringify(payload),
      });
      const res = await resp.json();
      if (!resp.ok || !res.ok) throw new Error(res.error || `HTTP ${resp.status}`);
      state.journalShown = sent;
      statusEl.textContent = `Guardado (${res.date})`;
      showToast(`Diario actualizado para ${res.date}.`);
      await loadOverview(false);
    } catch (err) {
      statusEl.textContent = `Error: ${err.message}`;
      statusEl.classList.add("is-error");
    } finally {
      saveBtn.disabled = false;
    }
  });
}

// -------------------- Tabla completa día a día --------------------

function renderDailyTable(data) {
  const tbody = document.getElementById("daily-tbody");
  const rows = [...(data.daily_series || [])].reverse();
  if (!rows.length) {
    tbody.replaceChildren(el("tr", {}, [el("td", { colspan: 11, text: "Sin registros." })]));
    return;
  }

  tbody.replaceChildren(
    ...rows.map((d) => {
      const selected = d.date === state.selectedDay;
      const sp = d.spo2_sleep;
      const spTxt = sp ? `${sp.min}% (${sp.lt90 > 0 ? `${sp.lt90}<90` : "ok"})` : "—";
      const j = d.journal;
      const jParts = [];
      if (j?.morning_feel) jParts.push(`Ánimo ${j.morning_feel}/10`);
      if (j?.rpe) jParts.push(`RPE ${j.rpe}/10`);
      if (j?.preworkout) jParts.push(`${j.preworkout}${j.preworkout_time ? ` (${j.preworkout_time})` : ""}`);
      if (j?.notes) jParts.push(j.notes);

      const dateBtn = el("button", {
        type: "button",
        class: "row-btn",
        text: d.date,
        title: "Inspeccionar este día en todo el panel",
        onclick: () => setSelectedDay(d.date),
      });

      return el("tr", { class: selected ? "is-selected" : null }, [
        el("th", { scope: "row" }, [dateBtn]),
        el("td", { text: d.sleep_net_min ? `${fmtMin(d.sleep_net_min)}${d.nap_min ? ` + ${fmtMin(d.nap_min)} siesta` : ""}` : "—" }),
        el("td", { text: d.sleep_score !== null ? `${d.sleep_score}` : "—" }),
        el("td", { text: d.rhr !== null ? `${d.rhr}` : "—" }),
        el("td", { text: d.hrv_rmssd !== null ? `${d.hrv_rmssd}` : "—" }),
        el("td", { text: spTxt }),
        el("td", { text: d.stress_avg !== null ? `${d.stress_avg} (${d.stress_valid_hours ?? "?"}h)` : "—" }),
        el("td", { text: d.training_load > 0 ? `${d.training_load}` : "0" }),
        el("td", { text: d.steps !== null ? d.steps.toLocaleString("es-CO") : "—" }),
      ]);
    })
  );
}

// -------------------- Paquete Markdown sin GPS para auditoría externa --------------------

async function exportAgentBrief(btn) {
  if (btn) btn.disabled = true;
  try {
    const resp = await fetch("/api/agent-brief", {
      method: "POST",
      headers: { "X-CSRF-Token": CSRF_TOKEN },
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) throw new Error(res.error || `HTTP ${resp.status}`);
    let copied = false;
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(res.markdown);
        copied = true;
      } catch (_err) {
        copied = false;
      }
    }
    showToast(
      copied
        ? "Paquete biométrico sin GPS copiado al portapapeles y guardado en data/latest_brief.md."
        : "Paquete biométrico sin GPS guardado en data/latest_brief.md.",
      5500
    );
  } catch (err) {
    showToast(`No se pudo generar el paquete: ${err.message}`, 5000);
  } finally {
    if (btn) btn.disabled = false;
  }
}

// -------------------- Carga principal + SSE en vivo --------------------

async function loadOverview(isAutoUpdate = false) {
  try {
    const resp = await fetch("/api/overview", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const firstLoad = state.overview === null;
    state.overview = data;

    // Al cambiar de día la página pasa a hoy, salvo que se esté mirando otro día o escribiendo en un formulario.
    const dayBefore = state.selectedDay;
    if (state.followToday && data.daily_series?.length && !(dayBefore && isEditingForm())) {
      state.selectedDay = data.today;
      // Con el foco dentro, el registro rápido no se refresca y guardaría lo de ayer en hoy.
      if (dayBefore && dayBefore !== data.today) document.activeElement?.blur?.();
    }

    renderSyncStrip(data);
    renderDayNavigator(data);
    renderExecutiveVerdict(data);
    renderSourcesFeedback(data);
    renderEnergyAndLoad(data);
    renderKpis(data);
    renderCrossAnalysis(data);
    renderSleepDeepSection(data);
    renderDayHrChart(data);
    renderSleepChart(data);
    renderSpo2Chart(data);
    renderWorkoutsCross(data);
    renderWorkoutsSection(data);
    renderAlgorithmLab(data);
    renderRecoveryChart(data);
    renderStressPaiChart(data);
    renderContrastSection(data);
    renderJournalCurve(data);
    renderDailyTable(data);
    ensureSymptomFields(data);
    if (!firstLoad) {
      const untouched = !hasUnsavedJournal();
      syncJournalForm();
      if (untouched && dayBefore && dayBefore !== state.selectedDay) populateJournalForm(state.selectedDay);
    }

    if (firstLoad) {
      populateJournalForm(state.selectedDay || data.today);
      if (state.selectedActivityId) await selectActivity(state.selectedActivityId);
    } else if (state.selectedActivityId) {
      await selectActivity(state.selectedActivityId);
    }

    if (isAutoUpdate) {
      showToast("Nuevos datos biométricos o auditoría detectados y actualizados en vivo.");
    }
  } catch (err) {
    showToast(`No se pudieron cargar los datos: ${err.message}`);
  }
}

// El foco puede quedarse en un campo toda la noche: solo cuenta como edición si se escribió hace poco.
function isEditingForm() {
  return Boolean(document.activeElement?.closest?.("form")) && Date.now() - state.lastFormInput < 600000;
}

// Una página abierta desde ayer no debe seguir mostrando el consejo de ayer como si fuera el de hoy.
function rollToToday() {
  if (!state.overview || document.hidden || isEditingForm()) return;
  const today = new Date().toLocaleDateString("sv-SE");
  const behind = state.followToday && state.selectedDay && state.selectedDay !== state.overview.today;
  if (state.overview.today !== today || behind) loadOverview();
}

function initDayRollover() {
  document.addEventListener("input", (ev) => {
    if (ev.target.closest?.("form")) state.lastFormInput = Date.now();
  });
  setInterval(rollToToday, 60000);
  document.addEventListener("visibilitychange", rollToToday);
}

function initLiveEvents() {
  const pill = document.getElementById("live-pill");
  const text = document.getElementById("live-pill-text");
  let sseErrors = 0;
  const es = new EventSource("/api/events");

  es.addEventListener("ready", () => {
    sseErrors = 0;
    if (pill) pill.className = "obs-live-dot";
    if (text) text.textContent = "En vivo";
  });

  es.addEventListener("update", () => {
    sseErrors = 0;
    if (pill) pill.className = "obs-live-dot";
    if (text) text.textContent = "En vivo";
    loadOverview(true);
  });

  es.addEventListener("error", () => {
    sseErrors += 1;
    if (sseErrors >= 5) {
      es.close();
      if (pill) pill.className = "obs-live-dot is-error";
      if (text) text.textContent = "Desconectado";
      return;
    }
    if (pill) pill.className = "obs-live-dot is-warn";
    if (text) text.textContent = "Reconectando…";
  });
}

function initControls() {
  // Accesos rápidos del Hero Performance Obsidian
  document.getElementById("btn-jump-trote")?.addEventListener("click", () => {
    const dayActs = (state.overview?.activities || []).filter((a) => a.date === state.selectedDay && !a.artifact);
    const mainDayAct = dayActs.sort((a, b) => (b.duration_s || 0) - (a.duration_s || 0))[0];
    const rf = state.overview?.cross_analysis?.running_focus;
    activateMainTab("main-panel-workouts", false);
    const targetId = mainDayAct?.id || rf?.activity_id;
    if (targetId) selectActivity(targetId);
  });
  document.getElementById("btn-jump-night")?.addEventListener("click", () => {
    activateMainTab("main-panel-sleep", false);
  });

  // Navegación global de días
  document.getElementById("global-day-select")?.addEventListener("change", (ev) => {
    setSelectedDay(ev.target.value);
  });

  document.getElementById("btn-day-prev")?.addEventListener("click", () => {
    const series = state.overview?.daily_series || [];
    const idx = series.findIndex((d) => d.date === state.selectedDay);
    if (idx > 0) setSelectedDay(series[idx - 1].date);
  });

  document.getElementById("btn-day-next")?.addEventListener("click", () => {
    const series = state.overview?.daily_series || [];
    const idx = series.findIndex((d) => d.date === state.selectedDay);
    if (idx >= 0 && idx < series.length - 1) setSelectedDay(series[idx + 1].date);
  });

  // Navegación de ejercicios
  document.getElementById("activity-select")?.addEventListener("change", (ev) => {
    selectActivity(ev.target.value);
  });

  document.getElementById("btn-act-prev")?.addEventListener("click", () => {
    const acts = state.overview?.activities || [];
    const idx = acts.findIndex((a) => a.id === state.selectedActivityId);
    if (idx >= 0 && idx < acts.length - 1) selectActivity(acts[idx + 1].id);
  });

  document.getElementById("btn-act-next")?.addEventListener("click", () => {
    const acts = state.overview?.activities || [];
    const idx = acts.findIndex((a) => a.id === state.selectedActivityId);
    if (idx > 0) selectActivity(acts[idx - 1].id);
  });

  document.getElementById("toggle-act-cadence")?.addEventListener("change", (ev) => {
    state.showCadence = ev.target.checked;
    if (state.selectedActivityDetail) renderActivityInspector(state.selectedActivityDetail);
  });

  // Calibración Banister en el Laboratorio de Algoritmos
  document.getElementById("banister-coef-select")?.addEventListener("change", (ev) => {
    state.banisterCoef = ev.target.value === "f" ? "f" : "m";
    if (state.overview) {
      renderAlgorithmLab(state.overview);
      renderWorkoutsSection(state.overview);
      if (state.selectedActivityDetail) renderActivityInspector(state.selectedActivityDetail);
    }
  });

  document.getElementById("toggle-compare-watch-cfg")?.addEventListener("change", (ev) => {
    state.compareWatchCfg = ev.target.checked;
    if (state.overview) renderAlgorithmLab(state.overview);
  });

  // Capas de la gráfica nocturna multimodal (Fases / Pulso / SpO2)
  document.getElementById("toggle-night-stages")?.addEventListener("change", (ev) => {
    state.nightShowStages = ev.target.checked;
    if (state.overview) renderSleepDeepSection(state.overview);
  });
  document.getElementById("toggle-night-hr")?.addEventListener("change", (ev) => {
    state.nightShowHr = ev.target.checked;
    if (state.overview) renderSleepDeepSection(state.overview);
  });
  document.getElementById("toggle-night-spo2")?.addEventListener("change", (ev) => {
    state.nightShowSpo2 = ev.target.checked;
    if (state.overview) renderSleepDeepSection(state.overview);
  });

  // Exportar paquete Markdown sin GPS
  const briefBtn = document.getElementById("btn-agent-brief");
  briefBtn?.addEventListener("click", () => exportAgentBrief(briefBtn));

  // Botón "Sincronizar": baja lo nuevo de Intervals.icu
  const syncBtn = document.getElementById("btn-sync-intervals");
  syncBtn?.addEventListener("click", async () => {
    syncBtn.disabled = true;
    const orig = syncBtn.textContent;
    syncBtn.textContent = "Sincronizando…";
    try {
      const resp = await fetch("/api/sync-intervals", {
        method: "POST",
        headers: { "X-CSRF-Token": CSRF_TOKEN },
      });
      const res = await resp.json();
      if (!resp.ok || !res.ok) throw new Error(res.message || res.error || `HTTP ${resp.status}`);
      showToast(res.message || "Intervals.icu actualizado.");
      await loadOverview(false);
    } catch (err) {
      showToast(`Error Intervals.icu: ${err.message}`, 6000);
    } finally {
      syncBtn.disabled = false;
      syncBtn.textContent = orig;
    }
  });
}

// Arranque
initThemeAndMotion();
initMainTabs();
initControls();
initAthleteProfileForm();
initQuickDayForm();
initJournalForm();
loadOverview(false);
initLiveEvents();
initDayRollover();
