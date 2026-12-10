# Tiiny Pocket — HTTP Service Timeout Audit

**Date:** 2026-11-22
**Method:** read-only inspection over SSH (now an official feature, see [DEVICE.md](DEVICE.md)) (`nginx -T`, `ss -tlnp`, config reads). **No changes were made to the device.**
**Why:** users reported hitting timeouts while using the device; this maps every public HTTP route to its
backend and its effective read timeout to find which ones can cut a request off.

Re-run anytime with [`tools/audit-service-timeouts.sh`](../tools/audit-service-timeouts.sh) (read-only; needs root/sudo for `nginx -T` and process names).

---

## TL;DR

- The **heavy AI endpoints are already safe** — chat, media (TTS/ASR/music/3D), audio, generate/embed, models, etc.
  are all set to **`86400s` (24h)**. Long inference/generation is **not** the cause of the timeouts.
- The requests that get cut off are a cluster of **short-window routes** left at nginx's **60s default** or pinned at **120s**.
- **Top suspect for local users: `/api/v1/file/` → `:8800` at 60s** — it accepts a 1000 MB body but allows only 60s
  to transfer it, so large file/model up/downloads 504 while small ones succeed.

---

## How the device is fronted

All HTTP terminates at **nginx on `:80`**, which reverse-proxies to ~15 local backends. nginx is split into
per-subdomain API virtual hosts plus a default gateway:

| nginx config | server_name | purpose |
|---|---|---|
| `sites-enabled/tiiny-gateway.conf` | `_` (default) | main API gateway (all `/api/v1/*`, `/v1/*`, `/kb/*`, `/upgrade/*`) |
| `conf.d/50-tiiny-auth-api.conf` | `auth.api.tiiny` | auth / login |
| `conf.d/50-tiiny-connectors-api.conf` | `connector.api.tiiny` | connectors / integrations |
| `conf.d/61-tiiny-hardware-upgrade.conf` | `hardware-upgrade.api.tiiny` | hardware upgrade |
| `conf.d/70-tiiny-managed-gateway.conf` | `*.managed.tiiny` | remote/"managed" access → Traefik |
| `tiiny-wifi.conf` | `wifi.api.tiiny` | Wi-Fi / network sys API |
| `/data/backend/webapp/nginx/_agent_catch_all.conf` | `*.agent.tiiny` | web-agent catch-all |

Remote/"managed" access additionally passes through a **Traefik** gateway on `127.0.0.1:18080` (driven by
`gateway-controller`; dynamic routes under `/run/tiiny-gateway/`). Traefik is started with CLI flags only, so it
uses Traefik's **default** timeouts (no hard response cap; idle keep-alive ~180s).

### Listening port → process

| Port | Process / service |
|---|---|
| `:80` (public) | nginx (front proxy) |
| `:8004` (public, 0.0.0.0) | web-agent (`python main.py`) — serves `/v1/chat/` |
| `:8800` | `tiiny_model_service` — inference, media, audio, **file**, mem |
| `:1234` | llama-server (chat model) |
| `:5004` | llama-server (embeddings) |
| `:5005` | connectors |
| `:5003` | kb_service_runner (knowledge base) |
| `:5555` | upgrade-service |
| `:6666` | authd |
| `:8888` | account / catch-all (`python`) |
| `:8880` | compose-manager (`/api/config`, `/api/services`) |
| `:8777` | tiiny-wifi (Wi-Fi sys API) |
| `:18080` | Traefik (managed gateway data plane) |
| `:19090` | gateway-controller |
| `:11451` | tiiny-backup |
| `:3001` | node |
| `:3588` | sshd |
| `:39218` | discovery_agent |

---

## Route → backend → read timeout

### SAFE — `86400s` (24h); will not cut users off
`/v1/chat/completions`, `/api/chat`, `/api/generate`, `/api/embed`, `/api/tags`, `/api/ps`, `/health`,
`/v1/`, `/rerank`, `/listen`, `/v1/audio/listen` → `:8800` · `/v1/chat/` → `:8004` ·
`/api/v1/models/`, `/api/v1/npu/`, `/api/v1/media/`, `/api/v1/model-logs/`, `/api/v1/model-stats`,
`/api/v1/base-urls` → `:8800` · `/api/config`, `/api/config/`, `/api/services` → `:8880` ·
connector `/v1/stream` → `:5005` · `*.managed.tiiny /` → `:18080`.

### MEDIUM — `3600s` (1h)
All `/kb/*` routes incl. `*/stream` → `:5003` · `hardware-upgrade.api.tiiny /` → `:5555` ·
`/upgrade/api/web/status/stream` → `:5555` · wifi `connection_status` → `:8777`.

### SHORT — the suspects (backend silent longer than the window → 504)

| Route | Backend | Timeout | Risk |
|---|---|---|---|
| **`/api/v1/file/`** | `:8800` | **60s** (default) | ⭐ large file/model transfer (1000 MB body allowed, 60s to move it) |
| `/api/v1/mem/` | `:8800` | **60s** (default) | memory / vault operations |
| `/connectors/`, `connector.api.tiiny /` | `:5005` | **120s** | connector sync / OAuth / integration pulls |
| `/upgrade/api/` (+ `docs`, `redoc`, `openapi.json`) | `:5555` | **120s** | non-stream upgrade calls |
| auth `/api/v1/connect/ws` | `:6666` | **60s** | WebSocket — idle >60s is dropped |
| `/api/v1/sys/wifi/*` (connect / switch / scan) | `:8777` | **60s** (default) | a slow Wi-Fi scan/connect can exceed 60s |
| `/api/v1/account/`, `/api/v1/statistics/`, catch-all `/` | `:8888` / `:8800` | **60s** (default) | fall-through; usually quick |

> Routes with no explicit `proxy_read_timeout` inherit nginx's built-in **60s** default.

---

## Two things to keep in mind before concluding

1. **`proxy_read_timeout` is the gap *between reads from the backend*, not total request time.** A streaming / SSE /
   chunked response that keeps emitting bytes never trips it — which is why the streamed chat endpoints are safe even
   at shorter windows. A route is only at risk when the backend goes **silent** longer than the window (a blocking
   file transfer or connector pull, not a token stream).
2. **Remote users can also hit a cloud-edge timeout** (Tiiny cloud / CDN / relay, typically ~60–100s) that sits
   *above* the device and would cap even the `86400s` routes. For the case that prompted this audit the affected
   users are on the **local network**, so the device-side short routes above are the explanation — but if remote
   reports appear, test the same slow call locally vs. remotely to tell the layers apart.

---

## Reproducing

```bash
# On the device:
sudo ./audit-service-timeouts.sh
# Or over the official SSH from your computer:
ssh -t -p 3588 tiiny@192.168.1.50 'sudo bash -s' < tools/audit-service-timeouts.sh
```

Output: the live port→process map and the full route→backend→timeout table, flagging every window `< 300s`.

*This document records observations only. Nothing on the device was modified.*
