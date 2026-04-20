"""Backfill HA recorder statistics into Influx home_assistant bucket.

Writes each stat point as: measurement=state, tag entity_id, field value (mean).
Matches the live HA influxdb integration schema, so dashboard queries
filtering by entity_id pick up historical + live data seamlessly.
"""
import os
import sqlite3
import sys
import urllib.request
import urllib.parse

# Config via env vars; override defaults as needed
DB         = os.environ.get('HA_RECORDER_DB', r'F:\grafana-additions\ha_recorder.db')
INFLUX_URL = os.environ.get('INFLUX_URL', 'http://192.168.50.48:8086/api/v2/write')
ORG        = os.environ.get('INFLUX_ORG', 'home_monitoring')
BUCKET     = os.environ.get('INFLUX_BUCKET', 'home_assistant')
TOKEN      = os.environ.get('INFLUX_TOKEN')  # required
BATCH      = int(os.environ.get('INFLUX_BATCH', '5000'))
PREFIX_OK  = ('sensor.solar_assistant', 'sensor.jk_')

if not TOKEN:
    sys.exit('ERROR: set INFLUX_TOKEN environment variable before running')

def esc(s):
    # escape commas, spaces, = in tag values
    return s.replace(',', r'\,').replace(' ', r'\ ').replace('=', r'\=')

def post(lines):
    body = '\n'.join(lines).encode()
    url = f'{INFLUX_URL}?org={ORG}&bucket={BUCKET}&precision=ns'
    req = urllib.request.Request(url, data=body, method='POST', headers={
        'Authorization': f'Token {TOKEN}',
        'Content-Type': 'text/plain; charset=utf-8',
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        print(f'HTTP {e.code}: {e.read()[:500]}', file=sys.stderr)
        raise

con = sqlite3.connect(DB)
cur = con.cursor()

# metadata_id -> entity_id (no sensor. prefix)
meta = {}
for mid, sid, _unit in cur.execute(
    "SELECT id, statistic_id, unit_of_measurement FROM statistics_meta "
    "WHERE statistic_id LIKE 'sensor.solar_assistant%' "
    "   OR statistic_id LIKE 'sensor.jk_%'"
):
    meta[mid] = sid.replace('sensor.', '', 1)

ids = ','.join(str(i) for i in meta)
print(f'Backfilling {len(meta)} entities to {BUCKET}...')

total = 0
for table in ('statistics', 'statistics_short_term'):
    print(f'\n== {table} ==')
    q = f"SELECT metadata_id, start_ts, mean FROM {table} WHERE metadata_id IN ({ids}) AND mean IS NOT NULL ORDER BY start_ts"
    cur2 = con.cursor()
    cur2.execute(q)
    batch = []
    n = 0
    while True:
        rows = cur2.fetchmany(BATCH)
        if not rows: break
        for mid, ts, mean in rows:
            entity = meta[mid]
            ts_ns = int(ts * 1_000_000_000)
            batch.append(f'state,entity_id={esc(entity)},source=recorder_backfill value={mean} {ts_ns}')
        post(batch)
        n += len(batch)
        batch = []
        if n % 50000 == 0:
            print(f'  {n:,} points written...')
    print(f'  {table} done: {n:,} points')
    total += n

print(f'\nTOTAL: {total:,} points backfilled')
