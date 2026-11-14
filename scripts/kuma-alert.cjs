// Add + test an Uptime Kuma Telegram notification channel through its socket.io API.
// Env: TG_TOKEN (required), TG_CHAT (optional, auto-detected from bot getUpdates),
//      KUMA_URL, KUMA_USER, KUMA_PASS, KUMA_NOTIFY_NAME.
// Run from C:\lab\scripts so node_modules/socket.io-client resolves.
const { io } = require('socket.io-client');

const URL = process.env.KUMA_URL || 'http://127.0.0.1:3001';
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

function connect() {
  return new Promise((resolve, reject) => {
    const socket = io(URL, { transports: ['websocket'], reconnection: false, timeout: 10000 });
    socket.once('connect_error', reject);
    socket.once('connect', () => {
      socket.emit('login', { username: process.env.KUMA_USER, password: process.env.KUMA_PASS, token: '' }, (res) => {
        if (!res || !res.ok) { reject(new Error('kuma login failed: ' + JSON.stringify(res))); return; }
        resolve(socket);
      });
    });
  });
}

(async () => {
  const chatId = await resolveChat();
  await tg('sendMessage', { chat_id: chatId, text: 'lab platform: Kuma alert channel test OK' });
  console.log('telegram delivery OK');

  const socket = await connect();
  const notification = {
    name: NAME,
    type: 'telegram',
    isDefault: true,
    applyExisting: true,
    telegramBotToken: TOKEN,
    telegramChatID: chatId,
    telegramUseTemplate: false,
  };
  // Kuma signature: addNotification(notification, notificationID, callback)
  const res = await new Promise((resolve) => {
    socket.emit('addNotification', notification, null, resolve);
    setTimeout(() => resolve({ ok: false, msg: 'timeout' }), 20000);
  });
  socket.close();
  if (!res || !res.ok) { console.error('addNotification failed: ' + JSON.stringify(res)); process.exit(1); }
  console.log(`channel "${NAME}" added, default, linked to all existing monitors`);
})();
