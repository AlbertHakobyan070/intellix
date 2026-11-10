# ADR-0012: The MacBook as a dev and test host on a second architecture

| | |
|---|---|
| Status | Accepted by the owner, 2026-11-10 ("yes I approve of the allocation and ADR-0012"), with a total DSA allocation of 30 GiB on the Mac (see Caps). Owner decisions 1–3 are settled; §5 is amended by the owner's ruling below; 4–11 can wait |
| Date | 2026-11-10 |
| Decides | Whether the owner's MacBook joins the project, and in what role. It touches D17 (data policy, read through L-50), D19 (deployment stages), M4a-D13 and M4a-D14 (the sandbox's seccomp golden and host gate, by naming where their non-Windows revisions land) and TRD [Deployment](../TRD.md#deployment). No frozen contract changes |

## Context

- The PC is the local production host: the owner's live stack, the Telegram bot, Noetrix, ARGUS and FreeLLMAPI.
  D19 plans Stage 2 (VPS control plane, PC workers, M10-5) and Stage 3 (AWS). The owner offers a MacBook
  (Apple M1 Pro, arm64, 16 GB, macOS, home LAN at <lan-ip>, `<mac-host>.local`, SSH and VNC enabled,
  a work folder "VPS imitation for DSA") as a step before a VPS. The Mac also runs another project of the owner's
  with Claude Code.
- Session work on the PC drives its non-paged pool leak (memory note, L-15). Moving test runs off the PC may help.
  That is a hypothesis, not a measurement.
- Verified on 2026-11-10 (on the PC, read-only unless stated):
  - The base images are pinned by multi-arch index digests that include linux/arm64 (`docker buildx imagetools inspect`,
    panel runs): `python:3.12-slim-bookworm`, `ghcr.io/astral-sh/uv:0.11.21`, `pgvector/pgvector:0.8.7-pg17`,
    `ubuntu/squid`.
  - **The frozen ds-py lock serves aarch64 unchanged.** I re-ran its header command with
    `--python-platform aarch64-unknown-linux-gnu` (uv 0.11.21). Apart from the header comment, the output is
    byte-identical to `images/ds-py/requirements.lock` (123 pins, same hashes). Each pin lists the hashes of all its wheels
    (66 for numpy), so `--require-hashes --no-build` installs the same file on both architectures. One panel proposal said
    ds-py needs a second lock; that is wrong. The ds-py image has not been *built* on arm64 yet.
  - `uv.lock` is universal and pyproject sets no `environments` limit.
  - `contracts/golden/seccomp_kernel.v1.json` has `archMap` = `SCMP_ARCH_X86_64` only. M4a-D13's Rev clause says
    "a new golden per host architecture". M4a-D14 refuses a non-Desktop engine "until the VPS milestone defines its own
    host gate". Without `DSA_WSL_VERIFIED`, sandboxd exits 2 with `host_unpatched` (M4a §3.1). On a Mac it fails closed
    as frozen.
  - `compose.yaml` services: `postgres`, `migrate`, `gateway`, `orchestrator`, `sandboxd` (default), `egress` (profile).
    There is no `api` service. Only `postgres` is a `depends_on` target, so a stack without sandboxd starts by naming
    services. `orchestrator.py:132` probes sandboxd (`probe_sandboxd_and_host`), so a missing sandboxd is reported by
    existing code.
  - `images.v1.json` lives under `<DS_AGENTS_HOME>/runtime/images` (M4a-D5), so image pins are already per host.
  - `core.step_stats.key` is `'<cookbook.step>|<agent>|<profile>/<tier>|<size_bucket>'` and has no host column. Mac
    timings must never reach the PC's database.
  - `plan/content.py` normalises CRLF to LF before hashing, so a digest that differs between macOS and Windows is a bug,
    not noise.
  - `gateway/app.py:210`: on `Conflict` (a second poller on the token) the gateway logs a warning and retries every 5 s.
    That is an unnamed degradation today.
  - `images/test/Dockerfile:24` installs with an unlocked `pip install -e ".[dev,checks,kernel]"`, so two builds made
    on different days can resolve different versions.
  - `src/ds_agents/engines/schema.py:48` comments `locality`: "local only for models on this machine/LAN". That
    contradicts L-50 ("`local_only` means nothing leaves this PC (no cloud model, no home-network host)").
  - L-50's row is still `open`. The lead's reading (B applies to `local_only` projects only) is pending the owner's
    review. This ADR holds under either reading because it only adds the Mac to the side that receives nothing.
  - Docker Desktop for Mac (docs.docker.com, Settings > Resources > Advanced): the memory limit defaults to 50% of host RAM,
    swap defaults to 1 GB, and there are a CPU limit, a disk usage limit and a "Use Rosetta" toggle. These settings apply to
    the whole engine, so the owner's other project shares them.
- Measured on the Mac 2026-11-10 over SSH (key auth, read-only): macOS 27.0.1, arm64, 16 GB, 10 cores; the data volume
  is 926 GiB with 123 GiB free (87% used), so **F = 123 GiB**; git, uv and claude are Homebrew's (`/opt/homebrew/bin`, on
  the PATH of a login shell `zsh -lc`), docker is `/usr/local/bin/docker` and Docker Desktop was not running. The work
  root is `/Users/<mac-user>/DS/Toolkit/Big Projects/DS Agents/VPS imitation for DSA` (not Desktop or Documents; it was
  listable over SSH, so not TCC-blocked).
- Not verified: git on the Mac (`/usr/bin/git` is a shim that needs the Xcode Command Line Tools); the Mac's Docker
  `Platform.Name` and CLI version; whether `claude -p` authenticates in a non-interactive SSH session (the macOS login
  Keychain may be locked, and Homebrew paths may be missing from the PATH); Windows mDNS resolution of `.local`;
  whether M1 cores run AArch32 at EL0 (sources conflict); the Mac's free disk space F.

## Decision

**Yes: the Mac is a dev and test host only.** It never serves production, never fails over for the PC, and never
produces acceptance evidence. It is not a D19 stage.

### Invariants

- **I1** Nothing on the PC depends on the Mac. The PC is only an SSH client: it opens no inbound port, and no production
  config holds the Mac's address.
- **I2** The Mac holds no production secret and no production bot token; owner project data only under §5's ruling.
  It never connects to the PC's Postgres, Noetrix, ARGUS or FreeLLMAPI, and never uses its own (outdated) Noetrix or
  ARGUS.
- **I3** The Mac is never a failover. When the PC is down, the owner's bot is down (ADR-0002 stands). Failover is
  D19/M10-5's question.
- **I4** A Mac result counts only when it names a commit sha and was produced from a clean `git archive` or checkout of
  that sha (L-70). Results are advisory. The PC's x86_64 runs remain the run of record and the only sign-off and
  acceptance evidence.

### 1. arm64 vs x86_64

- One set of Dockerfiles, index-digest pins and locks serves both architectures. There are no per-architecture locks in
  the repo (verified above) and no multi-platform push or registry. Each host builds natively. Image ids differ, and each
  host keeps its own `images.v1.json` under its own `DS_AGENTS_HOME`.
- The image digest is a plan input, so the same request compiles to a different plan digest on each host. That is correct.
  A replay must use its pinned image id. On the other architecture, sandboxd's `409 image_not_allowed` refuses it.
  **Moving a run across architectures is a fork, never a replay.**
- Lock-refresh rule (lead, no code): whenever a lock is regenerated, re-run the compile for
  `aarch64-unknown-linux-gnu` and diff the bodies. A difference blocks the refresh until it is explained.
- **The Mac can rehearse:** arm64 builds of `dsa/test`, `dsa/core`, `egress` and `ds-py`; arm64 numerics of the checks,
  goldens and real-ipykernel tests in the S2 container (Graviton is arm64); Postgres/pgvector on arm64; compose without
  Windows paths; compiled-plan golden digests on a second OS (the "plan determinism 100%" gate across OSes).
- **It cannot rehearse:** WSL, schtasks, the host snapshot, the Docker-Desktop-on-Windows AF_VSOCK gate, the commit
  limit and boot/sleep (ADR-0002); the x86 32-bit `int 0x80`/`socketcall` and x32 A8 cells; CUDA (M9-3); x86 or Graviton
  timings.
- Rosetta / amd64 emulation is never used for DSA: not for goldens, timings, A8 or acceptance. Emulated x86 code reaches
  the arm64 kernel as arm64 syscalls, so it says nothing about the x86 seccomp semantics.

### 2. The sandbox on macOS

- **Now: a declared no-kernels dev mode, with no new code.** The Mac never starts sandboxd and never sets
  `DSA_WSL_VERIFIED`; a fake value would be a false owner acknowledgement. A Mac stack, when one is needed, starts
  `docker compose -p dsamac up -d postgres migrate gateway orchestrator`. The orchestrator's sandboxd probe then reports
  not ok in `/status` and `dsa doctor`, and sandbox tools fail with `SandboxUnavailable`. That is a named, visible
  degradation, and the Mac runbook states the mode ("dev host: no kernels").
- Real-kernel coverage on arm64 comes from the S2 test container (`images/test`), run with M4a §10's frozen command
  (`--network none --read-only`) plus `--memory 4g --memory-swap 4g --cpus 4`. Each result records `pip freeze`, because
  the test image's install is unlocked.
- **No Docker-Desktop-for-Mac host profile is ever built.** No deployment target runs Docker Desktop on macOS, so such a
  gate would be code with no production case.
- **When kernels are wanted on the Mac, they run on Docker Engine in an arm64 Linux VM on the Mac.** They pass the
  Linux-engine host gate that M10-5 must define anyway (M4a-D14; fable P18). That lands as **WP M10-5a**, "the
  Linux-engine host gate, rehearsed on the Mac", with its own contract amendment. Its contents:
  - the non-Desktop host gate that ADR-0008 A2 defers, with ADR-0008 §1.3 f's `off` mode defined for a Linux host;
  - an arm64 seccomp golden (`SCMP_ARCH_AARCH64`, `SCMP_ARCH_ARM` cut, the `socketcall`-equivalent review);
  - arm64 A8 cells. The AArch32 cell is a measured probe: if compat execution is present, the golden must deny it; if it
    is absent, the cell is `not_applicable`, with the probe output as evidence;
  - the group_add re-measure that Revision 14 asks of a VPS host;
  - the VM tool (Lima, UTM or another), chosen and verified then.
- By default M10-5a runs inside M10. The owner may pull it forward after M4 and M5 sign off. It needs an architect,
  an implementer and a security-auditor review.

### 3. Telegram

- No gateway runs on the Mac until a milestone needs a Mac stack. Then the owner creates a separate test bot with
  BotFather and types its token into the Mac's `.env` himself. `DSA_TELEGRAM_ALLOWED_USER_ID` may stay the owner's id
  (not a secret).
- The production and ARGUS tokens never leave the PC.
- Guard, Mac runbook (from the phase in which a gateway first runs): before any `compose up`, `getMe` must return the test
  bot's username. The bot-id prefix of `DSA_TELEGRAM_BOT_TOKEN` must not equal the production bot id kept in the Mac's
  guard file. The id is public, not a secret.

### 4. Secrets

- The Mac's `.env` is written on the Mac from `.env.example` with test values: a fresh Postgres password, a fresh
  `DSA_SANDBOXD_TOKEN`, internal tokens from `dsa secrets split`, and the test bot token. It is never a copy of the PC's.
  No `.env*` crosses between hosts in either direction, and neither does `DS_AGENTS_HOME` or a Docker volume.
- `.env` and `.env.*` are gitignored, so git, the only code path, carries no secret.
- No provider keys by default; the hermetic suite needs none. A live LLM check on the Mac would use a key minted for the
  Mac with a provider-side spend cap and revocable on its own, never one of the PC's keys. The Gemini project behind the
  PC's key is billing-linked (owner, 2026-11-10), so a Mac key would come from a separate key or project. That is the
  owner's call.
- The Mac holds no GitHub credential (see 6).

### 5. Data policy

- *Proposed, superseded by the owner's ruling below:* `local_only` (and `redacted`) mean the PC only (L-50 as recorded,
  ADR-0008 §5, M4a-D12), and the Mac holds no owner project data under any policy. Default fixtures stay repo fixtures,
  synthetic generators and public datasets; owner data goes to the Mac only when a job needs it.
- Stage-2 hosts: unchanged. D19 keeps sandboxd, kernels and the data on the PC, and any widening is F-08's owner question
  for the data-policy ADR (fable P2, M6).
- The engines' `locality` comment ("machine/LAN") contradicts this. A model served from the Mac (for example Ollama) and
  declared `local` would let `local_only` prompts leave the PC. Follow-ups F5 and F6 fix the comment and add a validator.
  Until then the Mac serves no model to the PC (I2).

**Owner's ruling, 2026-11-10:** "yes local_only data is ok to go to the Mac".
The Mac is a `local_only` host: the owner's own machine on the home LAN. The lead's conditions, so the ruling holds no
wider than meant:
- owner project data on the Mac lives only under the DSA work root, which must not be iCloud-synced (checked by the job
  preflight: the root is not under `~/Library/Mobile Documents` and not in a synced Desktop or Documents);
- the owner's other project's agent is never pointed at the DSA work root (its briefs name only its own folder);
- data goes to the Mac only when a job needs it, and the job's cleanup removes it; nothing is mirrored by default;
- a model served from the Mac is still not `local` to the PC's engines until F6's validator states which hosts count
  (`local_only` prompts may go to a Mac-served model only once the owner adds the Mac to that list).
The lead's caveat, recorded: a laptop leaves the house and may sync; the ruling accepts that risk for the owner's data.
This also answers the Fable review's F-08 question for the LAN; Stage-2 hosts stay open (M6 data-policy ADR).

**The Mac's own Noetrix and ARGUS are outdated (owner, 2026-11-10).** DSA never uses them: a Mac stack points at no
Noetrix or ARGUS, or at fakes, and any setup plan names the version it needs and checks it first.

### 6. Connectivity and code flow

- **The PC drives the Mac; the Mac never connects to the PC.** The PC gets a dedicated ed25519 key
  (`~/.ssh/dsa_mac_ed25519`) and one ssh config entry, `Host dsa-mac` (HostName <lan-ip>, User = the Mac account,
  `HostKeyAlias dsa-mac`, `StrictHostKeyChecking yes`, `BatchMode yes`). If DHCP moves the address, the connection fails
  loudly instead of reaching another device.
- **The owner** installs the public key once, by password or over VNC; no agent types the owner's password. He checks the
  host-key fingerprint on the Mac. Tailscale is not needed on the LAN; D19 brings it with M10-5.
- **Git is the only code path.** A bare repo sits on the Mac under the work root. The PC pushes branches to it over SSH,
  and fetches the Mac's `mac/<topic>` branches back. Merges stay with the lead on the PC. The Mac needs no GitHub
  credential, the PC needs no inbound port, and nothing waits on GitHub. GitHub stays the PC's off-site remote.
  - A GitHub deploy key cannot be limited to branches; it is read-only or read-write for the whole repo. That is why it is
    not used.
  - If git comes from Homebrew, `remote.mac.receivepack` and `uploadpack` are set to absolute paths.
- Images build only from a clean `git archive` of a named sha, never from a working tree.
- **Phase 0 runs no Claude Code on the Mac.** The PC session starts detached jobs (`nohup … &` under
  `caffeinate -i -w <pid>`), one job at a time, behind an atomic `mkdir` lock. Each job writes
  `results/<sha>/<suite>.json` plus a log under the work root, and the PC fetches them with `scp`. A job that dies leaves
  no result, and the lead re-runs it.
- **Phase 1 (optional):** Claude Code sessions on the Mac, started from the PC over SSH, one DSA session at a time, never
  during the owner's other project's work. The brief restates the Mac rules: no root searches (`/`, `~`, `/Volumes`,
  `~/Library/CloudStorage`), no owner data, no `.env` copies. Before that phase, `ssh dsa-mac 'claude -p "ok"'` must
  succeed. The auth method is the owner's call.

### What starts now (no frozen M4/M5 contract, no `src/` change)

0. **Measure, read-only, after the owner's other job ends (30–40 min window).** The commands: `sw_vers`, `uname -m`,
   `sysctl hw.memsize hw.ncpu`, `df -k` and `diskutil info` of the work root's volume (gives F), `vm_stat`, `pmset -g`,
   `xcode-select -p`, `git --version`, `uv --version`, `docker version`, `docker system df`, `claude --version`. Also
   check where "VPS imitation for DSA" lives: not in an iCloud-synced Desktop/Documents, and not in a TCC-protected
   folder. If it is, move it under `~` rather than granting SSH full disk access. Never run `find` or `du` from `/` or
   `~` (L-15 applies on the Mac).
1. **Native hermetic run of commit X.** Run `uv sync --frozen --extra dev --extra checks` with the venv and `UV_CACHE_DIR`
   under the work root, then `uv run pytest -q` and `uv run pytest -q skills`. pg tests run against a Mac-local
   `pgvector` container (`--memory 1g`). Record the peak RSS (`/usr/bin/time -l`) and the outcome set by node id. If the
   peak RSS exceeds 3 GB, the run moves into a capped container.
2. **S2 on arm64:** build `images/test` from `git archive` at X and run `-m "kernel or posix"` with §10's command plus the
   limits in 2 above. Diff the pass set against the PC's S2 at X.
3. **Optional, build only:** `dsa/core`, `egress` and `ds-py` for arm64 (ds-py only if the disk allowance has 10 GB
   spare). No kernel ever runs from these images on the Mac.
4. **Twin-run ledger** (`docs/notes/MAC_TWIN_RUNS.md`, owned by the lead): one row per (sha, host, arch, suite), with
   pass/fail counts and the node ids that disagree.
   - Every disagreement is a finding: a float-exact golden, an architecture-dependent fixture
     (`tests/kernel_agent/late_modules.v1.json`), or a host assumption in a "hermetic" test.
   - It is never `skipif`'d away. Tolerances change only with the methodologist's sign-off (the L-73 practice).
   - A macOS-only failure becomes a B-item for the owning WP. Nobody patches it inside a freeze.
   - No Mac result, timing or dump ever enters the PC's database or ETA priors.

### Caps on the Mac (numbers fixed once F is measured)

- **Folder:** everything DSA writes lives under the work root: repo, bare repo, at most 2 worktrees, venv, `UV_CACHE_DIR`,
  results, logs and the Mac's `DS_AGENTS_HOME`. Budget: `du -sk` of the root ≤ 10 GB, checked by the job preflight.
  Together with Docker's share below, DSA's total on the Mac is at most **30 GiB**, the owner's allocation.
  `uv cache prune` weekly. The only exception is Docker's own disk image (as ADR-0009 allows).
- **Docker, DSA's share:**
  - images, build cache and volumes together ≤ 20 GB (measured with `docker system df` filtered to DSA's tags and the
    `dsamac` project);
  - at most 2 `dsa/test:*` and 2 `dsa/core:*` tags;
  - every job runs with `--rm`, and stack volumes only under project name `dsamac`;
  - `docker builder prune` after builds (verify the `--max-used-space` / `--filter until=` forms on the Mac's CLI first);
  - `docker image prune -f` after each S2 run.
- **Preflight floor:** refuse any job while free space on the volume is below 60 GB (a fixed floor: the volume is already
  87% used, so a percentage floor such as 15% = 139 GB would refuse every job). If free space falls below 50 GB, native
  jobs only and no DSA images (S2 stays on the PC).
- **Memory:** one DSA job at a time, a container at 4 GB and pg at 1 GB, so DSA uses at most about 5 GB inside Docker
  Desktop's default VM (8 GB of 16). That leaves about 11 GB for macOS and the other project. Docker Desktop's global
  memory, CPU and disk limits and its Resource Saver are **not changed** without the owner, because the other project
  shares the engine. Rosetta stays off for DSA images; DSA never pulls an amd64 image.
- Long jobs run under `caffeinate -i`. Closing the lid still sleeps the Mac, and that is the owner's choice.

## Consequences

- TRD [Deployment](../TRD.md#deployment) gains a "dev/test host, not a stage" paragraph, and Open items gains this ADR.
  CONSENSUS D17 and D19, every frozen contract and all of `src/` are unchanged.
- The PC keeps every sign-off (the Windows venv suite, A8, live acceptance) on x86_64. The Mac adds arm64 and second-OS
  evidence and offloads iteration runs only.
- The arm64 kernel path costs a WP (M10-5a, estimated 3–5 days) with a contract amendment and new goldens, paid when M10
  or the owner calls for it, not now.
- One more host to keep in step: every ledger row carries a sha, images build only from `git archive`, and Mac results
  are advisory.
- What gets harder: a macOS-native suite exercises darwin branches that no deployment runs, so parity by node id can hide
  branch differences. That is why the PC stays the run of record.

## Alternatives considered

Panel scores (three judges, mean of totals):

| Proposal | Score | Taken from it | Why it was not taken whole |
|---|---|---|---|
| DS-quality twin: the Mac re-runs the same commit to show host-dependent numbers; kernels wait for a macOS profile at M10-5 | 41.5 | the base: twin-run ledger, fork-not-replay, lock-refresh rule, no Mac stats in ETA priors, the `locality` comment finding | its `compose up … api …` names a service that does not exist; a deploy key "limited to `mac/*`" is impossible; it sets Docker Desktop's engine-wide caps as if DSA were the only user; its Docker-Desktop-for-Mac profile serves no deployment target |
| Simplicity first: code, tests and arm64 builds only, no data, no secrets, no stack in phase 1 | 41.2 | no `.env` in phase 1, explicit root-search ban on macOS, CI as a cheaper offload (F8), the `claude -p` over SSH check | the GitHub write deploy key; it calls L-50 "decided" while its row is open |
| Risk first: the Mac is sealed and expendable; the PC opens every connection | 40.5 | invariants I1–I4, the bare repo on the Mac, the bot-id guard, the silent-Conflict finding (F3), the unlocked test-image install (F4), per-container limits instead of global caps, the iCloud/TCC folder check, M10-5a as a Linux-VM gate | it claims ds-py needs an aarch64 lock (disproved above); it lets Mac native runs become the run of record between sign-offs; its job script is more than phase 0 needs |

Not scored:
- **Mac as a second production host or failover.** Rejected: two pollers split the owner's updates, and two databases
  split runs (I3).
- **No Mac; offload to GitHub CI only.** Kept as a complement (F8); CI has been red on 3 `passfile` tests since 11-08.
- **Rosetta/amd64 emulation for x86 parity.** Rejected: emulated runs are not evidence for x86 seccomp or numerics.

## Owner decisions

These block phase 0:
1. Accept the role: dev and test only, never failover, results advisory.
2. Install the PC's public key on the Mac (password once or VNC) and confirm the host-key fingerprint. If git is missing,
   approve the Xcode Command Line Tools prompt.
3. The work folder's location: not iCloud-synced and not TCC-protected.

These can wait:
4. A DHCP reservation for <lan-ip>.
5. Docker Desktop's global limits on the Mac: leave them (recommended) or set them with the other project in mind.
6. The test bot, when a Mac stack is first needed.
7. Provider keys on the Mac: none (recommended), or separate capped keys.
8. Claude Code sessions on the Mac (phase 1) and their auth.
9. Pull M10-5a forward after M5, or keep it in M10.
10. Review L-50: does the lead's reading stand? (This ADR holds either way.)
11. Fix CI's 3 failures so CI carries the default suite.

## Follow-ups

- F1 (lead, docs): `docs/MAC_DEV_HOST.md` runbook (ssh alias, bare repo, job preflight, caps, the no-kernels mode, the
  bot guard) and `docs/notes/MAC_TWIN_RUNS.md`.
- F2 (lead, after owner decisions 1–3): phase 0 steps 0–4. Fill F and the resulting caps into this ADR's Context.
- F3 (B-item, gateway owner): a persisting `Conflict` becomes a named degradation with an event and an owner notice after N
  minutes. This is an M2a amendment and does not change M2a here.
- F4 (B-item, lead): propose locking `images/test`'s install (an M4a §10 revision).
- F5 (engines, owner-acknowledged; ARGUS-ported file): change the `schema.py:48` comment to "this host only".
- F6 (engines): a validator that accepts `locality: local` only when `base_url`'s host is loopback,
  `host.docker.internal` or a compose service name.
- F7 (plan): add the M10-5a row to `docs/IMPLEMENTATION_PLAN.md` when this ADR is accepted.
- F8 (owner's choice): fix CI's `passfile` failures.
- F9 (lead): compare the PC's pool readings for a week before and after the offload. Drop the offload claim if there is no
  gain.
