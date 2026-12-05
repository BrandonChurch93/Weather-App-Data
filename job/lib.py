"""Shared parts of the job: fetching, GRIB decoding, the grids, packing and PNG writing."""
import json
import struct
import time
import urllib.error
import urllib.request
import zlib

import numpy as np

UA = 'Weather-App-Data (https://github.com/BrandonChurch93/Weather-App)'
HRRR = 'https://noaa-hrrr-bdp-pds.s3.amazonaws.com'
MRMS = 'https://noaa-mrms-pds.s3.amazonaws.com'
NWS = 'https://api.weather.gov'
SWPC = 'https://services.swpc.noaa.gov/json/ovation_aurora_latest.json'
BASE = 'https://brandonchurch93.github.io/Weather-App-Data'
SCHEMA = 1


def get(url, rng=None, timeout=90, tries=3, accept=None):
    """One call with the job's User-Agent. Returns the bytes, or None when the file is not there."""
    err = None
    for k in range(tries):
        headers = {'User-Agent': UA}
        if rng:
            headers['Range'] = f'bytes={rng[0]}-{"" if rng[1] is None else rng[1]}'
        if accept:
            headers['Accept'] = accept
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
            err = e
        except Exception as e:  # noqa: BLE001  a network fault is retried
            err = e
        time.sleep(5 if k == 0 else 30)
    raise err


def exists(url):
    return get(url, rng=(0, 0), tries=2) is not None


# ---------- GRIB ----------

def decode(msg):
    """One GRIB2 message to (values as float32 rows north to south, its grid keys)."""
    import eccodes
    gid = eccodes.codes_new_from_message(msg)
    try:
        keys = {}
        for k in ('gridType', 'Nx', 'Ny', 'Ni', 'Nj', 'LaDInDegrees', 'LoVInDegrees', 'Latin1InDegrees', 'Latin2InDegrees',
                  'latitudeOfFirstGridPointInDegrees', 'longitudeOfFirstGridPointInDegrees', 'DxInMetres', 'DyInMetres',
                  'iDirectionIncrementInDegrees', 'jDirectionIncrementInDegrees', 'uvRelativeToGrid', 'jScansPositively',
                  'iScansNegatively', 'shapeOfTheEarth', 'packingType', 'shortName', 'dataDate', 'dataTime'):
            try:
                keys[k] = eccodes.codes_get(gid, k)
            except Exception:  # noqa: BLE001  a key the grid type does not have
                pass
        eccodes.codes_set(gid, 'missingValue', 1e30)
        v = np.asarray(eccodes.codes_get_values(gid), dtype=np.float32)
    finally:
        eccodes.codes_release(gid)
    nx = keys.get('Nx') or keys.get('Ni')
    ny = keys.get('Ny') or keys.get('Nj')
    a = v.reshape(ny, nx)
    a[a > 1e29] = np.nan
    if keys.get('jScansPositively'):
        a = a[::-1]
    return a, keys


def hrrr_fields(base, wanted):
    """Fetch the named fields of one HRRR file by byte range from its .idx list."""
    idx = get(base + '.idx')
    if idx is None:
        return None, None, 0
    lines = [l.split(':') for l in idx.decode().strip().split('\n')]
    out, keys, nbytes = {}, None, len(idx)
    for name, var, level in wanted:
        n = next((i for i, l in enumerate(lines) if l[3] == var and l[4] == level), None)
        if n is None:
            raise RuntimeError(f'{var} {level} is not in {base}.idx')
        end = int(lines[n + 1][1]) - 1 if n + 1 < len(lines) else None
        msg = get(base, rng=(int(lines[n][1]), end))
        nbytes += len(msg)
        out[name], k = decode(msg)
        keys = keys or k
    return out, keys, nbytes


# ---------- the HRRR grid (Lambert conformal, on a sphere) ----------

R_EARTH = 6371229.0


class Lambert:
    def __init__(self, keys):
        self.lat0 = np.radians(keys['LaDInDegrees'])
        self.lon0 = np.radians(((keys['LoVInDegrees'] + 180) % 360) - 180)
        self.n = np.sin(np.radians(keys['Latin1InDegrees']))
        self.f = np.cos(self.lat0) * np.tan(np.pi / 4 + self.lat0 / 2) ** self.n / self.n
        self.rho0 = R_EARTH * self.f / np.tan(np.pi / 4 + self.lat0 / 2) ** self.n
        self.dx = float(keys['DxInMetres'])
        self.nx, self.ny = keys['Nx'], keys['Ny']
        self.lat1 = float(keys['latitudeOfFirstGridPointInDegrees'])
        self.lon1 = float(((keys['longitudeOfFirstGridPointInDegrees'] + 180) % 360) - 180)
        self.x1, self.y1 = self._xy(self.lat1, self.lon1)

    def _xy(self, lat, lon):
        rho = R_EARTH * self.f / np.tan(np.pi / 4 + np.radians(lat) / 2) ** self.n
        th = self.n * (np.radians(lon) - self.lon0)
        return rho * np.sin(th), self.rho0 - rho * np.cos(th)

    def ij(self, lat, lon):
        """Latitude and longitude to grid position: i east from the first point, j north from it."""
        x, y = self._xy(lat, lon)
        return (x - self.x1) / self.dx, (y - self.y1) / self.dx

    def latlon(self, i, j):
        x = self.x1 + i * self.dx
        y = self.y1 + j * self.dx
        rho = np.sqrt(x * x + (self.rho0 - y) ** 2)
        th = np.arctan2(x, self.rho0 - y)
        lat = 2 * np.arctan((R_EARTH * self.f / rho) ** (1 / self.n)) - np.pi / 2
        return np.degrees(lat), np.degrees(self.lon0 + th / self.n)

    def meta(self):
        return {
            'projection': 'lambert_conformal', 'earthRadiusMetres': R_EARTH,
            'referenceLatitude': float(np.degrees(self.lat0)), 'standardParallel': float(np.degrees(np.arcsin(self.n))),
            'centralLongitude': float(np.degrees(self.lon0)),
            'firstPoint': {'latitude': self.lat1, 'longitude': self.lon1, 'corner': 'south-west'},
            'cellMetres': self.dx, 'columns': int(self.nx), 'rows': int(self.ny),
        }


def block_mean(a, f):
    """Mean over blocks of f by f cells, rows north to south, the grid's south-west corner kept aligned."""
    a = a[::-1]  # south to north, so block 0 starts at the first grid point
    h, w = a.shape
    H, W = -(-h // f), -(-w // f)
    p = np.pad(a, ((0, H * f - h), (0, W * f - w)), mode='edge')
    with np.errstate(all='ignore'):
        m = np.nanmean(p.reshape(H, f, W, f), axis=(1, 3))
    return m[::-1]


# ---------- packing (kit/spec/DATA.md 6.3: value = offset + step x byte) ----------

SCALES = {
    'rain': {'unit': 'mm/h', 'channels': [{'name': 'rate', 'offset': 0.0, 'step': 0.5, 'max': 254}], 'noData': 255, 'allowedError': 0.25},
    'temp': {'unit': 'degF', 'channels': [{'name': 'temperature', 'offset': -60.0, 'step': 0.75, 'max': 254}], 'noData': 255, 'allowedError': 0.4},
    'wind': {'unit': 'mph', 'channels': [{'name': 'east', 'offset': -127.0, 'step': 1.0, 'max': 254}, {'name': 'north', 'offset': -127.0, 'step': 1.0, 'max': 254}, {'name': 'gust', 'offset': 0.0, 'step': 1.0, 'max': 254}], 'noData': 255, 'allowedError': 0.5},
    'cloud': {'unit': 'percent', 'channels': [{'name': 'cover', 'offset': 0.0, 'step': 1.0, 'max': 100}], 'noData': 255, 'allowedError': 0.5},
    'pres': {'unit': 'hPa', 'channels': [{'name': 'pressure', 'offset': 900.0, 'step': 0.01, 'max': 65534, 'bytes': 2, 'order': 'red is the high byte, green the low byte, blue is 0'}], 'noData': 65535, 'allowedError': 0.01},
}


def pack(layer, fields):
    """Fields (float arrays in the layer's unit, one per channel) to the uint8 picture array."""
    s = SCALES[layer]
    if layer == 'pres':
        c = s['channels'][0]
        b = np.rint((fields[0] - c['offset']) / c['step'])
        b = np.where(np.isnan(fields[0]), s['noData'], np.clip(b, 0, c['max'])).astype(np.uint16)
        return np.stack([(b >> 8).astype(np.uint8), (b & 255).astype(np.uint8), np.zeros(b.shape, np.uint8)], axis=-1)
    chans = []
    for c, f in zip(s['channels'], fields):
        b = np.rint((f - c['offset']) / c['step'])
        chans.append(np.where(np.isnan(f), s['noData'], np.clip(b, 0, c['max'])).astype(np.uint8))
    return chans[0] if len(chans) == 1 else np.stack(chans, axis=-1)


def unpack(layer, arr):
    """The reverse of pack, for the read-back test."""
    s = SCALES[layer]
    if layer == 'pres':
        c = s['channels'][0]
        b = arr[..., 0].astype(np.uint32) * 256 + arr[..., 1]
        return [np.where(b == s['noData'], np.nan, c['offset'] + c['step'] * b)]
    planes = [arr] if arr.ndim == 2 else [arr[..., k] for k in range(arr.shape[2])]
    return [np.where(p == s['noData'], np.nan, c['offset'] + c['step'] * p.astype(np.float64)) for c, p in zip(s['channels'], planes)]


def png(arr):
    """An 8-bit PNG, grey or RGB. Tries three row filters and keeps the smallest."""
    h, w = arr.shape[:2]
    ch = 1 if arr.ndim == 2 else arr.shape[2]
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
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0 if ch == 1 else 2, 0, 0, 0))
            + chunk(b'IDAT', best) + chunk(b'IEND', b''))


def unpng(data):
    """Reads back a PNG written by png()."""
    pos, idat, w, h, color = 8, b'', 0, 0, 0
    while pos < len(data):
        n, t = struct.unpack('>I4s', data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if t == b'IHDR':
            w, h, _, color = struct.unpack('>IIBB', body[:10])
        elif t == b'IDAT':
            idat += body
        pos += 12 + n
    ch = 1 if color == 0 else 3
    rows = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(h, 1 + w * ch)
    code, d = int(rows[0, 0]), rows[:, 1:]
    if code == 2:
        d = np.cumsum(d, axis=0, dtype=np.uint8)
    elif code == 1:
        d = np.cumsum(d.reshape(h, w, ch), axis=1, dtype=np.uint8)
    return d.reshape(h, w) if ch == 1 else d.reshape(h, w, ch)


def layer_meta(layer, cols, rows, stride):
    s = SCALES[layer]
    return {
        'unit': s['unit'], 'columns': int(cols), 'rows': int(rows), 'rowOrder': 'north to south',
        'stride': stride, 'centreOfFirstCell': (stride - 1) / 2,
        'note': 'the centre of column c lies at grid position centreOfFirstCell + stride x c, east from the first point; rows count the same way north from the first point, and the picture is stored with the north row first',
        'channels': [{k: v for k, v in c.items() if k != 'max'} | {'highest': c['max']} for c in s['channels']],
        'noData': s['noData'], 'value': 'offset + step x byte',
    }


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, separators=(',', ':')) + '\n')
