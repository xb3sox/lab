@echo off
rem Stitch MCP bridge for clients that cannot set a custom HTTP header (Codex CLI).
rem stdio  <->  mcp-remote  <->  https://stitch.googleapis.com/mcp, with the key injected from the
rem User environment at spawn time. The header is expanded by cmd.exe, so the secret is never
rem written into an agent config or committed here. See docs/AGENT-TOOLING.md.
setlocal
if "%STITCH_API_KEY%"=="" (
  echo stitch-bridge: STITCH_API_KEY is not set in the User environment 1>&2
  exit /b 78
)
npx -y mcp-remote@latest "https://stitch.googleapis.com/mcp" --header "X-Goog-Api-Key:%STITCH_API_KEY%"
exit /b %ERRORLEVEL%
