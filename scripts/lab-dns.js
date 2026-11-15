// lab.internal authoritative DNS for the tailnet: answers A for *.lab.internal with the Tailscale IP.
// Runs on the Windows host (bind 100.83.176.115:53). No deps, UDP only, no recursion, never an open resolver.
// shortcut: UDP only, no TCP/DNS-over-TCP and no cache; add TCP if a client ever needs >512B answers.
// Target of Tailscale split DNS: lab.internal -> 100.83.176.115
const dgram = require('dgram');
const fs = require('fs');
const path = require('path');

const LOG = process.env.LAB_DNS_LOG || path.join(__dirname, 'lab-dns.log');
const LOG_MAX = 5 * 1024 * 1024;

function rotate() {
  try {
    if (fs.existsSync(LOG) && fs.statSync(LOG).size > LOG_MAX) {
      fs.renameSync(LOG, LOG + '.1');
    }
  } catch (e) { /* rotation is best effort */ }
}

function log(line) {
  rotate();
  try { fs.appendFileSync(LOG, line + '\n'); } catch (e) { /* never let logging kill DNS */ }
}

const ADDR = process.env.LAB_DNS_ADDR || '100.83.176.115';
const PORT = Number(process.env.LAB_DNS_PORT || 53);
const ZONE = process.env.LAB_DNS_ZONE || 'lab.internal';
const ip = ADDR.split('.').map(Number);

function parseName(buf, off) {
  const labels = [];
  while (off < buf.length) {
    const len = buf[off];
    if (len === 0) { off += 1; break; }
    if ((len & 0xc0) === 0xc0) { off += 2; break; } // pointer: question names are never compressed
    if (off + 1 + len > buf.length) return { name: '', off: buf.length }; // truncated label
    labels.push(buf.toString('ascii', off + 1, off + 1 + len));
    off += 1 + len;
  }
  return { name: labels.join('.').toLowerCase(), off };
}

const server = dgram.createSocket('udp4');

server.on('message', (msg, rinfo) => {
  // Every malformed packet must be dropped, never throw: unhandled errors kill the process.
  try {
    if (msg.length < 16) return; // header + one minimal question
    const id = msg.readUInt16BE(0);
    const rd = msg.readUInt16BE(2) & 0x0100;
    const qdcount = msg.readUInt16BE(4);
    if (qdcount !== 1) return;

    const { name, off } = parseName(msg, 12);
    if (off < 12 || off + 4 > msg.length) return;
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
    server.send(Buffer.concat(parts), rinfo.port, rinfo.address, () => {});
    log(`${new Date().toISOString()} ${rinfo.address} ${name || '?'} type=${qtype} -> ${answer ? ADDR : (inZone ? 'NOERROR' : 'REFUSED')}`);
  } catch (e) {
    log(`drop bad packet from ${rinfo.address}: ${e.message}`);
  }
});

server.on('error', (e) => {
  // A second instance is harmless: the first one already owns the port.
  if (e.code === 'EADDRINUSE') { log('lab dns already running'); process.exit(0); }
  log('dns error: ' + e.message);
  process.exit(1);
});
server.bind(PORT, ADDR, () => log(`lab dns up on ${ADDR}:${PORT} for *.${ZONE}`));
