// Reads the starts of the scheduled runs of one workflow and lists the gaps between them.
// Use: node measure/schedule-gaps.mjs [workflow file] [repo]
// Needs the GitHub command line tool `gh`, signed in. Prints one JSON object.
import { execFileSync } from 'node:child_process';

const workflow = process.argv[2] || 'measure-schedule.yml';
const repo = process.argv[3] || 'BrandonChurch93/Weather-App-Data';

const out = execFileSync('gh', [
  'api', '--paginate',
  `repos/${repo}/actions/workflows/${workflow}/runs?event=schedule&per_page=100`,
  '--jq', '.workflow_runs[] | [.id, .created_at, .run_started_at, .updated_at, .conclusion] | @tsv',
], { encoding: 'utf8', maxBuffer: 1 << 28 });

const runs = out.trim().split('\n').filter(Boolean).map((line) => {
  const [id, created, started, updated, conclusion] = line.split('\t');
  return { id, created: Date.parse(created), started: Date.parse(started), updated: Date.parse(updated), conclusion };
}).sort((a, b) => a.created - b.created);

const minutes = (ms) => Math.round(ms / 600) / 100;
const gaps = [];
for (let i = 1; i < runs.length; i++) gaps.push(minutes(runs[i].created - runs[i - 1].created));
const sorted = [...gaps].sort((a, b) => a - b);
const pick = (q) => (sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))] : null);
// How late: the distance from each start to the scheduled mark before it (minutes 3, 8, 13 and so on of the hour).
const late = runs.map((r) => minutes((r.created - 180000) % 300000)).sort((a, b) => a - b);
const span = runs.length ? minutes(runs[runs.length - 1].created - runs[0].created) : 0;

console.log(JSON.stringify({
  workflow, repo,
  firstTen: runs.slice(0, 10).map((r) => new Date(r.created).toISOString()),
  firstTenGapMinutes: gaps.slice(0, 9),
  runs: runs.length,
  first: runs.length ? new Date(runs[0].created).toISOString() : null,
  last: runs.length ? new Date(runs[runs.length - 1].created).toISOString() : null,
  spanMinutes: span,
  startsExpected: Math.floor(span / 5) + (runs.length ? 1 : 0),
  gapMinutes: { shortest: sorted[0] ?? null, median: pick(0.5), p90: pick(0.9), longest: sorted[sorted.length - 1] ?? null },
  gapsOver20: gaps.filter((g) => g > 20).length,
  minutesPastThe5MinuteMark: { median: late[Math.floor(late.length / 2)] ?? null, longest: late[late.length - 1] ?? null },
  failed: runs.filter((r) => r.conclusion && r.conclusion !== 'success').length,
  rule: 'DATA.md 13, row 2: median gap 7 minutes or less and longest 20 or less keeps the 5 minute schedule',
  passes: sorted.length ? (pick(0.5) <= 7 && sorted[sorted.length - 1] <= 20) : null,
}, null, 2));
