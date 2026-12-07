const KEY_URL = 'server_url'
const KEY_TOKEN = 'sync_token'
const KEY_LAST_STATUS = 'last_status'
const ALLOWED_URL_RE =
  /^https:\/\/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.ts\.net\/ingest$/i

AppSettingsPage({
  build(props) {
    const savedUrl = String(props.settingsStorage.getItem(KEY_URL) || '').trim()
    const savedToken = String(props.settingsStorage.getItem(KEY_TOKEN) || '').trim()
    const lastStatus = String(props.settingsStorage.getItem(KEY_LAST_STATUS) || 'Sin envios aun')
    const urlValid = !savedUrl || ALLOWED_URL_RE.test(savedUrl)

    return View(
      {
        style: {
          padding: '16px',
          display: 'flex',
          flexDirection: 'column',
          gap: '14px',
        },
      },
      [
        Text(
          {
            style: {
              fontSize: '18px',
              fontWeight: 'bold',
              marginBottom: '4px',
            },
          },
          'BioSync v1.2 - Servidor local (sin GPS)',
        ),
        Text(
          {
            style: {
              fontSize: '13px',
              color: '#555555',
            },
          },
          'Solo se permite HTTPS privado de Tailscale terminado en /ingest.',
        ),
        TextInput({
          label: urlValid ? 'URL (HTTPS .ts.net/ingest)' : 'URL INVALIDA (requiere https://...ts.net/ingest)',
          placeholder: 'https://tu-equipo.ts.net/ingest',
          value: savedUrl,
          subStyle: {
            color: urlValid ? '#111111' : '#b91c1c',
            fontSize: '14px',
            wordBreak: 'break-all',
          },
          onChange: (value) => {
            const clean = String(value || '').trim()
            if (!clean) {
              props.settingsStorage.removeItem(KEY_URL)
            } else {
              props.settingsStorage.setItem(KEY_URL, clean)
            }
          },
        }),
        TextInput({
          label: savedToken
            ? `Token guardado (${savedToken.length} chars, oculto)`
            : 'Token (SYNC_TOKEN, min. 16 chars)',
          placeholder: 'Pega aqui tu SYNC_TOKEN',
          value: '',
          subStyle: {
            color: '#111111',
            fontSize: '14px',
          },
          onChange: (value) => {
            const clean = String(value || '').trim()
            if (clean.length >= 16) {
              props.settingsStorage.setItem(KEY_TOKEN, clean)
            }
          },
        }),
        Button({
          label: 'Borrar token guardado',
          color: 'secondary',
          onClick: () => {
            props.settingsStorage.removeItem(KEY_TOKEN)
            props.settingsStorage.setItem(KEY_LAST_STATUS, 'Token eliminado')
          },
        }),
        Text(
          {
            style: {
              fontSize: '12px',
              color: '#334155',
              marginTop: '8px',
            },
          },
          `Ultimo estado: ${lastStatus}`,
        ),
      ],
    )
  },
})
