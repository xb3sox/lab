// Add/update + test an Uptime Kuma Telegram notification channel through its socket.io API.
// Idempotent: an existing channel with the same name is updated in place, never duplicated
// (Kuma's Notification.save does not enforce unique names, duplicates fire every alert twice).
// Env: TG_TOKEN (required), TG_CHAT (optional, auto-detected from bot getUpdates),
//      KUMA_URL (default https://kuma.lab.internal, needs NODE_EXTRA_CA_CERTS=exports\root.crt),
//      KUMA_USER, KUMA_PASS, KUMA_NOTIFY_NAME.
// Run from C:\lab\scripts so node_modules/socket.io-client resolves (or set NODE_PATH).
const { io } = require('socket.io-client');

const URL = process.env.KUMA_URL || 'https://kuma.lab.internal';
const NAME = process.env.KUMA_NOTIFY_NAME || 'telegram';
const TOKEN = process.env.TG_TOKEN;
if (!TOKEN) { console.error('TG_TOKEN missing'); process.exit(2); }

async function tg(method, params) {
  const r = await fetch(`https://api.telegram.org/bot${TOKEN}/${method}`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(params || {}),
  });
  const j = await r.json();
  if (!j.ok) throw new Error(`${method} failed: ${j.description}`);
  return j.result;
}

async function resolveChat() {
  if (process.env.TG_CHAT) return String(process.env.TG_CHAT);
  const me = await tg('getMe');
  const updates = await tg('getUpdates', { limit: 100 });
  for (let i = updates.length - 1; i >= 0; i--) {
    const c = updates[i].message?.chat || updates[i].my_chat_member?.chat;
    if (c && c.id) { console.log(`chat auto-detected from @${me.username}`); return String(c.id); }
  }
  throw new Error('no chat found: send any message to @' + me.username + ' then rerun, or pass TG_CHAT');
}

// Kuma pushes notificationList right after login, so the listener must exist before login is emitted.
function connect() {
  return new Promise((resolve, reject) => {
    const socket = io(URL, { transports: ['websocket'], reconnection: false, timeout: 10000 });
    let listResolve;
    const list = new Promise((r) => { listResolve = r; });
    const timer = setTimeout(() => listResolve([]), 8000);
    socket.once('notificationList', (l) => { clearTimeout(timer); listResolve(l || []); });
    socket.once('connect_error', reject);
    socket.once('connect', () => {
      socket.emit('login', { username: process.env.KUMA_USER, password: process.env.KUMA_PASS, token: '' }, (res) => {
        if (!res || !res.ok) { reject(new Error('kuma login failed: ' + (res && res.msg))); return; }
        resolve({ socket, list });
      });
    });
  });
}

(async () => {
  const chatId = await resolveChat();
  await tg('sendMessage', { chat_id: chatId, text: 'lab platform: Kuma alert channel test OK' });
  console.log('telegram delivery OK');

  const { socket, list } = await connect();
  const existing = (await list).find((n) => n.name === NAME);
  if ((await list).filter((n) => n.name === NAME).length > 1) {
    console.error(`warning: ${NAME} duplicated server-side already; delete extras in the Kuma UI`);
  }
  const notification = {
    name: NAME,
    type: 'telegram',
    isDefault: true,
    applyExisting: true,
    telegramBotToken: TOKEN,
    telegramChatID: chatId,
    telegramUseTemplate: false,
  };
  // Kuma signature: addNotification(notification, notificationID, callback); an id updates in place.
  const res = await new Promise((resolve) => {
    const timer = setTimeout(() => resolve({ ok: false, msg: 'timeout' }), 20000);
    socket.emit('addNotification', notification, existing ? existing.id : null, (r) => { clearTimeout(timer); resolve(r); });
  });
  socket.close();
  if (!res || !res.ok) { console.error('addNotification failed: ' + JSON.stringify(res)); process.exit(1); }
  console.log(existing
    ? `channel "${NAME}" (id ${existing.id}) updated in place, default, linked to all existing monitors`
    : `channel "${NAME}" added, default, linked to all existing monitors`);
})().catch((e) => { console.error('error: ' + e.message); process.exit(1); });
