# DS Agents control panel

An operator panel for the whole stack: live service status, safe restarts, engines profile switch, presets, paths,
deliverables, Noetrix/ARGUS status, container logs and resource use, a 7-day status history, an audit log of the panel's own
actions, the settings inventory with staged (never applied) desired values, and a feature registry through M10 and beyond. It is separate from the M7 Telegram
Mini App run console. The backend is a Rust (axum) server built and run inside Docker; nothing is installed on Windows.
The UI is served from `static/`, the feature map from `registry/features.json`.

## Start, stop, rebuild

Always pass `-p dsa-panel`; never run compose for this file without it.

```bash
docker compose -p dsa-panel -f A:/DS_Agents/app/tools/control-panel/compose.panel.yaml build   # runs cargo test; fails if a test fails
docker compose -p dsa-panel -f A:/DS_Agents/app/tools/control-panel/compose.panel.yaml up -d
docker compose -p dsa-panel -f A:/DS_Agents/app/tools/control-panel/compose.panel.yaml ps
docker compose -p dsa-panel -f A:/DS_Agents/app/tools/control-panel/compose.panel.yaml down     # stops only the two panel containers
```

Open `http://127.0.0.1:8790` (read-only: actions need the write token), or run `install-shortcut.ps1` once for a desktop shortcut that opens a frameless Edge window
(`msedge --app=http://127.0.0.1:8790`). `static/` and `registry/` are copied into the image, so rebuild after changing them.
After a dependency change, refresh the lockfile with
`docker build --target lockfile --output type=local,dest=A:/DS_Agents/app/tools/control-panel A:/DS_Agents/app/tools/control-panel`.

## What runs

- `dockerproxy`: `tecnativa/docker-socket-proxy:v0.5.0` with its stock rules replaced by `haproxy.cfg.template` (mounted over
  `/usr/local/etc/haproxy/haproxy.cfg.template`). The stock env switches cannot express "restart two containers only"
  (`ALLOW_RESTARTS` also opens stop and kill; `POST=1` + `CONTAINERS=1` opens create, delete, archive, update, exec). The template is
  a strict allow-list, everything else is 403 at the proxy: `GET /_ping`, `GET /containers/json`, (no inspect: it would expose Config.Env)
  `GET /containers/{dsagents-gateway-1|dsagents-orchestrator-1|dsa-panel-panel-1}/logs` (v0.2), `GET /containers/<name>/stats` (v0.2; any name except a kernel or a hex ID),
  `POST /containers/{dsagents-gateway-1|dsagents-orchestrator-1}/restart`. After editing the template, recreate only the proxy:
  `docker compose -p dsa-panel -f <compose> up -d --force-recreate dockerproxy` (check it first with `haproxy -c` in a throwaway container). Internal network only, no published port. The
  socket's `:ro` flag does not restrict API calls; the template does. A canary test needs both
  `PANEL_EXTRA_RESTARTABLE=name` and `PANEL_PROXY_EXTRA='|name'` in the environment of `compose up`.
- `panel`: read-only rootfs, `cap_drop: ALL`, `no-new-privileges`, uid 10001, published only on `127.0.0.1:8790`.
  Mounts: the engines file (rw, written in place), `app/var/panel` as state (presets, backups, `staged.json`, `history.jsonl`,
  `audit.jsonl`; git-ignored), `workspace` read-only. A tokio task samples `/api/status` every 60 s into `history.jsonl`.

## API (v0.1, unchanged)

`GET /api/meta|status|engines|presets|paths|deliverables|features|knowledge`, `POST /api/services/{id}/restart`,
`POST /api/engines/active-profile`, `POST /api/presets`, `POST /api/presets/{name}/apply`, `DELETE /api/presets/{name}`.
Every request needs `Host: 127.0.0.1:8790` or `localhost:8790` (a container reaching the panel through `host.docker.internal`
gets 403). Every POST/DELETE also needs `X-DSA-Panel: <write token>` (compared in constant time) and, when sent, an
Origin/Referer of `http://127.0.0.1:8790` or `http://localhost:8790`; otherwise 403. The token is 64 hex chars generated on
first start into `app/var/panel/panel.token` (git-ignored, mounted only into the panel, mode 0600) and reused across restarts.
`install-shortcut.ps1` puts it in the shortcut URL (`#t=<token>`); the UI moves it to `sessionStorage` and strips the fragment.
A window opened without it can read but gets a clear "no write token" error on any action. To rotate: delete the file,
restart the panel container, re-run `install-shortcut.ps1`. Errors are `{ok:false, code, message}`. Env var names appear in the panel; values never do.

## API additions (v0.2)

All GETs need only the Host rule; writes need the token as before. `registry/settings_inventory.json` is read on every request.

| Route | Result |
| --- | --- |
| `GET /api/logs/{id}?tail=N&since=<unix s>` | `{id, lines:[{ts, stream, level, text}]}`. `id` is one of `dsagents-gateway-1`, `dsagents-orchestrator-1`, `dsa-panel-panel-1` (others 403). `tail` 1..2000 (default 300, out of range is 400). `level` is read from JSON lines (`level`/`levelname`/`severity`), else `level=x`, else an UPPERCASE level word near the line start, else `null`. Text is redacted before it leaves the panel: Telegram bot tokens, `sk-` keys, `Bearer ...`, `password=...`, JSON `password/api_key/token/secret` fields become `[redacted]`; lines are cut at 4000 chars. |
| `GET /api/stats` | `{at, containers:[{id, name, cpu_pct, mem_bytes, mem_limit, net_rx, net_tx}]}` for running containers, cached 5 s. Uses `stream=false` without `one-shot`: with `one-shot` docker leaves `precpu_stats` zeroed and CPU % cannot be computed (it would always be null). A container whose stats call fails has null numbers and an `error` field. |
| `GET /api/history?hours=H` | `{step_s:60, from, to, samples, skipped_lines, services:[{id, name, group, segments:[{from, to, state}]}]}`. `from`/`to` are unix seconds; `state` is `up`, `down` or `unknown`. Anything not covered by a sample (before the first, gaps over 1.5 steps, after the last) is `unknown`. `hours` 1..168, default 24. |
| `GET /api/audit?limit=N` | `{entries:[{at, action, target, ok, message}], skipped_lines}`, newest first. One line in `audit.jsonl` for every POST/PUT/DELETE a panel route handled (service restart, profile switch, preset save/apply/delete, staged put/delete/clear), including refused ones (`ok:false`); requests the CSRF guard refused are not logged. The file is capped at about 1 MB (newest 1000 lines kept). |
| `GET /api/settings` | The inventory (`areas`, `settings`, `commands`, `env_names`) with a `staged:{to,note,at}` on each staged setting and `staged_count`. |
| `GET /api/telegram` | `{settings, commands, env_names, bot_container:{id, state, health, since}, note}`: settings of areas `telegram`, `intake`, `questions`, `gates`; env names that mention TELEGRAM/WEBAPP or are defined in the gateway's own code; the gateway container's state (`state:"unknown"` plus `error` when docker cannot be reached). |
| `GET /api/staged`, `PUT /api/staged/{key}` `{to, note?}`, `DELETE /api/staged/{key}`, `DELETE /api/staged` | Staged desired values, `{changes:[{key, from, to, note, at}]}`. `key` must be a `stageable` or `planned` inventory setting (`read-only` is `not_stageable`, an unknown key is 404) and `to` must match the setting's type (switch bool, number/duration number, select one of `options`, text, path, list of strings, secret-name an env var NAME: a value with `:` or `-` is refused). Stored in `staged.json` (temp file + rename). Staged values are never applied to anything. |

Presets accept an optional `"staged":[{key,to,note}]` (validated like `PUT`); applying such a preset replaces the staged list
(`applied.staged` is the count). The history file is trimmed to 7 days at start and hourly; a torn last line is counted in
`skipped_lines`, never silently dropped.

## Kernel deny-list (M4a contract section 13 item 3)

Sandbox kernels are containers named `<stack>-k-<project>-<language>-<id>` on networks named `<stack>_sbx_<project>`, and a kernel's
environment holds its `KERNEL_TOKEN`. So the panel must never show or proxy them. It is enforced twice:

- `haproxy.cfg.template`: the first three `http-request deny` lines refuse any request whose path has `/containers/*-k-*`,
  `/networks/*_sbx_*` or a container addressed by hex ID, whatever the method, before any allow rule. A test in `src/logic.rs` reads
  the template and enforces that these lines stay above every `allow`.
- the panel itself (`src/logic.rs`: `is_kernel_container`, `is_kernel_network_name`; `src/main.rs`: `refuse_kernel`, error
  `kernel_denied`): kernels are left out of `/api/status` and only counted in `kernel_containers`, and a route that takes a container
  name or ID refuses a kernel (a container addressed by ID is looked up in the container list first).

Do not remove either layer. Live acceptance row A2 asks the proxy for a real kernel and its network and expects a refusal.

## What is locked, and why

The deny-list always wins over the allow-list (`src/logic.rs`):

| Name contains | Reason shown |
| --- | --- |
| `dsa-m3b-leg` | 24-hour test running, never touch |
| `postgres`, `-pg` | database, locked in v0.1 |
| `freellmapi` | owner's LLM proxy, never restart |
| `dockerproxy`, `dsa-panel` | the panel's own infrastructure |

Allowed in v0.1: `dsagents-gateway-1`, `dsagents-orchestrator-1`, and `noetrix-console` (which calls Noetrix
`POST /api/service/restart`, the warm service). `dsagents-sandboxd-1` is listed but locked ("not on the restart allow-list"): sandboxd
holds the Docker socket and is not restarted from here. Containers of the disposable check stacks (`dsa-m4a-check`, `dsa-m4b-check`,
`dsa-test*`) are grouped under Tests. `PANEL_EXTRA_RESTARTABLE=name1,name2` adds names for canary tests; it cannot
override the deny-list. Everything else in `/api/status` is shown with `locked: true` and a plain-English reason.
Secrets and money caps are not exposed at all.

## Engines profile switch

`POST /api/engines/active-profile` parses the engines JSON, rejects unknown profile names, backs the previous content up to
`var/panel/backups/`, replaces only the value in the single `"active_profile": "<x>"` line, writes it in place
(overwrite from offset 0, then cut to length and `fsync`; never truncate first, never rename: it is a single-file bind mount),
re-reads and verifies, and optionally restarts the orchestrator, which reads the file only at start. If the write or the
verification fails, the previous content is written back and the error names the backup; if even the restore fails the error
says the file may be damaged and gives the backup path. Open item: a dedicated bind-mounted directory (temp file + fsync + atomic
rename, `DS_AGENTS_ENGINES_FILE` pointing into it) would remove the need for rollback; it moves the orchestrator's config, so it
needs the owner's decision.

## Adding an action later

1. Pure rule first: extend `ALLOW` / `deny_reason` in `src/logic.rs` and add a unit test there (deny must still win).
2. Add the handler and route in `src/main.rs`; mutating routes are covered by the CSRF guard automatically.
3. Return the action in `actions` and drop `locked` for that service in `container_services` / `status`.
4. If the action needs another Docker API call, add exactly that rule to `haproxy.cfg.template` (the stock env switches are not used).
5. Update the matching entry in `registry/features.json` (its `status` is one of `done`, `live`, `partial`, `planned`).

## Versions

The image tag in `compose.panel.yaml` (`dsa-panel:<version>`) equals the crate version in `Cargo.toml` (and `Cargo.lock`'s own entry).
Bump all three together when the panel's code, registry or static files change in a way you want to tell apart; `/api/meta` reports
the crate version. The registry and static files are baked into the image, so a refresh of `registry/` needs a rebuild (and `up -d`).

## Notes

- HTTP probes use no TLS (plain http to localhost and the compose network); an https URL fails loudly. Add reqwest's `rustls`
  feature when a cloud probe is added.
- A probe counts as `up` when it gets any HTTP answer below 500; a refusal or timeout is `down` with the error as detail.
