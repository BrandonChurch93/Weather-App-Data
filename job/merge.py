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

def merge(task, out, site):
    site.mkdir(parents=True, exist_ok=True)
    try:
        idx = json.loads((site / 'index.json').read_text())
    except Exception:  # noqa: BLE001
        idx = {}
    if idx.get('schema') != SCHEMA:
        idx = {'schema': SCHEMA, 'families': {}}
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


if __name__ == '__main__':
    merge(sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
