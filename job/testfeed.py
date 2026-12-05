"""Test tool. Writes a warning feed made from the strongest storm cells NOAA is tracking right now,
so the storm blocks can be built and timed on a day with no warning in force.

  python job/testfeed.py FILE [COUNT]

The feed is marked as a test in every item and is never published: see the test switch in job.yml.
"""
import datetime as dt
import json
import pathlib
import sys

import storms

now = dt.datetime.now(dt.timezone.utc)
cells = storms.recent('ProbSevere', 'MRMS_PROBSEVERE_')
body = json.loads(storms.lib.get(f'{storms.lib.MRMS}/{cells[-1][1]}'))
top = sorted(body['features'], key=lambda f: -float(f['properties'].get('ProbSevere', 0)))[:int(sys.argv[2]) if len(sys.argv) > 2 else 10]
feed = []
for n, f in enumerate(top):
    tor = n in (3, 6)
    feed.append({'type': 'Feature', 'geometry': f['geometry'], 'properties': {
        'event': storms.KINDS[0 if tor else 1], 'messageType': 'Alert', 'status': 'Test', 'sent': storms.iso(now - dt.timedelta(minutes=n)),
        'ends': storms.iso(now + dt.timedelta(minutes=45)), 'headline': 'TEST FEED, NOT A WARNING',
        'parameters': {'VTEC': [f'/T.NEW.KTST.{"TO" if tor else "SV"}.W.{9000 + n:04d}.000000T0000Z-000000T0000Z/'],
                       'maxWindGust': [f'{60 + n} MPH'], 'maxHailSize': ['1.00']}}})
pathlib.Path(sys.argv[1]).write_text(json.dumps({'type': 'FeatureCollection', 'test': True, 'features': feed}))
print(f'test feed: {len(feed)} items from {cells[-1][1]}')
