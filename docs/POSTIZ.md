# Postiz setup

Postiz and its private Temporal runtime have no published host ports. They reuse lab Postgres and Redis. Postiz uses its own database role, Temporal uses a separate role and two databases, and Postiz tokens are encrypted with a local key.

## Before activation

- The owner runs `scripts/admin/hosts-admin.ps1` as administrator. For a fresh install, temporarily add the existing Caddy lab login before opening first-run registration. Remove that gate once the owner account exists and registration is closed. The deployed site uses Postiz's own sign-in.
- Provision fresh PostgreSQL databases and owner roles `postiz` and `postiz_temporal` with distinct passwords. Create `postiz` owned by `postiz`, plus `postiz_temporal` and `postiz_temporal_visibility` owned by `postiz_temporal`. Temporal initializes its schema in those databases. Use an authenticated administrative session and interactive password entry. Keep any historical Postiz database or Temporal backup offline to avoid restoring old scheduled posts.
- Copy the Postiz environment example to the ignored app `.env`. Use a URL-encoded PostgreSQL password in `POSTIZ_DATABASE_URL` and the authenticated core Redis URL with a dedicated unused logical database in `POSTIZ_REDIS_URL`. Generate a random JWT secret and a separate 32-byte base64 encryption key. Store the encryption key in the encrypted backup. Losing it prevents decrypting existing social tokens.
- Scan the final pinned Postiz and Temporal images before activation. Review critical findings with fixes available and update the pins when a compatible patched image is available.
- Run `lab.ps1 lint` and Compose config validation with the final configuration. Start or recreate live services only with owner authorization. Verify Postiz and Temporal health, internal HTTPS, and the absence of direct host port bindings.
- Run `node scripts/kuma-monitors.cjs --postiz` with the existing Kuma configuration after Postiz is healthy. If Postiz is retired later, remove its monitor in Kuma.

## Connect an account

The deployed workspace key is already configured. For a fresh install, create the owner account, close registration, and set `POSTIZ_API_KEY` in the ignored content-factory environment.

1. Create or select a provider developer app. Register the callback below and save its credential pair in the ignored `compose/apps/postiz/.env`. Keep the values out of chat and Git.
2. After the approved Postiz recreate, open **Brands → Channels → Connect in Postiz**. Add the channel and finish provider consent from a browser on the tailnet. If the provider refuses the private callback, use Buffer for that account.
3. In Brands, select **Refresh Postiz accounts**, choose the account for that network, and save. Changing the destination requires fresh approval for previously approved content.

| Provider | Callback | Variables |
| --- | --- | --- |
| [LinkedIn](https://docs.postiz.com/self-host/providers/linkedin) | `https://postiz.lab.internal/integrations/social/linkedin` | `POSTIZ_LINKEDIN_CLIENT_ID`, `POSTIZ_LINKEDIN_CLIENT_SECRET` |
| [LinkedIn Page](https://docs.postiz.com/self-host/providers/linkedin-page) | `https://postiz.lab.internal/integrations/social/linkedin-page` | Same LinkedIn pair |
| [X](https://docs.postiz.com/self-host/providers/x-twitter) | `https://postiz.lab.internal/integrations/social/x` | `POSTIZ_X_API_KEY`, `POSTIZ_X_API_SECRET` |
| [Facebook Page](https://docs.postiz.com/self-host/providers/facebook) | `https://postiz.lab.internal/integrations/social/facebook` | `POSTIZ_FACEBOOK_APP_ID`, `POSTIZ_FACEBOOK_APP_SECRET` |

Postiz can upload approved local attachments for supported accounts. Instagram stays on Buffer because its media fetch needs a reachable URL. Use the existing Buffer route for reels so they reach Telegram handoff. If a Postiz submission shows as unknown, check Postiz before sending again.

[Postiz Compose](https://docs.postiz.com/self-host/installation/docker-compose) · [Configuration](https://docs.postiz.com/self-host/configuration/reference) · [LinkedIn](https://docs.postiz.com/self-host/providers/linkedin) · [X](https://docs.postiz.com/self-host/providers/x-twitter)
