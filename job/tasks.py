"""The scheduled job. One task per call:

  python job/tasks.py due now|forecast        prints due=, key= for the workflow
  python job/tasks.py rain OUT                ALERTS, the newest MRMS rain rate
  python job/tasks.py now OUT KEY             HRRR hour 01 of run KEY (YYYYMMDDHH), the aurora grid
  python job/tasks.py forecast OUT KEY        HRRR hours 02 to 33 of run KEY
  python job/tasks.py merge TASK OUT SITE     put one task's files into the published bundle
  python job/tasks.py test                    pack a known field, read it back, check the allowed error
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

UTC = dt.timezone.utc
MPH = 2.2369363
FAMILIES = {'rain': ['rain', 'storms'], 'now': ['now', 'sky'], 'forecast': ['forecast']}
FIELDS = [('temp', 'TMP', '2 m above ground'), ('u', 'UGRD', '10 m above ground'), ('v', 'VGRD', '10 m above ground'),
          ('gust', 'GUST', 'surface'), ('cloud', 'TCDC', 'entire atmosphere'), ('pres', 'MSLMA', 'mean sea level')]
WARNINGS = ['Tornado Warning', 'Severe Thunderstorm Warning']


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
        for back in range(0, 30):
            run = t - dt.timedelta(hours=back)
            if run.hour % 6 == 0 and lib.exists(hrrr_base(run, 33) + '.idx'):
                key = f'{run:%Y%m%d%H}'
                old = fam.get('forecast', {}).get('run', '')
                print(f'due={"true" if key > old else "false"}')
                print(f'key={key}')
                return
    print('due=false')
    print('key=')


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


def hrrr_layers(run, hour, with_rain):
    wanted = FIELDS + ([('rain', 'PRATE', 'surface')] if with_rain else [])
    f, keys, nbytes = lib.hrrr_fields(hrrr_base(run, hour), wanted)
    if f is None:
        return None, None, 0
    proj = lib.Lambert(keys)
    east, north = turn(f['u'], f['v'], keys, proj)
    half = lambda a: lib.block_mean(a, 2)  # noqa: E731
    out = {
        'temp': lib.pack('temp', [half((f['temp'] - 273.15) * 1.8 + 32)]),
        'wind': lib.pack('wind', [half(east * MPH), half(north * MPH), half(f['gust'] * MPH)]),
        'cloud': lib.pack('cloud', [half(f['cloud'])]),
        'pres': lib.pack('pres', [lib.block_mean(f['pres'] / 100.0, 4)]),
    }
    if with_rain:
        out['rain'] = lib.pack('rain', [half(f['rain'] * 3600.0)])
    return out, (keys, proj), nbytes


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
    hours = range(2, 34)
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
    east, north = turn(f['u'], f['v'], keys, proj)
    half = lambda a: lib.block_mean(a, 2)  # noqa: E731
    return {
        'rain': lib.pack('rain', [half(f['rain'] * 3600.0)]),
        'temp': lib.pack('temp', [half((f['temp'] - 273.15) * 1.8 + 32)]),
        'wind': lib.pack('wind', [half(east * MPH), half(north * MPH), half(f['gust'] * MPH)]),
        'cloud': lib.pack('cloud', [half(f['cloud'])]),
        'pres': lib.pack('pres', [lib.block_mean(f['pres'] / 100.0, 4)]),
    }, (keys, proj)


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
    # the warnings
    try:
        raw = lib.get(f'{lib.NWS}/alerts/active?status=actual&message_type=alert,update&event=' + ','.join(w.replace(' ', '%20') for w in WARNINGS), accept='application/geo+json')
        feats = json.loads(raw).get('features', [])
        storms = []
        for f in feats:
            p = f.get('properties', {})
            if not f.get('geometry'):
                continue
            storms.append({'id': p.get('id'), 'trackingCode': (p.get('parameters', {}).get('VTEC') or [None])[0], 'kind': p.get('event'),
                           'ends': p.get('ends') or p.get('expires'), 'polygon': f['geometry'].get('coordinates'),
                           'blocks': [], 'blockTime': None, 'echoTop': None, 'probSevere': None})
        storms.sort(key=lambda s: (WARNINGS.index(s['kind']) if s['kind'] in WARNINGS else 9, s['ends'] or ''))
        lib.dump(out / 'storms' / 'index.json', {'schema': lib.SCHEMA, 'generated': iso(now_utc()), 'activeWarnings': len(storms),
                                                'blocksBuilt': False, 'storms': storms[:8]})
        frag['storms'] = {'generated': iso(now_utc()), 'activeWarnings': len(storms), 'files': [{'path': 'storms/index.json', 'valid': iso(now_utc())}]}
    except Exception as e:  # noqa: BLE001  the warning list failing never loses the rain field
        print(f'alerts failed: {e}')
    lib.dump(out / 'fragment.json', frag)
    print(f'MEASURE task=short seconds={time.time() - t0:.1f}')


# ---------- merge ----------

def merge(task, out, site):
    site.mkdir(parents=True, exist_ok=True)
    try:
        idx = json.loads((site / 'index.json').read_text())
    except Exception:  # noqa: BLE001
        idx = {}
    if idx.get('schema') != lib.SCHEMA:
        idx = {'schema': lib.SCHEMA, 'families': {}}
    for p in list(site.iterdir()):  # nothing but the five families and the index is ever published
        if p.name not in ('rain', 'storms', 'now', 'forecast', 'sky', 'index.json'):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    frag = json.loads((out / 'fragment.json').read_text()) if (out / 'fragment.json').exists() else {}
    fam = idx['families']
    if task == 'rain':
        if 'rain' in frag:
            (site / 'rain').mkdir(exist_ok=True)
            for p in (out / 'rain').iterdir():
                shutil.copy2(p, site / 'rain' / p.name)
            new = frag['rain'].pop('new')
            files = [f for f in fam.get('rain', {}).get('files', []) if f['path'] != new['path'] and (site / f['path']).exists()] + [new]
            files = sorted(files, key=lambda f: f['valid'])[-12:]
            keep = {f['path'] for f in files}
            for p in (site / 'rain').glob('*.png'):
                if f'rain/{p.name}' not in keep:
                    p.unlink()
            fam['rain'] = frag['rain'] | {'files': files}
        if 'storms' in frag:
            shutil.rmtree(site / 'storms', ignore_errors=True)
            shutil.copytree(out / 'storms', site / 'storms')
            fam['storms'] = frag['storms']
    if task == 'now' and 'now' in frag:
        v = frag['now']['meta'].split('/')[1]
        shutil.rmtree(site / 'now', ignore_errors=True)
        shutil.copytree(out / 'now', site / 'now')
        fam['now'] = frag['now']
        if 'sky' in frag:
            shutil.rmtree(site / 'sky', ignore_errors=True)
            shutil.copytree(out / 'sky', site / 'sky')
            fam['sky'] = frag['sky']
        print(f'now is {v}')
    if task == 'forecast' and 'forecast' in frag:
        if frag['forecast']['run'] >= fam.get('forecast', {}).get('run', ''):
            shutil.rmtree(site / 'forecast', ignore_errors=True)
            shutil.copytree(out / 'forecast', site / 'forecast')
            fam['forecast'] = frag['forecast']
    idx['generated'] = iso(now_utc())
    lib.dump(site / 'index.json', idx)
    check(site)


def check(site):
    """Shape check: every file the index names exists; the index is under 20 KB."""
    idx = json.loads((site / 'index.json').read_text())
    assert isinstance(idx['schema'], int)
    missing = []
    for name, f in idx['families'].items():
        assert 'generated' in f, name
        paths = [f['meta']] if 'meta' in f else []
        for e in f.get('files', []):
            paths += e['files'] if 'files' in e else [e['path']]
        missing += [p for p in paths if not (site / p).exists()]
    size = (site / 'index.json').stat().st_size
    total = sum(p.stat().st_size for p in site.rglob('*') if p.is_file())
    largest = max((p.stat().st_size, str(p.relative_to(site))) for p in site.rglob('*') if p.is_file())
    print(f'MEASURE bundle bytes={total} files={sum(1 for p in site.rglob("*") if p.is_file())} indexBytes={size} largestFile={largest[0]} largestName={largest[1]} families={",".join(sorted(idx["families"]))}')
    assert not missing, f'index.json names files that are not there: {missing[:5]}'
    assert size < 20000, f'index.json is {size} bytes'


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
    elif cmd == 'merge':
        merge(sys.argv[2], pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4]))
    elif cmd == 'check':
        check(pathlib.Path(sys.argv[2]))
    elif cmd == 'test':
        test()
