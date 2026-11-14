# Tenant template

Copy this folder to `compose/apps/<name>/` and edit 4 values.

1. Rename the service and container to `<name>`.
2. Create the database: `C:\lab\scripts\new-tenant.ps1 -Name <name>` (prints a password).
3. Put that password in `.env` here (`DB_PASSWORD=...`).
4. Add to `config/caddy/Caddyfile`:

```
<name>.lab.internal {
	import local
	reverse_proxy <name>:8000
}
```

Then: `docker compose --project-directory C:\lab\compose\apps\<name> up -d --build`

Rules:
- `expose` only, never `ports`.
- Join `core_edge` (for Caddy) and `core_data` (for Postgres) if needed.
- Own database, own role, own volume.
- Never mount the Docker socket.
