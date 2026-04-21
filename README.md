# grafana-additions

Off-grid solar monitoring pipeline: Home Assistant + Solar Assistant + InfluxDB 2.x + Grafana, with
weather correlation from Open-Meteo and a historical backfill from the HA recorder database.

Built to answer a specific question — **"did moving panels to chase afternoon sun actually help,
and is mixing south with south/west panels on one MPPT dragging production down?"** — by plotting
per-MPPT production against cloud cover and shortwave irradiance, annotated with the exact
timestamps of physical panel changes.

## System under test

- **Inverter:** EG4 with 3 MPPTs (`pv_power_1/2/3`)
- **Batteries:** 2x JK BMS banks + EG4 internal bank, totaling ~1200 Ah usable
- **Data source:** Solar Assistant (Raspberry Pi, `192.168.50.56`) publishing MQTT
- **Compute:** batmon Hyper-V VM (`192.168.50.48`) running Docker (Influx + Grafana + Telegraf + Mosquitto)
- **HA:** separate VM at `192.168.50.115`, writes to Influx via the official integration

## Architecture

```
                     Open-Meteo API (irradiance, cloud, temp)
                              |
                              v  (REST sensors, 5-min poll)
 Solar Assistant ----MQTT---> Home Assistant --InfluxDB integration--\
    (Pi, .56)                    (VM, .115)                           \
       |                                                                v
       \----MQTT------> Telegraf (batmon) -----------------> InfluxDB 2.x
                                                             (batmon, .48)
                        home_assistant bucket  <-- HA live + recorder backfill
                        solar bucket           <-- Telegraf MQTT direct
                        battery_data bucket    <-- local battery MCU MQTT
                                                             |
                                                             v
                                                          Grafana
                                                      "Solar Production
                                                       vs Weather"
```

Two ingest paths land in Influx on purpose:

- **HA path** (`home_assistant` bucket): tagged with `entity_id`, matches HA's native integration
  schema so the recorder backfill merges seamlessly with live data. Also carries weather sensors
  and panel-change annotations.
- **Telegraf path** (`solar` bucket): higher-cadence raw MQTT tap, independent of HA availability.

## Files

| File | Purpose |
|---|---|
| `dashboard.json` | Grafana dashboard `solar-weather` — HA-bucket view, 9 panels, 30-day default range, annotated with panel-change events. Pulls from the `home_assistant` bucket (HA integration path). |
| `dashboard_solar.json` | Grafana dashboard `sa-mqtt` — raw MQTT view, 10 panels, 24-hour default range. Pulls from the `solar` bucket (Telegraf path) — per-MPPT power/voltage, per-JK-BMS SOC/power, cell-delta health, inverter temp. Independent of HA availability. |
| `backfill.py` | One-shot script: reads `home-assistant_v2.db` (HA recorder SQLite), writes hourly + 5-min stats for `sensor.solar_assistant_*` and `sensor.jk_*` into the `home_assistant` bucket using HA-compatible line protocol. |
| `ha-config.yaml` | Reference copy of the HA `configuration.yaml` additions: InfluxDB block, Open-Meteo REST sensors, Battery Bank template sensors (weighted-average SOC with stale-bank skip), panel-change `input_text` / `input_datetime` for annotations. |

## Battery bank math

System: **Sol-Ark inverter** in **closed-loop mode** with the two JK BMSes over CAN
(Sol-Ark takes SOC directly from JK BMS #1 as battery #1 on the CAN chain). Six
BMSes in parallel physically:

| Bank | Capacity | Role in SOC math |
|---|---|---|
| JK BMS #1 | 320 Ah | **Authoritative** — `sensor.jk_battery_soc` (also on Sol-Ark CAN) |
| JK BMS #2 | 320 Ah | **Authoritative** — `sensor.jk_bms_battery_2_soc` |
| EG4 rack pack #1-4 | 4x100 Ah | Ignored (SA reports pack-to-pack SOC drift across the 4 nodes; cell-level balance inside each pack is opaque because SA doesn't expose per-cell data for the EG4s — summing the 4 pack SOCs adds noise either way) |
| **Total nameplate** | **1040 Ah** | Used for remaining-Ah estimate only |

The `Battery Bank SOC` template is the **equal-weighted average of the two JK
BMSes**, matching what the inverter is controlling on. The EG4 per-pack SOCs
(`solar_assistant_state_of_charge_1..4`) and the Sol-Ark's voltage aggregate
(`solar_assistant_battery_state_of_charge`) are intentionally NOT summed —
the first group is noisy, the second is a derived estimate.

`Battery Bank Remaining Ah` assumes the parallel bank equilibrates at JK-average
SOC applied to the full 1040 Ah nameplate (since that's what the inverter's
closed-loop controller is effectively managing).

### Future work: EG4 per-pack SOC

The EG4 rack BMSes are wired to the Solar Assistant Pi but aren't reliably read
through SA. If you want per-pack EG4 visibility, options are:

- A direct BMS-to-MQTT poller on the Pi (same approach the JKs use)
- A Telegraf `inputs.serial` poller hitting the EG4 BMS protocol directly

Not yet implemented.

## Dashboard panels

1. Total PV Power (stat)
2. Battery Bank SOC (stat)
3. Shortwave Irradiance (stat)
4. Cloud Cover (stat)
5. Power per MPPT (timeseries, 3 lines)
6. Total PV Power vs Shortwave Irradiance (dual-axis timeseries)
7. MPPT Voltages (timeseries)
8. Battery SOC all banks
9. Weather: Cloud Cover & Temperature

Annotations on every panel mark physical panel changes logged via the HA
`input_text.panel_change_log` sensor.

## Setup

### Home Assistant

1. Copy the `influxdb:`, `rest:`, `template:`, `input_text:`, `input_datetime:` blocks from
   `ha-config.yaml` into your own `configuration.yaml`.
2. Add the matching keys to `secrets.yaml`:

   ```yaml
   influx_host: 192.168.50.48
   influx_org: home_monitoring
   influx_bucket_ha: home_assistant
   influx_token: <token-with-write-on-home_assistant>
   ```
3. Set the Open-Meteo latitude/longitude to your site in the REST URL.
4. Restart HA.

### InfluxDB / Grafana

- Create a bucket `home_assistant` in org `home_monitoring`.
- Create a Grafana InfluxDB (Flux) datasource pointing at the bucket. Note its `uid`.
- In `dashboard.json`, replace `cfjm8xrc610qoc` with your datasource `uid`
  (`sed -i 's/cfjm8xrc610qoc/<your-uid>/g' dashboard.json`).
- Import `dashboard.json` via **Grafana -> Dashboards -> Import**.

### Historical backfill (optional)

If you have existing HA recorder history you want in the same bucket:

```bash
# Pull the HA recorder DB to a working copy (do not read it in place while HA is running)
cp /config/home-assistant_v2.db ./ha_recorder.db

export INFLUX_TOKEN=<token>
export HA_RECORDER_DB=./ha_recorder.db
python3 backfill.py
```

The script writes to measurement `state` with tag `entity_id` and field `value`, matching the
live HA integration schema. It also tags `source=recorder_backfill` so you can distinguish
historical from live points if needed.

Adjust `PREFIX_OK` in the script to change which entities get backfilled.

## Security notes

- Secrets (`secrets.yaml*`, tokens, `.CFG` router backups, `.ovpn` files) are gitignored.
- `backfill.py` reads `INFLUX_TOKEN` from the environment — never commit the token.
- The HA recorder `.db` file is gitignored (typically 100s of MB to GB).

## License

MIT.
