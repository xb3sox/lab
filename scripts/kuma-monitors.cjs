// Uptime Kuma monitors as code: add missing ones, bring existing ones to the alert policy below,
// delete retired ones, then report the latest heartbeat ("exists" is never confused with "up").
// Run from C:\lab\scripts (node_modules/socket.io-client) with KUMA_URL/KUMA_USER/KUMA_PASS and
// NODE_EXTRA_CA_CERTS=D:\lab-data\exports\root.crt.
// Use --postiz to reconcile only the Postiz monitor.
const { io } = require('socket.io-client');

const URL = process.env.KUMA_URL || 'https://kuma.lab.internal';
const CHANNEL = process.env.KUMA_NOTIFY_NAME || 'telegram';
const postizOnly = process.argv.includes('--postiz');

// Only services Kuma can actually reach over core_edge. browserless lives on the isolated
// core_render network, so a monitor there would be a
// permanent false DOWN: renderer health is covered by the app's /verify and the rag-daily workflow.
// Alert policy: a monitor goes DOWN (and Telegram fires) only after 3 failed retries, about 4 min
// of real outage. Restarts and recreates finish well inside that, so they stay silent.
const POLICY = { interval: 60, retryInterval: 60, maxretries: 3, resendInterval: 0 };

const postizMonitor = {
  name: 'postiz', type: 'http', url: 'http://postiz:5000/api/public/v1/is-connected',
  accepted_statuscodes: ['401', '403'],
};
const desired = postizOnly ? [postizMonitor] : [
  { name: 'vaultwarden', type: 'http', url: 'http://vaultwarden:80' },
  { name: 'n8n', type: 'http', url: 'http://n8n:5678' },
  { name: 'litellm', type: 'http', url: 'http://litellm:4000/health/liveliness' },
  { name: 'factory', type: 'http', url: 'http://content-factory:8000/health' },
  { name: 'ollama', type: 'http', url: 'http://ollama:11434/api/tags' },
  { name: 'garage', type: 'port', hostname: 'garage', port: 3900 },
  // Container names: Kuma cannot resolve *.lab.internal (that lives in the Windows hosts file).
  { name: 'searxng', type: 'http', url: 'http://searxng:8080/' },
  { name: 'open-webui', type: 'http', url: 'http://open-webui:8080/health' },
  { name: 'whisper', type: 'http', url: 'http://whisper-asr:9000' },
  { name: 'tts', type: 'http', url: 'http://tts:8880/health' },
  postizMonitor,
];
// Monitors for removed or unreachable services; deleted if a previous run created them.
const doomed = postizOnly ? [] : ['browserless', 'temporal', 'comfyui', 'vane',
  'comfyui-health', 'twenty', 'umami', 'changedetection', 'phoenix'];

const base = (m) => ({
  parent: null,
  method: 'GET',
  ...POLICY,
  timeout: 48,
  ignoreTls: false,
  upsideDown: false,
  accepted_statuscodes: ['200-299'],
  conditions: [],
  dns_resolve_type: 'A',
  dns_resolve_server: '1.1.1.1',
  notificationIDList: {},
  httpBodyEncoding: 'json',
  active: true,
  ...m,
});

function connect() {
  return new Promise((resolve, reject) => {
    const socket = io(URL, { transports: ['websocket'], reconnection: false, timeout: 10000 });
    const state = { notifications: null, monitors: null, beats: {} };
    socket.on('heartbeatList', (id, beats) => { state.beats[id] = beats || []; });
    socket.on('heartbeat', (beat) => { state.beats[beat.monitorID] = [beat]; });
    socket.on('notificationList', (l) => { state.notifications = l || []; });
    socket.on('monitorList', (l) => { state.monitors = l && !Array.isArray(l) ? Object.values(l) : (l || []); });
    socket.once('connect_error', reject);
    socket.once('connect', () => {
      socket.timeout(10000).emit('login', { username: process.env.KUMA_USER, password: process.env.KUMA_PASS, token: '' }, (error, res) => {
        if (error) { reject(new Error('Kuma did not acknowledge login')); return; }
        if (!res || !res.ok) { reject(new Error('kuma login failed: ' + (res && res.msg))); return; }
        resolve({ socket, state });
      });
    });
  });
}

const call = (socket, event, ...args) => new Promise((resolve) => {
  const timer = setTimeout(() => resolve({ ok: false, msg: 'timeout' }), 15000);
  socket.emit(event, ...args, (r) => { clearTimeout(timer); resolve(r); });
});

(async () => {
  const { socket, state } = await connect();
  for (let i = 0; i < 40 && (!state.notifications || !state.monitors); i++) {
    await new Promise((r) => setTimeout(r, 250));
  }
  const channel = (state.notifications || []).find((n) => n.name === CHANNEL);
  if (!channel) throw new Error(`notification channel "${CHANNEL}" not found; run kuma-alert.cjs first`);
  const existing = new Map((state.monitors || []).map((m) => [m.name, m]));
  console.log(`existing monitors: ${[...existing.keys()].join(', ')}`);

  for (const name of doomed) {
    const m = existing.get(name);
    if (!m) continue;
    const del = await call(socket, 'deleteMonitor', m.id);
    if (del && del.ok) console.log('removed ' + name + ': unreachable by design');
    else console.log('FAILED to remove ' + name + ': ' + JSON.stringify(del));
  }

  const added = [];
  for (const want of desired) {
    const cur = existing.get(want.name);
    if (cur) {
      const drift = Object.entries({ ...POLICY, ...want })
        .filter(([k, v]) => JSON.stringify(cur[k]) !== JSON.stringify(v));
      if (!drift.length) { console.log(`ok ${want.name}`); continue; }
      const res = await call(socket, 'editMonitor', { ...cur, ...want, ...POLICY });
      if (!res || !res.ok) throw new Error(`edit ${want.name} failed: ${JSON.stringify(res)}`);
      console.log(`updated ${want.name}: ${drift.map(([k]) => k).join(', ')}`);
      continue;
    }
    const monitor = base({ ...want, notificationIDList: { [channel.id]: true } });
    const res = await call(socket, 'add', monitor);
    if (!res || !res.ok) throw new Error(`add ${want.name} failed: ${JSON.stringify(res)}`);
    added.push({ name: want.name, id: res.monitorID });
    console.log(`added ${want.name} (id ${res.monitorID}) linked to channel ${channel.id}`);
  }

  if (!added.length) console.log('nothing to add; verifying existing beats');

  // Kuma pushes `heartbeatList (monitorID, beats)` after login and `heartbeat` live for each check.
  await new Promise((r) => setTimeout(r, added.length ? 20000 : 3000));
  let bad = 0;
  for (const want of desired) {
    const m = added.find((a) => a.name === want.name) || existing.get(want.name);
    if (!m) { console.log(`beat ${want.name}: monitor missing`); bad++; continue; }
    const beats = state.beats[m.id] || [];
    const latest = beats[beats.length - 1];   // Kuma sends oldest first (verified against raw beats)
    const status = latest ? (latest.status === 1 ? 'UP' : `DOWN (${latest.status})`) : 'no beat yet';
    if (!latest || latest.status !== 1) bad++;
    console.log(`beat ${want.name}: ${status}${latest && latest.msg ? ' msg=' + latest.msg : ''}`);
  }
  socket.close();
  if (bad) { console.log(`${bad} monitor(s) not up`); process.exit(1); }
  console.log('all monitored services up');
})().catch((e) => { console.error('error: ' + e.message); process.exit(1); });
