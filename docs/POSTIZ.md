# Postiz setup

The candidate deploys Postiz and its required Temporal runtime without publishing host ports. It reuses lab Postgres and Redis. Postiz uses its own database role, Temporal uses a separate role and two databases, and Postiz tokens are encrypted with a local key.

## Before activation

- Obtain owner approval for private Temporal. The owner adds `postiz.lab.internal` to `$names` in `scripts/admin/hosts-admin.ps1` and runs that script as administrator. In the same activation change, rename `apps/postiz/compose.candidate.yaml` to `compose.yaml` and add it to the root includes. Rename `config/caddy/postiz.caddyfile.candidate` to `postiz.caddyfile`, then mount and import it alongside the existing Caddy snippets.
- Provision fresh PostgreSQL databases and owner roles `postiz` and `postiz_temporal` with distinct passwords. Create `postiz` owned by `postiz`, plus `postiz_temporal` and `postiz_temporal_visibility` owned by `postiz_temporal`. Temporal initializes its schema in those databases. Use an authenticated administrative session and interactive password entry. Keep any historical Postiz database or Temporal backup offline to avoid restoring old scheduled posts.
- Copy the Postiz environment example to the ignored app `.env`. Use a URL-encoded PostgreSQL password in `POSTIZ_DATABASE_URL` and the authenticated core Redis URL with a dedicated unused logical database in `POSTIZ_REDIS_URL`. Generate a random JWT secret and a separate 32-byte base64 encryption key. Store the encryption key in the encrypted backup. Losing it prevents decrypting existing social tokens.
- Scan the final pinned Postiz and Temporal images before activation. Review critical findings with fixes available and update the pins when a compatible patched image is available.
- Run `lab.ps1 lint` and Compose config validation with the final configuration. Start or recreate live services only with owner authorization. Verify Postiz and Temporal health, internal HTTPS, and the absence of direct host port bindings.
- Run `node scripts/kuma-monitors.cjs --postiz` with the existing Kuma configuration after Postiz is healthy. If Postiz is retired later, remove its monitor in Kuma.

## Connect an account

1. The owner creates the first Postiz account during a controlled setup window with registration open, then disables registration. Create one workspace API key and set `POSTIZ_API_KEY` in the ignored content-factory environment.
2. For each chosen network, the owner configures the relevant app credentials and registers the provider-specific callback under `https://postiz.lab.internal/integrations/social/`. Complete consent in Postiz from a browser on the tailnet. If the provider requires a public endpoint, keep that account on Buffer.
3. Open **Brands → Channels**, click **Connect in Postiz**, then return and click **Refresh Postiz accounts**. Choose a provider and account for each network and save. Changing a Postiz destination requires fresh approval for previously approved content.

Postiz can upload approved local attachments for supported accounts. Instagram stays on the existing Buffer route because its media fetch needs a reachable URL. Reels keep the existing Telegram handoff. If a Postiz submission shows as unknown, check Postiz before sending again.

[Postiz Compose](https://docs.postiz.com/self-host/installation/docker-compose) · [Configuration](https://docs.postiz.com/self-host/configuration/reference) · [LinkedIn](https://docs.postiz.com/self-host/providers/linkedin) · [X](https://docs.postiz.com/self-host/providers/x-twitter)
