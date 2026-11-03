# Telegram ↔ PC link — setup guide

> How the Telegram bot and its Mini App reach the DS Agents backend on the owner's Windows PC,
> where everything is stored (`A:/DS_Agents`), how it survives reboots, and how the same stack
> moves to a VPS or AWS. Decisions **D2, D3, D4, D14, D19** are settled in
> [`debate/CONSENSUS.md`](debate/CONSENSUS.md); the technical design is in [`TRD.md`](TRD.md).

---

## 1. The picture

```mermaid
flowchart LR
  subgraph TGC["Telegram cloud"]
    BOTAPI["Bot API"]
    WV["Owner's Telegram app<br/>chat + Mini App WebView"]
  end
  CFE["Cloudflare edge<br/>named tunnel: console.your-domain"]
  subgraph PC["Owner's Windows PC"]
    subgraph VM["Linux VM (Docker Desktop WSL2, or Docker Engine in a WSL2 distro)<br/>disk image on the NVMe G: (ADR-0009)"]
      subgraph CORE["network dsa_core"]
        GW["gateway<br/>python-telegram-bot, long polling, sole poller"]
        API["api :8790<br/>Mini App, REST, SSE"]
        ORC["orchestrator<br/>run engine, step runtime, engines, knowledge clients, outbox"]
        SBXD["sandboxd :8791<br/>sole Docker API client"]
        PG[("postgres 17<br/>system of record")]
        CFD["cloudflared"]
        OBS["phoenix :6006 · mlflow :5000<br/>(profile obs)"]
      end
      subgraph SBX["network dsa_sbx_&lt;project&gt; (internal, no egress)"]
        K["project kernels<br/>ds-py · ds-py-ml · ds-r · ds-py-gpu"]
      end
      VOL[("ext4 volumes: dsa_pg · dsa_cas · dsa_projects")]
    end
    subgraph NATIVE["Windows native (existing)"]
      AR["ARGUS :8787"]
      NX["Noetrix :8051 · :8052 · :8053"]
      FL["FreeLLMAPI :3001"]
    end
    WS[("A:\\DS_Agents\\workspace<br/>published copies + inbox")]
  end
  GW <-->|getUpdates / send (outbound)| BOTAPI
  WV -->|HTTPS| CFE --> CFD --> API
  GW & API & ORC --> PG
  ORC -->|profile name only| SBXD --> K
  K --- VOL
  PG --- VOL
  ORC -->|host.docker.internal| AR & NX & FL
  ORC -->|publish, write once| WS
```

- **Chat never needs an inbound port**: the `gateway` long-polls `getUpdates`. Telegram keeps
  undelivered updates for 24 hours, so a PC that slept catches up on wake. Chat keeps working when
  the tunnel is down.
- **Only the Mini App is public**, and only through the tunnel to `api:8790`. Postgres, sandboxd,
  kernels, Phoenix, MLflow, Noetrix, ARGUS and FreeLLMAPI are never exposed.
- **All Python runs in Linux containers.** psycopg's async driver is not compatible with Windows'
  default Proactor event loop, and the Selector loop breaks asyncio subprocess pipes; containers
  avoid both, and the same images run on a VPS.
- **One bot per token**: only one machine polls a token at a time (a second poller gets
  `409 Conflict`). DS Agents gets its **own** bot token, separate from ARGUS's.

## 2. Prerequisites on the PC

| Item | Why | How |
|---|---|---|
| Windows 11 + **WSL2** | the Linux VM | `wsl --install`, `wsl --update` |
| **Docker** — option A: **Docker Desktop** (WSL2 backend) | containers | Settings → Resources → Advanced → **Disk image location** = `A:\DS_Agents\runtime\docker-data` (moves every volume to `A:`; a global setting, ADR-0002). Not done on the owner's PC: the image stays at `G:\DockerData\DockerDesktopWSL` on the NVMe, [ADR-0009](adr/0009-docker-disk-image-location.md) (accepted 2026-11-03; `A:` is a hard disk, and the rule that all files live under `A:\DS_Agents` is relaxed for this development PC) |
| **Docker** — option B: **Docker Engine in a WSL2 distro** | unattended reboots without signing in | `wsl --import ds-agents <dir> <ubuntu rootfs>` with `<dir>` on the same disk as the Docker image (on the owner's PC `G:`, for example `G:\DockerData\ds-agents-wsl`, ADR-0009; the generic layout in §3 uses `A:\DS_Agents\runtime\wsl`); enable systemd in `/etc/wsl.conf`; install Docker Engine CE; Task Scheduler "At startup" runs `wsl -d ds-agents --exec systemctl start docker` |
| `.wslconfig` | memory for kernels | `[wsl2] memory=<cap>GB processors=8`, then `[experimental] autoMemoryReclaim=gradual` (a separate section); the cap is set by the rule in ADR-0006; `sandboxd` admits a kernel only if its profile's memory is free |
| **NVIDIA driver + WSL CUDA** (optional) | `ds-py-gpu` kernels | `docker run --gpus all nvidia/cuda:… nvidia-smi` must work |
| **Cloudflare account + a domain** (recommended) | stable Mini App URL | §5 option B |
| Git + `uv` (for development only) | running tests on the host | the services themselves run in containers |
| Power plan: no sleep while plugged in (recommended) | long runs | sleep is survivable anyway: runs resume from the last completed step |
| Defender exclusion for `A:\DS_Agents\runtime` | VHDX scanning slows I/O | keep `workspace\inbox` scanned. On the owner's PC the image sits under `G:\DockerData\DockerDesktopWSL` (ADR-0009), so the exclusion would target that folder instead; whether to add it is the owner's call |

The **M0 spike** chooses A or B (measured: boot without sign-in, I/O on the relocated disk image (on the owner's PC the image is not relocated, ADR-0009),
reachability of the native services). Never put `A:\DS_Agents\runtime` or any database in a synced
folder (OneDrive/Dropbox/iCloud).

## 3. Directory layout (`DS_AGENTS_HOME`, default `A:/DS_Agents`)

```
A:\DS_Agents\
├─ app\                    git checkout: compose.yaml, src\, images\, cookbooks\, skills\, bench\
│  ├─ .env                 secrets only (gitignored)
│  └─ config\              dsa.yaml · engines.json (= ds_agents_engines.json) · engines.local.json · policies.yaml
├─ runtime\
│  ├─ docker-data\         Docker disk image (VHDX; on the owner's PC it stays on G:, ADR-0009) holding the ext4 volumes:
│  │                       dsa_pg (Postgres) · dsa_cas (content-addressed blobs) ·
│  │                       dsa_projects\<slug>\{raw,bronze,silver,gold,work,notebooks,warehouse.duckdb}
│  ├─ wsl\                 (option B) the ds-agents distro's VHDX (owner's PC: on G:, ADR-0009)
│  └─ logs\                JSON logs per service · cloudflared.log
├─ workspace\              NTFS, owner-facing, written once by the publisher
│  ├─ inbox\               drop files here (or send them in Telegram) → ingested into the CAS → inbox\done\
│  └─ projects\<slug>\     PROJECT.md · runs\<run_id>\{plan.yaml, report.*, evidence.json, notebooks\, figures\, manifest.json} · data\ · models\
└─ backups\                nightly pg_dump (keep 14) · CAS manifests
```

Rules: the **CAS + Postgres are the source of truth**; `workspace\` is a view (edits there come back
only through `/import`). Code never hard-codes `A:`: paths derive from `DS_AGENTS_HOME`, and rows store
`art://<project>/<sha256>` URIs, so the same rows work on a VPS or with S3.

## 4. Telegram side (once)

1. **Create the bot** with [@BotFather](https://t.me/BotFather): `/newbot` → name (e.g. *DS Agents*),
   username → token into `.env` as `DSA_TELEGRAM_BOT_TOKEN`.
2. **Your user id**: [@userinfobot](https://t.me/userinfobot) or the bot's `/whoami` →
   `DSA_TELEGRAM_ALLOWED_USER_ID`. Every other user is refused; the Mini App's `initData` must carry the same id.
3. **Commands**: registered by the gateway at start (`setMyCommands`); see [`PRD.md` §6](PRD.md#6-telegram-commands).
4. **Menu button**: set by the gateway with `setChatMenuButton(web_app=<public URL>)` and re-set
   whenever the URL changes (ARGUS behaviour). Nothing to configure in BotFather.
5. Group privacy stays on: the bot works in a private chat.

## 5. The Mini App URL

| Option | URL | Push (SSE) | Setup | Use |
|---|---|---|---|---|
| **B. Cloudflare named tunnel** *(default)* | stable `https://console.<your-domain>` | yes | `cloudflared tunnel login` → `cloudflared tunnel create ds-agents` → DNS route → the `cloudflared` service in Compose with `ingress: - hostname: console.<domain> service: http://api:8790` and only `/`, `/static/*`, `/api/*` routed; optional Cloudflare Access + WAF rate limit | daily |
| **C. Tailscale Funnel** | stable `https://<pc>.<tailnet>.ts.net` | yes | `tailscale funnel --bg 8790` (ports 443/8443/10000 only; beta; bandwidth-limited) | no domain |
| **A. cloudflared quick tunnel** | random `*.trycloudflare.com`, new on every restart | **no** (the console falls back to polling) | binary only | first day, testing |
| ngrok | stable only when paid | — | — | not used |

`.env`: `DS_WEBAPP_TUNNEL=named|funnel|quick|none`, `DS_WEBAPP_PUBLIC_URL=` (set for named/funnel:
the gateway registers it as the menu button), `DSA_CF_TUNNEL_TOKEN=` (named tunnel).

**Console security in every option** (ported from ARGUS `webapp/auth.py`, `server.py`): every `/api/*`
call carries `Authorization: tma <initData>` (HMAC with the bot token, `auth_date` ≤ max age, the
single allowed user id), exchanged for a 12 h session token; strict CSP (scripts only from self and
`telegram.org`, no inline code, no `unsafe-eval`); admin UIs (Phoenix, MLflow, Postgres) bound to
`127.0.0.1` only; service calls (orchestrator → ARGUS) use their own bearer tokens.

## 6. Running it

```bash
# once
cd A:/DS_Agents/app && cp .env.example .env      # fill DSA_TELEGRAM_*, engine keys, DSA_CF_TUNNEL_TOKEN
docker compose build                              # images are digest-pinned
docker compose run --rm orchestrator dsa db migrate
# every day (or at boot)
docker compose up -d                              # profile core: postgres gateway api orchestrator sandboxd cloudflared
docker compose --profile obs up -d phoenix mlflow # optional
```

- Every service has `restart: unless-stopped`; `docker compose ps` must show all healthy.
- **Unattended reboot** (option A): enable Windows auto sign-in and "Start Docker Desktop when you sign
  in". (Option B): the startup task starts Docker in the `ds-agents` distro; Compose restarts the stack.
- **After a reboot**: pending runs resume from their last completed step; kernels are rebuilt from
  artifacts; the gateway posts "back online: N runs resumed, M gates pending" and re-posts open gate cards.
- **Native services from containers**: Noetrix, ARGUS and FreeLLMAPI are reached at
  `http://host.docker.internal:<port>`; add `host.docker.internal` to Noetrix's `security.allowed_hosts`.
  (If Noetrix is containerised later: a shared external network `dsa_knowledge` and `http://rag:8051`.)
- **Health**: `/status` in Telegram (gateway, api, orchestrator, Postgres, sandboxd and kernels, tunnel,
  Noetrix `/health`, ARGUS, providers, engine profile); one DM when something goes down and one when it
  is back (ARGUS console supervisor behaviour).

## 7. Files between Telegram and the PC

- Files sent to the bot (≤ 20 MB through the cloud Bot API: CSV, XLSX, Parquet, JSON, PDF, images) are
  written to `workspace\inbox\<date>\`, hashed into the CAS, type-checked and PII-sniffed, then attached to
  a project's raw zone (immutable).
- Bigger data: drop it into `workspace\inbox\`, give a URL or a database connection, or use the Mini
  App's resumable uploader (ported from ARGUS). A **local Bot API server** (2000 MB uploads) is an
  optional M9 add-on.
- Outputs come back as Telegram documents and photo albums (≤ 10 per album, ≤ 50 MB per file) and are
  always in the console and under `workspace\projects\<slug>\runs\<run_id>\`.

## 8. Backups

- Nightly `pg_dump` → `A:\DS_Agents\backups\pg\` (keep 14) + a CAS manifest (sha256 list); weekly copy of
  `app\config`, `cookbooks`, `skills`. Restore drill in M10 (target < 30 min).
- Optional `restic` of `workspace\` and the CAS to cloud storage (raw data is immutable, so increments are small).

## 9. Moving off the PC

| Stage | Shape | Notes |
|---|---|---|
| **1. PC** (now) | everything above | — |
| **2. VPS control plane + PC workers** | `postgres`, `gateway`, `api`, `cloudflared`/Caddy on a small VPS (always reachable); `orchestrator` workers and `sandboxd` + kernels stay on the PC with the data, connected over **Tailscale** | workers lease runs from the VPS Postgres; the bot answers even while the PC sleeps; gVisor (`runsc`) for kernels where they run on the VPS |
| **3. AWS** | EKS (a gVisor node pool for kernels) or ECS; RDS Postgres; S3 behind the `ArtifactStore`; Secrets Manager; ALB + ACM for the Mini App; webhook instead of polling | same images, same Plan IR, events and ledger |
| **Noetrix on Kubernetes** | today `replicas: 1` (ChromaDB single writer, RWO volumes); scale reads with read-only replicas over a snapshot, a server-mode vector DB, or Pinecone | DS Agents changes only `NOETRIX_BASE_URLS` ([`NOETRIX_INTEGRATION.md` §7](NOETRIX_INTEGRATION.md#7-scale-out-path-noetrix-on-kubernetes-vps-or-aws)) |

Move checklist: stop the PC `gateway` (one poller per token) → restore the latest `pg_dump` and CAS →
copy `workspace\` → set `DS_AGENTS_HOME` and the public URL → `docker compose up -d` → `/status` green.
