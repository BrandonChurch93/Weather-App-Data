// Reads the MEASURE lines of the newest measure-publish run.
// Use: node measure/publish-times.mjs [run id] [repo]. Needs `gh`, signed in.
import { execFileSync } from 'node:child_process';
const repo = process.argv[3] || 'BrandonChurch93/Weather-App-Data';
const gh = (...a) => execFileSync('gh', a, { encoding: 'utf8', maxBuffer: 1 << 28 });
const run = process.argv[2] || gh('run', 'list', '-R', repo, '--workflow', 'measure-publish.yml', '--limit', '1', '--json', 'databaseId', '--jq', '.[0].databaseId').trim();
const info = JSON.parse(gh('run', 'view', run, '-R', repo, '--json', 'status,conclusion,createdAt,updatedAt,jobs'));
let lines = [];
try { lines = gh('run', 'view', run, '-R', repo, '--log').split('\n').filter((l) => /MEASURE n=\d/.test(l) && !/LINE=|echo/.test(l)).map((l) => l.slice(l.indexOf('MEASURE'))); } catch { /* the log is not there until the run ends */ }
const num = (l, k) => Number((l.match(new RegExp(`${k}=(\\d+)`)) || [])[1]);
const rows = [...new Set(lines)].map((l) => ({ n: num(l, 'n'), bundleBytes: num(l, 'bundleBytes'), uploadSeconds: num(l, 'uploadSeconds'), deploySeconds: num(l, 'deploySeconds'), publicSeconds: num(l, 'publicSeconds'), totalSeconds: num(l, 'totalSeconds'), headers: (l.match(/headers=\[(.*)\]/) || [])[1] }));
console.log(JSON.stringify({
  run, status: info.status, conclusion: info.conclusion, created: info.createdAt, updated: info.updatedAt,
  jobs: info.jobs.map((j) => ({ name: j.name, conclusion: j.conclusion, started: j.startedAt, completed: j.completedAt })),
  publishes: rows,
  longestTotalSeconds: rows.length ? Math.max(...rows.map((r) => r.totalSeconds)) : null,
  rule: 'DATA.md 13, row 3: CORS open, public within 4 minutes, no failure keeps 6.6',
  passes: rows.length === 6 && info.conclusion === 'success' ? rows.every((r) => r.totalSeconds <= 240) : null,
}, null, 2));
