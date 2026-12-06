// Uptime Kuma as code, one idempotent run (`lab.ps1 kuma`):
//   1. Telegram channel "telegram": created from D:\lab-data\exports\telegram-bot.txt if missing.
//   2. Service monitors added or brought to POLICY; monitors not listed here are reported.
//   3. Push monitors for host-side checks; their capability URLs go to exports\kuma-push.json
//      (ACL-locked, never printed).
//   4. Latest beat of every monitor read back ("exists" is never confused with "up").
// Credentials: exports\kuma-admin.txt (user=... pass=...), never printed. Never edit monitors in the UI.
const fs = require('fs');
const crypto = require('crypto');
const { execFileSync } = require('child_process');
const { io } = require('socket.io-client');

const EXPORTS = 'D:\\lab-data\\exports';
const URL = 'https://kuma.lab.internal';
const CHANNEL = 'telegram';
const PUSH_FILE = `${EXPORTS}\\kuma-push.json`;

// A monitor goes DOWN (and Telegram fires) only after 3 failed retries, ~4 min of real outage.
const POLICY = { interval: 60, retryInterval: 60, maxretries: 3, resendInterval: 0 };
// Container names: Kuma cannot resolve *.lab.internal (that lives in the Windows hosts file).
const HTTP = [
  { name: 'vaultwarden', type: 'http', url: 'http://vaultwarden:80' },
  { name: 'n8n', type: 'http', url: 'http://n8n:5678' },
  { name: 'litellm', type: 'http', url: 'http://litellm:4000/health/liveliness' },
  { name: 'searxng', type: 'http', url: 'http://searxng:8080/' },
  { name: 'postiz', type: 'http', url: 'http://postiz:5000/api/public/v1/is-connected', accepted_statuscodes: ['401', '403'] },
];
// Push = the Windows host reports the result. interval ~2x the check cadence so one skipped run is no alert.
const PUSH = [
  { name: 'backup-freshness', interval: 3600, retryInterval: 1800,
    description: 'newest pg-*.sql.gz <26 h old and >1 KB (scripts/backup-monitor.ps1 via lab.ps1 tick)' },
];

const BASE = {
  parent: null, method: 'GET', timeout: 48, ignoreTls: false, upsideDown: false,
  accepted_statuscodes: ['200-299'], conditions: [], dns_resolve_type: 'A', dns_resolve_server: '1.1.1.1',
  notificationIDList: {}, httpBodyEncoding: 'json', active: true,
};

const read = (f) => (fs.existsSync(`${EXPORTS}\\${f}`) ? fs.readFileSync(`${EXPORTS}\\${f}`, 'utf8').trim() : '');

function creds() {
  const c = {};
  for (const tok of read('kuma-admin.txt').split(/\s+/)) {
    const i = tok.indexOf('=');
    if (i > 0) c[tok.slice(0, i).toLowerCase()] = tok.slice(i + 1);
  }
  const user = c.user || c.username;
  const pass = c.pass || c.password;
  if (!user || !pass) throw new Error(`cannot read ${EXPORTS}\\kuma-admin.txt (expected user=... pass=...)`);
  return { user, pass };
}

// Kuma pushes its lists right after login, so listeners exist before login is emitted.
function connect({ user, pass }) {
  return new Promise((resolve, reject) => {
    const socket = io(URL, { transports: ['websocket'], reconnection: false, timeout: 10000 });
    const state = { notifications: null, monitors: null, beats: {} };
    socket.on('heartbeatList', (id, beats) => { state.beats[id] = beats || []; });
    socket.on('heartbeat', (b) => { state.beats[b.monitorID] = [b]; });
    socket.on('notificationList', (l) => { state.notifications = l || []; });
    socket.on('monitorList', (l) => { state.monitors = l && !Array.isArray(l) ? Object.values(l) : (l || []); });
    socket.once('connect_error', reject);
    socket.once('connect', () => {
      socket.timeout(15000).emit('login', { username: user, password: pass, token: '' }, (err, res) => {
        if (err) return reject(new Error('Kuma did not acknowledge login (re-run)'));
        if (!res || !res.ok) return reject(new Error('kuma login failed: ' + (res && res.msg)));
        resolve({ socket, state });
      });
    });
  });
}

const call = (socket, event, ...args) => new Promise((resolve) => {
  const t = setTimeout(() => resolve({ ok: false, msg: 'timeout' }), 20000);
  socket.emit(event, ...args, (r) => { clearTimeout(t); resolve(r); });
});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function tg(token, method, params) {
  const r = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(params || {}),
  });
  const j = await r.json();
  if (!j.ok) throw new Error(`telegram ${method} failed: ${j.description}`);
  return j.result;
}

async function ensureChannel(socket, state) {
  const found = state.notifications.filter((n) => n.name === CHANNEL);
  if (found.length > 1) throw new Error(`duplicate "${CHANNEL}" channels: delete the extras in the Kuma UI`);
  const cur = found[0];
  const token = read('telegram-bot.txt');
  if (!token) {
    if (cur) return cur;
    console.log(`no "${CHANNEL}" channel and no telegram-bot.txt: monitors stay unlinked`);
    return null;
  }
  let cfg = {};
  try { cfg = JSON.parse((cur && cur.config) || '{}'); } catch { /* unreadable: treat as changed */ }
  let chat = read('telegram-chat.txt') || (cfg.telegramChatID ? String(cfg.telegramChatID) : '');
  if (!chat) {
    const ups = await tg(token, 'getUpdates', { limit: 100 });
    const c = ups.reverse().map((u) => u.message?.chat || u.my_chat_member?.chat).find((x) => x && x.id);
    if (!c) throw new Error('no chat found: message the bot once, or write exports\\telegram-chat.txt');
    chat = String(c.id);
  }
  // Test-send only when the channel is new or its token/chat changed (rotation); otherwise stay quiet.
  const changed = !cur || cfg.telegramBotToken !== token || String(cfg.telegramChatID) !== chat;
  if (changed) await tg(token, 'sendMessage', { chat_id: chat, text: 'lab: Kuma alert channel test OK' });
  // Always upsert in place (by id) with applyExisting, so an unlinked monitor gets relinked.
  const res = await call(socket, 'addNotification', {
    name: CHANNEL, type: 'telegram', isDefault: true, applyExisting: true,
    telegramBotToken: token, telegramChatID: chat, telegramUseTemplate: false,
  }, cur ? cur.id : null);
  if (!res || !res.ok) throw new Error('addNotification failed: ' + JSON.stringify(res));
  await sleep(1500);
  console.log(`channel "${CHANNEL}" ${!cur ? 'added' : changed ? 'updated (token/chat changed)' : 'in sync'}, linked to every monitor`);
  return cur || state.notifications.find((n) => n.name === CHANNEL) || { id: res.id };
}

function genToken(len = 10) {   // Kuma's own alphabet/length (push_token is VARCHAR(20))
  const a = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
  return [...crypto.randomBytes(len)].map((b) => a[b % a.length]).join('');
}

(async () => {
  const { socket, state } = await connect(creds());
  for (let i = 0; i < 40 && (!state.notifications || !state.monitors); i++) await sleep(250);
  if (!state.monitors || !state.notifications) throw new Error('Kuma did not send its lists');
  const channel = await ensureChannel(socket, state);
  const link = channel ? { [channel.id]: true } : {};
  const have = new Map(state.monitors.map((m) => [m.name, m]));

  const known = new Set([...HTTP, ...PUSH].map((m) => m.name));
  const extra = state.monitors.filter((m) => !known.has(m.name)).map((m) => m.name);
  if (extra.length) console.log(`not in code (delete in the UI or add here): ${extra.join(', ')}`);

  const ids = {};
  let added = 0;
  for (const want of HTTP) {
    const cur = have.get(want.name);
    if (cur) {
      ids[want.name] = cur.id;
      const drift = Object.entries({ ...POLICY, ...want }).filter(([k, v]) => JSON.stringify(cur[k]) !== JSON.stringify(v));
      if (!drift.length) continue;
      const r = await call(socket, 'editMonitor', { ...cur, ...want, ...POLICY });
      if (!r || !r.ok) throw new Error(`edit ${want.name} failed: ${JSON.stringify(r)}`);
      console.log(`updated ${want.name}: ${drift.map(([k]) => k).join(', ')}`);
      continue;
    }
    const r = await call(socket, 'add', { ...BASE, ...POLICY, ...want, notificationIDList: link });
    if (!r || !r.ok) throw new Error(`add ${want.name} failed: ${JSON.stringify(r)}`);
    ids[want.name] = r.monitorID; added++;
    console.log(`added ${want.name}`);
  }

  const doc = { version: 1, baseUrl: URL, monitors: {} };
  for (const want of PUSH) {
    const cur = have.get(want.name);
    let id; let token;
    if (cur) {
      if (cur.type !== 'push') throw new Error(`monitor ${want.name} is ${cur.type}, not push`);
      const full = await call(socket, 'getMonitor', cur.id);
      if (!full || !full.ok || !full.monitor || !full.monitor.pushToken) throw new Error(`cannot read push token of ${want.name}`);
      id = cur.id; token = full.monitor.pushToken;
    } else {
      token = genToken();
      const r = await call(socket, 'add', { ...BASE, maxretries: 0, resendInterval: 0, ...want, type: 'push', pushToken: token, notificationIDList: link });
      if (!r || !r.ok) throw new Error(`add ${want.name} failed: ${r && r.msg}`);
      id = r.monitorID; console.log(`added push ${want.name}`);
    }
    ids[want.name] = id;
    doc.monitors[want.name] = { id, url: `${URL}/api/push/${token}` };
  }
  fs.writeFileSync(`${PUSH_FILE}.tmp`, JSON.stringify(doc, null, 2) + '\n');
  fs.renameSync(`${PUSH_FILE}.tmp`, PUSH_FILE);
  try {
    execFileSync('icacls.exe', [PUSH_FILE, '/inheritance:r', '/grant:r', 'BUILTIN\\Administrators:(F)',
      'NT AUTHORITY\\SYSTEM:(F)', `${process.env.USERDOMAIN}\\${process.env.USERNAME}:(F)`], { stdio: 'ignore' });
  } catch { console.log('warning: could not tighten the ACL on kuma-push.json'); }
  console.log(`wrote kuma-push.json (${PUSH.length} push url, not printed)`);

  // Kuma streams heartbeatList right after login: stop waiting as soon as every monitor has a beat
  // (a newly added monitor gets up to 20 s for its first check).
  const names = [...HTTP, ...PUSH].map((m) => m.name);
  for (let t = 0; t < (added ? 20000 : 3000); t += 200) {
    if (names.every((n) => (state.beats[ids[n]] || []).length)) break;
    await sleep(200);
  }
  let bad = 0;
  for (const name of [...HTTP.map((m) => m.name), ...PUSH.map((m) => m.name)]) {
    let beats = state.beats[ids[name]] || [];
    if (!beats.length) { const r = await call(socket, 'getMonitorBeats', ids[name], 24); beats = (r && r.ok && r.data) || []; }
    const last = beats[beats.length - 1];   // Kuma sends oldest first
    if (!last || last.status !== 1) bad++;
    console.log(`${name}: ${!last ? 'no beat yet' : last.status === 1 ? 'UP' : `DOWN (${last.status}) ${last.msg || ''}`}`);
  }
  socket.close();
  console.log(channel ? `channel "${CHANNEL}" linked` : 'no alert channel');
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.error('kuma: ' + e.message); process.exit(1); });
