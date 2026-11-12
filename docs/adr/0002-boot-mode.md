# ADR-0002: Boot mode, Docker Desktop vs WSL2 Docker Engine

| | |
|---|---|
| Status | Deferred by the owner (2026-11-03) |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (boot mode) |

## Context
Spike: `docs/notes/M0-spikes/0002-boot.md`. The result file `docs/notes/M0-spikes/0002-boot.json` does not exist. The two
unattended reboots (one per mode) need the owner at the machine, so there is no measurement. Only host facts are known
(Docker Engine 29.9.2, WSL 3.0.3.0, Windows 11 build 10.0.26300; host block of `0003-cas_throughput.json`, commit b44cd00). Both modes are already described in
`docs/TELEGRAM_PC_LINK.md` §2 (option A Docker Desktop, option B Docker Engine in a WSL2 distro).

## Deferral (2026-11-03)
The owner decided on 2026-11-03 not to reboot the PC during the build: it runs 24/7. The two unattended reboots are not
done, so there is no measurement and no boot mode is chosen. The owner steps below are kept as written, for when the
reboots are done.

Two facts for the time without a reboot:
- Docker Desktop's `AutoStart` ("Start Docker Desktop when you sign in") was false (read 2026-11-03 in Docker Desktop's
  `settings-store.json`, the reading ADR-0009 cites). After any restart, Docker and Postgres stay down until Docker
  Desktop is opened by hand.
- Turning `AutoStart` on and pausing Windows Update restarts are the owner's safety nets against an unplanned restart.
  Both are optional and the owner's to take; Claude does not change either.

## Decision
Undecided, and deferred by the owner (see Deferral). No boot mode is chosen until `0002-boot.json` holds both modes.

Decision rule (from the spike report), applied to `modes.<mode>.boot_to_healthy_s`:
1. The faster mode wins.
2. If the two differ by 10 s or less, keep Docker Desktop (tooling).
3. If unattended start fails in either mode (no healthy event, script raises), escalate to the `adr-panel` workflow.

## Owner steps
Deferred by the owner (see Deferral); the steps are unchanged. Do the Docker Desktop mode first, then the WSL2 mode. Each needs a reboot with nobody touching the machine (mode 1 signs in automatically; mode 2 does not sign in). The stack must start on its own.

Mode 1, `docker-desktop` (option A, TELEGRAM_PC_LINK §2):
1. Docker Desktop's disk image: leave it where it is, `G:\DockerData\DockerDesktopWSL` (NVMe), as settled in ADR-0009
   (accepted 2026-11-03); `A:` is a hard disk (read 2026-11-03).
2. Enable Windows auto sign-in and "Start Docker Desktop when you sign in" (TELEGRAM_PC_LINK §6). Stack: `docker compose up -d`.
3. Reboot. Do not click anything. Wait until `docker compose ps` shows `postgres` healthy (check from another device or after the wait).
4. From `A:\DS_Agents\app`: `uv run python scripts/spikes/boot.py --mode docker-desktop --json`

Mode 2, `wsl2-engine` (option B, TELEGRAM_PC_LINK §2):
1. Quit Docker Desktop and disable its autostart. Disable Windows auto sign-in (enabled in Mode 1 step 2), so the Mode 2 reboot stays at the sign-in screen. For setting up the distro, follow TELEGRAM_PC_LINK §2 row B:
   `wsl --import ds-agents <dir> <ubuntu rootfs>`, with `<dir>` on `G:`, the disk of Mode 1's image (ADR-0009; for example
   `G:\DockerData\ds-agents-wsl`), enable systemd in `/etc/wsl.conf`, install Docker Engine CE
   (see Docker docs for the install), and a Task Scheduler "At startup" task running `wsl -d ds-agents --exec systemctl start docker`.
   Also now, before the stack runs: make dockerd in the distro listen on `127.0.0.1:2375` as well as the unix socket. Add a
   systemd drop-in (`systemctl edit docker`) that sets `ExecStart=` empty and then
   `ExecStart=/usr/bin/dockerd -H unix:///var/run/docker.sock -H tcp://127.0.0.1:2375`, then run `systemctl daemon-reload`
   and `systemctl restart docker`. Loopback only, never a non-loopback address. This must be done before step 2 and the
   reboot: a dockerd restart drops its in-memory event log and Compose then restarts postgres, which would make `boot.py`
   read a later healthy event and report a too-slow time. (The `/usr/bin/dockerd` path is the usual one; check `which dockerd`.)
2. Start the stack in the distro: `cd /mnt/a/DS_Agents/app && docker compose up -d` (compose.yaml and `.env` are there; the container keeps the name `dsagents-postgres-1` because compose.yaml sets `name: dsagents`). Every service has `restart: unless-stopped`.
3. Reboot. Do not log in or click anything. Wait until `postgres` is healthy. Do not restart dockerd or the containers
   between the reboot and running `boot.py`.
4. Point the Windows docker CLI at the distro's engine. `boot.py` runs on Windows and calls the Windows `docker` CLI, which
   still targets Docker Desktop's pipe unless you change it. In PowerShell:
   `docker context create ds-agents --docker host=tcp://127.0.0.1:2375` and `docker context use ds-agents`
   (or set `$env:DOCKER_HOST = "tcp://127.0.0.1:2375"` for the shell that runs the script).
   Run `docker version`: the Server section must show the distro engine (not Docker Desktop) before you run `boot.py`.
   If it fails, the script raises `docker events ... failed` and records nothing.
5. From `A:\DS_Agents\app`: `uv run python scripts/spikes/boot.py --mode wsl2-engine --json`
6. Clean up. The TCP listener is for this spike only: it is an unauthenticated, root-equivalent Docker API.
   In the distro delete the drop-in (`systemctl revert docker`, or remove the file under
   `/etc/systemd/system/docker.service.d/`), then `systemctl daemon-reload` and `systemctl restart docker`.
   In PowerShell: `docker context use default` and `docker context rm ds-agents`.

To go back to Docker Desktop afterwards: do step 6, disable the startup task, re-enable Docker Desktop and its autostart, and re-enable auto sign-in (see Docker docs).

What to record: the script prints a table and merges one entry per mode into `docs/notes/M0-spikes/0002-boot.json`
(`boot_to_healthy_s`, `booted_at`, `healthy_at`). Commit that file, then update this ADR and the spike report with the two
numbers and the rule's outcome. The script's `--container` default is `dsagents-postgres-1`; pass `--container <name>` if the
Compose project name differs.

## Consequences
Unattended-start wiring (autostart task, service dependencies) cannot be finalized until the mode is chosen, which is
deferred; the Deferral section says what that means for an unplanned restart. No CONSENSUS guarantee is touched.

## Alternatives considered
| Option | Result |
|---|---|
| Docker Desktop, disk image on `G:` (location: ADR-0009) | not measured |
| WSL2 Docker Engine distro | not measured |

## Follow-ups
Deferred by the owner (2026-11-03): no reboot during the build. When the owner chooses to reboot: perform the two
reboots, commit `0002-boot.json`, and set Status to Accepted with the numbers and the rule outcome.

M0's exit criterion 1 (`docs/IMPLEMENTATION_PLAN.md`: ADR-0001 to 0006 accepted) cannot hold while this ADR is deferred.
`docs/blueprints/SCHEDULE.md` (Risks) plans for M0 to merge with the deferral recorded; see `docs/notes/M0.md`.
