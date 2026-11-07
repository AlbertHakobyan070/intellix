# DS Agents control panel

An operator panel for the whole stack: live service status, safe restarts, engines profile switch, presets, paths,
deliverables, Noetrix/ARGUS status, and a feature registry through M10 and beyond. It is separate from the M7 Telegram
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
  a strict allow-list, everything else is 403 at the proxy: `GET /_ping`, `GET /containers/json`, `GET /containers/<name>/json`,
  `POST /containers/{dsagents-gateway-1|dsagents-orchestrator-1}/restart`. Internal network only, no published port. The
  socket's `:ro` flag does not restrict API calls; the template does. A canary test needs both
  `PANEL_EXTRA_RESTARTABLE=name` and `PANEL_PROXY_EXTRA='|name'` in the environment of `compose up`.
- `panel`: read-only rootfs, `cap_drop: ALL`, `no-new-privileges`, uid 10001, published only on `127.0.0.1:8790`.
  Mounts: the engines file (rw, written in place), `app/var/panel` as state (presets, backups; git-ignored), `workspace` read-only.

## API (v0.1)

`GET /api/meta|status|engines|presets|paths|deliverables|features|knowledge`, `POST /api/services/{id}/restart`,
`POST /api/engines/active-profile`, `POST /api/presets`, `POST /api/presets/{name}/apply`, `DELETE /api/presets/{name}`.
Every request needs `Host: 127.0.0.1:8790` or `localhost:8790` (a container reaching the panel through `host.docker.internal`
gets 403). Every POST/DELETE also needs `X-DSA-Panel: <write token>` (compared in constant time) and, when sent, an
Origin/Referer of `http://127.0.0.1:8790` or `http://localhost:8790`; otherwise 403. The token is 64 hex chars generated on
first start into `app/var/panel/panel.token` (git-ignored, mounted only into the panel, mode 0600) and reused across restarts.
`install-shortcut.ps1` puts it in the shortcut URL (`#t=<token>`); the UI moves it to `sessionStorage` and strips the fragment.
A window opened without it can read but gets a clear "no write token" error on any action. To rotate: delete the file,
restart the panel container, re-run `install-shortcut.ps1`. Errors are `{ok:false, code, message}`. Env var names appear in the panel; values never do.

## What is locked, and why

The deny-list always wins over the allow-list (`src/logic.rs`):

| Name contains | Reason shown |
| --- | --- |
| `dsa-m3b-leg` | 24-hour test running, never touch |
| `postgres`, `-pg` | database, locked in v0.1 |
| `freellmapi` | owner's LLM proxy, never restart |
| `dockerproxy`, `dsa-panel` | the panel's own infrastructure |

Allowed in v0.1: `dsagents-gateway-1`, `dsagents-orchestrator-1`, and `noetrix-console` (which calls Noetrix
`POST /api/service/restart`, the warm service). `PANEL_EXTRA_RESTARTABLE=name1,name2` adds names for canary tests; it cannot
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
4. If the action needs another Docker API call, enable exactly that env var on `dockerproxy` in `compose.panel.yaml`.
5. Flip the matching entry in `registry/features.json` from planned to active.

## Notes

- HTTP probes use no TLS (plain http to localhost and the compose network); an https URL fails loudly. Add reqwest's `rustls`
  feature when a cloud probe is added.
- A probe counts as `up` when it gets any HTTP answer below 500; a refusal or timeout is `down` with the error as detail.
