"""The scheduled job. One task per call:

  python job/tasks.py due now|forecast        prints due=, key= for the workflow
  python job/tasks.py rain OUT                ALERTS, the newest MRMS rain rate
  python job/tasks.py now OUT KEY             HRRR hour 01 of run KEY (YYYYMMDDHH), the aurora grid
  python job/tasks.py forecast OUT KEY        HRRR hours 02 to 33 of run KEY
  python job/tasks.py test                    pack a known field, read it back, check the allowed error; the storm list, box and block
  python job/tasks.py real-error KEY HOUR     the same check on one real HRRR hour, against the field before packing
"""
import datetime as dt
import gzip
import json
import os
import pathlib
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import lib
import storms

UTC = dt.timezone.utc
MPH = 2.2369363
FAMILIES = {'rain': ['rain', 'storms'], 'now': ['now', 'sky'], 'forecast': ['forecast']}
FORECAST_HOURS = range(2, 34)  # the hours of a run the forecast task reads
FIELDS = [('temp', 'TMP', '2 m above ground'), ('u', 'UGRD', '10 m above ground'), ('v', 'VGRD', '10 m above ground'),
          ('gust', 'GUST', 'surface'), ('cloud', 'TCDC', 'entire atmosphere'), ('pres', 'MSLMA', 'mean sea level')]


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def now_utc():
    return dt.datetime.now(UTC)


def hrrr_base(run, hour):
    return f'{lib.HRRR}/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsfcf{hour:02d}.grib2'


def parse_key(key):
    return dt.datetime.strptime(key, '%Y%m%d%H').replace(tzinfo=UTC)


def published():
    try:
        raw = lib.get(f'{lib.BASE}/index.json?t={int(time.time())}', tries=2)
        idx = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001  nothing published yet reads as an empty index
        idx = {}
    return idx.get('families', {}) if idx.get('schema') == lib.SCHEMA else {}


# ---------- due ----------

def due(task):
    fam = published()
    t = now_utc().replace(minute=0, second=0, microsecond=0)
    if task == 'now':
        for back in range(0, 6):
            run = t - dt.timedelta(hours=back)
            if lib.exists(hrrr_base(run, 1) + '.idx'):
                key = f'{run:%Y%m%d%H}'
                print(f'due={"true" if fam.get("now", {}).get("run") != key else "false"}')
                print(f'key={key}')
                return
    if task == 'forecast':
        is_due, key = forecast_due(fam.get('forecast', {}).get('run', ''), t, lambda run, h: lib.exists(hrrr_base(run, h) + '.idx'))
        print(f'due={"true" if is_due else "false"}')
        print(f'key={key}')
        return
    print('due=false')
    print('key=')


def forecast_due(old, t, up):
    """(due, key) for the forecast task. old: the run published; t: this hour; up(run, hour): is that hour's index posted.

    A run is taken only when the index of every hour the task reads is posted. NOAA does not post
    the hours in order: on Dec 10, 2026, 01:32 UTC hour 33 of the 00 UTC run was up and hour 32 was
    not, the task was called due on hour 33 alone and failed (run 48449226136). A newer run that is
    not whole yet is passed over for an older whole one, which is due only if it is newer than the
    one published.
    """
    for back in range(0, 30):
        run = t - dt.timedelta(hours=back)
        if run.hour % 6 or not up(run, FORECAST_HOURS[-1]):
            continue
        key = f'{run:%Y%m%d%H}'
        if key <= old:
            return False, key
        with ThreadPoolExecutor(8) as pool:
            missing = [h for h, there in zip(FORECAST_HOURS, pool.map(lambda h: up(run, h), FORECAST_HOURS)) if not there]
        if not missing:
            return True, key
        print(f'MEASURE due forecast run={key} is not whole yet: hours {missing} are not posted', file=sys.stderr)
    return False, ''


# ---------- HRRR ----------

_grid = {}


def turn(u, v, keys, proj):
    """Wind parts along the grid's own axes turned to true east and north."""
    if not keys.get('uvRelativeToGrid'):
        return u, v
    if 'angle' not in _grid:
        jj, ii = np.mgrid[proj.ny - 1:-1:-1, 0:proj.nx]  # rows north to south
        _, lon = proj.latlon(ii, jj)
        _grid['angle'] = proj.n * (np.radians(lon) - proj.lon0)
    a = _grid['angle']
    return u * np.cos(a) + v * np.sin(a), -u * np.sin(a) + v * np.cos(a)


def layer_fields(f, keys, proj):
    """Decoded HRRR fields to each layer's fields in the layer's unit, on the published grid, before packing."""
    east, north = turn(f['u'], f['v'], keys, proj)
    half = lambda a: lib.block_mean(a, 2)  # noqa: E731
    out = {
        'temp': [half((f['temp'] - 273.15) * 1.8 + 32)],
        'wind': [half(east * MPH), half(north * MPH), half(f['gust'] * MPH)],
        'cloud': [half(f['cloud'])],
        'pres': [lib.block_mean(f['pres'] / 100.0, 4)],
    }
    if 'rain' in f:
        out = {'rain': [half(f['rain'] * 3600.0)]} | out
    return out


def hrrr_layers(run, hour, with_rain):
    wanted = FIELDS + ([('rain', 'PRATE', 'surface')] if with_rain else [])
    f, keys, nbytes = lib.hrrr_fields(hrrr_base(run, hour), wanted)
    if f is None:
        return None, None, 0
    proj = lib.Lambert(keys)
    return {l: lib.pack(l, v) for l, v in layer_fields(f, keys, proj).items()}, (keys, proj), nbytes


def real_error(key, hour):
    """Row 8: each layer of one real run, packed, written, read back, against the field before packing."""
    run = parse_key(key)
    f, keys, _ = lib.hrrr_fields(hrrr_base(run, hour), FIELDS + [('rain', 'PRATE', 'surface')])
    ok = True
    for layer, fields in layer_fields(f, keys, lib.Lambert(keys)).items():
        back = lib.unpack(layer, lib.unpng(lib.png(lib.pack(layer, fields))))
        s = lib.SCALES[layer]
        worst, clipped = 0.0, 0
        for c, a, b in zip(s['channels'], fields, back):
            top = c['offset'] + c['step'] * c['max']
            inside = (a >= c['offset'] - c['step'] / 2) & (a <= top + c['step'] / 2)
            clipped += int((~inside & ~np.isnan(a)).sum())
            worst = max(worst, float(np.nanmax(np.abs(b - a)[inside])))
            assert int(np.isnan(a).sum()) == int(np.isnan(b).sum()), f'{layer}: no data cells differ'
        good = worst <= s['allowedError'] + 1e-6
        ok = ok and good
        print(f'ROW8 {layer} run={key} hour={hour:02d} largestError={worst:.4f} allowed={s["allowedError"]} cellsOutOfRange={clipped} {"pass" if good else "FAIL"}')
    print('ROW8 pass' if ok else 'ROW8 FAIL')


def grid_meta(keys, proj, layers, extra):
    return {
        'schema': lib.SCHEMA, 'grid': proj.meta(), 'windParts': 'true east and true north',
        'sourceWindRelativeToGrid': bool(keys.get('uvRelativeToGrid')),
        'layers': {l: lib.layer_meta(l, *( (450, 265, 4) if l == 'pres' else (900, 530, 2))) for l in layers},
    } | extra


def task_now(out, key):
    run = parse_key(key)
    valid = run + dt.timedelta(hours=1)
    v = f'{valid:%Y%m%d%H}'
    t0 = time.time()
    layers, (keys, proj), nbytes = hrrr_layers(run, 1, False)
    files = []
    for name, arr in layers.items():
        p = out / 'now' / v / f'{name}.png'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(lib.png(arr))
        files.append({'path': f'now/{v}/{name}.png', 'valid': iso(valid), 'bytes': p.stat().st_size})
    lib.dump(out / 'now' / v / 'meta.json', grid_meta(keys, proj, layers, {'run': key, 'valid': iso(valid), 'source': 'HRRR'}))
    frag = {'now': {'generated': iso(now_utc()), 'run': key, 'valid': iso(valid), 'meta': f'now/{v}/meta.json', 'files': files}}
    print(f'MEASURE task=now fetchedBytes={nbytes} seconds={time.time() - t0:.1f} largestFile={max(f["bytes"] for f in files)}')
    if os.environ.get('FETCH_SWPC', 'true') == 'true':
        try:
            frag['sky'] = task_sky(out)
        except Exception as e:  # noqa: BLE001  the aurora file is never a reason to lose the hour
            print(f'sky failed: {e}')
    lib.dump(out / 'fragment.json', frag)


def task_sky(out):
    raw = json.loads(lib.get(lib.SWPC))
    grid = np.full((31, 61), 0, dtype=np.int32)
    for lon, lat, val in raw['coordinates']:
        if 24 <= lat <= 54 and 234 <= lon <= 294:
            grid[54 - lat, lon - 234] = val
    obj = {'schema': lib.SCHEMA, 'source': 'NOAA Space Weather Prediction Center, OVATION aurora',
           'observation': raw.get('Observation Time'), 'forecast': raw.get('Forecast Time'),
           'north': 54, 'south': 24, 'west': -126, 'east': -66, 'rows': 31, 'columns': 61,
           'order': 'rows north to south, columns west to east, one value per whole degree',
           'values': grid.reshape(-1).tolist()}
    lib.dump(out / 'sky' / 'aurora.json', obj)
    return {'generated': iso(now_utc()), 'observation': obj['observation'], 'forecast': obj['forecast'],
            'files': [{'path': 'sky/aurora.json', 'valid': obj['forecast']}]}


def task_forecast(out, key):
    run = parse_key(key)
    hold = float(os.environ.get('HOLD_FORECAST_MINUTES') or 0)
    hours = FORECAST_HOURS
    t0 = time.time()
    total, largest, entries, gm = 0, 0, [], None

    def one(h):
        return h, hrrr_layers_bytes(run, h)

    with ThreadPoolExecutor(3) as pool:
        for h, (msgs, keys, nbytes) in pool.map(one, hours):
            layers, kp = pack_hour(msgs, keys)
            gm = gm or kp
            total += nbytes
            valid = run + dt.timedelta(hours=h)
            names = []
            for name, arr in layers.items():
                p = out / 'forecast' / key / f'{name}-f{h:02d}.png'
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(lib.png(arr))
                largest = max(largest, p.stat().st_size)
                names.append(f'forecast/{key}/{name}-f{h:02d}.png')
            entries.append({'valid': iso(valid), 'files': names})
    lib.dump(out / 'forecast' / key / 'meta.json', grid_meta(gm[0], gm[1], ['rain', 'temp', 'wind', 'cloud', 'pres'], {'run': key, 'source': 'HRRR'}))
    lib.dump(out / 'fragment.json', {'forecast': {'generated': iso(now_utc()), 'run': key, 'meta': f'forecast/{key}/meta.json', 'files': entries}})
    size = sum(p.stat().st_size for p in (out / 'forecast').rglob('*') if p.is_file())
    print(f'MEASURE task=forecast hours={len(entries)} fetchedBytes={total} seconds={time.time() - t0:.1f} outBytes={size} largestFile={largest}')
    if hold:
        print(f'test switch: holding the forecast task for {hold} minutes')
        time.sleep(hold * 60)


def hrrr_layers_bytes(run, h):
    """Fetch only (safe in a thread); decoding stays in the main thread."""
    base = hrrr_base(run, h)
    idx = lib.get(base + '.idx')
    if idx is None:
        raise RuntimeError(f'{base}.idx is not there')
    lines = [l.split(':') for l in idx.decode().strip().split('\n')]
    msgs, nbytes = {}, len(idx)
    for name, var, level in FIELDS + [('rain', 'PRATE', 'surface')]:
        n = next(i for i, l in enumerate(lines) if l[3] == var and l[4] == level)
        end = int(lines[n + 1][1]) - 1 if n + 1 < len(lines) else None
        msgs[name] = lib.get(base, rng=(int(lines[n][1]), end))
        nbytes += len(msgs[name])
    return msgs, None, nbytes


def pack_hour(msgs, _):
    f, keys = {}, None
    for name, m in msgs.items():
        f[name], k = lib.decode(m)
        keys = keys or k
    proj = lib.Lambert(keys)
    return {l: lib.pack(l, v) for l, v in layer_fields(f, keys, proj).items()}, (keys, proj)


# ---------- rain and storms ----------

HRRR_GRID = {'LaDInDegrees': 38.5, 'LoVInDegrees': 262.5, 'Latin1InDegrees': 38.5, 'DxInMetres': 3000.0, 'Nx': 1799, 'Ny': 1059,
             'latitudeOfFirstGridPointInDegrees': 21.138123, 'longitudeOfFirstGridPointInDegrees': 237.280472}


def newest_mrms(product):
    for back in (0, 1):
        day = now_utc() - dt.timedelta(days=back)
        xml = lib.get(f'{lib.MRMS}/?list-type=2&prefix=CONUS/{product}/{day:%Y%m%d}/&start-after=CONUS/{product}/{day:%Y%m%d}/MRMS_{product}_{(now_utc() - dt.timedelta(minutes=50)):%Y%m%d-%H%M%S}')
        names = re.findall(r'<Key>([^<]+\.grib2\.gz)</Key>', xml.decode()) if xml else []
        if not names and back == 0:
            xml = lib.get(f'{lib.MRMS}/?list-type=2&prefix=CONUS/{product}/{day:%Y%m%d}/')
            names = re.findall(r'<Key>([^<]+\.grib2\.gz)</Key>', xml.decode()) if xml else []
        if names:
            return sorted(names)[-1]
    return None


def task_rain(out):
    t0 = time.time()
    frag = {}
    # the rain field
    name = newest_mrms('PrecipRate_00.00')
    nbytes = 0
    if name:
        stamp = re.search(r'(\d{8}-\d{6})', name).group(1)
        when = dt.datetime.strptime(stamp, '%Y%m%d-%H%M%S').replace(tzinfo=UTC)
        gz = lib.get(f'{lib.MRMS}/{name}')
        nbytes += len(gz)
        a, keys = lib.decode(gzip.decompress(gz))
        a = a.astype(np.float32)
        a[a < 0] = np.nan  # MRMS marks no coverage and missing with negative values
        proj = lib.Lambert(HRRR_GRID)
        ny, nx = a.shape
        lat1, lon1 = keys['latitudeOfFirstGridPointInDegrees'], ((keys['longitudeOfFirstGridPointInDegrees'] + 180) % 360) - 180
        dlon, dlat = keys['iDirectionIncrementInDegrees'], keys['jDirectionIncrementInDegrees']
        lats = lat1 - dlat * np.arange(ny) if not keys.get('jScansPositively') else lat1 + dlat * np.arange(ny)[::-1]
        lons = lon1 + dlon * np.arange(nx)
        H, W = 530, 900
        tot = np.zeros(H * W)
        cnt = np.zeros(H * W)
        for r0 in range(0, ny, 500):
            la = lats[r0:r0 + 500][:, None] + np.zeros((1, nx))
            lo = np.zeros((la.shape[0], 1)) + lons[None, :]
            i, j = proj.ij(la, lo)
            ci = np.floor((i + 0.5) / 2).astype(np.int64)
            cj = np.floor((j + 0.5) / 2).astype(np.int64)
            v = a[r0:r0 + 500]
            ok = (ci >= 0) & (ci < W) & (cj >= 0) & (cj < H) & ~np.isnan(v)
            cell = ((H - 1 - cj[ok]) * W + ci[ok])
            tot += np.bincount(cell, weights=v[ok], minlength=H * W)
            cnt += np.bincount(cell, minlength=H * W)
        with np.errstate(all='ignore'):
            field = np.where(cnt > 0, tot / cnt, np.nan).reshape(H, W)
        p = out / 'rain' / f'{stamp}.png'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(lib.png(lib.pack('rain', [field])))
        lib.dump(out / 'rain' / 'meta.json', {'schema': lib.SCHEMA, 'grid': proj.meta(), 'source': 'MRMS PrecipRate',
                                              'layers': {'rain': lib.layer_meta('rain', W, H, 2)}})
        frag['rain'] = {'generated': iso(now_utc()), 'meta': 'rain/meta.json',
                        'new': {'path': f'rain/{stamp}.png', 'valid': iso(when), 'source': name.split('/')[-1]}}
        print(f'MEASURE task=rain fetchedBytes={nbytes} seconds={time.time() - t0:.1f} file={p.stat().st_size} cellsWithData={int((cnt > 0).sum())}')
    # the warnings and the storm blocks
    try:
        if os.environ.get('TEST_FEED'):
            feats = json.loads(pathlib.Path(os.environ['TEST_FEED']).read_text())['features']
        else:
            raw = lib.get(f'{lib.NWS}/alerts/active?status=actual&event=' + ','.join(w.replace(' ', '%20') for w in storms.KINDS), accept='application/geo+json')
            feats = json.loads(raw).get('features', [])
        ts = time.time()
        listed = storms.storm_list(feats, now_utc())
        first = listed[:8]
        got = 0
        try:
            got = storms.build(first, out)
            built = True
        except Exception as e:  # noqa: BLE001  the blocks failing never loses the warning list
            print(f'storm blocks failed: {e}')
            built = False
            for s in first:
                for k in [k for k in s if k.startswith('_')]:
                    del s[k]
        lib.dump(out / 'storms' / 'index.json', {'schema': lib.SCHEMA, 'generated': iso(now_utc()), 'activeWarnings': len(listed),
                                                'blocksBuilt': built, 'storms': first})
        files = [{'path': 'storms/index.json', 'valid': iso(now_utc())}]
        for s in first:
            if s['block']:
                files += [{'path': s['block']['levels'], 'valid': s['blockTime']}, {'path': s['block']['json'], 'valid': s['blockTime']}]
        frag['storms'] = {'generated': iso(now_utc()), 'activeWarnings': len(listed), 'blocksBuilt': built, 'files': files}
        sizes = [p.stat().st_size for p in (out / 'storms').rglob('*.png')]
        print(f'MEASURE task=storms warnings={len(listed)} blocks={sum(1 for s in first if s["block"])} fetchedBytes={got} seconds={time.time() - ts:.1f} '
              f'largestBlock={max(sizes) if sizes else 0} blockBytes={sum(sizes)}')
    except Exception as e:  # noqa: BLE001  the warning list failing never loses the rain field
        print(f'alerts failed: {e}')
    lib.dump(out / 'fragment.json', frag)
    print(f'MEASURE task=short seconds={time.time() - t0:.1f}')


# ---------- the packing test ----------

def test():
    rng = np.random.default_rng(1)
    worst = {}
    cases = {
        'rain': [rng.uniform(0, 127, (53, 90))], 'temp': [rng.uniform(-60, 130.5, (53, 90))],
        'wind': [rng.uniform(-127, 127, (53, 90)), rng.uniform(-127, 127, (53, 90)), rng.uniform(0, 254, (53, 90))],
        'cloud': [rng.uniform(0, 100, (53, 90))], 'pres': [rng.uniform(900, 1090, (27, 45))],
    }
    for layer, fields in cases.items():
        fields[0][3, 4] = np.nan
        back = lib.unpack(layer, lib.unpng(lib.png(lib.pack(layer, fields))))
        err = max(float(np.nanmax(np.abs(b - f))) for b, f in zip(back, fields))
        assert np.isnan(back[0][3, 4]), f'{layer}: the no data byte did not come back'
        allowed = lib.SCALES[layer]['allowedError']
        worst[layer] = err
        assert err <= allowed + 1e-9, f'{layer}: error {err} is over {allowed}'
        print(f'TEST {layer}: largest error {err:.4f}, allowed {allowed}')
    # the storm list: 10 warnings, 2 of them Tornado Warnings, give 8 storms with the 2 first (8.2)
    now = now_utc()
    feed = []
    for n in range(10):
        tor = n in (4, 7)
        feed.append({'geometry': {'type': 'Polygon', 'coordinates': [[[-84.5, 33.66], [-84.44, 33.9], [-83.92, 34.06], [-83.86, 33.84], [-84.5, 33.66]]]},
                     'properties': {'event': storms.KINDS[0 if tor else 1], 'messageType': 'Alert', 'sent': iso(now - dt.timedelta(minutes=n)),
                                    'ends': iso(now + dt.timedelta(minutes=30)),
                                    'parameters': {'VTEC': [f'/O.NEW.KFFC.{"TO" if tor else "SV"}.W.{100 + n:04d}.260619T0138Z-260619T0300Z/'],
                                                   'maxWindGust': [f'{60 + n} MPH'], 'maxHailSize': ['Up to .75'],
                                                   'thunderstormDamageThreat': ['CONSIDERABLE'] if n == 9 else []}}})
    feed.append(dict(feed[0], properties=dict(feed[0]['properties'], ends=iso(now - dt.timedelta(minutes=1)), parameters={'VTEC': ['/O.NEW.KFFC.SV.W.0999.260619T0138Z-260619T0300Z/']})))
    feed.append(dict(feed[1], properties=dict(feed[1]['properties'], sent=iso(now), messageType='Cancel')))
    got = storms.storm_list(feed, now)
    assert len(got) == 9 and [s['kind'] for s in got[:8]] == [storms.KINDS[0]] * 2 + [storms.KINDS[1]] * 6, [s['id'] for s in got]
    assert got[2]['id'] == 'kffc-sv-0109' and got[3]['maxWindGust'] == 68 and got[0]['maxHailSize'] == 0.75, got[2:4]
    assert all(s['id'] not in ('kffc-sv-0999', 'kffc-sv-0101') for s in got)
    print('TEST storm list: 10 warnings give 8 storms, the 2 Tornado Warnings first; ended and cancelled ones dropped')
    box = storms.box_for(feed[0]['geometry']['coordinates'][0])
    assert box == {'west': -84.83, 'south': 33.32, 'east': -83.53, 'north': 34.4, 'columns': 130, 'rows': 108, 'sideKm': 120.0}, box
    dbz = np.array([[-999.0, -99.0, -9.75, -9.5, 20.0, 62.0, 200.0, np.nan]])
    assert storms.to_bytes(dbz).tolist() == [[0, 0, 0, 1, 60, 144, 255, 0]], storms.to_bytes(dbz).tolist()
    lon, lat = storms.centres(box)
    mask = storms.inside(feed[0]['geometry']['coordinates'][0], lon, lat)
    assert mask[int(round((34.4 - 0.005 - 33.862) / 0.01)), int(round((-84.177 + 84.83 - 0.005) / 0.01))] and not mask[0, 0]
    levels = [storms.to_bytes(np.full((108, 130), 30.0 + n)) for n in range(33)]
    back = lib.unpng(storms.block_png(levels))
    assert back.shape == (108, 33 * 130) and (back[:, 130 * 5:130 * 6] == levels[5]).all()
    prof = storms.profile(levels, mask, lon, lat)
    assert len(prof) == 33 and prof[0]['maxDbz'] == 30.0 and prof[0]['areaKm2'] > 1000 and abs(prof[0]['centre'][0] + 84.177) < 0.02, prof[0]
    print(f'TEST storm box, bytes, slices and profile: box {box["columns"]} by {box["rows"]}, area inside the polygon {prof[0]["areaKm2"]} square km, centre {prof[0]["centre"]}')
    # the forecast is due only on a run whose every hour is posted
    hour = dt.datetime(2026, 12, 10, 1, tzinfo=UTC)
    run00, run18 = hour.replace(hour=0), hour.replace(hour=18) - dt.timedelta(days=1)
    posted = {(run00, h) for h in FORECAST_HOURS if h != 32} | {(run18, h) for h in FORECAST_HOURS}
    up = lambda run, h: (run, h) in posted  # noqa: E731
    assert forecast_due('2026120918', hour, up) == (False, '2026120918'), 'hour 32 of the 00 run is missing and the 18 run is published: not due'
    assert forecast_due('2026120912', hour, up) == (True, '2026120918'), 'the 00 run is not whole: the whole 18 run is due over the 12 run'
    posted.add((run00, 32))
    assert forecast_due('2026120918', hour, up) == (True, '2026121000'), 'every hour of the 00 run is posted: due'
    assert forecast_due('2026121000', hour, up) == (False, '2026121000') and forecast_due('', hour, lambda run, h: False) == (False, '')
    print('TEST forecast due: a run with an hour not posted is passed over; whole, it is due; published, it is not')
    import merge
    merge.test()
    print('TEST pass')


if __name__ == '__main__':
    cmd = sys.argv[1]
    if cmd == 'due':
        due(sys.argv[2])
    elif cmd == 'rain':
        task_rain(pathlib.Path(sys.argv[2]))
    elif cmd == 'now':
        task_now(pathlib.Path(sys.argv[2]), sys.argv[3])
    elif cmd == 'forecast':
        task_forecast(pathlib.Path(sys.argv[2]), sys.argv[3])
    elif cmd == 'test':
        test()
    elif cmd == 'real-error':
        real_error(sys.argv[2], int(sys.argv[3]))
