// lab.internal authoritative DNS for the tailnet: answers A for *.lab.internal with the Tailscale IP.
// Runs on the Windows host (bind 100.83.176.115:53). No deps, UDP only.
// shortcut: UDP only, no TCP/DNS-over-TCP and no cache; add TCP if a client ever needs >512B answers.
// Target of Tailscale split DNS: lab.internal -> 100.83.176.115
const dgram = require('dgram');

const ADDR = process.env.LAB_DNS_ADDR || '100.83.176.115';
const PORT = Number(process.env.LAB_DNS_PORT || 53);
const ZONE = process.env.LAB_DNS_ZONE || 'lab.internal';
const ip = ADDR.split('.').map(Number);

function parseName(buf, off) {
  const labels = [];
  while (off < buf.length) {
    const len = buf[off];
    if (len === 0) { off += 1; break; }
    if ((len & 0xc0) === 0xc0) { off += 2; break; } // compression pointer, question names are not compressed
    labels.push(buf.toString('ascii', off + 1, off + 1 + len));
    off += 1 + len;
  }
  return { name: labels.join('.').toLowerCase(), off };
}

// Skip a resource record (used to drop the EDNS OPT record from the additional section).
function skipRR(buf, off) {
  const { off: o1 } = parseName(buf, off);
  return o1 + 10 + buf.readUInt16BE(o1 + 8);
}

const server = dgram.createSocket('udp4');

server.on('message', (msg, rinfo) => {
  if (msg.length < 12) return;
  const id = msg.readUInt16BE(0);
  const rd = msg.readUInt16BE(2) & 0x0100;
  const qdcount = msg.readUInt16BE(4);
  if (qdcount !== 1) return;

  const { name, off } = parseName(msg, 12);
  const qend = off + 4; // QTYPE + QCLASS
  const qtype = msg.readUInt16BE(off);
  const qclass = msg.readUInt16BE(off + 2);
  const question = msg.subarray(12, qend);

  const inZone = name === ZONE || name.endsWith('.' + ZONE);
  const isA = qtype === 1 && qclass === 1;
  const answer = inZone && isA;

  const flags = 0x8000 | (rd ? 0x0100 : 0) | (answer ? 0x0400 : 0) | (inZone ? 0 : 5); // QR, RD, AA, REFUSED
  const head = Buffer.alloc(12);
  head.writeUInt16BE(id, 0);
  head.writeUInt16BE(flags, 2);
  head.writeUInt16BE(1, 4); // QDCOUNT
  head.writeUInt16BE(answer ? 1 : 0, 6);

  const parts = [head, question];
  if (answer) {
    const rr = Buffer.alloc(16);
    rr.writeUInt16BE(0xc00c, 0); // pointer to question name
    rr.writeUInt16BE(1, 2); // TYPE A
    rr.writeUInt16BE(1, 4); // CLASS IN
    rr.writeUInt32BE(60, 6); // TTL
    rr.writeUInt16BE(4, 10); // RDLENGTH
    ip.forEach((b, i) => { rr[12 + i] = b; });
    parts.push(rr);
  }
  const res = Buffer.concat(parts);
  server.send(res, rinfo.port, rinfo.address, () => {});
  console.log(`${new Date().toISOString()} ${rinfo.address} ${name} type=${qtype} -> ${answer ? ADDR : (inZone ? 'NOERROR' : 'REFUSED')}`);
});

server.on('error', (e) => {
  // A second instance is harmless: the first one already owns the port.
  if (e.code === 'EADDRINUSE') { console.log('lab dns already running'); process.exit(0); }
  console.error('dns error: ' + e.message);
  process.exit(1);
});
server.bind(PORT, ADDR, () => console.log(`lab dns up on ${ADDR}:${PORT} for *.${ZONE}`));
