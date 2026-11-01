# Telegram ↔ PC link — setup guide

> How the Telegram bot and its Mini App reach the DS Agents backend running on the owner's
> Windows PC, where everything is stored (`A:/DS_Agents`), and how the same setup moves to a
> VPS or AWS later. Decisions referenced as **D2/D3/D14/D19** are settled in
> [`debate/CONSENSUS.md`](debate/CONSENSUS.md); the technical design is in [`TRD.md`](TRD.md).

---

## 1. The picture

```mermaid
flowchart LR
  subgraph TG["Telegram cloud"]
    BOTAPI["Bot API (api.telegram.org)"]
    CLIENT["Owner's Telegram app<br/>chat + Mini App WebView"]
  end
  subgraph CF["Tunnel edge (HTTPS)"]
    EDGE["console.example.com<br/>or *.trycloudflare.com / *.ts.net"]
  end
  subgraph PC["Owner's Windows PC"]
    subgraph HOST["Windows host + WSL2 + Docker Desktop"]
      GW["gateway<br/>bot (long polling) + Mini App server :8797"]
      ORC["orchestrator<br/>control API :8790 + LangGraph runs"]
      SBX["sandboxd<br/>(only process with Docker API access)"]
      PG[("postgres :5432")]
      PHX[("phoenix :6006")]
      MLF[("mlflow :5000")]
      K1["project sandboxes<br/>(Jupyter kernels, no network)"]
      TUN["cloudflared / tailscale"]
    end
    NX["Noetrix :8051/:8052/:8053 (existing)"]
    AR["ARGUS bot + console :8787 (existing)"]
    FL["FreeLLMAPI :3001 (existing)"]
    DISK[("A:/DS_Agents")]
  end
  CLIENT <--> BOTAPI
  GW -- "getUpdates (outbound only)" --> BOTAPI
  CLIENT -- "Mini App HTTPS" --> EDGE --> TUN --> GW
  GW --> ORC --> SBX --> K1
  ORC --> PG & PHX & MLF
  ORC --> NX & AR & FL
  K1 --- DISK
  ORC --- DISK
```

- **Chat traffic never needs an inbound port**: the bot long-polls `getUpdates` (outbound HTTPS).
  Telegram keeps undelivered updates for up to 24 hours, so a PC that was asleep catches up
  on wake.
- **Only the Mini App needs a public HTTPS URL**, and only the gateway's console port is
  exposed through the tunnel. Postgres, Phoenix, MLflow, Noetrix, ARGUS, FreeLLMAPI and the
  sandboxes stay on `127.0.0.1` / the Docker network.
- **One bot per token**: only one machine may poll a token at a time (a second poller gets
  `409 Conflict`). Moving to a VPS means stopping the PC's gateway first (ARGUS's rule).

## 2. Prerequisites on the PC

| Item | Why | Notes |
|---|---|---|
| Windows 11 + **WSL2** | Linux containers and tooling | `wsl --install`, then `wsl --update` |
| **Docker Desktop** (WSL2 backend) | Postgres, Phoenix, MLflow, sandboxes | Settings → Resources → File sharing: add `A:\DS_Agents`. Give WSL ≥ 8 GB RAM in `%UserProfile%\.wslconfig` (`[wsl2] memory=12GB processors=8`) |
| **Python 3.12** + `uv` | gateway / orchestrator / sandboxd on the host | the repo pins `requires-python = ">=3.12,<3.13"` like ARGUS |
| `git`, Git Bash | run scripts (ARGUS convention) | |
| **NVIDIA driver + WSL CUDA** (optional) | `ds-dl` GPU sandbox image | `docker run --gpus all nvidia/cuda:… nvidia-smi` must work |
| **cloudflared** *or* **Tailscale** | the Mini App URL | binary in `A:/DS_Agents/tools/bin/` or `ARGUS`-style env var |
| Power plan: never sleep while plugged in | runs are long | or accept pause/resume: cancel = drain, `/continue` resumes |
| Defender exclusion for `A:\DS_Agents\projects` and `\state` | real-time scanning slows Parquet/DuckDB I/O 2–5× | keep `\inbox` (owner uploads) scanned |

**Never put `A:/DS_Agents/state` (Postgres data, checkpoints) in a synced folder**
(OneDrive/Dropbox/iCloud): databases and file sync corrupt each other.

## 3. Directory layout (`DS_AGENTS_HOME`, default `A:/DS_Agents`)

The canonical layout is defined in [`TRD.md` §Storage layout](TRD.md#storage-layout); the short
version:

```
A:/DS_Agents/
├── config/            engines.json, engines.local.json, settings.yaml, sandbox images, egress allow-lists
├── cookbooks/         <domain>/<id>.md  (YAML front matter + procedure; golden tests beside them)
├── skills/            <name>/SKILL.md   (loaded into agents)
├── projects/<slug>/   data/{raw,interim,processed}, warehouse.duckdb, notebooks, models, reports, figures, memory
├── runs/<run_id>/     plan.v*.json, plan.lock.json, events.jsonl, ledger.json, evidence.json, checks.json, artifacts/
├── inbox/             files the owner sends in Telegram land here first (scanned, then moved to a project)
├── reports/           delivered reports (md/html/pdf/ipynb), also linked from runs
├── memory/            owner.yaml preferences, episodes/
├── state/             postgres/, phoenix/, mlflow/ volumes  (never synced)
├── logs/              gateway, orchestrator, sandboxd, cloudflared
├── backups/           nightly pg_dump + config snapshot
└── tools/bin/         cloudflared(.exe) etc.
```

Code never hard-codes `A:/`: every path derives from `DS_AGENTS_HOME`, and database rows store
`art://<project>/<run>/<path>` URIs, so the same rows work on a VPS (`/srv/ds_agents`) or with an
S3 backend later.

**WSL2 / Docker paths**: Docker Desktop mounts `A:\DS_Agents` into containers through the
Windows file-sharing layer. It works, but many small-file operations are slow. Rules:
- sandboxes bind-mount only their **project** folder (`/work`) and the **run** folder (`/run`);
- big analytical files are Parquet/DuckDB (few large files, which the mount handles well);
- heavy jobs may stage into a named Docker volume (`ds_hot_cache`) and copy results back at
  step end (a sandbox option, measured in M1 with a 1 GB Parquet smoke test);
- Postgres/Phoenix/MLflow keep their data in named volumes **or** in `A:/DS_Agents/state/*`
  (named volumes are faster; the nightly `pg_dump` to `A:/DS_Agents/backups` is the portable copy).

## 4. Telegram side (once)

1. **Create the bot** with [@BotFather](https://t.me/BotFather): `/newbot` → name (e.g. *DS
   Agents*) and username → copy the token into `.env` as `TELEGRAM_BOT_TOKEN`.
2. **Your user id**: message [@userinfobot](https://t.me/userinfobot) (or the bot's own
   `/whoami` once it runs) → `TELEGRAM_ALLOWED_USER_ID`. Every other user is refused, and the
   Mini App's `initData` is checked against the same id.
3. **Commands**: the gateway registers them at start (`setMyCommands`), so BotFather's
   `/setcommands` is optional. The list is in [`PRD.md` §Telegram commands](PRD.md#telegram-commands).
4. **Profile**: `/setdescription`, `/setabouttext`, `/setuserpic` as you like.
5. **Mini App button**: nothing to do in BotFather. The gateway calls `setChatMenuButton`
   with the current public URL every time the tunnel URL changes (ARGUS behaviour), so the
   menu button always opens the live console.
6. **Group privacy**: leave it on; the bot is used in a private chat. (Forum topics per project are a later
   option; see `debate/CONSENSUS.md` on the Gemini forum-topic proposal.)

## 5. The Mini App URL (choose one)

| Option | URL | Cost | Setup | When |
|---|---|---|---|---|
| **A. cloudflared quick tunnel** | random `https://<words>.trycloudflare.com`, changes on every restart | free, no account | binary only | day one; the gateway re-registers the menu button on each new URL (ported from ARGUS `webapp/tunnel.py`) |
| **B. cloudflared named tunnel** *(recommended once you own a domain on Cloudflare)* | stable `https://console.<your-domain>` | free | `cloudflared tunnel login` → `cloudflared tunnel create ds-agents` → DNS route → `config.yml` with `ingress: - hostname: console.<domain> service: http://127.0.0.1:8797` → run as a Windows service (`cloudflared service install`) | daily use; optional **Cloudflare Access** policy in front (email OTP) as a second lock |
| **C. Tailscale Funnel** | stable `https://<pc>.<tailnet>.ts.net` | free tier | install Tailscale → `tailscale funnel --bg 8797` | no domain; Funnel serves only ports 443/8443/10000 publicly |
| D. ngrok | stable only on paid plans | paid | — | not recommended |

Settings (`.env`): `DS_WEBAPP_TUNNEL=quick|named|none`, `DS_WEBAPP_PUBLIC_URL=` (set it for B or
C: the gateway then skips spawning a quick tunnel and just registers that URL),
`DS_CLOUDFLARED=` (binary path), `DS_WEBAPP_PORT=8797` (ARGUS keeps `:8787`).

**Security of the console, in every option** (ported from ARGUS `webapp/auth.py` + `server.py`):
- every `/api/*` request carries `Authorization: tma <initData>`; the server checks the HMAC
  with the bot token, `auth_date` age (default 1 h) and the single allowed user id;
- strict CSP: scripts only from self and `telegram.org`; no inline script/style; frames only
  from Telegram's origins;
- the console server listens on `127.0.0.1` only; the tunnel is its only public face;
- service-to-service calls (orchestrator ↔ ARGUS, a dev script) use a separate bearer token
  (`DS_LINK_TOKEN`), never initData.

## 6. Running it

**Day one (development):**

```bash
cp .env.example .env            # fill TELEGRAM_*, engine keys, DS_AGENTS_HOME
docker compose up -d postgres phoenix mlflow
uv venv --python 3.12 .venv && VIRTUAL_ENV=.venv uv pip install -e ".[dev]"
./scripts/run.sh                # pre-flight checks, then gateway + orchestrator + sandboxd
```

**Always on (the PC as a server):**
- Docker services: `restart: unless-stopped` in `compose.yaml`.
- Host processes (gateway, orchestrator, sandboxd): one Windows **Task Scheduler** task "At
  log on" running `scripts/run.ps1` with "restart on failure", or wrap each as a Windows
  service with NSSM. Only one instance per token (the pre-flight refuses to start a second).
- Tunnel: option B/C run as their own Windows services.

**Health:** `/status` in Telegram shows gateway, orchestrator, Postgres, sandbox pool, tunnel,
Noetrix (`GET :8051/health`), ARGUS and engine-profile problems. A tunnel or service that dies
sends one DM, and a "back up" DM when it recovers (ARGUS console supervisor).

## 7. Files between Telegram and the PC

- Files sent to the bot (CSV/XLSX/Parquet/JSON/PDF/images, ≤ 20 MB via the cloud Bot API)
  are saved to `A:/DS_Agents/inbox/<date>/`, hashed, scanned (type, size, PII sniff) and then
  attached to a project (`projects/<slug>/data/raw/`, immutable).
- Larger datasets do not travel through Telegram: point the bot at a path under
  `A:/DS_Agents`, a URL, a database, or upload through the Mini App's chunked uploader
  (ported from ARGUS's media uploader). A **local Bot API server** (2 GB limit) is an optional
  later add-on, not a requirement.
- Outputs go back as Telegram documents/photos (charts as PNG albums, report as PDF/HTML,
  notebook as `.ipynb`) and are always viewable in the Mini App.

## 8. Backups

- Nightly `pg_dump` → `A:/DS_Agents/backups/pg/<date>.sql.gz` (keep 14).
- Weekly copy of `config/`, `cookbooks/`, `skills/`, `memory/` and `projects/*/reports`.
- Optional: `restic` to cloud storage for `projects/` (raw data is immutable, so increments are small).

## 9. Moving off the PC

| Stage | What changes | What stays |
|---|---|---|
| **VPS** (Hetzner/OVH/DigitalOcean, 8–16 vCPU, 32–64 GB) | same `compose.yaml`; `DS_AGENTS_HOME=/srv/ds_agents`; bot switches to **webhook** behind Caddy (TLS) or keeps polling; sandboxes get **gVisor** (`runsc`) runtime; the tunnel is replaced by the VPS's own HTTPS | images, config, `art://` URIs, cookbooks, data (rsync `A:/DS_Agents` → `/srv/ds_agents`) |
| **AWS** | ECS/EKS for gateway, orchestrator, sandboxd (sandboxes as Fargate/EKS pods with gVisor-like isolation or Firecracker-based runtimes); **RDS Postgres**; **S3** behind the `ArtifactStore` (`s3://` backend); Secrets Manager instead of `.env`; ALB + ACM for the Mini App | the same Plan IR, events, ledger and engine registry |
| **Noetrix** on Kubernetes | see [`NOETRIX_INTEGRATION.md`](NOETRIX_INTEGRATION.md#scale-out): today `replicas: 1` (ChromaDB single writer, RWO volumes); scale reads with read-only replicas over a snapshot (ROX) or a server-mode vector DB (Qdrant/pgvector) or Pinecone | the DS Agents side only changes `NOETRIX_BASE_URL` |

Moving checklist: stop the PC gateway (one bot per token) → restore the latest `pg_dump` →
rsync the home folder → set the new `DS_AGENTS_HOME` / public URL → start → `/status` green.
