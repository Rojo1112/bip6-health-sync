import { BaseSideService, settingsLib } from '@zeppos/zml/base-side'

const KEY_URL = 'server_url'
const KEY_TOKEN = 'sync_token'
const KEY_LAST_STATUS = 'last_status'
const FETCH_TIMEOUT_MS = 10000

// Restringe estrictamente a HTTPS sobre MagicDNS de Tailscale (/ingest, sin credenciales en URL).
const ALLOWED_URL_RE =
  /^https:\/\/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.ts\.net\/ingest$/i

function isAllowedUrl(url) {
  return ALLOWED_URL_RE.test(url)
}

function sanitizeMessage(msg) {
  return String(msg || 'Error de red')
    .replace(/https?:\/\/[^\s]+/gi, '<url>')
    .replace(/[a-z0-9.-]+\.ts\.net/gi, '<tailnet>')
    .slice(0, 80)
}

function saveStatus(msg) {
  try {
    const stamp = new Date().toISOString().slice(0, 19).replace('T', ' ')
    settingsLib.setItem(KEY_LAST_STATUS, `[${stamp} UTC] ${sanitizeMessage(msg)}`)
  } catch (_err) {
    // ignorar errores de almacenamiento
  }
}

AppSideService(
  BaseSideService({
    onInit() {
      // Desactiva el proxy HTTP generico de ZML para evitar peticiones fuera de ALLOWED_URL_RE.
      this.httpRequestHandler = (_req, res) => {
        res({ code: 403, message: 'http.request disabled' })
      }
    },

    onRequest(req, res) {
      if (!req || req.method !== 'SYNC_BIOMETRICS') {
        res(null, { ok: false, error: 'Metodo no soportado' })
        return
      }

      const rawUrl = String(settingsLib.getItem(KEY_URL) || '').trim()
      const token = String(settingsLib.getItem(KEY_TOKEN) || '').trim()

      if (!rawUrl || !isAllowedUrl(rawUrl)) {
        saveStatus('URL invalida (usa https://<equipo>.ts.net/ingest)')
        res(null, { ok: false, error: 'URL HTTPS .ts.net invalida' })
        return
      }
      if (token.length < 16) {
        saveStatus('Falta token valido en ajustes de BioSync')
        res(null, { ok: false, error: 'Configura token en Zepp' })
        return
      }

      this.fetch({
        url: rawUrl,
        method: 'POST',
        timeout: FETCH_TIMEOUT_MS,
        headers: {
          'Content-Type': 'application/json',
          'X-Sync-Token': token,
        },
        body: JSON.stringify(req.params || {}),
      })
        .then((response) => {
          const status = response && response.status
          const ok = status >= 200 && status < 300
          let deduplicated = false
          try {
            const parsed =
              response && typeof response.body === 'string'
                ? JSON.parse(response.body)
                : response && response.body
            deduplicated = Boolean(parsed && parsed.deduplicated)
          } catch (_err) {
            deduplicated = false
          }
          saveStatus(ok ? (deduplicated ? `OK HTTP ${status} (sin cambios)` : `OK HTTP ${status}`) : `Error HTTP ${status}`)
          res(null, {
            ok,
            status,
            deduplicated,
            error: ok ? null : `HTTP ${status}`,
          })
        })
        .catch((err) => {
          const clean = sanitizeMessage(err && err.message ? err.message : 'Error de red')
          saveStatus(`Fallo: ${clean}`)
          res(null, { ok: false, error: clean })
        })
    },
  }),
)
