# App template

Copy this folder to `compose/<group>/<name>/` (automation or publishing), then follow `docs/RUNBOOK.md` → **Add an app**.

- `expose` only, never `ports`. Join `edge` (Caddy) and `data` (Postgres/Redis) only if needed.
- Own database, own role, own data dir. Never mount the Docker socket. No `name:` in this file.
