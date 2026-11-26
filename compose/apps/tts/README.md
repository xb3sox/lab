# tts — Kokoro TTS (internal-only)

`hwdsl2/kokoro-server` (SpeakCrate, Kokoro-82M), CPU, digest-pinned, `core_edge` only, no published
ports. Reached by content-factory as `http://tts:8880` (`POST /v1/audio/speech`, `GET /health`).

See `docs/RUNBOOK.md` for the digest, verification commands, auth/key options and rollback.
Start: `docker compose --project-directory C:\lab\compose\apps up -d tts`

