// Create/refresh the Uptime Kuma PUSH monitors that carry host-side checks, and write their
// capability URLs to a protected file for the scheduled watchdogs. Idempotent: a monitor is found by
// name and reused, never duplicated. No token is ever printed.
//
// Why push: the worker-freshness and backup-freshness checks run on the Windows host, not inside the
// Kuma container, and a push monitor is the only Kuma type where the host reports the result.
//
// Env (KUMA_USER/KUMA_PASS fall back to D:\lab-data\exports\kuma-admin.txt):
//   KUMA_URL           default https://kuma.lab.internal
//   KUMA_NOTIFY_NAME   default telegram (linked to the new monitors when it exists)
//   KUMA_PUSH_FILE     default D:\lab-data\exports\kuma-push.json
//   NODE_EXTRA_CA_CERTS=D:\lab-data\exports\root.crt   (Caddy internal CA, needed for wss://)
// Run from C:\lab\scripts (node_modules/socket.io-client lives there) or set NODE_PATH.
//
//   node kuma-push.cjs            create/refresh monitors + write the push-url file
//   node kuma-push.cjs --verify   read-only: print the total monitor count and the latest beat of
//                                 each push monitor (proves a heartbeat actually landed)
//
// Exit: 0 ok · 1 error · 3 monitors exist but there is no channel to link (run kuma-alert.cjs)
const fs = require('fs');
const crypto = require('crypto');
const { io } = require('socket.io-client');

const URL = process.env.KUMA_URL || 'https://kuma.lab.internal';
const CHANNEL = process.env.KUMA_NOTIFY_NAME || 'telegram';
const PUSH_FILE = process.env.KUMA_PUSH_FILE || 'D:\\lab-data\\exports\\kuma-push.json';
const ADMIN_FILE = process.env.KUMA_ADMIN_FILE || 'D:\\lab-data\\exports\\kuma-admin.txt';
const VERIFY = process.argv.includes('--verify');

// interval = how long Kuma waits for the next push before flagging DOWN; it is deliberately ~2x the
// scheduled-script cadence (5 min worker, 15 min backup) so one skipped task run is not an alert.
const DESIRED = [
  {
    name: 'factory-worker',
    interval: 600,
    retryInterval: 300,
    description: 'content-factory worker freshness: /health ok=true, worker.alive=true, ' +
      'worker.last_beat_age_s<60 (scripts/worker-watchdog.ps1, lab.ps1 tick, every 5 min)',
  },
  {
    name: 'backup-freshness',
    interval: 3600,
    retryInterval: 1800,
    description: 'newest D:\\lab-data\\backups\\staging\\pg-*.sql.gz is <26 h old and >1 KB ' +
      '(scripts/backup-monitor.ps1, lab.ps1 tick, every 5 min)',
  },
];

function readAdmin() {
  let user = process.env.KUMA_USER;
  let pass = process.env.KUMA_PASS;
  if (!user || !pass) {
    const raw = fs.readFileSync(ADMIN_FILE, 'utf8').trim();
    const cred = {};
    for (const tok of raw.split(/\s+/)) {
      const i = tok.indexOf('=');
      if (i > 0) cred[tok.slice(0, i).toLowerCase()] = tok.slice(i + 1);
    }
    user = user || cred.user || cred.username;
    pass = pass || cred.pass || cred.password;
  }
  if (!user || !pass) throw new Error(`cannot read Kuma credentials from ${ADMIN_FILE} (expected user=... pass=...)`);
  return { user, pass };
}

// Same alphabet and length Kuma's own UI uses for a push token (genSecret(10)); push_token is VARCHAR(20).
const ALNUM = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
function genToken(len = 10) {
  let s = '';
  for (const byte of crypto.randomBytes(len)) s += ALNUM[byte % ALNUM.length];
  return s;
}

function connect() {
  return new Promise((resolve, reject) => {
    const socket = io(URL, { transports: ['websocket'], reconnection: false, timeout: 10000 });
    const state = { notifications: null, monitors: null };
    socket.on('notificationList', (l) => { state.notifications = l || []; });
    socket.on('monitorList', (l) => {
      state.monitors = l && !Array.isArray(l) ? Object.values(l) : (l || []);
    });
    socket.once('connect_error', reject);
    socket.once('connect', () => {
      socket.emit('login', { username: process.env.KUMA_USER, password: process.env.KUMA_PASS, token: '' }, (res) => {
        if (!res || !res.ok) { reject(new Error('kuma login failed (check KUMA_USER/KUMA_PASS)')); return; }
        resolve({ socket, state });
      });
    });
  });
}

const call = (socket, event, ...args) => new Promise((resolve) => {
  const timer = setTimeout(() => resolve({ ok: false, msg: 'timeout' }), 20000);
  socket.emit(event, ...args, (r) => { clearTimeout(timer); resolve(r); });
});

const base = {
  parent: null,
  method: 'GET',
  resendInterval: 0,
  maxretries: 0,
  timeout: 48,
  ignoreTls: false,
  upsideDown: false,
  accepted_statuscodes: ['200-299'],
  dns_resolve_type: 'A',
  dns_resolve_server: '1.1.1.1',
  notificationIDList: {},
  httpBodyEncoding: 'json',
  active: true,
};

async function waitFor(state) {
  for (let i = 0; i < 40 && (!state.monitors || !state.notifications); i++) {
    await new Promise((r) => setTimeout(r, 250));
  }
  if (!state.monitors) throw new Error('Kuma did not send monitorList');
  if (!state.notifications) throw new Error('Kuma did not send notificationList');
}

(async () => {
  const { user, pass } = readAdmin();
  process.env.KUMA_USER = user;
  process.env.KUMA_PASS = pass;
  const { socket, state } = await connect();
  await waitFor(state);

  const monitors = new Map(state.monitors.map((m) => [m.name, m]));

  if (VERIFY) {
    console.log(`kuma monitors total=${state.monitors.length}`);
    console.log(`kuma notification channels=${state.notifications.length} [${state.notifications.map((n) => n.name).join(',')}]`);
    let missing = 0;
    for (const want of DESIRED) {
      const m = monitors.get(want.name);
      if (!m) { console.log(`beat ${want.name}: monitor MISSING`); missing++; continue; }
      const res = await call(socket, 'getMonitorBeats', m.id, 24);
      const beats = (res && res.ok && Array.isArray(res.data)) ? res.data : [];
      const last = beats[beats.length - 1];
      const status = !last ? 'no beat in 24 h' : (last.status === 1 ? 'UP' : `DOWN (${last.status})`);
      console.log(`beat ${want.name}: ${status}` +
        (last ? ` time=${last.time}${last.msg ? ' msg=' + last.msg : ''}` : ''));
      if (!last || last.status !== 1) missing++;
    }
    socket.close();
    process.exit(missing ? 1 : 0);
  }

  const channels = state.notifications.filter((n) => n.name === CHANNEL);
  if (channels.length > 1) throw new Error(`duplicate "${CHANNEL}" channels server-side: delete the extras in the Kuma UI`);
  const channel = channels[0] || null;

  const written = {};
  const unlinked = [];
  for (const want of DESIRED) {
    const existing = monitors.get(want.name);
    if (existing) {
      if (existing.type !== 'push') throw new Error(`monitor ${want.name} exists with type ${existing.type}, not push`);
      const full = await call(socket, 'getMonitor', existing.id);
      if (!full || !full.ok || !full.monitor || !full.monitor.pushToken) {
        throw new Error(`cannot read push token back for existing monitor ${want.name}`);
      }
      written[want.name] = { id: existing.id, token: full.monitor.pushToken, created: false };
      const linked = channel && full.monitor.notificationIDList && full.monitor.notificationIDList[channel.id];
      if (channel && !linked) unlinked.push(want.name);
      console.log(`monitor ${want.name} id=${existing.id} push=existing ` +
        `linked=${linked ? `${CHANNEL}(${channel.id})` : 'none'}`);
      continue;
    }
    const monitor = {
      ...base,
      name: want.name,
      type: 'push',
      interval: want.interval,
      retryInterval: want.retryInterval,
      description: want.description,
      pushToken: genToken(),
      notificationIDList: channel ? { [channel.id]: true } : {},
    };
    const res = await call(socket, 'add', monitor);
    if (!res || !res.ok) throw new Error(`add ${want.name} failed: ${res && res.msg}`);
    written[want.name] = { id: res.monitorID, token: monitor.pushToken, created: true };
    console.log(`monitor ${want.name} id=${res.monitorID} push=created` +
      (channel ? ` linked=${CHANNEL}(${channel.id})` : ' linked=none'));
  }

  const baseUrl = URL.replace(/\/+$/, '');
  const doc = { version: 1, baseUrl, monitors: {} };
  for (const [name, m] of Object.entries(written)) {
    doc.monitors[name] = { id: m.id, url: `${baseUrl}/api/push/${m.token}` };
  }
  fs.mkdirSync(require('path').dirname(PUSH_FILE), { recursive: true });
  const tmp = `${PUSH_FILE}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(doc, null, 2) + '\n', { mode: 0o600 });
  fs.renameSync(tmp, PUSH_FILE);
  console.log(`wrote ${PUSH_FILE} (${Object.keys(written).length} push urls, not printed)`);

  socket.close();
  if (!channel) {
    console.log(`NOTE: no "${CHANNEL}" notification channel; monitors are unlinked. ` +
      'Create it with scripts/kuma-alert.cjs (needs the bot token), then re-run alerting-setup.');
    console.log('EXIT 3: monitors exist, channel missing');
    process.exit(3);
  }
  if (unlinked.length) {
    console.log(`NOTE: channel "${CHANNEL}" exists but monitor(s) ${unlinked.join(', ')} are not linked. ` +
      'Kuma links a channel to all monitors when it is created; relink in the Kuma UI if this persists.');
  }
  console.log(`channel "${CHANNEL}" (id ${channel.id}) is linked to the push monitors`);
  console.log('kuma push monitors ready');
})().catch((e) => {
  console.error('error: ' + e.message);
  process.exit(1);
});
