// Compares a live n8n workflow (nodes+connections+settings+pinData read from Postgres) with the
// committed JSON. Compared: per-node {name,type,typeVersion,parameters,disabled,onError,credentials
// (name+id only)}, the connections graph, settings and pinData. Cosmetic defaults n8n adds to the DB
// row (positions, node ids) are ignored, but any behavioural edit (a moved connection, a changed
// parameter, a changed error workflow, a newly disabled node) fails. `active` is NOT compared here:
// n8n-sync.ps1 already asserts exactly one active row per workflow via SQL.
// Usage: node n8n-diff.cjs <committed.json> <live.json>
//        live.json = {"nodes":[...],"connections":{},"settings":{},"pinData":{}}
const fs = require('fs');

const canon = (v) => {
  if (Array.isArray(v)) return v.map(canon);
  if (v && typeof v === 'object') {
    const o = {};
    for (const k of Object.keys(v).sort()) o[k] = canon(v[k]);
    return o;
  }
  return v;
};

// Credentials are referenced by id+name; the secret itself never lives in the workflow JSON.
const creds = (c) => {
  if (!c || typeof c !== 'object') return null;
  const o = {};
  for (const k of Object.keys(c).sort()) o[k] = { id: (c[k] && c[k].id) ?? null, name: (c[k] && c[k].name) ?? null };
  return o;
};

const project = (wf) => ({
  nodes: (wf.nodes || [])
    .map((n) => ({
      name: n.name,
      type: n.type,
      typeVersion: n.typeVersion,
      parameters: n.parameters || {},
      disabled: n.disabled ?? false,
      onError: n.onError ?? null,
      credentials: creds(n.credentials),
    }))
    .sort((a, b) => a.name.localeCompare(b.name)),
  connections: canon(wf.connections || {}),
  settings: canon(wf.settings || {}),
  pinData: canon(wf.pinData || {}),
});

const [committedPath, livePath] = process.argv.slice(2);
if (!committedPath || !livePath) { console.error('usage: n8n-diff.cjs <committed.json> <live.json>'); process.exit(2); }

const committed = project(JSON.parse(fs.readFileSync(committedPath, 'utf8')));
const live = project(JSON.parse(fs.readFileSync(livePath, 'utf8')));
const a = JSON.stringify(committed);
const b = JSON.stringify(live);
if (a === b) { console.log('match'); process.exit(0); }

console.log('DRIFT');
const names = (x) => x.nodes.map((n) => n.name).join(', ');
console.log('  committed nodes: ' + names(committed));
console.log('  live nodes:      ' + names(live));
for (const n of committed.nodes) {
  const l = live.nodes.find((x) => x.name === n.name);
  if (!l) { console.log('  missing live node: ' + n.name); continue; }
  if (JSON.stringify(canon(n)) !== JSON.stringify(canon(l))) console.log('  node differs: ' + n.name);
}
for (const n of live.nodes) if (!committed.nodes.find((x) => x.name === n.name)) console.log('  extra live node: ' + n.name);
if (JSON.stringify(committed.connections) !== JSON.stringify(live.connections)) console.log('  connections differ');
if (JSON.stringify(committed.settings) !== JSON.stringify(live.settings)) {
  console.log('  settings differ (committed ' + JSON.stringify(committed.settings) + ' vs live ' + JSON.stringify(live.settings) + ')');
}
if (JSON.stringify(committed.pinData) !== JSON.stringify(live.pinData)) console.log('  pinData differs');
process.exit(1);
