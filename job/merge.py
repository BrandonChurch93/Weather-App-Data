"""Puts one task's files into the published bundle, rebuilds index.json and checks its shape.

  python job/merge.py TASK OUT SITE

Needs no packages, so the publish job installs nothing.
"""
import datetime as dt
import json
import pathlib
import shutil
import sys

SCHEMA = 1  # the same number as in lib.py


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, separators=(',', ':')) + '\n')


# ---------- merge ----------

KEEP_MINUTES = 30  # how long the run before stays published after a newer one took its place
LEFT = 'left.txt'  # in a run's folder: the time a newer run took its place


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def place(out_family, site_family, current):
    """Puts a task's run folder beside the one it replaces. A browser, and the cache in front of the
    pages, hold index.json for ten minutes: for that long they still ask for the files of the run before.
    Measured Dec 12, 2026, 19:40 UTC: forecast/2026121212/meta.json answered 404 to a page whose index
    was a few minutes old, two minutes after run 2026121218 was published."""
    site_family.mkdir(parents=True, exist_ok=True)
    for p in out_family.iterdir():
        target = site_family / p.name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
        shutil.copytree(p, target) if p.is_dir() else shutil.copy2(p, target)
    stamp = now_utc().strftime('%Y-%m-%dT%H:%M:%SZ')
    for p in site_family.iterdir():
        if p.name == current:
            (p / LEFT).unlink(missing_ok=True)
        elif not p.is_dir():
            p.unlink()
        elif not (p / LEFT).exists():
            (p / LEFT).write_text(stamp + '\n')


def tidy(site_family, current):
    """Takes out the runs a newer one replaced more than KEEP_MINUTES ago. Every publish does this."""
    if not site_family.is_dir():
        return
    for p in list(site_family.iterdir()):
        if not p.is_dir() or p.name == current:
            continue
        try:
            left = dt.datetime.strptime((p / LEFT).read_text().strip(), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)
        except Exception:  # noqa: BLE001  no time, or one that cannot be read: the folder is not kept
            left = None
        if left is None or (now_utc() - left).total_seconds() > KEEP_MINUTES * 60:
            shutil.rmtree(p, ignore_errors=True)


def run_of(family):
    """The folder of the run a family's index entry names: now/2026121219/meta.json is 2026121219."""
    parts = str(family.get('meta', '')).split('/')
    return parts[1] if len(parts) == 3 else None


def merge(task, out, site):
    site.mkdir(parents=True, exist_ok=True)
    try:
        idx = json.loads((site / 'index.json').read_text())
    except Exception:  # noqa: BLE001
        idx = {}
    if idx.get('schema') != SCHEMA:
        idx = {'schema': SCHEMA, 'families': {}}
    for p in list(site.iterdir()):  # nothing but the five families, the far field and the index is ever published
        if p.name not in ('rain', 'storms', 'now', 'forecast', 'sky', 'far', 'index.json'):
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
            # the new list and blocks, plus the one block before of each storm still listed, so a
            # browser holding the index of five minutes ago still finds its files
            old = site / 'storms.old'
            shutil.rmtree(old, ignore_errors=True)
            if (site / 'storms').exists():
                (site / 'storms').rename(old)
            shutil.copytree(out / 'storms', site / 'storms')
            for d in [p for p in (site / 'storms').iterdir() if p.is_dir()]:
                if (old / d.name).is_dir():
                    for p in (old / d.name).iterdir():
                        if not (d / p.name).exists():
                            shutil.copy2(p, d / p.name)
                stamps = sorted({p.name[:14] for p in d.iterdir()})
                for p in list(d.iterdir()):
                    if p.name[:14] not in stamps[-2:]:
                        p.unlink()
            shutil.rmtree(old, ignore_errors=True)
            fam['storms'] = frag['storms']
    if task == 'now' and 'now' in frag:
        v = frag['now']['meta'].split('/')[1]
        place(out / 'now', site / 'now', v)
        fam['now'] = frag['now']
        if 'sky' in frag:
            shutil.rmtree(site / 'sky', ignore_errors=True)
            shutil.copytree(out / 'sky', site / 'sky')
            fam['sky'] = frag['sky']
        print(f'now is {v}')
    if task == 'forecast' and 'forecast' in frag:
        if frag['forecast']['run'] >= fam.get('forecast', {}).get('run', ''):
            place(out / 'forecast', site / 'forecast', frag['forecast']['run'])
            fam['forecast'] = frag['forecast']
    for name in ('now', 'forecast'):
        if name in fam:
            tidy(site / name, run_of(fam[name]))
    idx['generated'] = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    dump(site / 'index.json', idx)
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


# ---------- test ----------

def test():
    """python job/merge.py test: the run before stays KEEP_MINUTES after a newer one is published."""
    import tempfile
    global now_utc
    real = now_utc
    clock = [dt.datetime(2026, 12, 12, 19, 38, tzinfo=dt.timezone.utc)]
    now_utc = lambda: clock[0]  # noqa: E731
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            site = tmp / 'site'

            def forecast(run):
                out = tmp / f'out-f-{run}'
                names = [f'forecast/{run}/pres-f02.png', f'forecast/{run}/pres-f03.png']
                for n in names:
                    (out / n).parent.mkdir(parents=True, exist_ok=True)
                    (out / n).write_bytes(b'png')
                dump(out / 'forecast' / run / 'meta.json', {'run': run})
                dump(out / 'fragment.json', {'forecast': {'generated': 'g', 'run': run, 'meta': f'forecast/{run}/meta.json', 'files': [{'valid': 'v', 'files': names}]}})
                merge('forecast', out, site)

            def now(hour):
                out = tmp / f'out-n-{hour}'
                (out / 'now' / hour).mkdir(parents=True, exist_ok=True)
                (out / 'now' / hour / 'temp.png').write_bytes(b'png')
                dump(out / 'now' / hour / 'meta.json', {'run': hour})
                dump(out / 'fragment.json', {'now': {'generated': 'g', 'run': hour, 'valid': 'v', 'meta': f'now/{hour}/meta.json', 'files': [{'path': f'now/{hour}/temp.png', 'valid': 'v'}]}})
                merge('now', out, site)

            def rain():
                out = tmp / 'out-r'
                out.mkdir(exist_ok=True)
                merge('rain', out, site)

            def runs(name):
                return sorted(p.name for p in (site / name).iterdir())

            forecast('2026121212')
            now('2026121219')
            # the far field (job/far.py, job/far-ride.sh) is carried by every publish as it is; anything else is not
            dump(site / 'far' / 'index.json', {'run': '2026121212'})
            dump(site / 'other' / 'x.json', {})
            assert runs('forecast') == ['2026121212'] and runs('now') == ['2026121219']
            assert not (site / 'forecast/2026121212' / LEFT).exists()
            clock[0] += dt.timedelta(minutes=2)
            forecast('2026121218')
            assert runs('forecast') == ['2026121212', '2026121218'], runs('forecast')
            assert (site / 'forecast/2026121212/meta.json').exists() and (site / 'forecast/2026121212/pres-f03.png').exists()
            assert (site / 'forecast/2026121212' / LEFT).read_text().strip() == '2026-12-12T19:40:00Z'
            assert json.loads((site / 'index.json').read_text())['families']['forecast']['run'] == '2026121218'
            # an older run that comes late does not take the newer one's place
            forecast('2026121206')
            assert runs('forecast') == ['2026121212', '2026121218'], runs('forecast')
            # a publish of another task 29 minutes on leaves the run before; one 31 minutes on takes it out
            clock[0] += dt.timedelta(minutes=29)
            rain()
            assert runs('forecast') == ['2026121212', '2026121218']
            clock[0] += dt.timedelta(minutes=2)
            rain()
            assert runs('forecast') == ['2026121218'], runs('forecast')
            # the hour's fields the same way, and the same run published again stays whole
            now('2026121220')
            assert runs('now') == ['2026121219', '2026121220']
            now('2026121220')
            assert runs('now') == ['2026121219', '2026121220'] and not (site / 'now/2026121220' / LEFT).exists()
            clock[0] += dt.timedelta(minutes=20)
            now('2026121221')
            assert runs('now') == ['2026121219', '2026121220', '2026121221']
            clock[0] += dt.timedelta(minutes=11)
            rain()
            assert runs('now') == ['2026121220', '2026121221'], runs('now')
            # a folder with no time is not kept, and a bundle laid out the old way (no folder left) is read as before
            (site / 'now' / '2026121220' / LEFT).unlink()
            rain()
            assert runs('now') == ['2026121221']
            assert json.loads((site / 'far' / 'index.json').read_text()) == {'run': '2026121212'} and not (site / 'other').exists()
            assert 'far' not in json.loads((site / 'index.json').read_text())['families']
    finally:
        now_utc = real
    print('TEST merge: the run before stays 30 minutes after a newer one is published, for the forecast and for the hour; the far field is carried as it is')


if __name__ == '__main__':
    if sys.argv[1] == 'test':
        test()
    else:
        merge(sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
