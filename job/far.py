"""The far field: the surface pressure of the coming hours at the places the country's field
does not reach (Alaska, Hawaii, Puerto Rico and the Virgin Islands).

  python job/far.py due            is a bake due? prints due=, key=, have= for the workflow
  python job/far.py bake OUT KEY   bakes the GFS run KEY (YYYYMMDDHH) into OUT/far
  python job/far.py check FOLDER   shape check of a baked far folder; needs no packages
  python job/far.py test           the packing, the picture and the check, with no network

Source: GFS 0.25 degree, PRES at the surface, from NOAA's open bucket. No key.
A run is read by byte range, about 0.9 MB an hour, 24 hours of it. Four runs a day.

What is published, always under the same names, so nothing piles up:
  far/index.json    the list: the time it was made, the GFS run and its time, one entry an hour
  far/meta.json     the grid and the packing, with the same two times
  far/pres-HH.png   one picture for each valid hour, HH the hour of the day in UTC

The form of a picture:
  cells of latitude and longitude, 0.25 degree a cell, from 17N 172E (south-west) to 72N 64W, north row first;
  a cell is the surface pressure in hPa, 2 bytes (red high, green low, blue 0), value = 400 + 0.02 x stored;
  65535 marks a cell outside the three boxes below, so the lower 48, Canada and the open sea hold no value.

This task stands apart from the country's tasks. Nothing waits on it; when it fails the files
published last stay where they are (job.yml, job/far-ride.sh).
"""
import datetime as dt
import json
import os
import pathlib
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib

GFS = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com'
BASE = 'https://brandonchurch93.github.io/Weather-App-Data'
UA = 'Weather-App-Data (https://github.com/BrandonChurch93/Weather-App)'
UTC = dt.timezone.utc
SCHEMA = 1
CELL = 0.25
SOUTH, NORTH = 17.0, 72.0
WEST, EAST = 172.0, 296.0  # degrees east, 0 to 360: 172E to 64W
# (south, north, west, east), west and east in degrees east, 0 to 360
BOXES = {
    'alaska': (50.0, 72.0, 172.0, 230.0),
    'hawaii': (18.0, 23.5, 199.0, 206.0),
    'puerto-rico-virgin-islands': (17.0, 19.5, 291.5, 296.0),
}
OFFSET, STEP, HIGHEST, NO_DATA = 400.0, 0.02, 65534, 65535
# The hours of a run that are baked. A run is posted about 4.5 hours after its time and the next one 6 hours
# later; the app reads the hour nearest the clock and the seven after it. With one run missed, the last hour
# asked for before the run after it is published is hour 24. Hours 3 to 26 hold that with 2 hours to spare,
# and are the most that fit: a picture is named by its hour of the day, and a day has 24.
HOURS = range(3, 27)
RUNS_BACK = 5  # how many runs back from the clock are looked at: 30 hours
PLACES = [('anchorage-ak', 61.2181, -149.9003), ('honolulu-hi', 21.3069, -157.8583), ('san-juan-pr', 18.4655, -66.1057)]


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def now_utc():
    return dt.datetime.now(UTC)


def parse_key(key):
    return dt.datetime.strptime(key, '%Y%m%d%H').replace(tzinfo=UTC)


def get(url, rng=None, tries=3, timeout=90):
    for _ in range(tries):
        headers = {'User-Agent': UA}
        if rng:
            headers['Range'] = f'bytes={rng[0]}-{"" if rng[1] is None else rng[1]}'
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
        except Exception:  # noqa: BLE001  a network fault is tried again
            pass
        time.sleep(3)
    return None


def gfs_file(run, lead):
    return f'{GFS}/gfs.{run:%Y%m%d}/{run:%H}/atmos/gfs.t{run:%H}z.pgrb2.0p25.f{lead:03d}'


# ---------- due ----------

def newest_run(now):
    """The newest GFS run whose last baked hour is posted, or None."""
    t = now.replace(minute=0, second=0, microsecond=0)
    t -= dt.timedelta(hours=t.hour % 6)
    for _ in range(RUNS_BACK):
        if get(gfs_file(t, HOURS[-1]) + '.idx', tries=2, timeout=30) is not None:
            return t
        t -= dt.timedelta(hours=6)
    return None


def published_run():
    """The run of the far list at the public address, or '' when there is none or it cannot be read."""
    raw = get(f'{BASE}/far/index.json?t={int(time.time())}', tries=2, timeout=30)
    try:
        return str(json.loads(raw)['run'])
    except Exception:  # noqa: BLE001
        return ''


def due():
    run = newest_run(now_utc())
    key = f'{run:%Y%m%d%H}' if run else ''
    old = published_run()
    is_due = bool(key) and key > old
    have = 'false'
    if os.environ.get("FAR_FORCE") == "true" and key:  # test switch: bake again
        is_due = True
    elif is_due and os.environ.get('GITHUB_REPOSITORY'):
        try:
            prefix = os.environ.get('FAR_PREFIX') or 'task-far-'
            r = subprocess.run(['gh', 'api', f'repos/{os.environ["GITHUB_REPOSITORY"]}/actions/artifacts?name={prefix}{key}&per_page=5'],
                               capture_output=True, text=True, timeout=60)
            have = 'true' if any(not a['expired'] for a in json.loads(r.stdout).get('artifacts', [])) else 'false'
        except Exception:  # noqa: BLE001  not knowing means baking
            have = 'false'
    print(f'due={"true" if is_due else "false"}\nkey={key}\nhave={have}\npublished={old}')


# ---------- the picture ----------

def cut(globe):
    """The picture's cells out of the globe (rows north to south, columns from 0 east), with no value outside the boxes."""
    import numpy as np
    r0, r1 = int(round((90 - NORTH) / CELL)), int(round((90 - SOUTH) / CELL))
    c0, c1 = int(round(WEST / CELL)), int(round(EAST / CELL))
    part = globe[r0:r1 + 1, c0:c1 + 1].copy()
    lat = NORTH - CELL * np.arange(part.shape[0])[:, None]
    lon = WEST + CELL * np.arange(part.shape[1])[None, :]
    inside = np.zeros(part.shape, bool)
    for s, n, w, e in BOXES.values():
        inside |= (lat >= s) & (lat <= n) & (lon >= w) & (lon <= e)
    part[~inside] = np.nan
    return part


def pack(field):
    import numpy as np
    b = np.rint((field - OFFSET) / STEP)
    b = np.where(np.isnan(field), NO_DATA, np.clip(b, 0, HIGHEST)).astype(np.uint16)
    return np.stack([(b >> 8).astype(np.uint8), (b & 255).astype(np.uint8), np.zeros(b.shape, np.uint8)], axis=-1)


def unpack(arr):
    import numpy as np
    b = arr[..., 0].astype(np.uint32) * 256 + arr[..., 1]
    return np.where(b == NO_DATA, np.nan, OFFSET + STEP * b)


def png(arr):
    """An 8 bit RGB PNG, as the job writes its fields: three row filters tried, the smallest kept."""
    import numpy as np
    h, w, ch = arr.shape
    flat = np.ascontiguousarray(arr).reshape(h, w * ch)
    up = flat.copy()
    up[1:] = flat[1:] - flat[:-1]
    sub = flat.copy()
    sub[:, ch:] = flat[:, ch:] - flat[:, :-ch]
    best = None
    for code, d in ((0, flat), (2, up), (1, sub)):
        z = zlib.compress(np.concatenate([np.full((h, 1), code, np.uint8), d], axis=1).tobytes(), 9)
        if best is None or len(z) < len(best):
            best = z

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', best) + chunk(b'IEND', b'')


def at(field, lat, lon):
    """The nearest cell of the picture to a place, or None outside it."""
    import numpy as np
    r = int(round((NORTH - lat) / CELL))
    c = int(round(((lon - WEST) % 360) / CELL))
    if r < 0 or c < 0 or r >= field.shape[0] or c >= field.shape[1] or np.isnan(field[r, c]):
        return None
    return float(field[r, c])


def surface_pressure(base):
    """The PRES surface message of one GFS file by byte range: (hPa, rows north to south over the globe, bytes read)."""
    import eccodes
    import numpy as np
    idx = get(base + '.idx')
    if idx is None:
        return None, 0
    lines = [l.split(':') for l in idx.decode().strip().split('\n')]
    for n, l in enumerate(lines):
        if l[3] == 'PRES' and l[4] == 'surface':
            msg = get(base, (int(l[1]), int(lines[n + 1][1]) - 1 if n + 1 < len(lines) else None))
            if msg is None:
                return None, len(idx)
            gid = eccodes.codes_new_from_message(msg)
            try:
                kind = eccodes.codes_get(gid, 'gridType')
                ni, nj = eccodes.codes_get(gid, 'Ni'), eccodes.codes_get(gid, 'Nj')
                first_lon = eccodes.codes_get(gid, 'longitudeOfFirstGridPointInDegrees')
                step = eccodes.codes_get(gid, 'iDirectionIncrementInDegrees')
                south_first = eccodes.codes_get(gid, 'jScansPositively')
                values = np.asarray(eccodes.codes_get_values(gid), dtype=np.float64).reshape(nj, ni)
            finally:
                eccodes.codes_release(gid)
            if kind != 'regular_ll' or abs(step - CELL) > 1e-9 or abs(first_lon) > 1e-9 or ni != 1440 or nj != 721:
                raise SystemExit(f'a grid this bake does not read: {kind} {ni}x{nj} step {step} first longitude {first_lon}')
            if south_first:
                values = values[::-1]
            return values / 100.0, len(idx) + len(msg)
    return None, len(idx)


def grid_meta(rows, cols, key, made):
    return {
        'schema': SCHEMA, 'generated': iso(made), 'run': key, 'runTime': iso(parse_key(key)),
        'source': 'GFS 0.25 degree, PRES at the surface, NOAA',
        'grid': {'projection': 'latitude_longitude', 'firstPoint': {'latitude': SOUTH, 'longitude': WEST - 360, 'corner': 'south-west'},
                 'cellDegrees': CELL, 'columns': cols, 'rows': rows},
        'boxes': {k: {'south': b[0], 'north': b[1], 'west': b[2] - 360, 'east': b[3] - 360} for k, b in BOXES.items()},
        'layers': {'pres': {
            'unit': 'hPa', 'columns': cols, 'rows': rows, 'rowOrder': 'north to south', 'stride': 1, 'centreOfFirstCell': 0,
            'channels': [{'name': 'pressure', 'offset': OFFSET, 'step': STEP, 'bytes': 2, 'order': 'red is the high byte, green the low byte, blue is 0', 'highest': HIGHEST}],
            'noData': NO_DATA, 'value': 'offset + step x stored',
        }},
    }


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, separators=(',', ':')) + '\n')


def write(out, key, fields, made):
    """Writes OUT/far from the fields of a run: a list of (lead hour, hPa picture with nan outside the boxes)."""
    import numpy as np
    run = parse_key(key)
    folder = out / 'far'
    folder.mkdir(parents=True, exist_ok=True)
    files, worst, shape = [], 0.0, None
    for lead, field in fields:
        packed = pack(field)
        back = unpack(packed)
        worst = max(worst, float(np.nanmax(np.abs(back - field))))
        if int(np.isnan(back).sum()) != int(np.isnan(field).sum()):
            raise SystemExit('the marks of no value did not survive the packing')
        valid = run + dt.timedelta(hours=lead)
        data = png(packed)
        name = f'pres-{valid:%H}.png'
        (folder / name).write_bytes(data)
        files.append({'path': f'far/{name}', 'valid': iso(valid), 'bytes': len(data)})
        shape = packed.shape[:2]
    dump(folder / 'meta.json', grid_meta(shape[0], shape[1], key, made))
    dump(folder / 'index.json', {'schema': SCHEMA, 'generated': iso(made), 'run': key, 'runTime': iso(run), 'meta': 'far/meta.json', 'files': files})
    return files, worst


def bake(out, key):
    if os.environ.get('FAR_BREAK') == 'true':  # test switch: the bake fails, to show what a failure leaves behind
        raise SystemExit('test switch: this bake is made to fail')
    run = parse_key(key)
    t0 = time.time()
    fields, fetched, series = [], 0, {p[0]: [] for p in PLACES}
    for lead in HOURS:
        globe, n = surface_pressure(gfs_file(run, lead))
        fetched += n
        if globe is None:
            raise SystemExit(f'hour f{lead:03d} of run {key} did not come')
        field = cut(globe)
        fields.append((lead, field))
        for pid, lat, lon in PLACES:
            series[pid].append(at(field, lat, lon))
    files, worst = write(out, key, fields, now_utc())
    check(out / 'far')
    print(f'MEASURE far run={key} pictures={len(files)} fetchedBytes={fetched} writtenBytes={sum(f["bytes"] for f in files)} '
          f'largest={max(f["bytes"] for f in files)} readBackErrorHpa={worst:.4f} seconds={time.time() - t0:.0f}')
    for pid, values in series.items():
        print(f'MEASURE far place={pid} first={values[0]:.2f} hour6={values[6]:.2f} changeHpa={values[6] - values[0]:+.2f} '
              f'firstValid={iso(run + dt.timedelta(hours=HOURS[0]))}')


# ---------- check ----------

def check(folder):
    """Shape check of a far folder: the list is whole, names only its own files, the hours follow each other."""
    folder = pathlib.Path(folder)
    idx = json.loads((folder / 'index.json').read_text())
    meta = json.loads((folder / 'meta.json').read_text())
    assert idx['schema'] == SCHEMA and meta['schema'] == SCHEMA
    run = parse_key(idx['run'])
    assert idx['runTime'] == iso(run) and meta['run'] == idx['run'] and meta['runTime'] == idx['runTime']
    made = dt.datetime.strptime(idx['generated'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC)
    assert meta['generated'] == idx['generated'] and made >= run
    assert idx['meta'] == 'far/meta.json'
    files = idx['files']
    assert 8 <= len(files) <= 24, len(files)
    valids = [dt.datetime.strptime(f['valid'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC) for f in files]
    assert all(b - a == dt.timedelta(hours=1) for a, b in zip(valids, valids[1:])), 'the hours do not follow each other'
    assert valids[0] > run
    names = set()
    for f, v in zip(files, valids):
        assert f['path'] == f'far/pres-{v:%H}.png', f['path']
        p = folder / f['path'].split('/', 1)[1]
        size = p.stat().st_size
        assert size == f['bytes'] and 1000 < size < 200000, (f['path'], size)
        assert p.read_bytes()[:8] == b'\x89PNG\r\n\x1a\n'
        names.add(p.name)
    extra = sorted(p.name for p in folder.iterdir() if p.name not in names | {'index.json', 'meta.json'})
    assert not extra, f'files the list does not name: {extra[:5]}'
    g = meta['grid']
    assert g['projection'] == 'latitude_longitude' and g['columns'] == meta['layers']['pres']['columns'] and g['rows'] == meta['layers']['pres']['rows']
    total = sum(p.stat().st_size for p in folder.iterdir())
    assert total < 2_000_000, total
    print(f'CHECK far run={idx["run"]} made={idx["generated"]} pictures={len(files)} bytes={total}')


# ---------- test ----------

def test():
    """python job/far.py test: no network. The packing keeps a value to 0.01 hPa and the marks of no value; the
    picture reads back; the files carry the names of their valid hours; the check takes a whole folder and refuses a broken one."""
    import tempfile
    import numpy as np
    rows, cols = int(round((NORTH - SOUTH) / CELL)) + 1, int(round((EAST - WEST) / CELL)) + 1
    globe = np.full((721, 1440), 1000.0)
    globe += np.linspace(-60, 40, 1440)[None, :] + np.linspace(-20, 20, 721)[:, None]
    field = cut(globe)
    assert field.shape == (rows, cols) == (221, 497), field.shape
    assert at(field, 39.7392, -104.9903) is None, 'Denver holds no value'
    for pid, lat, lon in PLACES:
        assert at(field, lat, lon) is not None, pid
    packed = pack(field)
    back = unpack(packed)
    assert float(np.nanmax(np.abs(back - field))) <= STEP / 2 + 1e-9
    assert int(np.isnan(back).sum()) == int(np.isnan(field).sum()) > 0
    # the picture, read back by hand
    data = png(packed)
    assert data[:8] == b'\x89PNG\r\n\x1a\n' and struct.unpack('>II', data[16:24]) == (cols, rows)
    n = struct.unpack('>I', data[33:37])[0]
    raw = np.frombuffer(zlib.decompress(data[41:41 + n]), np.uint8).reshape(rows, cols * 3 + 1)
    code, d = int(raw[0, 0]), raw[:, 1:].copy()
    assert (raw[:, 0] == code).all()
    if code == 2:
        d = np.cumsum(d, axis=0, dtype=np.uint8)
    elif code == 1:
        d = np.cumsum(d.reshape(rows, cols, 3), axis=1, dtype=np.uint8).reshape(rows, cols * 3)
    assert (d.reshape(rows, cols, 3) == packed).all(), 'the picture does not read back'
    with tempfile.TemporaryDirectory() as tmp:
        out = pathlib.Path(tmp)
        key = '2026121218'
        made = parse_key(key) + dt.timedelta(hours=4)
        files, worst = write(out, key, [(lead, field + lead * 0.1) for lead in HOURS], made)
        assert len(files) == 24 and files[0] == {'path': 'far/pres-21.png', 'valid': '2026-12-12T21:00:00Z', 'bytes': files[0]['bytes']}
        assert files[-1]['path'] == 'far/pres-20.png' and files[-1]['valid'] == '2026-12-13T20:00:00Z'
        assert len({f['path'] for f in files}) == 24, 'each hour of the day names one picture'
        check(out / 'far')
        idx = json.loads((out / 'far' / 'index.json').read_text())
        assert idx['generated'] == '2026-12-12T22:00:00Z' and idx['runTime'] == '2026-12-12T18:00:00Z'
        # a second run written over the first leaves only its own names once the folder is replaced, as far-ride.sh does
        (out / 'far' / 'pres-x.png').write_bytes(b'left over')
        try:
            check(out / 'far')
            raise SystemExit('a file the list does not name went through the check')
        except AssertionError:
            pass
        (out / 'far' / 'pres-x.png').unlink()
        (out / 'far' / 'pres-21.png').write_bytes(b'broken')
        try:
            check(out / 'far')
            raise SystemExit('a broken picture went through the check')
        except AssertionError:
            pass
    print('TEST far: the packing keeps 0.01 hPa and the marks of no value, the picture reads back, the names are the valid hours, the check refuses a broken folder')


if __name__ == '__main__':
    cmd = sys.argv[1]
    if cmd == 'due':
        due()
    elif cmd == 'bake':
        bake(pathlib.Path(sys.argv[2]), sys.argv[3])
    elif cmd == 'check':
        check(sys.argv[2])
    elif cmd == 'test':
        test()
    else:
        raise SystemExit(__doc__)
