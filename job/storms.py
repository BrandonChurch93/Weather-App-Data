"""The storm part of the short task: the warning list in the order of the plan, and one block per storm.

A block is the 33 MRMS reflectivity levels cut to a box round the warning's polygon, as one PNG
(the slices side by side) and one JSON file (the box, the heights, the profile, the echo top).
"""
import datetime as dt
import gzip
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import lib

UTC = dt.timezone.utc
KINDS = ['Tornado Warning', 'Severe Thunderstorm Warning']
LEVELS = ['00.50', '00.75', '01.00', '01.25', '01.50', '01.75', '02.00', '02.25', '02.50', '02.75', '03.00', '03.50', '04.00',
          '04.50', '05.00', '05.50', '06.00', '06.50', '07.00', '07.50', '08.00', '08.50', '09.00', '10.00', '11.00', '12.00',
          '13.00', '14.00', '15.00', '16.00', '17.00', '18.00', '19.00']
HEIGHTS = [int(round(float(l) * 1000)) for l in LEVELS]
KM_PER_DEGREE = 111.195
SCALE = {'offset': -10.0, 'step': 0.5, 'noEcho': 0, 'value': 'dBZ = offset + step x byte'}


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def number(text):
    m = re.search(r'(\d*\.?\d+)', str(text or ''))
    return float(m.group(1)) if m else None


def when(text):
    try:
        return dt.datetime.fromisoformat(str(text).replace('Z', '+00:00')).astimezone(UTC)
    except Exception:  # noqa: BLE001
        return None


# ---------- the warning list (8.1, 8.2) ----------

def storm_list(features, now):
    """Newest item per tracking code, ended and cancelled ones dropped, sorted as the plan says."""
    newest = {}
    for f in features:
        p = f.get('properties') or {}
        par = p.get('parameters') or {}
        if p.get('event') not in KINDS:
            continue
        vtec = (par.get('VTEC') or [None])[0]
        parts = (vtec or '').strip('/').split('.')
        if len(parts) < 6:
            continue
        code = (parts[2], parts[3], parts[5])
        sent = when(p.get('sent'))
        if code not in newest or (sent and sent > newest[code][0]):
            newest[code] = (sent or dt.datetime.min.replace(tzinfo=UTC), f, parts, vtec)
    storms = []
    for code, (sent, f, parts, vtec) in newest.items():
        p = f['properties']
        par = p.get('parameters') or {}
        ends = p.get('ends') or (par.get('eventEndingTime') or [None])[0] or p.get('expires')
        if p.get('messageType') == 'Cancel' or parts[1] in ('CAN', 'EXP'):
            continue
        if when(ends) is None or when(ends) <= now:
            continue
        g = f.get('geometry') or {}
        ring = g['coordinates'][0] if g.get('type') == 'Polygon' else g['coordinates'][0][0] if g.get('type') == 'MultiPolygon' else None
        if not ring:
            continue  # a warning with no polygon makes no storm
        threat = (par.get('tornadoDamageThreat') or par.get('thunderstormDamageThreat') or [None])[0]
        storms.append({
            'id': '-'.join(code).lower(), 'trackingCode': vtec, 'kind': p['event'], 'sent': p.get('sent'), 'ends': ends,
            'damageThreat': threat, 'maxWindGust': number((par.get('maxWindGust') or [None])[0]),
            'maxHailSize': number((par.get('maxHailSize') or [None])[0]),
            'polygon': [[float(x), float(y)] for x, y, *_ in ring],
            'block': None, 'blockTime': None, 'echoTopKm': None, 'probSevere': None,
        })

    def rank(s):
        t = (s['damageThreat'] or '').upper()
        return (KINDS.index(s['kind']), 0 if t in ('CATASTROPHIC', 'DESTRUCTIVE') else 1 if t == 'CONSIDERABLE' else 2,
                -(s['maxWindGust'] or 0), -(s['maxHailSize'] or 0), -(when(s['sent']) or dt.datetime.min.replace(tzinfo=UTC)).timestamp())
    storms.sort(key=rank)
    return storms


# ---------- the box (8.5) ----------

def box_for(polygon):
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    clon, clat = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    c = math.cos(math.radians(clat))
    side = min(300.0, max(120.0, max((max(xs) - min(xs)) * KM_PER_DEGREE * c, (max(ys) - min(ys)) * KM_PER_DEGREE) + 60.0))
    rows = int(round(side / (KM_PER_DEGREE / 100)))
    cols = int(round(side / (KM_PER_DEGREE / 100 * c)))
    west = round(clon - cols * 0.005, 2)
    south = round(clat - rows * 0.005, 2)
    return {'west': west, 'south': south, 'east': round(west + cols * 0.01, 2), 'north': round(south + rows * 0.01, 2),
            'columns': cols, 'rows': rows, 'sideKm': round(side, 1)}


def inside(polygon, lon, lat):
    """Which cell centres lie inside the ring (even-odd rule)."""
    hit = np.zeros(lon.shape, dtype=bool)
    for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1]):
        if y1 == y2:
            continue
        cross = ((y1 > lat) != (y2 > lat)) & (lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1)
        hit ^= cross
    return hit


def centres(box):
    lon = box['west'] + 0.005 + 0.01 * np.arange(box['columns'])
    lat = box['north'] - 0.005 - 0.01 * np.arange(box['rows'])
    return np.meshgrid(lon, lat)


def crop(a, keys, box):
    """Cut the box out of a whole MRMS field (rows north to south). Cells off the field are NaN."""
    lat1 = keys['latitudeOfFirstGridPointInDegrees']
    lon1 = ((keys['longitudeOfFirstGridPointInDegrees'] + 180) % 360) - 180
    if keys.get('jScansPositively'):
        lat1 = lat1 + 0.01 * (a.shape[0] - 1)
    r0 = int(round((lat1 + 0.005 - box['north']) / 0.01))
    c0 = int(round((box['west'] - (lon1 - 0.005)) / 0.01))
    out = np.full((box['rows'], box['columns']), np.nan, dtype=np.float32)
    rs, cs = max(r0, 0), max(c0, 0)
    re_, ce = min(r0 + box['rows'], a.shape[0]), min(c0 + box['columns'], a.shape[1])
    if re_ > rs and ce > cs:
        out[rs - r0:re_ - r0, cs - c0:ce - c0] = a[rs:re_, cs:ce]
    return out


def to_bytes(dbz):
    """dBZ to the block's byte: 0 is no echo; MRMS's -99 and -999 and anything not over -9.75 become 0."""
    with np.errstate(invalid='ignore'):
        ok = dbz > -9.75
        b = np.clip(np.rint((dbz - SCALE['offset']) / SCALE['step']), 1, 255)
    return np.where(ok, b, 0).astype(np.uint8)


def profile(levels, mask, lon, lat):
    """33 rows from the block's own bytes, for the cells inside the polygon."""
    area = (KM_PER_DEGREE / 100) * (KM_PER_DEGREE / 100) * np.cos(np.radians(lat))
    rows = []
    for h, b in zip(HEIGHTS, levels):
        echo = mask & (b > 0)
        strong = mask & (b >= 60)  # 20 dBZ
        rows.append({
            'heightMetres': h,
            'maxDbz': round(float(b[echo].max()) * 0.5 - 10, 1) if echo.any() else None,
            'areaKm2': round(float(area[strong].sum()), 1),
            'centre': [round(float(lon[strong].mean()), 3), round(float(lat[strong].mean()), 3)] if strong.any() else None,
        })
    return rows


def block_png(levels):
    return lib.png(np.concatenate(levels, axis=1))


# ---------- fetching MRMS for the blocks ----------

def recent(prefix_dir, name_prefix, minutes=14):
    """The names under a day folder from the last minutes, oldest first, as (time, key)."""
    now = dt.datetime.now(UTC)
    out = []
    for day in {(now - dt.timedelta(minutes=minutes)).date(), now.date()}:
        start = max(now - dt.timedelta(minutes=minutes), dt.datetime.combine(day, dt.time(0), UTC))
        sep = '_' if 'PROBSEVERE' in name_prefix else '-'
        xml = lib.get(f'{lib.MRMS}/?list-type=2&prefix={prefix_dir}/{day:%Y%m%d}/&start-after={prefix_dir}/{day:%Y%m%d}/{name_prefix}{start:%Y%m%d}{sep}{start:%H%M%S}')
        for key in re.findall(r'<Key>([^<]+)</Key>', xml.decode() if xml else ''):
            m = re.search(r'(\d{8})[-_](\d{6})', key)
            if m:
                out.append((dt.datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M%S').replace(tzinfo=UTC), key))
    return sorted(out)


def field(key):
    a, keys = lib.decode(gzip.decompress(lib.get(f'{lib.MRMS}/{key}')))
    return a, keys


def build(storms, out, log=print):
    """Adds a block to each of the first 8 storms. Returns the bytes fetched."""
    storms = storms[:8]
    if not storms:
        return 0
    fetched = 0
    for s in storms:
        s['_box'] = box_for(s['polygon'])
        lon, lat = centres(s['_box'])
        s['_lon'], s['_lat'], s['_mask'] = lon, lat, inside(s['polygon'], lon, lat)
        s['_levels'] = [None] * len(LEVELS)

    with ThreadPoolExecutor(8) as pool:
        lists = list(pool.map(lambda l: recent(f'CONUS/MergedReflectivityQC_{l}', f'MRMS_MergedReflectivityQC_{l}_'), LEVELS))
        tops = recent('CONUS/EchoTop_18_00.50', 'MRMS_EchoTop_18_00.50_')
        # The levels of one scan post over about a minute. The newest scan is used only once all of its
        # levels are posted; until then the one before it is, so a block is never built half posted.
        ref, keys = None, [None] * len(LEVELS)
        for t0 in sorted({t for names in lists for t, _ in names}, reverse=True)[:240]:
            pick = []
            for names in lists:
                near = sorted((abs((t - t0).total_seconds()), k) for t, k in names if abs((t - t0).total_seconds()) <= 45)
                pick.append(near[0][1] if near else None)
            have = sum(1 for k in pick if k)
            if have > sum(1 for k in keys if k):
                ref, keys = t0, pick
            if have == len(LEVELS):
                break
        if ref is not None:  # the block's time is its lowest posted level's time
            low = next(k for k in keys if k)
            ref = next(t for names in lists for t, k in names if k == low)
        raw = list(pool.map(lambda k: lib.get(f'{lib.MRMS}/{k}') if k else None, keys))
    for n, gz in enumerate(raw):  # decoding stays in this thread, one whole field at a time
        if gz is None:
            continue
        fetched += len(gz)
        try:
            a, k = lib.decode(gzip.decompress(gz))
        except Exception as e:  # noqa: BLE001  one unreadable level is one absent level
            log(f'level {LEVELS[n]} could not be read: {e}')
            continue
        for s in storms:
            s['_levels'][n] = to_bytes(crop(a, k, s['_box']))
        del a

    # echo top: the newest file at or before the block's time, else the newest
    top = None
    if tops:
        pick = [k for t, k in tops if ref is None or t <= ref + dt.timedelta(seconds=90)] or [tops[-1][1]]
        try:
            gz = lib.get(f'{lib.MRMS}/{pick[-1]}')
            fetched += len(gz)
            top = lib.decode(gzip.decompress(gz))
        except Exception as e:  # noqa: BLE001
            log(f'echo top could not be read: {e}')

    # ProbSevere: the outline that overlaps the polygon most
    cells = []
    try:
        ps = recent('ProbSevere', 'MRMS_PROBSEVERE_')
        if ps:
            body = lib.get(f'{lib.MRMS}/{ps[-1][1]}')
            fetched += len(body)
            cells = json.loads(body).get('features', [])
    except Exception as e:  # noqa: BLE001
        log(f'ProbSevere could not be read: {e}')

    for s in storms:
        box, mask, lon, lat = s['_box'], s['_mask'], s['_lon'], s['_lat']
        present = sum(1 for l in s['_levels'] if l is not None)
        if top is not None:
            t = crop(top[0], top[1], box)
            with np.errstate(invalid='ignore'):
                hit = mask & (t > 0)
            s['echoTopKm'] = round(float(t[hit].max()), 2) if hit.any() else None
        match, best = None, 0
        for c in cells:
            g = c.get('geometry') or {}
            if g.get('type') != 'Polygon':
                continue
            ring = [[float(x), float(y)] for x, y, *_ in g['coordinates'][0]]
            if max(p[0] for p in ring) < box['west'] or min(p[0] for p in ring) > box['east'] or max(p[1] for p in ring) < box['south'] or min(p[1] for p in ring) > box['north']:
                continue
            n = int((mask & inside(ring, lon, lat)).sum())
            if n > best:
                match, best = c['properties'], n
        flash = motion = None
        if match:
            east, north = number_signed(match.get('MOTION_EAST')), -number_signed(match.get('MOTION_SOUTH'))
            motion = {'toDegrees': int(round(math.degrees(math.atan2(east, north)) % 360)) % 360, 'mph': int(round(math.hypot(east, north) * 2.2369363))}
            flash = number_signed(match.get('FLASH_RATE'))
            s['probSevere'] = {'id': str(match.get('ID')), 'probSevere': number_signed(match.get('ProbSevere')), 'probHail': number_signed(match.get('ProbHail')),
                               'probWind': number_signed(match.get('ProbWind')), 'probTor': number_signed(match.get('ProbTor')), 'flashRate': flash, 'motion': motion}
        if present and ref is not None:
            levels = [l if l is not None else np.zeros((box['rows'], box['columns']), np.uint8) for l in s['_levels']]
            stamp = f'{ref:%Y%m%dT%H%MZ}'
            d = out / 'storms' / s['id']
            d.mkdir(parents=True, exist_ok=True)
            (d / f'{stamp}-levels.png').write_bytes(block_png(levels))
            lib.dump(d / f'{stamp}.json', {
                'schema': lib.SCHEMA, 'id': s['id'], 'time': iso(ref), 'source': 'MRMS MergedReflectivityQC',
                'box': {k: box[k] for k in ('west', 'south', 'east', 'north')}, 'columns': box['columns'], 'rows': box['rows'],
                'cellDegrees': 0.01, 'sideKm': box['sideKm'], 'heightsMetres': HEIGHTS, 'levelsPresent': present, 'scale': SCALE,
                'layout': {'slices': len(LEVELS), 'sliceColumns': box['columns'], 'order': 'lowest level first, left to right', 'rowOrder': 'north to south'},
                'echoTopKm': s['echoTopKm'], 'profile': profile(levels, mask, lon, lat), 'flashRate': flash, 'motion': motion,
            })
            s['block'] = {'levels': f'storms/{s["id"]}/{stamp}-levels.png', 'json': f'storms/{s["id"]}/{stamp}.json'}
            s['blockTime'] = iso(ref)
    for s in storms:
        for k in [k for k in s if k.startswith('_')]:
            del s[k]
    return fetched


def number_signed(text):
    try:
        v = float(text)
        return int(v) if v == int(v) else v
    except Exception:  # noqa: BLE001
        return 0
