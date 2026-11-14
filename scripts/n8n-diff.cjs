// Compares a live n8n workflow (nodes+connections read from Postgres) with the committed JSON.
// Only stable essentials are compared: per-node {name,type,typeVersion,parameters} and the connections
// graph. Cosmetic defaults n8n adds to the DB row (positions, ids, settings it filled in) are ignored,
// but any behavioural edit (a moved connection, a changed parameter) fails.
// Usage: node n8n-diff.cjs <committed.json> <live.json>   live.json = {"nodes": [...], "connections": {...}}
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

const project = (wf) => ({
  nodes: (wf.nodes || [])
    .map((n) => ({ name: n.name, type: n.type, typeVersion: n.typeVersion, parameters: n.parameters || {} }))
    .sort((a, b) => a.name.localeCompare(b.name)),
  connections: canon(wf.connections || {}),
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
process.exit(1);
