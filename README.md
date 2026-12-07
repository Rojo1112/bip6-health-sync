# bip6-health-sync

Sincronización biométrica local **sin GPS** y panel web **Performance Obsidian (OLED)** para el **Amazfit Bip 6** + **Intervals.icu** en Linux, con algoritmos abiertos basados en literatura revisada por pares.

> **Privacidad por diseño:** este repositorio contiene exclusivamente el código fuente, el frontend HTML/CSS/JS, los algoritmos abiertos y pruebas con datos sintéticos. Tus archivos biométricos (`data/`), credenciales (`.env`) y bitácoras personales están excluidos de Git mediante `.gitignore` y nunca salen de tu máquina local.

---

## Cómo funciona la arquitectura completa

```mermaid
flowchart LR
    W["Amazfit Bip 6\n(BioSync Zepp OS v1.2)\nSin permiso Geolocation"] -->|HTTPS privado Tailnet| R["server/receiver.py\n127.0.0.1:8787\nFiltro strip_gps()"]
    I["Intervals.icu API\n(Wellness + Streams ~1 Hz)"] -->|sync_intervals.py| F["common_utils.py\nstrip_gps() + escritura 0600"]
    R --> D["data/ local\n(excluido de Git)"]
    F --> D
    D --> M["dashboard/metrics.py\n+ dashboard/algorithms.py\n(Banister, Pa:Hr, Plews/Buchheit,\nWindred, Cruce T-1)"]
    M --> S["dashboard/server.py\n127.0.0.1:8788 (solo loopback)\nCSP + Trusted Types + CSRF + SSE"]
    S --> UI["Performance Obsidian UI\nHTML/CSS/JS puro (0 CDNs)\nHoy · Noche · Trote · Lab"]
```

### Flujo de datos paso a paso

1. **Captura desde el reloj (`watch-app/` → `server/receiver.py`):**
   - La mini-app de Zepp OS lee sueño (fases y eficiencia), pulso (`last`, `resting`, `today` minuto a minuto), estrés (diario y por hora), `SpO₂`, `PAI`, carga/recuperación, pasos, calorías y batería.
   - No declara permiso de geolocalización y solo permite enviar por HTTPS privado de Tailscale (`/ingest`) con `SYNC_TOKEN`.
   - El receptor local (`127.0.0.1:8787`) pasa todo el JSON por `common_utils.strip_gps()` antes de escribirlo atómicamente con permisos `0600` en `data/watch_snapshots/` y `data/watch_latest.json`.

2. **Sincronización de entrenamientos y HRV (`intervals/sync_intervals.py`):**
   - Descarga wellness diario (`sleepSecs`, `restingHR`, `hrv` rMSSD, `steps`, `ctl`, `atl`) y actividades con sus series `~1 Hz` (`time`, `heartrate`, `velocity_smooth`, `cadence`), descartando `latlng`, altitud y clima derivado antes de guardar en `data/`.

3. **Motor analítico y algoritmos abiertos (`dashboard/algorithms.py` + `dashboard/metrics.py`):**
   - Fusiona todas las fuentes locales por fecha, valida timestamps (`_safe_fromtimestamp`), deduplica lecturas `SpO₂` por segundo UTC y audita la alineación 1:1 de `heart_rate.today`.
   - Construye la matriz cruzada **Ayer (T-1) → Noche y Hoy** comparando `Post-Trote`, `Post-Pesas/Otros` y `Post-Descanso`, además de la serie nocturna multimodal (`Fases + Pulso nocturno + SpO₂`).

4. **Servidor local endurecido y Panel Performance Obsidian (`dashboard/server.py` + `dashboard/static/`):**
   - Escucha **exclusivamente en loopback (`127.0.0.1:8788`)**, aislado de `tailscale serve` (`8787`).
   - Seguridad HTTP: validación estricta de `Host` (anti DNS-rebinding), `Sec-Fetch-Site`, `Origin`, token `X-CSRF-Token` por sesión en `POST`, CSP con `nonce` por petición, `style-src 'self'`, `require-trusted-types-for 'script'`, `X-Frame-Options: DENY` y `Cross-Origin-Resource-Policy: same-origin`.
   - Interfaz OLED `#000000` sin dependencias ni CDNs, con actualizaciones automáticas por Server-Sent Events (`/api/events`) y 4 vistas:
     - **Hoy**: anillo luminoso de índice compuesto local (fórmula transparente), 4 pilares con micro-curva de FC, barra segmentada de fases + `SpO₂`, ECG animado en vivo, banner de impacto del último trote y cruce `Post-Trote` vs `Post-Pesas` vs `Post-Descanso`.
     - **Noche**: gráfica nocturna multimodal unificada (**Fases + Pulso nocturno + SpO₂** con capas activables y scrubber minuto a minuto), 5 medidores de rangos adultos (AASM/NSF), regularidad semanal y pulso diario.
     - **Trote y Entrenos**: foco en el último trote y su huella en la noche siguiente, tarjetas comparativas por tipo de ejercicio (`Run`, `VirtualRun`, `WeightTraining`, `Swim`, `Workout`) e inspector `~1 Hz`.
     - **Lab y Diario**: laboratorio auditable de los 4 algoritmos abiertos vs reloj (`*`), curvas autonómicas (`HRV + rHR + SWC`), estrés/PAI con filtro MNAR, diario subjetivo local (`0600`) y tabla completa.

---

## Algoritmos abiertos implementados y auditados

| Módulo | Algoritmo y referencia primaria | Qué calcula y por qué mejora al firmware cerrado (`*`) | Límites honestos documentados |
|---|---|---|---|
| **Carga interna** | **Banister TRIMPexp (1991)** + **Desacople aeróbico `Pa:Hr`** (Friel / Coyle) | Integra segundo a segundo `Σ (Δt/60) · ΔHR · Y · exp(k·ΔHR)` usando tu `rHR` real medida y `HRmax` observado (constantes seleccionables `k=1,92 / Y=0,64` o `k=1,67 / Y=0,86`), cuantificando el sesgo porcentual de las zonas por defecto del reloj. `Pa:Hr = (EF₁ − EF₂) / EF₁` mide deriva aeróbica en carrera (`<5 %` estable). | `HRmax` es pico de campo observado, no prueba máxima de laboratorio. En fuerza (`WeightTraining`), el sensor PPG de muñeca tiende a subestimar el pulso (~−7 bpm; Zhang et al., 2020). |
| **Recuperación autonómica** | **Plews et al. (2012, 2014)** + **Buchheit (2014)** | Calcula `ln(rMSSD)`, coeficiente de variación (`CV`), banda de cambio mínimo útil `SWC = ±0,5·SD` y relación `ln(rMSSD) / RR_s` para separar señal real de ruido diario. | Banda `SWC` marcada como provisional mientras `n < 14` noches; requiere al menos `3` noches/semana con HRV sincronizado. |
| **Regularidad del sueño** | **Windred et al. (2024, Sleep)** · inspirado en SRI (Phillips 2017) | Mide desviación estándar (`SD`) de duración nocturna, amplitud máx−mín, saltos entre noches consecutivas e inicios tras medianoche, exponiendo irregularidad que el puntaje nocturno aislado (`sleepScore*`) oculta. | Es un índice proxy semanal hasta acumular `≥14` noches minuto a minuto. Las fases Profundo/REM/Ligero dependen de PPG + acelerómetro (no EEG). |
| **Calidad de señal** | **Filtro MNAR + Clústeres SpO₂ + Auditoría 1:1** | Marca días parciales de estrés (`<16 h` válidas, sesgo MNAR), separa caídas aisladas de `SpO₂ < 90 %` frente a clústeres consecutivos (`≤15 min`) y verifica si `heart_rate.today` omitió minutos sin marca temporal. | La **frecuencia respiratoria nocturna** figura como `null` en Intervals.icu y no la expone la API actual del reloj; la interfaz siempre la muestra como `Sin dato exportado (null)` sin interpolar. |

---

## Estructura del proyecto

```text
bip6-health-sync/
├── common_utils.py            # Filtro anti-GPS (strip_gps), .env y escritura atómica 0600
├── dashboard/
│   ├── algorithms.py          # Banister TRIMPexp, Pa:Hr, Plews/Buchheit SWC, Windred, auditoría señal
│   ├── metrics.py             # Agregador multi-fuente, cruce T-1, vista nocturna multimodal y veredicto
│   ├── server.py              # Servidor HTTP solo loopback (CSP nonce, Trusted Types, CSRF, SSE)
│   └── static/
│       ├── index.html         # Interfaz Performance Obsidian de 4 vistas (sin CDNs)
│       ├── styles.css         # Tema OLED #000000 / Claro / Sistema con elevación por luminancia
│       └── app.js             # Gráficas SVG animadas, scrubber 60fps, cero innerHTML
├── intervals/
│   └── sync_intervals.py      # Sincronización Intervals.icu sin GPS
├── server/
│   └── receiver.py            # Receptor local BioSync (127.0.0.1:8787)
├── watch-app/                 # Mini-app Zepp OS v1.2 (Amazfit Bip 6)
├── tools/                     # Utilidades CLI locales (resumen, configuración)
├── tests/
│   └── test_dashboard.py      # Pruebas unitarias y de seguridad HTTP con fixtures sintéticos
├── .env.example               # Plantilla de variables (sin credenciales)
└── .gitignore                 # Excluye data/, .env, node_modules/, caches y entornos locales
```

---

## Instalación y uso local

### 1. Variables locales (nunca se suben a Git)
```bash
cp .env.example .env
chmod 600 .env
openssl rand -hex 24   # pegar en SYNC_TOKEN
# Agregar tu API Key de Intervals.icu en INTERVALS_API_KEY
```

### 2. Sincronizar Intervals.icu y levantar el receptor BioSync
```bash
python3 intervals/sync_intervals.py --days 30 --streams --max-streams 20
python3 server/receiver.py
# En iPhone / Tailscale (opcional, HTTPS privado en tu tailnet):
tailscale serve --bg http://127.0.0.1:8787
```

### 3. Abrir el panel biométrico Performance Obsidian
```bash
python3 dashboard/server.py --host 127.0.0.1 --port 8788
```
Abre `http://127.0.0.1:8788` en tu navegador.

### 4. Ejecutar las pruebas unitarias y de seguridad (datos 100 % sintéticos)
```bash
python3 -m unittest discover -s tests -v
```
