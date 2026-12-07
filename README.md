# bip6-health-sync

Sincronización y panel biométrico local para **Amazfit Bip 6** en Linux **sin datos GPS** y sin dependencias externas.

Combina tres componentes locales:
1. **Mini-app Zepp OS (`watch-app/`) + receptor local (`server/receiver.py`)**: sueño con fases y siestas, pulso (actual/reposo/día minuto a minuto), estrés (diario y por hora), SpO₂, PAI, VO₂Max/carga/recuperación, pasos, calorías y batería. Sin permiso `Geolocation` y con filtro anti-GPS en el servidor.
2. **Intervals.icu (`intervals/sync_intervals.py`)**: entrenamientos detallados (~1 Hz en pulso, ritmo y cadencia), sueño, pulso en reposo (`rHR`) y **HRV (`rMSSD`)**, descartando cualquier campo GPS/coordenadas antes de guardar.
3. **Panel biométrico local (`dashboard/server.py`)**: aplicación web local solo en loopback (`http://127.0.0.1:8788`), tema **Negro OLED**, actualización en vivo por SSE, cero CDNs y 4 vistas ejecutivas:
   - **Veredicto y Cruce**: índice compuesto local reproducible, resumen de acciones y cruce **Ayer (T-1) → Noche y Hoy** comparando `Post-Trote` vs `Post-Pesas/Otros` vs `Post-Descanso`.
   - **Sueño y Noche**: gráfica nocturna multimodal unificada (**Fases + Pulso nocturno + SpO₂** con capas activables y scrubber minuto a minuto), 5 medidores de rangos adultos (AASM/NSF) y regularidad semanal.
   - **Ejercicios y Trote**: foco en el último trote y su huella en la noche siguiente, retroalimentación por tipo de ejercicio (`Run`, `VirtualRun`, `WeightTraining`, `Swim`, `Workout`) e inspector interactivo `~1 Hz`.
   - **Algoritmos, Auditoría y Diario**: comparativa auditable de algoritmos abiertos frente a las estimaciones cerradas del reloj (`*`), diario subjetivo local (`0600`) y registro completo día a día.

## Algoritmos abiertos auditados

Todos se ejecutan localmente sobre los archivos JSON en `data/` (excluidos de Git):

- **Carga interna calibrada — Banister TRIMPexp (1991) + Desacople aeróbico `Pa:Hr`**: integra la serie `~1 Hz` usando tu `rHR` real medida y `HRmax` observado en lugar de las zonas por defecto del reloj, cuantificando el sesgo porcentual sesión a sesión.
- **Recuperación autonómica — Plews (2012, 2014) & Buchheit (2014)**: calcula `ln(rMSSD)`, coeficiente de variación (`CV`), banda `SWC = ±0,5·SD` y relación `ln(rMSSD)/RR_s`.
- **Regularidad circadiana del sueño — Windred et al. (2024)**: mide desviación estándar de duración nocturna, amplitud máx−mín, saltos entre noches e inicios tras medianoche.
- **Control de calidad de señal**: detecta días parciales de estrés (`<16 h`, sesgo MNAR), clústeres de SpO₂ `<90 %` y alineación 1:1 de `heart_rate.today`.

> **Límites de hardware documentados:** el reloj óptico de muñeca no sustituye polisomnografía (EEG), suele subestimar pulso en fuerza (`WeightTraining`, Zhang et al., 2020) y la frecuencia respiratoria nocturna no está exportada por el puente actual (`null`, mostrada explícitamente sin interpolar).

## Configuración

1. Crea `.env` desde `.env.example` (nunca se sube a Git):
   ```bash
   cp .env.example .env
   chmod 600 .env
   openssl rand -hex 24   # pega el resultado en SYNC_TOKEN
   ```
2. Pega tu clave de Intervals.icu en `INTERVALS_API_KEY` (`Settings -> Developer Settings -> API Key`).

## Uso

### 1. Sincronizar Intervals.icu
```bash
python3 intervals/sync_intervals.py --days 30 --streams --max-streams 20
```

### 2. Receptor local + Mini-app Zepp OS
```bash
python3 server/receiver.py
```
Para enviar desde el iPhone a través de tu tailnet sin abrir puertos públicos:
```bash
tailscale serve --bg http://127.0.0.1:8787
```
Instala la mini-app en el Amazfit Bip 6 con Modo Desarrollador activo en Zepp:
```bash
cd watch-app
npm run login
npm run preview
```
En **Zepp -> BioSync -> Ajustes**, configura `https://<tu-equipo>.ts.net/ingest` y tu `SYNC_TOKEN`.

### 3. Abrir el panel biométrico local
```bash
python3 dashboard/server.py --host 127.0.0.1 --port 8788
```
Abre `http://127.0.0.1:8788` en tu navegador. El panel escucha **solo en loopback** (aislado de `tailscale serve` en el puerto `8787`) y aplica:
- Validación estricta de `Host` (anti DNS-rebinding), `Sec-Fetch-Site`, `Origin` y token `X-CSRF-Token` por sesión en peticiones `POST`.
- CSP estricta con `nonce` por petición, `style-src 'self'`, `require-trusted-types-for 'script'`, `X-Frame-Options: DENY` y `Cross-Origin-Resource-Policy: same-origin`.
- Filtro anti-GPS (`common_utils.strip_gps`) y permisos `0600` al guardar el diario o paquetes locales.

### 4. Resumen por terminal y pruebas
```bash
python3 tools/resumen.py
python3 -m unittest discover -s tests -v
```

## Automatización opcional (`systemd --user`)

- `bip6-receiver.service`: mantiene `server/receiver.py` activo en `127.0.0.1:8787`.
- `bip6-intervals.timer`: ejecuta `intervals/sync_intervals.py` al iniciar sesión y cada 4 horas.

```bash
systemctl --user status bip6-receiver.service bip6-intervals.timer
```
