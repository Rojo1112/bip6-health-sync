import { createWidget, widget, align, text_style, prop } from '@zos/ui'
import { getDeviceInfo } from '@zos/device'
import { setTimeout as zosSetTimeout, clearTimeout as zosClearTimeout } from '@zos/timer'
import {
  Battery,
  BloodOxygen,
  Calorie,
  Distance,
  FatBurning,
  HeartRate,
  Pai,
  Sleep,
  Stand,
  Step,
  Stress,
  Workout,
} from '@zos/sensor'
import { BasePage } from '@zeppos/zml/base-page'

const AUTO_SEND_DELAY_MS = 600
const MAX_ATTEMPTS = 3
const RETRY_DELAY_MS = 2000
const REQUEST_TIMEOUT_MS = 25000

function safeCall(fn, errors, label) {
  try {
    const val = fn()
    return val === undefined ? null : val
  } catch (err) {
    errors.push(`${label}: ${err && err.message ? err.message : String(err)}`)
    return null
  }
}

function fmtMinutes(total) {
  if (typeof total !== 'number' || total <= 0) return '--'
  const h = Math.floor(total / 60)
  const m = Math.round(total % 60)
  return `${h}h ${m < 10 ? '0' : ''}${m}m`
}

function resetBleShakeState() {
  try {
    if (typeof getApp !== 'function') return
    const app = getApp()
    const opts = app && (app._options || app)
    const msg = opts && opts.globalData && opts.globalData.messaging
    const tr = msg && msg.transport
    if (tr) {
      if (typeof tr.clearShakeTimer === 'function') tr.clearShakeTimer()
      tr.shakeStatus = 1
      tr.waitingShakePromise = null
    }
  } catch (_err) {
    // ignorar si ZML cambia estructura interna
  }
}

function isRetryableError(message) {
  const lower = String(message || '').toLowerCase()
  return lower.includes('shake timeout') || lower.includes('timeout')
}

function friendlyError(message) {
  const lower = String(message || '').toLowerCase()
  if (lower.includes('shake timeout')) return 'Abre Zepp en iPhone'
  if (lower.includes('ble disconnect')) return 'Conecta Bluetooth'
  if (lower.includes('timeout')) return 'Tiempo agotado (reintenta)'
  return String(message || 'Error de envio').slice(0, 30)
}

function collectBiometrics() {
  const errors = []

  const device = safeCall(() => {
    const info = getDeviceInfo()
    return {
      deviceName: info && info.deviceName,
      width: info && info.width,
      height: info && info.height,
      deviceSource: info && info.deviceSource,
    }
  }, errors, 'device')

  const sleep = safeCall(() => {
    const s = new Sleep()
    safeCall(() => s.updateInfo(), errors, 'sleep.updateInfo')
    return {
      info: safeCall(() => s.getInfo(), errors, 'sleep.getInfo'),
      stage_constants: safeCall(() => s.getStageConstantObj(), errors, 'sleep.getStageConstantObj'),
      stages: safeCall(() => s.getStage(), errors, 'sleep.getStage'),
      status: safeCall(() => s.getSleepingStatus(), errors, 'sleep.getSleepingStatus'),
      naps: safeCall(() => s.getNap(), errors, 'sleep.getNap'),
    }
  }, errors, 'sleep')

  const heart_rate = safeCall(() => {
    const hr = new HeartRate()
    return {
      current: safeCall(() => hr.getCurrent(), errors, 'hr.getCurrent'),
      last: safeCall(() => hr.getLast(), errors, 'hr.getLast'),
      resting: safeCall(() => hr.getResting(), errors, 'hr.getResting'),
      daily_summary: safeCall(() => hr.getDailySummary(), errors, 'hr.getDailySummary'),
      today: safeCall(() => hr.getToday(), errors, 'hr.getToday'),
      afib: safeCall(() => hr.getAFibRecord(), errors, 'hr.getAFibRecord'),
    }
  }, errors, 'heart_rate')

  const stress = safeCall(() => {
    const st = new Stress()
    return {
      current: safeCall(() => st.getCurrent(), errors, 'stress.getCurrent'),
      today: safeCall(() => st.getToday(), errors, 'stress.getToday'),
      today_by_hour: safeCall(() => st.getTodayByHour(), errors, 'stress.getTodayByHour'),
      last_week: safeCall(() => st.getLastWeek(), errors, 'stress.getLastWeek'),
      last_week_by_hour: safeCall(() => st.getLastWeekByHour(), errors, 'stress.getLastWeekByHour'),
    }
  }, errors, 'stress')

  const spo2 = safeCall(() => {
    const ox = new BloodOxygen()
    return {
      current: safeCall(() => ox.getCurrent(), errors, 'spo2.getCurrent'),
      last_few_hour: safeCall(() => ox.getLastFewHour(24), errors, 'spo2.getLastFewHour'),
      last_day: safeCall(() => ox.getLastDay(), errors, 'spo2.getLastDay'),
    }
  }, errors, 'spo2')

  const pai = safeCall(() => {
    const p = new Pai()
    return {
      total: safeCall(() => p.getTotal(), errors, 'pai.getTotal'),
      today: safeCall(() => p.getToday(), errors, 'pai.getToday'),
      last_week: safeCall(() => p.getLastWeek(), errors, 'pai.getLastWeek'),
    }
  }, errors, 'pai')

  const workout = safeCall(() => {
    const w = new Workout()
    return {
      status: safeCall(() => w.getStatus(), errors, 'workout.getStatus'),
      history: safeCall(() => w.getHistory(), errors, 'workout.getHistory'),
      hr_zones: safeCall(() => w.getUserHrZoneSettings(), errors, 'workout.getUserHrZoneSettings'),
    }
  }, errors, 'workout')

  const stepSensor = safeCall(() => new Step(), errors, 'step.init')
  const calSensor = safeCall(() => new Calorie(), errors, 'calorie.init')
  const standSensor = safeCall(() => new Stand(), errors, 'stand.init')

  const daily = {
    battery: safeCall(() => new Battery().getCurrent(), errors, 'battery'),
    steps: stepSensor ? safeCall(() => stepSensor.getCurrent(), errors, 'steps') : null,
    steps_target: stepSensor ? safeCall(() => stepSensor.getTarget(), errors, 'steps_target') : null,
    calories: calSensor ? safeCall(() => calSensor.getCurrent(), errors, 'calories') : null,
    calories_target: calSensor ? safeCall(() => calSensor.getTarget(), errors, 'calories_target') : null,
    fat_burning: safeCall(() => new FatBurning().getCurrent(), errors, 'fat_burning'),
    stand: standSensor ? safeCall(() => standSensor.getCurrent(), errors, 'stand') : null,
    stand_target: standSensor ? safeCall(() => standSensor.getTarget(), errors, 'stand_target') : null,
    distance_m: safeCall(() => new Distance().getCurrent(), errors, 'distance'),
  }

  return {
    schema: 'bip6-biosync-v1',
    app_version: '1.2.0',
    collected_at_ms: Date.now(),
    gps_included: false,
    device,
    daily,
    sleep,
    heart_rate,
    stress,
    spo2,
    pai,
    workout,
    sensor_warnings: errors,
  }
}

Page(
  BasePage({
    state: {
      snapshot: null,
      busy: false,
      destroyed: false,
      autoTimer: null,
      retryTimer: null,
      summaryWidget: null,
      statusWidget: null,
    },

    build() {
      this.state.destroyed = false

      createWidget(widget.FILL_RECT, {
        x: 0,
        y: 0,
        w: 390,
        h: 450,
        color: 0x000000,
      })

      createWidget(widget.TEXT, {
        x: 20,
        y: 22,
        w: 350,
        h: 40,
        color: 0x38bdf8,
        text_size: 28,
        align_h: align.CENTER_H,
        align_v: align.CENTER_V,
        text: 'BioSync v1.2 (sin GPS)',
      })

      createWidget(widget.FILL_RECT, {
        x: 20,
        y: 72,
        w: 350,
        h: 206,
        radius: 18,
        color: 0x111827,
      })

      this.state.summaryWidget = createWidget(widget.TEXT, {
        x: 34,
        y: 84,
        w: 322,
        h: 182,
        color: 0xf8fafc,
        text_size: 22,
        align_h: align.LEFT,
        align_v: align.CENTER_V,
        text_style: text_style.WRAP,
        text: 'Leyendo sensores...',
      })

      this.state.statusWidget = createWidget(widget.TEXT, {
        x: 20,
        y: 288,
        w: 350,
        h: 34,
        color: 0x94a3b8,
        text_size: 19,
        align_h: align.CENTER_H,
        align_v: align.CENTER_V,
        text: 'Listo para enviar',
      })

      createWidget(widget.BUTTON, {
        x: 24,
        y: 332,
        w: 342,
        h: 52,
        radius: 16,
        normal_color: 0x0284c7,
        press_color: 0x0369a1,
        color: 0xffffff,
        text_size: 24,
        text: 'Enviar a PC',
        click_func: () => this.sendToPc(false),
      })

      createWidget(widget.BUTTON, {
        x: 24,
        y: 392,
        w: 342,
        h: 42,
        radius: 14,
        normal_color: 0x1e293b,
        press_color: 0x334155,
        color: 0xe2e8f0,
        text_size: 20,
        text: 'Actualizar',
        click_func: () => this.refreshData(),
      })

      this.refreshData()
      this.setStatus('Auto-enviando...', 0xfbbf24)
      this.state.autoTimer = zosSetTimeout(() => {
        this.state.autoTimer = null
        // Reutiliza el snapshot recien leido (evita doble lectura en 600 ms).
        this.sendToPc(true)
      }, AUTO_SEND_DELAY_MS)
    },

    onDestroy() {
      this.state.destroyed = true
      this.clearTimers()
    },

    clearTimers() {
      if (this.state.autoTimer !== null) {
        zosClearTimeout(this.state.autoTimer)
        this.state.autoTimer = null
      }
      if (this.state.retryTimer !== null) {
        zosClearTimeout(this.state.retryTimer)
        this.state.retryTimer = null
      }
    },

    setStatus(text, color = 0x94a3b8) {
      if (this.state.destroyed || !this.state.statusWidget) return
      this.state.statusWidget.setProperty(prop.MORE, { text, color })
    },

    refreshData() {
      const snap = collectBiometrics()
      this.state.snapshot = snap
      if (this.state.destroyed) return

      const hr = snap.heart_rate || {}
      const sl = (snap.sleep && snap.sleep.info) || {}
      const st = snap.stress || {}
      const ox = snap.spo2 || {}
      const d = snap.daily || {}

      // hr.last se actualiza en reposo; hr.current suele quedar fijo sin sesion continua.
      const hrVal = typeof hr.last === 'number' && hr.last > 0 ? hr.last : (hr.current || '--')
      const rhrVal = hr.resting || '--'
      let spo2Val = ox.current && typeof ox.current === 'object' ? ox.current.value : ox.current
      if (!spo2Val && Array.isArray(ox.last_few_hour) && ox.last_few_hour.length > 0) {
        const latestOx = ox.last_few_hour[ox.last_few_hour.length - 1]
        spo2Val = latestOx && typeof latestOx === 'object' ? latestOx.spo2 : latestOx
      }
      const stressVal = st.current && typeof st.current === 'object' ? st.current.value : st.current

      const lines = [
        `Pulso: ${hrVal} bpm (rep: ${rhrVal})`,
        `Sueno: ${fmtMinutes(sl.totalTime)} (pts: ${sl.score ?? '--'})`,
        `Profundo: ${fmtMinutes(sl.deepTime)}`,
        `Estres: ${stressVal ?? '--'}  |  SpO2: ${spo2Val || '--'}%`,
        `Pasos: ${d.steps ?? '--'}  |  Bat: ${d.battery ?? '--'}%`,
      ].join('\n')

      if (this.state.summaryWidget) {
        this.state.summaryWidget.setProperty(prop.TEXT, lines)
      }
      const warnCount = (snap.sensor_warnings || []).length
      this.setStatus(
        warnCount > 0 ? `Listo (${warnCount} avisos)` : 'Listo para enviar',
        0x94a3b8,
      )
    },

    sendToPc(reuseExisting = false) {
      if (this.state.busy || this.state.destroyed) return
      this.clearTimers()
      this.state.busy = true
      if (!reuseExisting || !this.state.snapshot) {
        this.refreshData()
      }
      this.attemptSend(1)
    },

    attemptSend(attempt) {
      if (this.state.destroyed) {
        this.state.busy = false
        return
      }
      this.setStatus(
        attempt === 1 ? 'Enviando a PC...' : `Reintentando (${attempt}/${MAX_ATTEMPTS})...`,
        0xfbbf24,
      )

      this.request(
        {
          method: 'SYNC_BIOMETRICS',
          params: this.state.snapshot,
        },
        { timeout: REQUEST_TIMEOUT_MS },
      )
        .then((res) => {
          if (this.state.destroyed) return
          if (res && res.ok) {
            const label = res.deduplicated
              ? 'Sin cambios (OK)'
              : `Enviado OK (${res.status || 200})`
            this.setStatus(label, 0x4ade80)
          } else {
            const msg = (res && res.error) || 'Error del servidor'
            this.setStatus(String(msg).slice(0, 30), 0xf87171)
          }
          this.state.busy = false
        })
        .catch((err) => {
          if (this.state.destroyed) {
            this.state.busy = false
            return
          }
          const rawMsg = (err && (err.message || err.reason)) || 'Sin respuesta del telefono'
          if (attempt < MAX_ATTEMPTS && isRetryableError(rawMsg)) {
            resetBleShakeState()
            this.setStatus(`Esperando Zepp (${attempt}/${MAX_ATTEMPTS})...`, 0xfbbf24)
            this.state.retryTimer = zosSetTimeout(() => {
              this.state.retryTimer = null
              this.attemptSend(attempt + 1)
            }, RETRY_DELAY_MS)
            return
          }
          this.setStatus(friendlyError(rawMsg), 0xf87171)
          this.state.busy = false
        })
    },
  }),
)
