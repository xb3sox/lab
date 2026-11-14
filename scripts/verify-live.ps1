# Post-publish verification: render a public URL in browserless (Chromium on core_edge) and assert
# text is present. Prints PASS/FAIL and exit code 0/1. Optional PNG screenshot written to disk.
# Browserless publishes no ports (invariant), so the check runs inside the n8n container on core_edge.
#   C:\lab\scripts\verify-live.ps1 -Url https://example.com -Expect 'Example Domain'
#   ... -Screenshot D:\lab-data\media\verify\post.png
param(
  [Parameter(Mandatory)][string]$Url,
  [string]$Expect = '',
  [string]$Screenshot = ''
)

$ErrorActionPreference = 'Stop'
if ($Expect) { $ExpectJson = ConvertTo-Json -Compress $Expect } else { $ExpectJson = 'null' }
if ($Screenshot) {
  $dir = Split-Path -Parent $Screenshot
  if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
  $ShotJson = ConvertTo-Json -Compress $Screenshot
} else { $ShotJson = 'null' }

$js = @"
const fs = require('fs');
const url = process.env.V_URL, expect = process.env.V_EXPECT || null, shotPath = process.env.V_SHOT || null;
const run = async () => {
  const res = await fetch('http://browserless:3000/content', {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ url, gotoOptions: { waitUntil: 'networkidle2' } }),
  });
  const html = await res.text();
  if (res.status !== 200) { console.log('FAIL http=' + res.status + ' ' + html.slice(0, 200)); process.exit(1); }
  const title = (html.match(/<title[^>]*>([^<]*)</i) || [, ''])[1].trim();
  const found = expect ? html.includes(expect) : true;
  console.log((found ? 'PASS' : 'FAIL') + ' ' + url + ' title="' + title + '" bytes=' + html.length + (expect ? ' expect="' + expect + '"' : ''));
  if (shotPath) {
    const shot = await fetch('http://browserless:3000/screenshot', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ url }), });
    fs.writeFileSync('/tmp/verify-shot.png', Buffer.from(await shot.arrayBuffer()));
    console.log('screenshot ' + shot.status + ' saved');
  }
  process.exit(found ? 0 : 1);
};
run().catch(e => { console.log('FAIL ' + e.message); process.exit(1); });
"@

$tmp = Join-Path $env:TEMP 'verify-live.js'
Set-Content -Path $tmp -Value $js -Encoding utf8
docker cp $tmp n8n:/tmp/verify-live.js | Out-Null
$out = docker exec -e "V_URL=$Url" -e "V_EXPECT=$Expect" -e "V_SHOT=$Screenshot" n8n node /tmp/verify-live.js 2>&1
$out | Where-Object { $_ }
if ($Screenshot -and ($out -match 'screenshot 200')) {
  docker cp n8n:/tmp/verify-shot.png $Screenshot | Out-Null
  Write-Host "screenshot written: $Screenshot"
}
if ($LASTEXITCODE -ne 0) { exit 1 }
