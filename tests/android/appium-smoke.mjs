// Appium UiAutomator2 smoke over raw W3C HTTP (no extra deps: Node 26 has fetch).
// Requires: appium server on 127.0.0.1:4723 and a booted device (runner sets ANDROID_DEVICE).
// Fails fast on a missing device instead of silently picking whatever is attached.
const base = process.env.APPIUM_URL ?? 'http://127.0.0.1:4723';
const outDir = process.env.E2E_OUT ?? '.';
const serial = process.env.ANDROID_DEVICE;
const fs = await import('node:fs/promises');
const T = 30_000;

if (!serial) throw new Error('ANDROID_DEVICE is not set (adb serial of the booted device)');

async function req(path, init = {}) {
  const res = await fetch(`${base}${path}`, { ...init, signal: AbortSignal.timeout(T) });
  const text = await res.text();
  let json = null;
  try { json = text ? JSON.parse(text) : null; } catch { /* keep null */ }
  return { ok: res.ok, status: res.status, json, text };
}

const st = await req('/status');
if (!st.ok || !st.json?.value?.ready) throw new Error(`appium not ready: ${st.text.slice(0, 200)}`);
console.log(`appium ready: ${st.json.value.build?.version ?? '?'}`);

const caps = {
  capabilities: {
    alwaysMatch: {
      platformName: 'Android',
      'appium:automationName': 'UiAutomator2',
      'appium:udid': serial, // deviceName does NOT select a device
      'appium:appPackage': 'com.android.settings',
      'appium:appActivity': '.Settings',
      'appium:appWaitActivity': '.Settings', // top-level Settings only
      'appium:forceAppLaunch': true,
      'appium:noReset': false,
      'appium:newCommandTimeout': 120,
      // cold emulators are slow: the settings helper and the UiAutomator2 server need headroom
      'appium:adbExecTimeout': 60000,
      'appium:uiautomator2ServerLaunchTimeout': 60000,
      'appium:uiautomator2ServerInstallTimeout': 120000,
    },
  },
};

// First session on a cold emulator can lose the race with the settings helper; retry a few times.
let created = null;
for (let attempt = 1; attempt <= 3; attempt++) {
  created = await req('/session', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(caps),
  });
  if (created.ok) break;
  console.error(`session attempt ${attempt} failed ${created.status}: ${created.text.slice(0, 200)}`);
  if (attempt < 3) await new Promise((r) => setTimeout(r, 10_000));
}
if (!created?.ok) {
  await fs.writeFile(`${outDir}/appium-session-error.json`, String(created?.text ?? ''), 'utf8').catch(() => {});
  throw new Error(`session failed ${created?.status}: ${String(created?.text).slice(0, 300)}`);
}
const id = created.json.value.sessionId;
console.log(`session ${id} on ${serial}`);

let failures = 0;
try {
  const pkg = await req(`/session/${id}/appium/device/current_package`);
  const currentPackage = String(pkg.json?.value ?? '').trim();
  if (currentPackage !== 'com.android.settings') throw new Error(`wrong package: ${currentPackage || pkg.text.slice(0, 200)}`);

  const act = await req(`/session/${id}/appium/device/current_activity`);
  const activity = String(act.json?.value ?? '').trim();
  // device current_activity is unqualified (".Settings"), so accept qualified or relative forms
  if (!/(^|\.)(Settings|SettingsActivity|SettingsHomepageActivity)$/.test(activity)) throw new Error(`wrong activity: ${activity || act.text.slice(0, 200)}`);
  console.log(`activity: ${currentPackage}/${activity}`);

  // Settings home lists rows with android:id/title; an ANR/launcher screen has none.
  let titles = 0;
  for (let i = 0; i < 20 && titles < 3; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    const src = await req(`/session/${id}/source`);
    if (src.ok && src.json?.value) {
      titles = (String(src.json.value).match(/resource-id="android:id\/title"/g) ?? []).length;
    }
  }
  if (titles < 3) throw new Error(`Settings list not rendered (title nodes: ${titles})`);
  console.log(`ui asserted: ${titles} title nodes`);

  const shot = await req(`/session/${id}/screenshot`);
  if (!shot.ok || !shot.json?.value) throw new Error(`screenshot failed ${shot.status}: ${shot.text.slice(0, 200)}`);
  const bytes = Buffer.from(shot.json.value, 'base64');
  const isPng = bytes.length > 8 && bytes.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]));
  const width = isPng ? bytes.readUInt32BE(16) : 0;
  const height = isPng ? bytes.readUInt32BE(20) : 0;
  if (!isPng || width < 300 || height < 300 || bytes.length < 20_000) {
    throw new Error(`bad screenshot: png=${isPng} ${width}x${height} ${bytes.length}B`);
  }
  await fs.writeFile(`${outDir}/appium-settings.png`, bytes);
  console.log(`screenshot ${width}x${height} ${Math.round(bytes.length / 1024)} KB`);
} catch (err) {
  failures++;
  throw err;
} finally {
  const del = await req(`/session/${id}`, { method: 'DELETE' }).catch((e) => ({ ok: false, status: 0, text: String(e) }));
  if (!del.ok) {
    failures++;
    console.error(`session delete failed (${del.status}); appium may still hold it: ${String(del.text).slice(0, 200)}`);
  }
}
if (failures > 0) process.exitCode = 1;






