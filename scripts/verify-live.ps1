# Post-publish verification: fetch a public URL (status check) + render it in browserless (Chromium on
# core_edge) and assert text is present. Prints PASS/FAIL, exits 0/1. Optional PNG screenshot.
# Browserless publishes no ports (invariant), so the check runs inside the n8n container on core_edge.
#   C:\lab\scripts\verify-live.ps1 -Url https://example.com -Expect 'Example Domain'
#   ... -Screenshot D:\lab-data\media\verify\post.png
# -Expect is mandatory: without an assertion any 200 page would pass.
param(
  [Parameter(Mandatory)][string]$Url,
  [Parameter(Mandatory)][string]$Expect,
  [string]$Screenshot = ''
)

$ErrorActionPreference = 'Stop'
$id = [guid]::NewGuid().ToString('N').Substring(0, 12)
# Under /home/node: the container runs as `node`, so the script can delete itself (root-owned /tmp
# files from `docker cp` are not removable by that user).
$remoteJs = "/home/node/verify-live-$id.js"
$remoteShot = "/home/node/verify-shot-$id.png"

# Single-quoted here-string: nothing in the JS body is PowerShell-expanded; values arrive via env.
$js = @'
const fs = require('fs');
const url = process.env.V_URL, expect = process.env.V_EXPECT, shotPath = process.env.V_SHOT_PATH;
const selfClean = () => { try { fs.unlinkSync(__filename); } catch (e) {} };
const fail = (m) => { console.log('FAIL ' + m); selfClean(); process.exit(1); };
const run = async () => {
  // 1. real HTTP status of the post itself (browserless /content would happily render a 404 page)
  const probe = await fetch(url, { redirect: 'follow' });
  if (probe.status !== 200) fail('http=' + probe.status + ' finalUrl=' + probe.url);
  await probe.arrayBuffer();

  // 2. rendered DOM from Chromium, then the caller's assertion
  const res = await fetch('http://browserless:3000/content', {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ url, gotoOptions: { waitUntil: 'networkidle2' } }),
  });
  const html = await res.text();
  if (res.status !== 200) fail('browserless=' + res.status + ' ' + html.slice(0, 200));
  if (html.length < 50) fail('empty body from browserless');
  const title = (html.match(/<title[^>]*>([^<]*)</i) || [, ''])[1].trim();
  if (!html.includes(expect)) fail('expect not found title="' + title + '" bytes=' + html.length);

  // 3. optional screenshot; a requested artifact that is not produced is a failure
  if (shotPath) {
    const shot = await fetch('http://browserless:3000/screenshot', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ url }),
    });
    if (shot.status !== 200) fail('screenshot=' + shot.status);
    fs.writeFileSync(shotPath, Buffer.from(await shot.arrayBuffer()));
    console.log('SHOT_OK ' + shotPath);
  }
  console.log('PASS ' + url + ' title="' + title + '" bytes=' + html.length + ' expect="' + expect + '"');
  selfClean();
};
run().catch(e => fail(e.message));
'@

$code = 1   # conservative default: any path that throws before the check completes exits non-zero
try {
  $tmp = Join-Path $env:TEMP "verify-live-$id.js"
  Set-Content -Path $tmp -Value $js -Encoding utf8
  docker cp $tmp "n8n:$remoteJs" | Out-Null

  $shotEnv = ''
  if ($Screenshot) { $shotEnv = $remoteShot }
  $out = docker exec -e "V_URL=$Url" -e "V_EXPECT=$Expect" -e "V_SHOT_PATH=$shotEnv" n8n node $remoteJs 2>&1
  $code = $LASTEXITCODE          # capture before any other native call overwrites it
  $out | ForEach-Object { Write-Host $_ }

  if ($code -eq 0 -and $Screenshot) {
    $dir = Split-Path -Parent $Screenshot
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    docker cp "n8n:$remoteShot" $Screenshot | Out-Null
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Screenshot)) {
      Write-Host "FAIL screenshot not copied to $Screenshot"
      $code = 1
    } else {
      Write-Host "screenshot written: $Screenshot"
    }
    docker exec n8n sh -c "rm -f $remoteShot" 2>&1 | Out-Null
  }
} finally {
  # best effort; the script already deletes itself, this covers a crashed run
  docker exec n8n sh -c "rm -f $remoteJs $remoteShot" 2>&1 | Out-Null
  Remove-Item (Join-Path $env:TEMP "verify-live-$id.js") -Force -ErrorAction SilentlyContinue
}

exit $code
