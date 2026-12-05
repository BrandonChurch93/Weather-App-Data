"""Is a task due? Prints due=, key=, have= for the workflow. Needs no packages.

due   the step NOAA has posted is newer than the one published
key   the HRRR run, YYYYMMDDHH
have  true when another run has already made this step's files and only the publish is owed
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))


def main():
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        import tasks
        tasks.due(sys.argv[1])
    out = dict(l.split('=', 1) for l in buf.getvalue().strip().split('\n'))
    have = 'false'
    if os.environ.get('FORCE') == 'true' and out.get('key'):  # test switch: do the task again
        out['due'] = 'true'
    elif out.get('due') == 'true':
        try:
            r = subprocess.run(['gh', 'api', f'repos/{os.environ["GITHUB_REPOSITORY"]}/actions/artifacts?name=task-{sys.argv[1]}-{out["key"]}&per_page=5'],
                               capture_output=True, text=True, timeout=60)
            have = 'true' if any(not a['expired'] for a in json.loads(r.stdout).get('artifacts', [])) else 'false'
        except Exception:  # noqa: BLE001  not knowing means doing the task
            have = 'false'
    print(f'due={out.get("due", "false")}\nkey={out.get("key", "")}\nhave={have}')


main()
