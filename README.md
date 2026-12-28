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
   - Fusiona todas las fuentes locales por fecha, valida timestamps (`_safe_fromtimestamp`), deduplica lecturas `SpO₂` por segundo UTC y corrige la hora de `heart_rate.today`: el reloj omite minutos sin avisar, así que se usan como referencia los entrenos con hora exacta y el pulso máximo del día. Si la hora no se puede fijar, se marca como aproximada y esa noche no entra en las comparaciones.
   - Construye la matriz cruzada **Ayer (T-1) → Noche y Hoy** comparando `Post-Trote`, `Post-Pesas/Otros` y `Post-Descanso`, además de la serie nocturna multimodal (`Fases + Pulso nocturno + SpO₂`).

4. **Servidor local endurecido y Panel Performance Obsidian (`dashboard/server.py` + `dashboard/static/`):**
   - Escucha **exclusivamente en loopback (`127.0.0.1:8788`)**, aislado de `tailscale serve` (`8787`).
   - Seguridad HTTP: validación estricta de `Host` (anti DNS-rebinding), `Sec-Fetch-Site`, `Origin`, token `X-CSRF-Token` por sesión en `POST`, CSP con `nonce` por petición, `style-src 'self'`, `require-trusted-types-for 'script'`, `X-Frame-Options: DENY` y `Cross-Origin-Resource-Policy: same-origin`.
   - Interfaz OLED `#000000` sin dependencias ni CDNs, con actualizaciones automáticas por Server-Sent Events (`/api/events`) y 4 vistas:
     - **Hoy** (cada día muestra solo sus datos: veredicto, media de 7 días y avisos; sin datos dice «Sin veredicto»): anillo con el índice de entreno (cuánto se apartan tu pulso en reposo y tu HRV de tu propia variación: mediana y MAD de los 28 días previos, sin días con síntomas; la carga y los estimulantes explican, no restan; exige 7 días con dato en los últimos 14 y el pulso o la HRV de hoy: si no han llegado, dice «Sin veredicto» en vez de repetir el último consejo; nunca verde con menos de 4 h de sueño o con 3 noches de menos de 6 h en la semana, contando la siesta si el reloj la envió; en los 30 min siguientes a esos límites el tope sube poco a poco de 74 a 95, porque los relojes suelen contar sueño de más: entre 6 y 40 min de media en seis modelos, Schyvens 2025, sin medir en el Bip 6; con síntomas activos en el diario el índice no se aplica y aconseja descansar o consultar) y, aparte, el mensaje de sueño (horas, irregularidad de los últimos 7 días y `SpO₂`), 4 pilares con micro-curva de FC, barra segmentada de fases + `SpO₂`, última lectura de pulso con trazo decorativo (el reloj no mide ECG), banner de impacto del último trote y cruce `Post-Trote` vs `Post-Pesas` vs `Post-Descanso`.
     - **Noche**: gráfica nocturna multimodal unificada (**Fases + Pulso nocturno + SpO₂** con capas activables y scrubber minuto a minuto), 5 medidores de rangos adultos (AASM/NSF), regularidad semanal y pulso diario.
     - **Trote y Entrenos**: foco en el último trote y su huella en la noche siguiente, tarjetas comparativas por tipo de ejercicio (`Run`, `VirtualRun`, `WeightTraining`, `Swim`, `Workout`) e inspector `~1 Hz`.
     - **Lab y Diario**: laboratorio auditable de los 4 algoritmos abiertos vs reloj (`*`), curvas autonómicas (`HRV + rHR + SWC`), estrés/PAI con filtro MNAR, diario subjetivo local (`0600`), síntomas (siguen activos hasta marcar «No tengo síntomas»; no diagnostican y no salen en el paquete exportado) y tabla completa.

---

## Algoritmos abiertos y reglas científicas auditadas

| Módulo | Referencias primarias | Qué aporta frente al firmware cerrado (`*`) | Límites honestos declarados |
|---|---|---|---|
| **Carga interna y Pa:Hr** | **Banister (1991)** · **Friel/Coyle** · **Bent et al. (2020, npj Digital Med.)** · **Zhang et al. (2020)** · **INTERLIVE / Molina-Garcia et al. (2022)** | Integra `TRIMPexp` a `~1 Hz` con tu `rHR` real y el pico de FC observado (constantes `k=1,92` o `k=1,67`). El sesgo de las zonas del reloj se da como rango: con ese pico y con el máximo configurado en el reloj, porque tu `HRmax` real no está medida. Evalúa `Pa:Hr` con detector de caminata no estacionaria (`>25 %` en `0,5–1,8 m/s`). | `Pa:Hr` se sesga sin barómetro ni GPS; PPG óptico aumenta error `+30 %` en movimiento, subestima pesas (`−7 a −10+ bpm`) y falla en agua (`13 a >50 bpm`). `VO₂Max*` tiene MAPE individual `>10 %`. |
| **Recuperación autonómica** | **Plews et al. (2012, 2014)** · **Buchheit (2014)** · **Manresa-Rocamora et al. (2021, IJERPH)** · **Nauman / HUNT (`PAI*`)** | Compara la media de 7 días de `ln(rMSSD)` con tu banda (mediana `±0,5` de tu variación en los 28 días previos, sin días con síntomas). Una noche suelta informa, no decide sola un descanso. | Ruido diario `~10–12 %` en `rMSSD` (no decidir por 1 noche; base madura desde `n ≥ 14–30`). `PAI* ≥ 100` es dosis cardiovascular poblacional, no fatiga muscular aguda. |
| **Sueño y cronobiología** | **Depner et al. (2019, Curr. Biol.)** · **Van Dongen (2003)** · **Lamon (2021)** · **Windred (2024)** · **Wittmann (2006) / Roenneberg (2012)** · **Leota et al. (Nat. Commun. abr 2025)** · **Gardiner et al. (Sleep Med. Rev. 2023)** | Separa sueño lun–vie vs sáb–dom (déficit acumulado y rebote sin proxy inventado `/100`), calcula *Social Jetlag* solo si `n_wk ≥ 3` y `n_we ≥ 2` BioSync, y dispara alertas por ejercicio intenso `<4 h` antes de dormir o cafeína `<8,8 h / <13,2 h`. | Fases ópticas `Profundo*/REM*/Ligero*` tienen precisión `50–75 %` (`κ=0,20–0,53`; Miller 2022; Schyvens 2024/2025) y no hay validación PSG publicada del Bip 6. Aviso anti-ortosomnia (**Baron et al., JCSM 2017**). |
| **Calidad de señal y hardware** | **BioTracker 6.0 PPG (5PD+2LED)** · **ISO 80601-2-61 / AASM** | Semáforo de fiabilidad (Alta / Media / Baja), filtro MNAR en estrés (`<16 h`), `SpO₂` por mediana/p05 + clústeres `<90 %` (`≤15 min`) y verificación 1:1 de `heart_rate.today`. | El Bip 6 no tiene ECG, barómetro, temperatura cutánea ni EDA; la frecuencia respiratoria nocturna figura como `null`. `SpO₂` de muñeca es solo tendencia basal, nunca diagnóstico de apnea. |

> **Separación de evidencia en toda la interfaz:** `[medido]` directo del reloj/Intervals · `*` algoritmo propietario del dispositivo · `[algoritmo validado]` fórmula publicada reproducible · `[heurística local]` índice de entreno orientativo con límites no validados clínicamente (el sueño solo pone un tope; la `SpO₂` no entra) · `[límite]` muestra o sensor.

---

## Arquitectura de 2 repositorios (Plantilla pública + Nube privada)

Este proyecto está diseñado para usarse con dos repositorios separados y aislados:

1. **Plantilla pública (`bip6-health-sync`)**: código fuente, panel HTML/CSS/JS, algoritmos abiertos y pruebas con fixtures sintéticos (`0` datos reales, `0` credenciales).
2. **Nube privada personal (ej. `bip6-health-data`, repositorio privado)**: almacena únicamente tus archivos biométricos sin GPS (`data/`), nunca tu archivo `.env` ni tus claves API.

Para respaldar o restaurar tus datos locales hacia tu repositorio privado:
```bash
# Respaldar data/ local (aplicando strip_gps() y excluyendo .env) hacia ../bip6-health-data
python3 tools/sync_cloud_data.py --vault-dir ../bip6-health-data --push

# Restaurar en otro equipo Linux desde tu repositorio privado
python3 tools/sync_cloud_data.py --vault-dir ../bip6-health-data --pull
```

- **Qué guarda:** bienestar, entrenos y sus series, lecturas del reloj, diario (con síntomas) y perfil.
- **`--pull` solo agrega lo que falta:** ante el mismo día o entreno manda el dato local, y del perfil y la última lectura vale el más reciente. Un día borrado del diario vuelve si seguía en el respaldo.
- **Si algo falla, sale con código distinto de 0:** nombra los archivos dañados sin pisar su copia buena, y si no pudo subir, el siguiente `--push` sube lo pendiente.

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
│   ├── test_dashboard.py      # Pruebas de cálculo, respaldo y seguridad HTTP con fixtures sintéticos
│   └── *.mjs                  # Pruebas de la página con node (las lanza test_dashboard.py)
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
