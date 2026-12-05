// Reads the published index.json and checks that every file it names answers, and which rain file is newest.
//   node measure/hold-check.mjs
const base = 'https://brandonchurch93.github.io/Weather-App-Data/';
const index = await (await fetch(`${base}index.json?t=${Date.now()}`)).json();
const paths = new Set();
const walk = (o) => {
  if (typeof o === 'string') { if (/^[a-z]+\/.*\.(png|json)$/.test(o)) paths.add(o); } else if (o && typeof o === 'object') Object.values(o).forEach(walk);
};
walk(index);
const missing = [];
const list = [...paths];
for (let i = 0; i < list.length; i += 12) {
  await Promise.all(list.slice(i, i + 12).map(async (p) => {
    const r = await fetch(`${base}${p}?t=${Date.now()}`, { method: 'HEAD' });
    if (r.status !== 200) missing.push(`${p} ${r.status}`);
  }));
}
const f = index.families;
console.log(JSON.stringify({
  read: new Date().toISOString(), indexGenerated: index.generated,
  rainFiles: f.rain.files.map((x) => x.path), rainGenerated: f.rain.generated,
  forecastRun: f.forecast?.run, forecastGenerated: f.forecast?.generated, nowGenerated: f.now?.generated,
  stormsGenerated: f.storms?.generated, blocksBuilt: f.storms?.blocksBuilt,
  namedFiles: list.length, missing,
}, null, 1));
