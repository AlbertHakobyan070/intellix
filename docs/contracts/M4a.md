# M4a frozen contracts: sandboxd, the kernel agent, the ds-py image, egress, the data-policy filter, the host snapshot

Frozen before implementation, on `milestone/M0` at 284fa00, by the architect under the owner's delegation to the lead. Revised
the same day after an independent review (§16). Nothing here has been reviewed by the owner. Decisions are in §0; what this
file could not settle is in §13, for the lead.

M4a is the first half of M4 (`docs/blueprints/SCHEDULE.md` A1, Tracks): the sandbox, with no T1 wiring. Its second half is
`docs/contracts/M4b.md` (sandbox tools, publishing, the profiler, the T1 path, B-48, B-49), frozen in the same commit, because
M4b's tool codes against §3 and §4 below.

Sources, in order: CONSENSUS D3, D5, D17 (and D4 for paths); ADR-0003, ADR-0004, ADR-0006 (accepted, L-53), ADR-0007,
**ADR-0008 §1.3 and §8's M4a rows (accepted 2026-11-04; a citation is the definition)**, ADR-0009; TRD Services, Storage
layout, Sandbox, Data policy, Security; `M1.md` §4, §6, §9.2; `M2a.md` §10, §14; `M3b.md` §5, §6.5 (the `EgressFilter` seam,
M3b-D7); DECISIONS L-15, L-31, L-34, L-50, L-53, L-62, L-68; F-08.

**How to read this file.** As `M3b.md`: sections marked **Frozen** bind names, fields, types, defaults, SQL and behaviour.
Later pieces may *add* (a field with a default, a route, an enum member, a kind), never change without an ADR. Nothing here
redefines an earlier contract; a citation is the definition. Every number that may change over time is a named setting (§9)
or a named constant of a versioned rule set (§6.1); prose names it, not the number, except where it quotes a default.

## 0. Decisions in this contract, at a glance

Each row gives the alternative (Alt) and how to reverse it (Rev).

| # | Decision | Section |
|---|---|---|
| M4a-D1 | **Split and order.** W0a; then M4-1 ∥ M4-2 ∥ M4-6 ∥ M4-11; then M4-3 ∥ M4-4; then M4-12 (compose and `images/core/Dockerfile`, the one editor of both in M4); then M4-8 (red team, live). Alt: the plan's three waves with compose inside M4-1. Rev: fold M4-12 back into M4-1 | §11 |
| M4a-D2 | **sandboxd holds no database credential and appends no event.** Everything it observes reaches the run through its HTTP answers, which the M4b tool journals and turns into events in `durable_call`'s hooks. The TRD's services table already gives it only `DSA_SANDBOXD_TOKEN` and the socket. Alt: a `dsa_sandboxd` role. Rev: add the role and an events grant; nothing in the API changes | §2 |
| M4a-D3 | **A kernel is a container per (stack, project, language, image digest); it holds at most one live session, an ipykernel process per step attempt.** `session = "<run_id>:<step_id>:<attempt>"`. A fresh session is a fresh namespace (`kernel_seq` 0). An execute for another session shuts the current one down first (after its running cell), so two attempts never share a namespace. **A project has at most one live kernel container** (any language or digest): a create for another (language, digest) of the project waits with `queue_reason: project_busy`, outside D8's FIFO, while the live one has an execute queued or running, then sandboxd stops that container and joins the FIFO. The stopped kernel's next tool call recreates it through its own `sandbox.kernel` call, and that call's first execute starts a fresh session (M4b's `kernel_recreated`), as a session switch does; an execute already past its `sandbox.kernel` call when the stop lands answers `404`, which M4b maps (§5.2). So `/work` has one writer container at a time, and inside it the agent kills every leftover process between sessions (§4.1). One session per container keeps ADR-0008 §1.3 b's definitions exact: `mem_need_start`, `oom_killed` and `oom_cause` are read from the container's cgroup, and `kernel_seq` counts "since the kernel's process last started". Concurrent attempts on one project therefore alternate sessions, and each switch is M4b's named `kernel_recreated` (§13.6). Alt: several sessions per container, which needs ADR-0008 to define per-session measurements first. Rev: an ADR-0008 amendment (per-session PSS, the OOM victim's pid mapped to its session), then a session cap setting | §4.1 |
| M4a-D4 | **Mounts.** `/data/in` read-only: this project's staged inputs, by sha256. `/work` read-write: this project's working set (scratch, notebooks, `out/`), under a disk ceiling (M4a-D17). Nothing else: no CAS, no other project, no host path, no socket, no secret. The task brief's "read-only except the step's output dir" cannot hold on a long-lived container, whose mounts are fixed at create. It is also not needed: an artifact is committed by sha256 into a CAS that no kernel mounts, so a later write under `/work` cannot alter a committed output. Alt: a container per step attempt with a per-step mount (rejected by D5's per-project kernel). Rev: an ADR on D5 | §3.2 |
| M4a-D5 | **The image allow-list is a pin file written by `dsa images build`**, `<home>/runtime/images/images.v1.json`. Per image name it holds a `current` build and an append-only `allowed` list of every build's local image id (`sha256:…`). sandboxd creates only an id in `allowed`, and only when the request's `image_digest` equals it, which is the plan's pin (`Pins.images`). Compile pins `current`. So a run compiled before a rebuild keeps running, re-drives and replays on its own image. A locally built image has no registry digest, so its id is the content address. Alt: registry digests (no registry exists). Rev: add a `repo_digest` field | §3.1, §5 |
| M4a-D6 | **`dsa images build` is an owner CLI on the host that runs `docker build`, as `docker compose build` already builds `dsa/core`.** D17's "sandboxd sole Docker client" is read as the runtime: no service, agent or kernel holds Docker except sandboxd. Agent-requested derived images (`POST /v1/images/build`, D5) answer `501 not_implemented` until M9. **For the security auditor's review.** Alt: base builds through sandboxd's Engine API `/build`, whose BuildKit session protocol this contract has not verified. Rev: route the CLI through `/v1/images/build` once M9 builds it | §5 |
| M4a-D7 | **A sandboxd restart ends every kernel of its stack.** At startup it stops and removes every container labelled `dsa.kernel=1` **and** `dsa.stack=<DSA_STACK>`. Kernels are caches (D5): their per-kernel tokens, execute queues and dedupe stores lived only in the old process. A queued create is dropped, and its caller sees `404` and creates again. An execute in flight answers `lost`, or the caller's connection fails, which M4b treats per ADR-0008 §1.4 (`on_error`). Alt: re-adopt kernels, with tokens kept in labels, which `docker inspect` shows to anyone with the socket (the control panel's proxy among them, L-68). Rev: an encrypted token store | §3.5 |
| M4a-D8 | **Admission is ADR-0008 §1.3 d verbatim.** M4a decides the parts that section left open: (a) a queued create completes when the caller polls `GET /v1/kernels/{id}` until `state` leaves `queued`; (b) the queue is strict FIFO, head of line, so a large request is never starved by small ones; (c) an entry that is not polled within `DSA_SANDBOX_QUEUE_POLL_TTL_S` is dropped (its caller went away); (d) a restart drops the queue (D7); (e) a request for a larger profile than the live kernel's raises the limits in place with one `ContainerUpdate` setting `Memory`, `MemorySwap` and `NanoCpus` together, never recreating it (ADR-0008 §1.3 d), and a smaller one keeps the larger. Alt: a priority queue. Rev: change the queue's order; the API is unchanged | §3.4 |
| M4a-D9 | **The kernel agent is standalone and isolated.** It imports only the standard library, `jupyter_client`, `nbformat` and the in-image `dsa_kernel` helpers, never `ds_agents` beyond its own package (a test enforces it). It runs as `python -I -m kernel_agent` with working directory `/`, so a module planted under `/work` is never imported by the process that masks. The kernels it starts run as `python -P -s -m ipykernel_launcher …` (which keeps `PYTHONHASHSEED`, unlike `-I`) **with working directory `/`, the read-only root**, so a `''` or cwd entry on `sys.path` resolves into the image during the window before the setup cell. The setup cell first fails the session if any loaded module's `__file__` lies under `/work` or `/tmp`, then removes `''`, `/work` and every entry under `/work` or `/tmp` from `sys.path`, imports `dsa_kernel`, and only then calls `os.chdir("/work")`, so a planted `/work/dsa_kernel/…`, a `/work/<module>.py` or a `usercustomize.py` in `/tmp` is never imported by a kernel either (§4.1, §4.2). **No loader that runs before the setup cell reads a writable directory:** the working directory is `/`, `IPYTHONDIR`, `JUPYTER_CONFIG_DIR` and `JUPYTER_DATA_DIR` point into the read-only image (§3.2), the agent builds the kernel's spec in code and never looks one up by name, and before and after each session it kills every other process in the container and empties `/tmp`, so nothing one session starts or writes there reaches the next (§4.1). Its server is `http.server.ThreadingHTTPServer`, so the kernel image carries no web framework. Alt: aiohttp in the kernel. Rev: swap the server; the routes are unchanged | §4 |
| M4a-D10 | **PII masking runs in the kernel agent, on every text output and traceback, before the answer leaves the container**, when the execute says `mask_pii` (M4b sets it for `cloud_ok` and `redacted`). So no unmasked value reaches sandboxd, the journal or a prompt (TRD Data policy: "masking runs inside the kernel"). Cell code runs as the agent's uid, so the agent protects itself: it is the container's PID 1 (no `Init`), and a member of its namespace can deliver to PID 1 only the signals PID 1 has a handler for (pid_namespaces(7)), so before it serves the agent sets every catchable signal except `SIGCHLD` to `SIG_IGN`, `SIGINT` included (CPython installs `default_int_handler` for it at start, so `kill(1, SIGINT)` would otherwise end the agent), and its `SIGCHLD` handler only wakes its reaper (§4.1); it makes itself non-dumpable (`prctl(PR_SET_DUMPABLE, 0)`) at start, so with every capability dropped a cell can neither `ptrace` it nor read its memory or `/proc/1/environ`; it gives kernels no `KERNEL_TOKEN`; and sandboxd recomputes `setup_code` and refuses an answer that differs (§3.4). Alt: mask in the orchestrator, which has no presidio and would see raw values. Rev: none without weakening TRD | §4.3, §6 |
| M4a-D11 | **The egress filter (`EgressFilter`, M3b §6.1) works per source, with an explicit rule for each data-derived source; a source with no rule is withheld** (`egress_rule_missing:<source>`, which M4b names as a degradation). Kernel text is parsed as M4b §5.2's escaped blocks, and text that does not parse exactly is withheld whole. Under `redacted`, free text from a kernel is withheld: an error keeps only an exception name from a fixed allow-list, never its message or traceback, and only aggregate bundles of the right shape pass, at most `show_max_rows` rows and `cloud_ok_chars` characters of them per result. No marker carries a count or size the cell controls: every withheld block of one result folds into one fixed marker, and the `<exec>` and `<written>` lines keep only fields the cell cannot set (§6.3). Under `cloud_ok`, masked text passes, bounded per result by the TRD's row limit and a character limit. Under `local_only`, text passes unchanged, since the facade refuses every non-local engine (L-34). Input previews in the contract message carry metadata only, except a `profile.json` input, which passes under the profile rule. `artifact.read` text is withheld under `cloud_ok` and `redacted`. That is stricter than the TRD's 20 masked sample rows, because the orchestrator cannot mask. Alt: parse arbitrary text for rows (unreliable). Rev: allow masked preview rows once a masking path outside the kernel exists | §6 |
| M4a-D12 | **Egress under `local_only` is refused** by the M4b tool and again by sandboxd (`409 egress_local_only`): L-50's reading of the owner's F-08 answer is that nothing leaves the PC. **M4 has no caller of the grant API.** No declared tool is L2 and reaches a kernel (`sandbox.exec*` is L1, `policy.v1.json`), so M4-4 builds and red-teams the mechanism, and the first L2 kernel tool declares itself with its milestone. **M4-4 is on the cut line:** without it, `POST /v1/egress` answers `409 egress_unavailable`. That is stricter, and no guarantee weakens. Alt: an L2 `sandbox.exec.net` now. Rev: declare it in `policy.v1.json` and the registry | §3.6 |
| M4a-D13 | **sandboxd refuses to start unless `docker info` lists seccomp in `SecurityOptions`.** AppArmor is used when the engine reports it and is not required: Docker Desktop's WSL 2 engine is expected not to have it (unverified, §15). A kernel never gets `seccomp=unconfined`, `privileged`, a device or an added capability. **It gets sandboxd's own seccomp profile**, `contracts/golden/seccomp_kernel.v1.json`: moby's default profile for the daemon's release with `archMap` cut to `SCMP_ARCH_X86_64` with no sub-architectures (moby lists `SCMP_ARCH_X86` and `SCMP_ARCH_X32` there, read 2026-11-08) and `socketcall` removed from every list. Kernels never need a 32-bit ABI, so the 32-bit `socketcall` class of D14's escape is closed even if a later Docker Desktop or WSL update regresses the fix; D14's host gate stays. Alt: refuse without AppArmor too, which on WSL 2 would block every kernel; the daemon's default profile (it admits the 32-bit ABIs). Rev: add `apparmor` to the required list on a host that has it; a new golden per host architecture | §3.2 |
| M4a-D14 | **The host's Docker Desktop and WSL versions gate sandboxd, fail-closed.** Docker Desktop 4.98.0's release notes (2026-11-03) fix "a container on the WSL 2 backend could bypass the AF_VSOCK restriction. Requires WSL 3.0.3 or later": an unprivileged container can escape the default seccomp restriction on `AF_VSOCK`, reaching host-facing services (§15; the identifier CVE-2026-112917 is a label, not corroborated by Docker's security announcements). The fix holds only with Docker Desktop ≥ `DSA_DOCKER_DESKTOP_MIN` **together with** WSL ≥ `DSA_WSL_MIN`. Seccomp is M4a-D13's mandatory control and the kernels run prompt-injectable code, so: (a) sandboxd **refuses to start** (exit 2, `host_unpatched`) when `/version` `Platform.Name` is not a parseable Docker Desktop version at or above the minimum, or when `DSA_WSL_VERIFIED` (the owner's acknowledgement) is absent, unparseable or below the minimum; (b) **the acknowledgement is corroborated at run time by the host snapshot**, which gains `wsl_version` and `wsl_kernel_version` (the `WSL version` and `Kernel version` lines of `wsl --version`, read by the host task; ADR-0008 §1.3 f plus two additive fields). sandboxd admits a create only while the snapshot is fresh, its `taken_at` has changed since sandboxd's first read, its `wsl_version` is parseable, at or above `DSA_WSL_MIN` and equal to `DSA_WSL_VERIFIED`, **and the numeric prefix of `/info` `KernelVersion` (the kernel the running VM booted) equals that of `wsl_kernel_version` (the kernel the installed package ships)**. The installed package's version alone says nothing about the running VM: that every Docker Desktop or WSL update restarts the VM is **unverified** (§15), and another distribution can keep the shared WSL VM alive across an update. The kernel comparison proves the running VM booted the installed package's kernel; it does not prove a restart when an update leaves the kernel version unchanged (§13.11). Before the first such reading, and while the snapshot is stale or its `wsl_version` or `wsl_kernel_version` is null (the command failed, missed its deadline or did not parse), **or the two kernel versions differ (the VM has not restarted onto the installed kernel)**, a create queues with `host_unknown` and running kernels continue (ADR-0008 §1.3 f): a missed reading is not evidence of a downgrade. A reading whose `wsl_version` parses and is below the minimum or differs from the acknowledgement, or `DSA_HOST_SNAPSHOT=off` on Docker Desktop, gives `409 host_unpatched` to every create and execute and stops every kernel of the stack. The `off` case withdraws ADR-0008 §1.3 f and §1.3 i's `off` cut line on Docker Desktop, an amendment listed in M4b §14 that landed in ADR-0008 (2026-11-09, A2). `dsa doctor` explains the same conditions. A non-Desktop engine is refused until the VPS milestone defines its own host gate. Alt: the env acknowledgement alone (rejected: a stale value after a downgrade is never caught); a doctor warning only (a failed doctor check does not stop kernels). Rev: drop `DSA_WSL_VERIFIED` and trust the snapshot alone once its writer has run a milestone without a parse failure | §3.1, §8, §12 |
| M4a-D15 | **`PYTHONHASHSEED=0` in every kernel, plus the per-session seed.** The agent's generated setup cell seeds `random` and NumPy's global generator from `step_seed(seed_root, step_id)` (M1 §2.5), which the execute carries, and binds `DSA_RNG = numpy.random.default_rng(DSA_SEED)`. `default_rng()` with no seed draws OS entropy whatever the global seed, so the analyst charter requires `DSA_RNG` or `random_state=DSA_SEED`, and M4b notes an unseeded generator in the result. Without a fixed hash seed, the iteration order of string sets differs per process, so a seeded cell would not re-execute to the same outputs (NFR-9). Alt: seed only. Rev: none needed | §4.2 |
| M4a-D16 | **Kernels have no route out, by construction.** sandboxd listens only on its `dsa_core` address, so kernels, which share their project network with it, cannot reach its API. Each project network is `Internal: true` **with the bridge's IPv4 gateway mode `isolated`**, so the bridge has no address on the Docker host and kernel code cannot reach host services bound to it or to `0.0.0.0` (Docker Engine 28.0 release notes, §15). sandboxd checks the option on the created network and refuses a create when it is absent. **DNS is a route too:** a kernel still reaches Docker's embedded resolver at `127.0.0.11`. Moby stopped forwarding external queries for a container connected only to an `internal` network in 26.0.2 and 25.0.5 (CVE-2024-29018, §15), and a kernel is connected to its project network alone, so on Engine 29.9 a kernel's lookup of an outside name should fail; A8 proves it with an authoritative server that must log zero queries, and **A8 does not pass while it logs one** (the remedy, an upstream that does not forward, is then verified and added by ADR). Alt: `Internal: true` alone, which leaves the bridge's host address reachable. Rev: none needed | §3.1, §3.2 |
| M4a-D17 | **Every project's `/work` has a disk ceiling in bytes and in entries, and the Docker data filesystem has a floor in bytes and in inodes.** Volumes have no size quota on Docker Desktop's ext4 VM disk, and ext4 fixes its inode count when the filesystem is made, so empty files exhaust it without moving a byte quota. sandboxd enforces all four by watching: a project's `/work` above `DSA_SANDBOX_WORK_QUOTA_BYTES` or `DSA_SANDBOX_WORK_QUOTA_FILES` entries, or the VM's free space (`vm_disk_free_bytes`, ADR-0008 §1.3 e) below `DSA_SANDBOX_DISK_FLOOR_GIB` (ADR-0008's `disk_floor_gib`), or its available inodes (`statvfs` `f_favail`) below `DSA_SANDBOX_INODE_FLOOR_PCT` percent of `f_files`, interrupts running cells and refuses new creates and executes (`409 disk_low`); **§3.4's disk watcher is the single definition of the actions** (Revision 7): a project over its quota has its kernel stopped when it writes between executes, and below either floor every kernel with no execute in flight is killed, and so is one whose execute is still running one watcher pass after its interrupt. The tree walk stops as soon as either project quota is exceeded, so its cost is bounded, and it runs in a worker thread, never on the event loop. It fails closed on what it cannot read (Revision 6): an entry it cannot open or list, or a directory deeper than `WALK_MAX_DEPTH`, counts the project as over quota. **The walk is best-effort against an adversarial cell** (Revision 7): an entry renamed while the walk runs is skipped as `ENOENT`, apparent size undercounts block allocation, and the per-project quotas do not bound their sum. The filesystem also holds the CAS and Postgres, and the guarantee that a kernel cannot take the stack down by filling it with bytes or with files is the floor and its kill, not the walk. Alt: an overlay2 `pquota` size option, which applies to container root filesystems, not volumes. Rev: a size-capped volume driver | §3.4 |
| M4a-D18 | **Every Docker name sandboxd makes is scoped by its compose stack, and the stack is checked against sandboxd's own container.** `DSA_STACK` (required) prefixes kernel container names and networks and is a label on both; `DSA_PROJECTS_VOLUME` (required) is the volume's real name, which compose declares as `${DSA_STACK}_projects`. Because `DSA_STACK` is a compose interpolation variable that an owner's `.env` naturally sets to `dsagents`, sandboxd inspects its own container (`GET /containers/<hostname>/json`; compose leaves the hostname as the container id) before anything else and refuses to start unless `DSA_STACK` equals its `com.docker.compose.project` label and `DSA_PROJECTS_VOLUME` equals `<DSA_STACK>_projects`. So a check stack started with `-p` but the owner's `DSA_STACK` refuses before its startup cleanup (§3.5) touches anything, never removes the owner's kernels, and the kernel mounts the volume sandboxd writes into. sandboxd refuses to start when that volume does not exist, since Docker would otherwise create an empty one at the first kernel create. Alt: derive both from the label alone. Rev: drop the two variables and read the label | §3.1, §3.2, §3.5 |
| M4a-D19 | **An execute is run at most once per `(session, cell_id)` within one sandboxd process.** **The key check comes first** (Revision 6): a key sandboxd has accepted answers its stored body, `lost` or a wait whether or not sandboxd still holds the kernel, and `404` is only for a key it has never accepted (§3.4). Across a sandboxd restart (D7) the key set is gone, so a re-issued call answers `404` until its `kernel_id` is recreated, and then runs once more, in a fresh session, which M4b names `kernel_recreated`, with a new `out_dir`, because `out_root` carries the process's `boot_id` (§4.2); M1's L1 rule (one re-issue with `call.reissued_uncommitted`) allows it, and B5 kills the orchestrator only. M4b sets `cell_id` to the call's `call_key`. sandboxd keeps, **per process** (not per container, so a kernel evicted and recreated under the same deterministic `kernel_id` still sees its old keys), every `(kernel_id, session, cell_id)` it has accepted and, per session, the last response (a re-drive re-issues only an attempt's last uncommitted call), bounded in bytes by `EXECUTE_KEEP_BYTES`; a repeat of a queued or running `(session, cell_id)` waits for it, a repeat of a finished one gets the stored response, unchanged, with no second run, and a repeat whose response was evicted answers `lost`, never a second run. sandboxd also drops a queued execute whose caller has disconnected before it reaches the kernel (ADR-0008 §1.3 b): aiohttp does not cancel a handler when its client goes away (`handler_cancellation=False`, §15), so a killed orchestrator's execute would otherwise still run, and the re-driven call would run the cell a second time. Alt: dedupe in the agent, whose stored result would carry the wrong sandboxd measurements. Rev: none needed | §3.4 |
| M4a-D20 | **The filter's numbers are constants of a versioned rule set, `FILTER_V1`, not live settings.** The filtered text enters the history, and the history is the next LLM call's request, which a re-driven attempt must rebuild byte for byte (M3b-D34). A setting read at startup could change between an attempt and its re-drive. A change ships as `FILTER_V2` and is deployed with no run in flight (M4b §12) until `Pins.filter` exists. Alt: pin the settings per run in a recorded artifact. Rev: add `Pins.filter` and read the version from it | §6.1 |

## 1. Scope and build gate (Frozen)

**In M4a:** sandboxd (`dsa serve sandboxd`) with §3's API; the kernel agent; the `ds-py` image and `dsa images build`; the
egress proxy and grants (cut line, M4a-D12); the data-policy filter and the in-kernel `dsa_kernel` helpers (`pii`, `show`);
the host snapshot writer, its probe and doctor check (ADR-0008 §1.3 f); `core.sandbox_executions`; the compose services and
memory limits; the red-team suite.

**Not in M4a (M4b):** any tool that runs code, the publisher, the profiler, T1, the result and notice cards, the effect
dispatcher. **Not in M4 at all:** §14.

**Build gate:** ADR-0006 accepted with `DSA_SANDBOX_MEM_BUDGET_GB` set by the owner (L-53, done); ADR-0008 §1 accepted
(done); M3 signed off, or its open live checks (M3b L3, L6, re-run under L-70) unaffected by M4a's files, which touch nothing
M3's leg imports. `substrate_reconciler.py` and its test files are frozen until 11-13 (SCHEDULE rule 6) and **M4 never edits
them**. **Live gate:** A9 (the host carrying Docker Desktop 4.98.0's AF_VSOCK fix, with its WSL requirement) before any live row
that starts sandboxd (M4a-D14).

| Consumed | From | Used as |
|---|---|---|
| `Paths`, `paths()`, `PathUnavailable` | M1 §4 (`config.py`) | W0a adds `host` and `images` |
| `LocalCas`, `BlobStore`, `identity` | M1 §6 (`artifacts/cas.py`, `registry.py`) | sandboxd stages and collects through `LocalCas` |
| `step_seed`, `IMAGE_DIGEST`, `Profile` users | M1 §2.5, §2.2 | the seed of §4.2; the pin |
| `EgressFilter`, `RuntimeDeps.egress_filter` | M3b §6.1, §6.5 | §6 implements it; M4b injects it |
| `ProbeResult`, `HeartbeatDetail`, `probe_*`, `doctor` | M2a §10 (`health/`) | §8 adds the `host_snapshot` and `sandboxd` probes and checks |
| `enqueue_tg`, `notice` | M2a (`outbox.py`, `gateway/cards.py`) | §8's host-state notice |
| `jcs`, `digest` | M1 §2.4 | response checks (ADR-0008 §1.3 b) |

## 2. Database (Frozen; W0a)

Range 0040-0044 (SCHEDULE A3). The highest file today is `0037_gate_l4_expired_rejects.sql`.

```sql
-- 0040_sandbox_executions.sql (M4a; ADR-0008 §1.3 c): one row per committed execute call. Written by M4b's sandbox tool in
-- durable_call's phase (c) on_commit, never by sandboxd (M4a-D2). The DDL is ADR-0008 §1.3 c's, verbatim.
CREATE TABLE core.sandbox_executions ( ... );   -- ADR-0008 §1.3 c, every column, CHECK and FK as written there
CREATE INDEX sandbox_executions_attempt ON core.sandbox_executions (run_id, step_id, attempt);
GRANT SELECT, INSERT ON core.sandbox_executions TO dsa_orchestrator;
```

W0a copies ADR-0008 §1.3 c's `CREATE TABLE` byte for byte; the elision above is this file's, never the migration's. No other
DDL. M4a adds no event kind: `sandbox.*`, `service.degraded` and `service.recovered` are M1's. sandboxd appends no event
(M4a-D2). **The `host_snapshot` probe appends no event:** `core.events.run_id` is `NOT NULL REFERENCES core.runs`
(`0001_core_tables.sql`), and a host state has no run. Its state changes go to the heartbeat and a Telegram notice (§8); the
ADR-0008 row 31 amendment this needs is listed in M4b §14 and landed in ADR-0008 (2026-11-09, A1). `service.recovered` has no model yet; W0a adds one to
`events/models.py` and `EVENT_MODELS` (a model for M1's kind; no M4 package emits it), with a `VALID` example and its schema:

```python
class ServiceRecovered(Frozen):      # service.recovered (a run event)
    service: NameStr
    reason: Annotated[str, Field(max_length=300)]   # the reason it recovers from (ADR-0008 row 31)
```

## 3. sandboxd (Frozen; `src/ds_agents/sandboxd/`; M4-1)

### 3.1 Process and auth

- `dsa serve sandboxd`: an aiohttp app on port `DSA_SANDBOXD_PORT`, bound to the container's `dsa_core` address only
  (M4a-D16). It is the only process with the Docker socket. It talks to the Engine through `httpx.AsyncHTTPTransport(uds=…)`,
  verified in httpx 0.28.1, the locked version. `aiohttp` moves from the `dev` extra to the main dependencies.
- Every route requires `Authorization: Bearer <DSA_SANDBOXD_TOKEN>`, compared with `hmac.compare_digest`. A missing or bad
  token is `401` with no detail. The token is never logged.
- **Engine floor:** `/version` `Version` ≥ 28.0 (the bridge gateway mode `isolated`, M4a-D16) and `ApiVersion` ≥ 1.48 (the
  API of Engine 28.0, §15). `VolumeOptions.Subpath` (v1.45), `CgroupnsMode` and `one-shot` stats (v1.41) are below it.
  sandboxd sends a versioned path (`/v1.48/…`).
- **Startup refusals**, each a typed `SandboxdStartupError` naming its cause, exit 2, checked in this order:
  - `stack_mismatch` (M4a-D18): sandboxd's own container (`GET /containers/<hostname>/json`) has no
    `com.docker.compose.project` label, or it differs from `DSA_STACK`, or `DSA_PROJECTS_VOLUME` is not `<DSA_STACK>_projects`.
    Nothing is stopped or removed before this check passes;
  - `DSA_SANDBOX_MEM_BUDGET_GB` unset, or above `MemTotal - 1 GiB` (ADR-0006, ADR-0008 §1.3 d);
  - `CgroupVersion` other than `2` (ADR-0008 §1.3 d);
  - no `name=seccomp` in `/info` `SecurityOptions` (M4a-D13);
  - an engine below the floor;
  - `host_unpatched` (M4a-D14): `Platform.Name` not matching `^Docker Desktop (\d+)\.(\d+)\.(\d+)( |$)` or below
    `DSA_DOCKER_DESKTOP_MIN`; `DSA_WSL_VERIFIED` absent, not `\d+(\.\d+){1,3}`, or below `DSA_WSL_MIN` (compared as integer
    tuples). The run-time corroboration by the snapshot's `wsl_version` (M4a-D14 b) is not a startup refusal; it is §3.4's
    `host_unpatched` admission rule;
  - `DSA_STACK` absent or not `^[a-z][a-z0-9-]{0,30}$`; `DSA_PROJECTS_VOLUME` absent, or `GET /volumes/{name}` not `200`
    (M4a-D18);
  - the pin file unreadable or failing `images.v1` (§5); a missing file is not a refusal: every create then answers
    `409 image_not_allowed`.
- Errors at the edge: `{"code": <name>, "message": <human, ≤ 300 chars, no secret>}`, with the HTTP status of the tables
  below.

### 3.2 Kernel container (the hardening list)

sandboxd builds every create body with one pure function, `kernel_create_body(stack, projects_volume, project, language,
image_id, profile, token)`. Its output for a fixture request is the golden `contracts/golden/kernel_create.v1.json`; a test
diffs it, and M4-8 diffs it against `docker inspect`. The body is the TRD's hardening list plus ADR-0008 §1.3 g, as Engine API
fields:

```text
Image          = <image id from the pin file's allowed list>   (never a tag)
Cmd            = ["python", "-I", "-m", "kernel_agent"]           (M4a-D9)
WorkingDir     = "/"
User           = "10001:10001"
Env            = KERNEL_TOKEN=<per-kernel random, 32 bytes hex>, PYTHONHASHSEED=0, HOME=/tmp,
                 JUPYTER_RUNTIME_DIR=/tmp/jupyter, MPLCONFIGDIR=/tmp/mpl, IPYTHONDIR=/opt/dsa/ipython,
                 JUPYTER_CONFIG_DIR=/opt/dsa/jupyter/config, JUPYTER_DATA_DIR=/opt/dsa/jupyter/data,
                 HTTPS_PROXY=http://egress:3128, HTTP_PROXY=http://egress:3128
                                                         (nothing else: no secret, no DSA_* setting)
Labels         = dsa.kernel=1, dsa.stack=<stack>, dsa.project=<project>, dsa.language=<language>, dsa.image=<name>,
                 dsa.profile=<profile>
HostConfig.ReadonlyRootfs = true
HostConfig.Tmpfs          = {"/tmp": "rw,noexec,nosuid,size=1g"}
HostConfig.CapDrop        = ["ALL"]                      (CapAdd absent; Privileged false; Devices empty)
HostConfig.SecurityOpt    = ["no-new-privileges:true", "seccomp=<jcs of contracts/golden/seccomp_kernel.v1.json>"]
                                                         (M4a-D13: never unconfined, never the daemon's default)
HostConfig.PidsLimit      = 512
HostConfig.Memory = HostConfig.MemorySwap = PROFILES[p].mem_bytes   (no swap)
HostConfig.NanoCpus       = PROFILES[p].cpus × 1e9
HostConfig.CgroupnsMode   = "private"                    (ADR-0008 §1.3 g)
HostConfig.OomScoreAdj    = 1000                         (ADR-0008 §1.3 g)
HostConfig.NetworkMode    = "<stack>_sbx_<project>"      (created by sandboxd, below)
HostConfig.Mounts         = [ {Type: volume, Source: <projects_volume>, Target: /work,    VolumeOptions.Subpath: <project>/work},
                              {Type: volume, Source: <projects_volume>, Target: /data/in, VolumeOptions.Subpath: <project>/inputs,
                               ReadOnly: true} ]
HostConfig.RestartPolicy  = {"Name": "no"}
HostConfig.ExtraHosts     = absent                       (no host.docker.internal)
HostConfig.LogConfig      = {"Type": "local", "Config": {"max-size": "10m", "max-file": "2"}}
                                                         (Revision 7: json-file's max-size defaults to unlimited)
```

- The container name is the `kernel_id` (§7). There is no `HostConfig.Init`, so the agent is PID 1 (M4a-D10, §4.1).
- **The container log is bounded** (Revision 7): the log file lives in Docker's data root, the filesystem D17 protects, and
  neither the walk nor the quotas see it. Docker's `json-file` driver defaults to `max-size` unlimited, nothing in this
  repository sets a log option, and Docker Desktop's own daemon config was not read, so the create body fixes the `local`
  driver at two files of 10 MiB rather than inherit a daemon default (Docker's logging driver pages, §15). A2's golden diff
  checks it. The kernels' own stdout and stderr go to `/dev/null` (§4.1).
- **The seccomp golden** (W0a) is moby's `profiles/seccomp/default.json` at the tag of the daemon's Engine release (29.9.x on
  the PC; W0a records the commit), with `archMap` reduced to `[{"architecture": "SCMP_ARCH_X86_64", "subArchitectures": []}]`
  and the name `socketcall` deleted from every `names` list, nothing else changed. A test checks both edits against the
  recorded upstream file; M4-8 checks `docker inspect`'s `SecurityOpt` against the golden and A8 runs the 32-bit cells.
- The three `/opt/dsa/…` directories are created by the `ds-py` image (M4-3), owned by root, empty, and read-only through
  `ReadonlyRootfs`. Without them IPython reads `$HOME/.ipython` (its profile's `ipython_kernel_config.py` and every file in
  `profile_default/startup/`, run at kernel start) and jupyter_client's kernelspec lookup reads `jupyter_data_dir()`
  (`$HOME/.local/share/jupyter`) before the image's own directories, and `HOME` is the writable `/tmp`. With an existing,
  non-writable `IPYTHONDIR`, IPython warns and uses a fresh `tempfile.mkdtemp()` (`IPython/paths.py`, `get_ipython_dir`),
  so its profile is empty in every session. IPython adds no working-directory config path (`config_file_paths` starts
  empty, `IPython/core/application.py`).
- `PROFILES` is ADR-0008 §1.3 a, verbatim, with the golden `contracts/golden/profiles.v1.json`. `gpu` answers
  `409 profile_unavailable` until M9-3. A value never changes; a new size is a new name.
- sandboxd creates `<project>/work` and `<project>/inputs` in its own mount of the projects volume before the first create.
  Docker requires a subpath to exist before the mount (Docker's volumes page, §15). The image `dsa/core` creates
  `/srv/dsa/projects` owned by 10001 (M4-12), as L-62 did for the CAS.
- **The project network** `<stack>_sbx_<project>` is created with one pure function, `project_network_body(stack, project)`
  (golden `contracts/golden/project_network.v1.json`): `Driver: bridge`, `Internal: true`, `EnableIPv6: false`,
  `Options: {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}`, `Labels: {dsa.stack, dsa.project}`. After
  creating it (or finding it), sandboxd inspects it and refuses every create for that project (`500 network_not_isolated`,
  listed in §3.3, logged) unless `Internal` is true and the option reads `isolated`. sandboxd connects its own container to it, and nothing
  else, except `egress` while a grant is live (§3.6).
- `<project>` is a project id (`PROJECT_ID`, M1), the only name a kernel's paths and networks are made from.

### 3.3 Routes

| Route | Body → answer | Notes |
|---|---|---|
| `POST /v1/kernels` | `KernelCreate` → `200 KernelState` (ready), `202 KernelState` (`state: queued`, `queue_reason`), `409 {code}`, `422`, `500 network_not_isolated` | idempotent per (project, language, image_digest); at most one live kernel per project (M4a-D3, `project_busy`); §3.4. `500` is a server-side invariant failure (§3.2) |
| `GET /v1/kernels/{kernel_id}` | → `KernelState` | `404` when sandboxd holds no such kernel or queued entry |
| `DELETE /v1/kernels/{kernel_id}` | → `204` | stops and removes; its session ends |
| `POST /v1/kernels/{kernel_id}/execute` | `ExecuteRequest` → `200 ExecuteResponse`; `404`, `409 kernel_not_ready \| disk_low \| host_unpatched` | per-kernel FIFO queue, one execute at a time (ADR-0008 §1.3 b); at most once per `(session, cell_id)` (M4a-D19); **the request's `collect` items are read inside the execute's FIFO slot** (§3.7) and answered in `ExecuteResponse.collected`; `404` when sandboxd holds no such kernel (stopped, evicted or reaped) **and has never accepted the request's key** (the key check runs first, §3.4) |
| `POST /v1/kernels/{kernel_id}/interrupt` | `{session}` → `200 {interrupted: bool}` | the running cell of that session only |
| `POST /v1/projects/{project}/stage` | `{inputs: [sha256, …]}` → `200 {staged: [{sha256, path, size_bytes}]}` | copies `cas/sha256/<ab>/<cd>/<hex>` to `<project>/inputs/<hex>`, checking the hash; idempotent; `path` is `/data/in/<hex>` |
| `POST /v1/egress/{project}` | `EgressGrantRequest` → `200 EgressGrant`; `409 egress_unavailable \| egress_local_only` | §3.6 |
| `DELETE /v1/egress/{grant_id}` | → `200 {log: [EgressLogLine]}` | also at TTL; the log is returned once |
| `POST /v1/images/build` | → `501 not_implemented` | M9 (M4a-D6) |
| `GET /v1/health` | → `Health` | ADR-0008 §1.3 e |

There is no `/restart`: deleting the kernel and creating it again is the same operation, and kernels are caches.

### 3.4 Admission and lifecycle

- **Admission:** ADR-0008 §1.3 d, every term, the lock, the `409`s and the `202` reasons, as written, plus M4a-D8. The
  answers are the `KernelState` and error models of §7. A create also answers `409 disk_low` while the disk floor or the
  project's ceiling is breached (M4a-D17). **One live kernel per project** (M4a-D3): a create whose project has a live kernel
  of another (language, digest) answers `202` with `queue_reason: project_busy` while that kernel has an execute queued or
  running. When it has none, sandboxd stops and removes it under the admission lock and the create proceeds through D8's
  FIFO. A `project_busy` entry is polled like any queued create, never holds the FIFO's head, and is dropped at
  `DSA_SANDBOX_QUEUE_POLL_TTL_S`.
- **Host corroboration** (M4a-D14 b), checked at each 5 s snapshot read and before every create and execute: the WSL check
  passes when the snapshot is fresh, its `taken_at` differs from the one sandboxd read first after it started,
  `wsl_version` is parseable (`\d+(\.\d+){1,3}`), at or above `DSA_WSL_MIN` and equal to `DSA_WSL_VERIFIED` (integer tuples,
  so `3.0.3` equals `3.0.3.0`), and the leading `\d+(\.\d+){1,3}` of `/info` `KernelVersion` (read at startup; the running
  VM's kernel, e.g. `6.18.54.1-microsoft-standard-WSL2`) equals the leading `\d+(\.\d+){1,3}` of `wsl_kernel_version` (e.g.
  `6.18.54.1-1`), compared as integer tuples. Until a reading has passed since start, and whenever the snapshot is stale or
  absent, its `wsl_version` or `wsl_kernel_version` is null (with `wsl` in `errors`), or the two kernel prefixes differ, a
  create queues with `queue_reason: host_unknown` and running kernels and
  their executes continue (ADR-0008 §1.3 f). A parsed `wsl_version` below `DSA_WSL_MIN` or different from
  `DSA_WSL_VERIFIED`, or `DSA_HOST_SNAPSHOT=off` with a Docker Desktop engine, sets `host_unpatched`: creates and executes
  answer `409 host_unpatched`, every kernel of the stack is stopped (an execute in flight answers `lost`), and it is logged.
  It clears only on a later passing reading. A null reading after `host_unpatched` does not clear it.
- **States:** `queued → starting → ready ⇄ busy → stopped | lost`. `busy` while an execute runs; `lost` when the container
  exited or vanished outside sandboxd's own stop.
- **Executes** (M4a-D19, ADR-0008 §1.3 b):
  - sandboxd keeps, for its process lifetime, the set of `(kernel_id, session, cell_id)` keys it has accepted, whatever
    happens to the container (an eviction, a reap, a `project_busy` stop or an OOM loss followed by a recreate under the
    same `kernel_id` keeps the keys), at most `EXECUTE_KEEP_KEYS` keys (a constant, 1,000,000, oldest dropped first: a
    re-drive re-issues only an attempt's last uncommitted call, promptly, so a million later executes never sit between a
    call and its re-issue), and per session the `ExecuteResponse` of its last finished execute, the stored bodies bounded
    in total by `EXECUTE_KEEP_BYTES` (a constant, 64 MiB; the oldest session's body is evicted first). **Its memory is
    budgeted** (Revision 6): M4-12 sets sandboxd's `mem_limit` at or above the key set at `EXECUTE_KEEP_KEYS` (measured in
    this venv, Python 3.12.13: about 285 MiB as `(kernel_id, session, cell_id)` tuples, 87 MiB as 16-byte `blake2b` digests
    of them; M4-1 may store either), plus `EXECUTE_KEEP_BYTES`, plus one bounded answer per live kernel (below), plus one
    `DSA_SANDBOX_COLLECT_MAX_BYTES` for the single collect item held in memory at a time (§3.7, Revision 7). The key check runs on arrival **and again at dequeue**,
    and **on arrival it runs first** (Revision 6), after the token and the body's validation and before the kernel lookup
    and every `409`: an accepted key gets its answer below even when sandboxd no longer holds that `kernel_id` (reaped,
    evicted or stopped since) or `disk_low` or `host_unpatched` holds, since a stored body runs nothing, and `404` is only
    for a key sandboxd has never accepted. A
    request whose key is queued or running waits for that run's response; a request whose key has a stored body gets it
    unchanged; a request whose key was accepted but whose body was evicted answers `status: lost`. Each is logged
    `execute_deduplicated` (session and cell id only), and none reaches the agent. Within one sandboxd process a key is never
    sent to the agent twice while it is held (a key dropped at `EXECUTE_KEEP_KEYS` is forgotten, as a disconnected caller's
    is), and a stored body carries its `collected` hashes (§3.7), so a deduplicated repeat reads nothing
    from `/work`. The set dies with the process (M4a-D7), so after a sandboxd restart a re-issued key answers `404` while
    its `kernel_id` is not recreated (M4b §5.2 maps it), and once it is, runs once more in a fresh session (`kernel_seq` 0,
    which M4b names `kernel_recreated`), whose `out_dir` is new because the new process's `boot_id` is in `out_root`
    (§4.2).
  - Before sending a queued execute to the agent, sandboxd checks that its caller is still connected (the request's
    transport exists and is not closing) and drops it if not; a dropped key is forgotten, so its re-issue runs once.
  - **A queued execute whose kernel ends** (Revision 7): when sandboxd ends a kernel for any reason in this file (Ending a
    kernel, below; an OOM loss), every execute still queued on it is removed unsent, its key is forgotten (as a
    disconnected caller's is), and it answers `404 not_found`, since that cell never ran. Only the execute in flight
    answers `lost`.
  - **Deadline:** sandboxd bounds each agent call at `timeout_s_used + DSA_SANDBOX_TIMEOUT_GRACE_S +
    DSA_SANDBOX_AGENT_SLACK_S`. Past it, sandboxd stops the container (a wedged or starved agent, or a crashed one whose
    connection hangs) and answers `lost`.
  - **Bounded answer:** sandboxd reads the agent's answer as a stream and stops at `DSA_SANDBOX_RESULT_BYTES +
    AGENT_ANSWER_SLACK_BYTES` (a constant, 1 MiB) without buffering the rest; past it, it stops the container and answers
    `lost`. So no answer can push sandboxd past its `mem_limit` and, through M4a-D7, end the stack's other kernels.
  - **Ending a kernel** (Revision 6): every stop in this file (the deadline, the bounded answer, `setup_code_mismatch`,
    `project_busy`, `host_unpatched`, the disk watcher, the reaper, `DELETE /v1/kernels/{id}`) is `POST
    /containers/{id}/kill` (its default signal is `SIGKILL`) followed by removal, or `DELETE /containers/{id}?force=true`
    (which kills a running container before removing it; both read in the Engine API v1.48 spec). Never
    `/containers/{id}/stop`: it sends `SIGTERM` first, which the agent ignores (§4.1), so it would wait out the stop timeout
    (the daemon-wide default when `StopTimeout` is omitted), with the admission lock held for `project_busy` and once per
    kernel for `host_unpatched`.
  - **`setup_code` is recomputed:** for an answer with `started`, sandboxd computes
    `kernel_agent.setup.setup_code(seed, inputs, out_dir, show)` with `out_dir = <out_root>/<this execute's cell_id>`
    (`out_root` as sandboxd sent it, its `boot_id` included; §4.2;
    pure, standard library, the function the agent runs), and records that `out_dir` as the session's for its collects
    (§3.7);
    when the agent's `setup_code` differs, it stops the container, answers `lost` and logs `setup_code_mismatch`. So the setup cell M4b writes into the authoritative notebook is never the cell's word.
  - **`kernel_seq`** is sandboxd's count (ADR-0008 §1.3 b, "measured by sandboxd"): the executes it sent to the kernel's
    current session process, before this one. It resets to 0 when sandboxd sends an execute for a different session (the
    agent then shuts the old one down, M4a-D3) and when the agent's answer says it started the process for this execute
    (`AgentResult.started`). Under M4a-D7 it is never null: ADR-0008's null is for a process start sandboxd did not see, and
    after a restart every kernel is new, so its first execute has `kernel_seq` 0 and `setup_code` set.
- **Idle reaper:** every `DSA_SANDBOX_REAP_EVERY_S`, it stops a kernel whose last execute ended more than
  `DSA_SANDBOX_IDLE_REAP_S` ago, and restarts one that uses CPU between executes above `DSA_SANDBOX_IDLE_CPU_RATE` (ADR-0008
  §1.3 b, "between executes"). CPU use never counts as activity. A stopped kernel is removed.
- **Disk watcher** (M4a-D17): every `DSA_SANDBOX_DISK_CHECK_S`, sandboxd reads `vm_disk_free_bytes` and the available
  inodes (ADR-0008 §1.3 e; its own `os.statvfs`: `f_bavail × f_frsize`, and `f_favail` against `f_files`, **of the
  projects-volume mount `/srv/dsa/projects`**, which the local volume driver keeps under Docker's data root, rather than of
  sandboxd's `read_only` root, whose reading ADR-0008 line 1824 leaves unverified; Revision 6, an ADR-0008 §1.3 e
  amendment listed in M4b §14 that landed in ADR-0008, 2026-11-09, A6) and, for each
  project with a live kernel, the total apparent size and the entry count (files, directories and links alike) of
  `<project>/work` in its own mount, **relative to descriptors**: each directory is opened with `os.open(name, O_RDONLY |
  O_DIRECTORY | O_NOFOLLOW, dir_fd=parent)` and listed with `os.scandir(fd)`, as §3.7's collect opens paths, so path length
  never matters, and no symlink is followed. **The walk stops as soon as the project
  exceeds either quota**, so it visits at most `DSA_SANDBOX_WORK_QUOTA_FILES + 1` entries, and **it runs in a worker thread
  (`asyncio.to_thread`), never on the aiohttp event loop**, one walk at a time; M4-1 records its time at the quota.
  - **Fail closed** (Revision 6): `os.walk` and `os.fwalk` skip a directory they cannot open or list unless `onerror`
    raises (CPython 3.12's `os.py`), so the walk is sandboxd's own. Any `OSError` on an entry, such as `EACCES` from a
    directory a cell `chmod`ed to `0300` (sandboxd and the kernels share uid 10001 with every capability dropped, so
    sandboxd cannot list it), `ELOOP` from a directory swapped for a symlink, or `EMFILE`, and any directory deeper than
    `WALK_MAX_DEPTH` (a constant, 128; the walk holds one descriptor per level), counts the project as over quota, with
    the action below. The one exception is `ENOENT` for an entry deleted while the walk runs, which is not counted. The
    kernel can `chmod` the directory back and delete its files.
  - **Classifying an entry** (Revision 7): each entry is classified from `DirEntry.is_dir(follow_symlinks=False)` (whose
    default follows symlinks) or `lstat` relative to its parent's descriptor. A symlink counts as one entry with its
    `lstat` size and is never opened or followed; only an entry that `d_type` or `lstat` showed as a directory is opened,
    and only its `ELOOP` (a directory swapped for a symlink between the listing and the open) counts as over quota.
  - Free space below `DSA_SANDBOX_DISK_FLOOR_GIB`, or `f_favail` below `DSA_SANDBOX_INODE_FLOOR_PCT` percent of `f_files`:
    every running cell is interrupted, and creates and executes answer `409 disk_low` until it recovers. **On each pass
    below either floor** (Revision 7) sandboxd also kills (Ending a kernel, above) every kernel with no execute in flight,
    since a process a cell left behind (a `setsid` child) can write between executes, and every kernel whose execute is
    still running one watcher pass after its interrupt, which answers `lost`, as at the deadline. Kernels are caches: the
    next execute answers `404`, and the next create, once the floor clears, starts a fresh session (`kernel_recreated`).
  - A project's work tree above `DSA_SANDBOX_WORK_QUOTA_BYTES` or `DSA_SANDBOX_WORK_QUOTA_FILES` entries: that project's
    running cell is interrupted; with no execute in flight (a write between executes), its kernel is stopped. Its next
    execute still runs, so a cell can delete files; a cell that writes again is interrupted again.
  - An interrupted cell answers `status: interrupted` with `error.ename` `DiskQuotaExceeded` or `DiskLow`, which M4b shows the
    model as a repairable error. `Health` reports the quota and every live project's usage (§7).
- **Kernels during a wait** keep their container (ADR-0008 §1.3 d). If one is reaped, evicted or stopped (`project_busy`,
  the disk watcher, `host_unpatched`) while an attempt waits, sandboxd no longer holds its `kernel_id`: an execute sent to it
  answers `404` (unless its key was accepted before, which answers as above), and the attempt's next tool call recreates the kernel through its `sandbox.kernel` call (M4b §5.2), whose
  first execute starts a fresh session (`kernel_seq` 0), which M4b turns into the named degradation `kernel_recreated`.
- **OOM:** sandboxd subscribes to the Engine's container `oom` events and sets `oom_killed` and `oom_cause` as ADR-0008
  §1.3 b defines them. A container that an OOM kill stopped becomes `lost` and is removed. The next create starts a new one.

### 3.5 Restart

M4a-D7. At startup, before it serves, sandboxd stops and removes every container labelled `dsa.kernel=1` and
`dsa.stack=<DSA_STACK>`, and removes the networks labelled `dsa.stack=<DSA_STACK>` with a `dsa.project` label, after
disconnecting itself. Nothing of another stack is touched. The pre-start state is logged by container name only, never by
environment.

### 3.6 Egress (M4-4; cut line)

- `EgressGrantRequest {allow_hosts: [host, …], ttl_s, gate_id, run_id, step_id, attempt, data_policy}`. Hosts are DNS names
  (`^[a-z0-9.-]{1,253}$`, at least one dot, no IP literal, no wildcard). `ttl_s` is at most `DSA_EGRESS_MAX_TTL_S`.
  `data_policy == "local_only"` gives `409 egress_local_only` (M4a-D12). sandboxd trusts the orchestrator's assertion that
  `gate_id` is an approved `approve_l2` gate: it has no database (M4a-D2), and the M4b-side caller checks the gate.
- A grant connects `egress` (Squid, pinned per §5's rule) to `<stack>_sbx_<project>` and loads an allow-list scoped to that
  project network's subnet: `CONNECT` to the granted hosts on port 443 only. Anything else is denied and logged.
- **Rule order** (the `egress` image's fixed `squid.conf` plus one generated include per granted project, M4-4). A `dst` ACL
  is slow: it resolves the requested name (Squid's `acl` documentation, §15). So every request for a name that is not
  granted is denied by fast ACLs first, and only a granted name is ever resolved; otherwise any `CONNECT` would send a
  kernel-chosen name to `DSA_EGRESS_DNS` and on to that name's authoritative server, a DNS channel past the allow-list:
  ```text
  # 1. fast denials, no lookup: anything but CONNECT to 443, and any request whose host is not granted to its source subnet
  http_access deny !CONNECT
  http_access deny !port_443
  include /etc/squid/grants/*.conf          # per project p: acl sbx_<p> src <subnet>; acl granted_<p> dstdomain -n <hosts>
                                            #                http_access deny sbx_<p> !granted_<p>
  http_access deny !sbx_granted             # sbx_granted: the union of the live grants' src subnets (empty: matches nothing)
  # 2. the destination guard, reached only by a granted name from its own project
  acl to_blocked dst 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16
  acl to_blocked dst 224.0.0.0/4 ::/128 ::1 ::ffff:0:0/96 fc00::/7 fe80::/10
  http_access deny CONNECT to_blocked
  # 3. allow, then deny the rest
  http_access allow CONNECT port_443 sbx_granted
  http_access deny all
  dns_nameservers <DSA_EGRESS_DNS>          # fixed upstream resolvers, never the project network's or Docker's embedded DNS
  ```
  `dstdomain -n` matches the name as sent and never does the reverse lookup it otherwise tries for an IP-literal request.
  So a granted name that resolves to an internal address (a hostile DNS answer or rebinding) is never connected, and a name
  that is not granted is never resolved. **The order and the fast/slow split are the contract; the loading mechanism is
  M4-4's** (a globbed `include`, or one regenerated file reloaded with `squid -k reconfigure`), checked against the pinned
  release, which this file has not read for `include` globbing or an empty `src` ACL.
  **Rebinding is not assumed away.** Fixed resolvers stop a hostile recursive resolver, not a hostile authoritative server
  that answers per query with TTL 0, and they forward such answers faithfully. Whether Squid's `dst` check and its connect
  read one resolution is **unverified** (§15). M4-4 reads the pinned release's source or documentation for it and records
  the finding in its notes, adding whatever configuration forces one resolution if it is not the default; the pass condition
  either way is A7's rebinding row. **Until that row passes, S3 counts as closed for the static case only: M4-4 is not done,
  egress stays cut (M4a-D12), and no L2 kernel tool may be declared.**
- Revocation happens on `DELETE`, at TTL, and at sandboxd startup (§3.5): the ACL entry is dropped, and `egress` is
  disconnected once the project holds no live grant. The log (`EgressLogLine {ts, host, method, status, bytes}`, one line per
  request, from Squid's access log) is returned by `DELETE`, at most `DSA_EGRESS_LOG_LINES` lines plus a `truncated` count.
  At TTL it is kept until the next `DELETE` of that grant, or until a sandboxd restart, which logs it.
- With no `egress` service configured, every grant answers `409 egress_unavailable`.

### 3.7 Staging and collection

- **Stage:** the M4b tool stages a step's inputs before its first execute. Only sha256s the caller names are copied, so a
  project's `/data/in` holds only artifacts that some run of that project used.
- **Collect is part of the execute** (no separate route). `ExecuteRequest.collect` names up to 16 items `{path,
  max_bytes}`, each relative to the session's `out_dir` (§4.2). When the agent's answer has status `ok`, sandboxd reads every
  item **after the agent answers and before the kernel's FIFO dequeues the next execute**, so no other session's cell runs
  between the cell's write and the read; with any other status each item answers `not_run`. The results go into
  `ExecuteResponse.collected` and so into the stored body, and a deduplicated repeat gets the same hashes without reading
  `/work` again (§3.4). **Only the current session's files can be collected:** each session has its own `out_dir`, created
  exclusively by its setup cell (§4.2), and a project's container runs one session at a time (M4a-D3), so a file in it was
  written by this session's cells. A cell of another run of the project can write only into an `out_dir` whose session has
  ended, which no later execute collects from, or plant a path ahead of time (the `out_dir` itself, or a symlink or a file
as any component of `out_root`, Revision 6), which makes the setup cell fail the session
  (`KernelIsolationError`, a named failure, never a forged collect).
- Each item reads `<project>/work/<out_dir below /work>/<path>`, where `path` is relative, normalised and has no `..`
  component, and names a regular file of at most `min(max_bytes, DSA_SANDBOX_COLLECT_MAX_BYTES)`. **Resolution uses file
  descriptors only**, because kernel code can swap a path component for a symlink between a check and an open:
  - open `<project>/work` once with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`, and `fstat` it for its `st_dev`;
  - open each directory component with `os.open(part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=parent)`;
  - open the leaf with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`; `os.fstat(fd)` must show `S_ISREG` and the root's `st_dev`;
  - check the size and read the bytes from that descriptor only.
  A symlink anywhere answers `outside_work`. The bytes go to the CAS through `LocalCas.put_bytes`, which checks the hash, and
  the sha256 is returned. **Items are read and stored one at a time, under one collect lock for the whole process**
  (Revision 7): `put_bytes` takes the whole file as `bytes`, so sandboxd holds at most one item's bytes at once, whatever
  the number of kernels collecting, and §3.4's memory sum counts one `DSA_SANDBOX_COLLECT_MAX_BYTES`. Errors are per item:
  `not_found`, `not_regular`, `too_large`, `outside_work`, `unreadable`, `not_run`. **The mapping is fixed** (Revision 7):
  `ENOENT` or `ENOTDIR` on any open answers `not_found`; `ELOOP`, an absolute `path` or one with a `..` component (which
  M4b's `Collect.path` already refuses) answers `outside_work`; any other `OSError` on the item's opens, `fstat`, read or
  CAS store (`EACCES` from a file or directory a cell `chmod`ed, since sandboxd shares the kernels' uid, `EIO`, `EMFILE`,
  `ENOSPC`) answers `unreadable`, logged with its errno name only. Collection never raises out of the execute: the
  response, `collected` included, is stored and deduplicated as usual (§3.4). sandboxd mounts
  `dsa_cas` read-write for staging and collection. No kernel mounts it (M4a-D4).

## 4. The kernel agent (Frozen; `src/ds_agents/kernel_agent/`; M4-2)

### 4.1 Process

`python -I -m kernel_agent` (the container's `Cmd`, §3.2; working directory `/`) in every kernel image, listening on port
8800 inside the container (never published), with bearer `KERNEL_TOKEN`. Standalone and isolated (M4a-D9). `-I` makes the
agent ignore `PYTHON*` variables and leave the current directory off `sys.path`; it passes its environment, with
`PYTHONHASHSEED` and **without `KERNEL_TOKEN`**, to the kernels it starts. **Self-protection** (M4a-D10): the agent is PID 1
(§3.2), reaps every child (`waitpid(-1, WNOHANG)` in a reaper thread; its `SIGCHLD` handler only sets a wake-up, through
`signal.set_wakeup_fd` and a Python handler that takes no lock, so a flood of `SIGCHLD`s costs nothing; Revision 16), and calls `prctl(PR_SET_DUMPABLE, 0)` through
`ctypes` before it serves. **Before it serves it sets every catchable signal except `SIGCHLD` to `SIG_IGN`** (every number
in `signal.valid_signals()` but `SIGKILL`, `SIGSTOP` and `SIGCHLD`; `SIGINT`, `SIGTERM`, `SIGHUP`, `SIGQUIT`, `SIGUSR1` and
`SIGUSR2` among them), because a namespace member can deliver to PID 1 exactly the signals it handles, and CPython handles
`SIGINT` from start-up. sandboxd still ends a kernel at once: it kills it with `SIGKILL`, which comes from the parent
namespace, never with a Docker `stop`, whose `SIGTERM` the agent ignores (§3.4, Ending a kernel). Ignored dispositions are
inherited across `exec`, so the kernels the agent starts must still be interruptible: M4-2 picks the mechanism (ipykernel
installs its own `SIGINT` handler around an execute, which the `-m kernel` interrupt test proves, or the launcher resets the
dispositions in the child). **Sessions** (M4a-D3): one `jupyter_client` `KernelManager` and client per
`session`, started on its first execute with working directory `/` (the read-only root; the setup cell moves to `/work`,
§4.2) and the argv `["python", "-P", "-s", "-m",
"ipykernel_launcher", "-f", "{connection_file}"]` (M4a-D9: `-P` keeps `/work` off the `-m` prepend and `-s` keeps the user
site under `HOME=/tmp` off `sys.path`, while `PYTHONHASHSEED` is still honoured). **The agent builds the kernel's spec
(this argv, language `python`) in code and hands it to the manager; it never looks a kernelspec up by name**, so no
`kernel.json` on any search path is read; M4-2 picks the `jupyter_client` 8 mechanism that does this and tests that no lookup
happens. **A kernel's stdout and stderr are `DEVNULL`** (Revision 7): `jupyter_client`'s `launch_kernel` passes them to
`Popen` unchanged on Linux, so by default a kernel inherits the agent's and a cell writing to the original descriptor
(`sys.__stdout__`, or one a subprocess inherits) would write into the container log; M4-2 passes `stdout` and `stderr`
through the manager's start call and tests it. The agent itself logs only fixed-format lines (session and execute events,
never cell text). **Before it starts a session and after it ends one**, the agent runs `os.kill(-1, SIGKILL)` (every process it
may signal except itself), reaps until `/proc` lists no process but its own, then removes every entry under `/tmp` and
recreates `JUPYTER_RUNTIME_DIR` and `MPLCONFIGDIR`. A shutdown alone does not end a process a cell started with `setsid`
or `start_new_session` (it leaves the kernel's process group), and such a process could rewrite an output under `/work/out`
before collection, or read the next session's connection file. With one session per container (M4a-D3) and one container
per project, nothing else lives there: no process and nothing a cell wrote to `/tmp` survives into another session. At most one live session. An execute for another
session shuts the current one down first. A session idle for `session_idle_s` is shut down. Messaging protocol 5.4,
`jupyter_client` 8.10.0, `ipykernel` 7.4.0, `nbformat` 5.11.1 (PyPI and `jupyter_client`'s `_version.py`, read 2026-11-08;
the image lockfile is the truth).

### 4.2 Routes

| Route | Body → answer |
|---|---|
| `POST /execute` | `AgentExecute {session, cell_id, code, timeout_s, seed, inputs: [[name, sha256]], out_root, mask_pii, show: ShowLimits, run_id, step_id, attempt, image_digest, session_idle_s, output_bytes, image_bytes, result_bytes}` → `AgentResult` (§7); `out_root` is `/work/out/<boot_id>/<run_id>/<step_id>/<attempt>`, where `boot_id` is 16 hex that sandboxd draws once at start (`secrets.token_hex(8)`; not a secret), so a session after a sandboxd restart never meets an `out_dir` that a session of an earlier process created (Revision 6) |
| `POST /interrupt` | `{session}` → `{interrupted}` |
| `GET /status` | → `{session: {session, idle_s, busy} \| null, cgroup_ok: bool}` |

- **A session's first execute** (`AgentResult.started`) runs a generated **setup cell** before the caller's cell. Its source
  is returned as `AgentResult.setup_code`, and M4b puts it in the authoritative notebook (M4b §6.1). The setup cell:
  - first checks `sys.modules`: a module whose `__file__` lies under `/work` or `/tmp` makes the agent end the session and
    answer `status: "error"` with `error.ename` `KernelIsolationError` (no caller code runs); then removes `''`, `/work` and
    every entry under `/work` or `/tmp` from `sys.path` (ipykernel's own path handling is unverified, so the cell does not
    rely on it), imports `dsa_kernel`, `dsa_kernel.show` and `dsa_kernel.pii`, and only then calls `os.chdir("/work")`, before
    any caller code. It does not import `dsa_kernel.profile`, which is M4b's (M4-7p): the profiler's fixed cell imports it, and it
    resolves through the already-imported package's path in site-packages, never `/work`;
  - sets `DSA_SEED = <seed>`, seeds `random` and, when importable, `numpy.random`, and binds
    `DSA_RNG = numpy.random.default_rng(DSA_SEED)` when NumPy is importable (M4a-D15);
  - sets `dsa_kernel.show`'s limits from `show` (§6.2);
  - sets `DSA_INPUTS = {name: Path("/data/in/<sha256>")}` and `DSA_OUT = Path(out_dir)`, and creates `out_dir`
    **exclusively, following no link** (Revision 6): from `os.open("/work", O_RDONLY | O_DIRECTORY | O_NOFOLLOW)`, for each
    component of `out_root` below `/work` it calls `os.mkdir(part, dir_fd=parent)` (an existing one is kept) and then
    `os.open(part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=parent)`, then `os.mkdir(<cell_id>, dir_fd=<out_root's
    descriptor>)` with no `exist_ok`. **Any `OSError` while making or opening `out_root`'s components or `out_dir`**
    (Revision 7) ends the session with `error.ename` `KernelIsolationError` before any caller code runs: a component that
    is a symlink or not a directory (`ELOOP`, `ENOTDIR`), an `out_dir` that already exists (`EEXIST`), a component
    planted with mode `0500` (`EACCES` on the next `os.mkdir`), each planted ahead of time by another run's cell, or any
    other errno. `os.makedirs(..., exist_ok=True)` is never used: it accepts a
    symlinked component, because it tests `path.isdir` (CPython 3.12's `os.py`).
  It is a pure function of (seed, inputs, out_dir, show), `kernel_agent.setup.setup_code`, so it re-executes the same way and
  sandboxd recomputes it (§3.4). **`out_dir` is per session:** `<out_root>/<cell_id of the execute that started the
  session>`, so a recreated session of the same attempt (`kernel_recreated`) gets a new, empty `out_dir`, and only the live
  session's files can be collected (§3.7). Files of an earlier session stay under `/work` but are never collected.
- **Timeout:** at `timeout_s` the agent interrupts the session's kernel. After `DSA_SANDBOX_TIMEOUT_GRACE_S` it shuts the
  process down, and the session ends (status `timeout`; the next execute starts a fresh session).
- **Outputs:** nbformat v4 output dicts (`stream`, `display_data`, `execute_result`, `error`). Each text payload is cut to
  `output_bytes`, with a marker, and the full text is written to `<out_dir>/cell_<cell_id>.txt`. `image/png` is kept as data
  (M4b collects figures by path, and the filter never shows images as text) when it is at most `DSA_SANDBOX_IMAGE_BYTES`;
  a larger one becomes the text `[figure over image_bytes: written to cell_<cell_id>_<n>.png]` and its bytes go to `out_dir`.
  **The whole result is bounded:** the agent adds outputs in order while their JSON size stays within
  `DSA_SANDBOX_RESULT_BYTES` (both are sent in `AgentExecute`); past it, it adds one `stream` output
  `[outputs over result_bytes: the rest is in cell_<cell_id>.txt]` and appends the rest's text there. The bound counts every
  output, so the number of outputs is bounded too.
- **Measurements:** ADR-0008 §1.3 b's agent fields: `mem_peak`, `mem_need_peak`, `mem_need_start`, `agent_duration_ms`, and
  the `memory.events` readings before and after. Sampling is every 100 ms, from `/sys/fs/cgroup` (`CgroupnsMode=private`).
  With one session per container (M4a-D3), the cgroup holds that session alone. `kernel_seq` is sandboxd's (§3.4).
- **Notebook (a convenience copy):** cell and outputs are appended to `/work/notebooks/<run_id>/<step_id>.ipynb`, with cell
  metadata `{step_id, attempt, cell_id, seed, image_digest, agent_duration_ms}`. **The authoritative notebook is M4b's**,
  built from the journal (M4b §6.1). This file is never read back by the platform.

### 4.3 PII masking and aggregate checks (M4a-D10)

With `mask_pii`, every `stream` text, every `text/*` payload of a `display_data` or `execute_result` bundle (`text/plain`,
`text/html`, `text/markdown`, `text/latex` and any other), and `error` `ename`, `evalue` and traceback go through
`dsa_kernel.pii.mask` before the answer is built. Every other MIME key except `image/png` and
`application/vnd.dsa.aggregate+json` (`application/json`, any `application/*` or custom key a cell chose) is removed from the
bundle, so no unmasked payload reaches sandboxd or the journal. `mask` replaces each span `dsa_kernel.pii.scan` finds with
`<ENTITY_TYPE>`. An `application/vnd.dsa.aggregate+json` payload, from `show` or hand-built, is checked against
`aggregate_ok(payload, show)` (§6.2), the same pure rule the filter applies. A payload that fails it is replaced by
`{"withheld": "aggregate_shape"}`; in one that passes, a string value that `scan` flags is replaced by `<ENTITY_TYPE>`.
**Revision 17:** `show` here is the request's (`AgentExecute.show`, sandboxd's copy of the orchestrator's limits, `max_n`
included), never the kernel's: a cell that calls `dsa_kernel.show.set_limits(...)` itself, or hand-builds a bundle, changes
what `show` lets it display, not what this check passes.

## 5. Images (Frozen; M4-3)

- `images/ds-py/Dockerfile`, `requirements.in` and `requirements.lock` (`uv pip compile --generate-hashes`; install with
  `--require-hashes`). The base is the `python:3.12-slim-bookworm` digest that `images/core/Dockerfile` pins. Two stages; the
  runtime stage has no compiler, `curl`, `wget`, `git`, `ssh` or package manager cache. The user is 10001. Its `CMD` equals
  §3.2's `Cmd`. It contains the kernel agent (from `src/ds_agents/kernel_agent/`) and `dsa_kernel` (from
  `images/ds-py/dsa_kernel/`).
- Packages: the TRD's `ds-py` list, in full (M4-3 runs before M4-7c writes the cookbooks, so a subset cannot be checked
  against their imports). The
  presidio NLP model is installed **at build**, from a hashed wheel, and named in `dsa_kernel.pii`'s configuration. Presidio's
  default engine downloads `en_core_web_lg` at runtime when it is missing (`spacy_nlp_engine.py`, §15). In a kernel with no
  egress that download must never be attempted, and a test patches `spacy.cli.download` to raise.
- **The build context is the repository root** (the image needs `src/ds_agents/kernel_agent/`), with `-f
  images/<name>/Dockerfile`. Its ignore file is `images/<name>/Dockerfile.dockerignore`, BuildKit's per-Dockerfile ignore
  file, which takes precedence over the root `.dockerignore` (Docker's build-context page, §15). So `dsa/core`'s root file
  never governs `ds-py`'s context, and an edit to it for core changes nothing here.
- **`dsa images build <name>`** (`cli_images.py`, host only, M4a-D6) runs `docker build -f images/<name>/Dockerfile .` from the
  repository root, tags it
  `dsa/<name>:<lock sha256[:12]>`, labels it `dsa.image=<name>`, reads its id with `docker image inspect`, and writes the pin
  file atomically (a temporary file and `os.replace`). The new build becomes `current` and is appended to `allowed` (once per
  id); no entry is ever removed:

  ```json
  {"schema_v": 1, "images": {"ds-py": {
     "current": {"id": "sha256:<64 hex>", "tag": "dsa/ds-py:<12 hex>", "lock_sha256": "<64 hex>",
                 "dockerfile_sha256": "<64 hex>", "built_at": "<ISO UTC, host clock, display only>", "build_s": <float>,
                 "profiler_version": "<x.y.z>" | null},
     "allowed": [{"id": "sha256:<64 hex>", "tag": "…", "lock_sha256": "…", "built_at": "…",
                  "profiler_version": "<x.y.z>" | null}, …]}}}
  ```

  `current.id` is always in `allowed`. **`profiler_version`** is read by the CLI from the build context, never by importing
  it: the first match of `^__version__ = "(\d+\.\d+\.\d+)"$` in `images/<name>/dsa_kernel/profile.py`, or null when that
  file or line is absent (an image built before M4-7p). M4b's profiler tool compares a profile's `profiler` with the entry
  of the step's pinned id, never with a constant, so a run pinned before a rebuild keeps profiling on its own image (M4a-D5,
  M4b §7). The schema is `contracts/schemas/images.v1.json`. The file lives at
  `Paths.images / "images.v1.json"`. The host view is `<home>/runtime/images`; the container view is `/srv/dsa/images`,
  mounted read-only into sandboxd and the orchestrator as a directory (ADR-0008 §1.3 f: a file mount can show stale content).
  sandboxd re-reads it on each create. The CLI never removes an older image: a replay needs it.
- The `egress` image (M4-4): Squid, pinned by digest, with §3.6's fixed configuration. The release must be at least 14 days
  old when pinned (L-02's rule), and M4-4's notes record the digest and the check. Candidates on 2026-11-08 were
  `ubuntu/squid:6.6-24.04_edge`, last pushed 2026-05-07, and upstream Squid 7.8, released 2026-10-30 and too new under that rule.

## 6. The data-policy filter and the kernel helpers (Frozen; M4-6)

### 6.1 `src/ds_agents/policy/data_policy.py`

```python
class DataPolicyFilter:                       # implements engine.runtime.EgressFilter (M3b §6.1, Revision 4)
    def __init__(self, rules: FilterSettings = FILTER_V1) -> None: ...
    def filter_text(self, text: str, *, data_policy: DataPolicy, source: str, show: ShowLimits | None = None) -> str: ...
        # Revision 17: `show` is the step attempt's limits (the runtime's); only its max_n is read, under redacted, and a
        # null show (or max_n) there withholds every aggregate (fail closed)

@dataclass(frozen=True)
class FilterSettings:                         # a versioned constant, never a live setting (M4a-D20)
    version: int
    cloud_ok_rows: int                        # TRD: sample rows <= 20 (per result, §13.7)
    cloud_ok_chars: int                       # characters of non-aggregate text per result under cloud_ok
    line_chars: int                           # each line under cloud_ok
    cell_chars: int                           # TRD: values cut to 64 chars
    small_cell_n: int                         # TRD: n >= 10 per cell under redacted
    show_max_rows: int                        # rows of one aggregate table; under redacted also the aggregate rows per result
    redacted_enames: frozenset[str]           # the only exception names shown under redacted (§6.3)

ENAME = r"^[A-Za-z_][A-Za-z0-9_.]{0,63}$"     # an ename that fails it is shown as <ename withheld>, under cloud_ok and redacted

FILTER_V1 = FilterSettings(version=1, cloud_ok_rows=20, cloud_ok_chars=4000, line_chars=512, cell_chars=64,
                           small_cell_n=10, show_max_rows=50,
                           redacted_enames=frozenset(PY312_BUILTIN_EXCEPTIONS | {"DiskQuotaExceeded", "DiskLow",
                                                     "KernelIsolationError",
                                                     "LinAlgError", "ParserError", "EmptyDataError", "MergeError"}))
    # the platform's synthetic names: DiskQuotaExceeded and DiskLow (sandboxd, §3.4), KernelIsolationError (the agent, §4.2)
    # PY312_BUILTIN_EXCEPTIONS: the names of CPython 3.12's builtin exception classes, written out as a literal in
    # data_policy.py (never computed from the running interpreter, so the set is the version's, not the host's)

def show_limits(data_policy: DataPolicy, rules: FilterSettings = FILTER_V1, *, max_n: int | None) -> ShowLimits: ...
    # small_cell_n: rules.small_cell_n under redacted, 0 under cloud_ok and local_only (TRD: small cells shown);
    # cell_chars and max_rows from rules; max_n as given under redacted, null under cloud_ok and local_only (Revision 17).
    # M4b sends the step attempt's limits in every execute.
PROFILED_KINDS = frozenset({"dataset.tabular", "table.parquet"})   # the kinds profiler.profile reads (Revision 17)
def unit_bound(profiles: Sequence[DataProfile | Json], staged: Sequence[tuple[ArtifactKind, Sha256Str]],
               rules: FilterSettings = FILTER_V1) -> int: ...       # Revision 17, pure; staged is (kind, sha256) per input
def blind_cause(profiles, staged, rules=FILTER_V1) -> Literal["small_data", "unprofiled_input", "no_profiled_input"] | None: ...
def aggregate_ok(payload: Json, limits: ShowLimits) -> bool: ...   # §6.2's shape rule; also vendored into dsa_kernel
def scrub_values(line: str) -> str: ...
    # every quoted literal ('…' or "…") and every number of 4 or more characters becomes <value>
RULES: dict[str, Rule]                        # by source prefix; §6.3
```

Pure, deterministic and total. Secrets are scrubbed (`redact.scrub`) after every rule, under every policy. An unknown
`source` returns `[withheld: egress_rule_missing:<source>]` (M4a-D11). `local_only` returns the scrubbed text for every source of
§6.3's table (an unknown source is withheld under every policy) with no other exception: block parsing, the `ENAME` rule and the client-failure rule of §6.3 apply under `cloud_ok` and `redacted`
only, since under `local_only` the facade refuses every non-local engine (L-34).
`aggregate_ok` exists twice, in `policy/data_policy.py` and `images/ds-py/dsa_kernel/show.py` (the agent cannot import
`ds_agents`, M4a-D9); a test runs both on one table of cases.

### 6.2 In-kernel helpers (`images/ds-py/dsa_kernel/`)

- `pii.scan(obj, *, sample_rows) -> list[{column | None, entity_type, count}]`: presidio over text, a Series or a DataFrame's
  string columns (a sample of `sample_rows` rows). It returns entity types and counts, **never a value**. **presidio is
  imported lazily**, on the first `scan` or `mask`, through one module-level engine factory `pii._engine()`; the hermetic
  suite replaces it with a deterministic fake (`tests/policy/fake_pii.py`: regular expressions for the planted email, phone
  number and name, returning presidio's entity types), so the default suite imports neither presidio nor spaCy and
  downloads nothing (§10). Real presidio runs only in the image: A11 (§12).
- `pii.mask(text) -> str`: §4.3.
- `col(df, name) -> Series` (in `dsa_kernel/__init__.py`): `df[name]` when `name` is a column; otherwise, when `name` is
  `col_<8 hex>`, the column whose `sha256(name)[:8]` matches (the `redacted` profile's alias, §6.3), else `KeyError`. The real
  name never leaves the kernel, so a `redacted` analysis can group by a flagged column it only knows by its alias.
- `show(values, *, title="", n=None)`: displays one `application/vnd.dsa.aggregate+json` bundle `{"title", "values", "n"}`.
  `values` is a table whose every row carries an integer count column `n`, or a scalar or a flat mapping of scalars given
  with `n=` (the number of rows it summarises). Limits are the execute's `ShowLimits` (set by the setup cell):
  - table rows with `n < small_cell_n` are replaced by `"<{small_cell_n}"`; at most `max_rows` rows;
  - a scalar or mapping with `n < small_cell_n`, or without `n` while `small_cell_n > 0`, raises `TypeError`;
  - each string is cut to `cell_chars`;
  - **Revision 17**, when `small_cell_n > 0`: an `n` above `max_n` (a scalar's, a mapping's or a table row's, which never
    becomes a marker) raises `TypeError("show: n exceeds the data's rows")`, and with `max_n` null or below `small_cell_n`
    every call raises `TypeError("show: under redacted this step's data has fewer than small_cell_n units; nothing is
    shown")`.
  Anything else raises `TypeError` in the cell, so a misuse is a visible error, never a silent leak. `show` is a convenience,
  not a boundary (Revision 17): a cell can hand-build a bundle or call `set_limits` itself; the kernel agent checks every
  bundle against the request's `show` (§4.3) and the filter again against the runtime's limits (§6.3).
- `aggregate_ok(payload, limits)`: true exactly when the payload is `{"title": str ≤ cell_chars, "values": …, "n": int |
  null}` where `values` is a scalar or a flat mapping of scalars with `n ≥ small_cell_n` (or `small_cell_n == 0`), or a list
  of at most `max_rows` flat mappings each with an integer `n ≥ small_cell_n` or the suppression marker; and every string is
  at most `cell_chars`. `n` is the cell's own claim (§13.8). **Revision 17:** when `small_cell_n > 0`, a `max_n` that is
  null, absent or below `small_cell_n` refuses every payload, suppression-marker tables included; otherwise every `n` (the
  payload's, a scalar's or mapping's, and every table row's) satisfies `small_cell_n ≤ n ≤ max_n`. `small_cell_n == 0`:
  unchanged. Both copies hold the same rule and a test runs both on one case table.

### 6.3 Rules by source (`text` is what the tool produced, already masked in the kernel when `mask_pii`)

**Kernel blocks** (under `cloud_ok` and `redacted`; `local_only` passes the text, §6.1). For `sandbox.exec` the filter
first parses `text` as M4b §5.2's block format: every body escaped, every `<output>` carrying `chars` equal to its escaped
body's length. Text that does not parse exactly becomes `[withheld: malformed_blocks]`. **Error blocks.** Kernel code
controls an exception's `ename` (its class `__name__`, any string), its `evalue` and, through generated modules, its
traceback lines. An `ename` that does not fully match `ENAME` is shown as `<ename withheld>`. Under `cloud_ok`, `evalue` and
the kept traceback lines go through `scrub_values`, then the `cloud_ok` bounds below. Under `redacted`, the result's first
error block becomes `[error <ename>: message withheld]`, where `<ename>` is the `ename` when it is in `redacted_enames` and
`<ename withheld>` otherwise: no `evalue`, no traceback line and no length passes, because `scrub_values` removes only quoted
literals and long numbers, presidio only recognised entities, and `redact.scrub_text` only secrets. The model repairs from
the exception name and its own code.

**What the cell controls under `redacted`.** A count, a length, a size, a timing or a hash that a cell can set is a channel
that carries a row value as an integer, so under `redacted` the filter rebuilds the result from fields the cell cannot set,
in this order:
1. the header `<exec status="<status>" kernel_seq="<k>"/>` (`kernel_seq` is sandboxd's count; `count`, `duration_ms` and
   `mem_peak` are dropped: a cell can set IPython's `execution_count`, and it sets its own run time and memory);
2. each aggregate block that passes `aggregate_ok` and the per-result caps, in order;
3. the first error block, as above;
4. exactly one `[withheld: data_policy redacted; use dsa_kernel.show() for aggregates]` when any other block was dropped
   (non-aggregate text, a later error block, an aggregate that fails its shape or a cap), whatever their number;
5. per `collect` item, in order, `<written name="<name>"/>` or `<collect_failed name="<name>"/>` (M4b §5.2, Revision 6),
   with no `sha256` (a hash of a low-entropy value is that value to anyone who tries the candidates), no `size` and no
   failure `code`, so a cell's choice per item stays one bit (§13.8);
6. the `<note>` lines (fixed texts, pure functions of the call, M4b §5.2).
No marker under `redacted` carries a number. Under `cloud_ok` masked text passes anyway, so its markers keep their counts.

**Blind steps (Revision 17).** The runtime computes a step attempt's `ShowLimits` once, `show_limits(policy,
max_n=unit_bound(profiles, staged))`, from the `DataProfile`s bound to the step (its `profile.json` inputs) and the `(kind,
sha256)` of each input it stages, and passes the same limits to every execute (M4b §5.2) and to the filter (`show=`). Under
`redacted` a step whose `max_n < small_cell_n` (its data, or its smallest arm, complete pairs or non-null outcomes, has fewer
than `small_cell_n` units; a staged `dataset.tabular` or `table.parquet` input has no matching profile; or it stages no such input) runs **blind**: no
aggregate passes, the runtime records one named degradation, `service.degraded {service: "step_runtime", reason:
"redacted_small_data", detail: small_data | unprofiled_input | no_profiled_input}` (event and banner, M4b-D26), and its
contract message carries one fixed `# Data policy` paragraph saying the step is blind and to call no `dsa_kernel.show`. Only a
step granted `sandbox.exec*` (M3b-D11's predicate) is ever blind; a tool step sends its limits but records nothing. The
results go to `result.json` and the artifacts as usual, and the deliverable's numbers trace to them.

**Client failures** (under `cloud_ok` and `redacted`). When a `sandbox.exec` or `profiler.profile` call raises a client
error, the runtime filters its failure text with the same source (`runtime.py`, `_tool_failure_text` then
`peek_filtered`). A text that fully matches `^sandbox_error (<a SandboxError code>|unavailable|protocol)$` (§7) passes
unchanged; any other failure text of these sources is `[withheld: malformed_blocks]`. M4b's `skip` text for a refused
profile is exactly such a text (M4b §5.2).

| Source | `cloud_ok` | `redacted` |
|---|---|---|
| `sandbox.exec` | aggregate blocks pass when `aggregate_ok` holds, else `[withheld: aggregate_shape]`. The result as a whole, aggregates included: at most `cloud_ok_rows + 1` lines and `cloud_ok_chars` characters in total, where every row of an aggregate table counts as one line and its JSON body toward the characters; in other blocks each line is cut to `line_chars` and each whitespace-separated token to `cell_chars`. Blocks are counted in order; past the bound an aggregate becomes `[… withheld: data_policy cloud_ok]` and other text `[… n lines / m chars withheld: data_policy cloud_ok]` | aggregate blocks pass when `aggregate_ok` holds (with `small_cell_n`), else `[withheld: aggregate_shape]`. The result as a whole: at most `show_max_rows` aggregate rows (a scalar or mapping counts as one) and `cloud_ok_chars` characters of aggregate JSON, counted in order; past either bound an aggregate is dropped. The result is then rebuilt as above (header, passing aggregates, the first error as `[error <ename>: message withheld]`, one fixed marker for everything dropped, `<written name>` lines, notes) |
| `profiler.profile` (a `DataProfile`, M4b §7) | passes when it validates as `DataProfile`, else `[withheld: not_a_profile]` (the tool has already refused a profile whose `input`, `sha256`, `image_digest` or `profiler` differ from the values it sent, M4b §7, so no such text reaches the filter); then the labels of an arm column whose `pii` is not empty become `lab_<sha256(label)[:8]>` (a label is a data value, which §4.3 would mask in a cell's output) | as `cloud_ok`, then: `numeric` dropped for columns with `n_non_null < small_cell_n`; `min` and `max` set to null in every `numeric` (an extreme singles out one individual: the largest salary is someone's; the quartiles stay, since `numeric` is already dropped below `small_cell_n` values, and a quantile of at least that many values, even one equal to a record's value, does not say whose it is, the TRD's `n ≥ 10` small-cell rule that `show` applies to every aggregate); `arms.counts` kept whole (arm sizes are design facts, and nulling one below `small_cell_n` protects nothing, since `n_min` or `n_rows` minus the others gives it back, M4b §13.7); the name of a column whose `pii` is not empty becomes `col_<sha256(name)[:8]>`, here and in `outcome.column` and `arms.column` (its labels are already `lab_<…>`); in the wide form (M4b §7), an arm label that names a flagged column becomes that column's `col_<…>` alias; when the profile's smallest unit count (`_smallest_units`, the rule of `unit_bound`: the smallest non-empty arm and `n_min`, else the outcome's non-null values at most `n_rows`, else `n_rows`) is below `small_cell_n`, `outcome.min_expected_count` and `outcome.skew_severe` are null (the first is `n_min × min(p, 1 − p)`, the pooled outcome rate; the second a one-bit statistic of the outcome; each over fewer than `small_cell_n` units; Revision 17, widened by Revision 18) |
| `input:profile.json:<name>` (the runtime's preview of a profile input, M4b §4) | as `profiler.profile` | as `profiler.profile` |
| `input:<kind>:<name>`, any other kind | `[metadata only: <kind>]` (the contract message already lists name, alias and sha256; no bytes) | same |
| `artifact.read` | `[withheld: read data through sandbox.exec, where it is masked; profiles arrive in the contract message]` | same |
| anything else | `[withheld: egress_rule_missing:<source>]` | same |

The runtime calls `filter_text` only for `data_derived` tools (M3b §6.5) and for previews. A rule never adds content that was
not in `text`, other than its markers. A `profile.json` artifact can only come from `profiler.profile`'s fixed cell, because
`sandbox.exec` refuses to collect that kind (M4b §5.1), and that cell runs in a fresh session whose `dsa_kernel` comes from the
read-only image, never from a writable directory, and in which no startup file, profile config or kernelspec from a writable
directory has run (M4a-D9, §3.2, §4.1, §4.2). **The profiler's execute writes and collects `profile.json` in one execute**
(`ExecuteRequest.collect`, §3.7): sandboxd reads it after the agent answers and before the kernel's FIFO dequeues the next
execute, which may be another run's session on the same project (M4a-D3), and a deduplicated re-issue gets the stored hash
without reading `/work` again (§3.4). The file lies in that session's own `out_dir`, created exclusively by its setup cell
(§4.2), and the agent killed every process of the previous session before this one started (§4.1), so no other cell can
have written it. The same holds for every file `sandbox.exec` collects, `result.json` included. The profile's free-text fields are bounded besides (M4b §7: `dtype` a closed family, `media_type` and
`profiler` by pattern, at most `PROFILE_MAX_COLUMNS` columns), so even a forged profile carries a bounded amount.

## 7. Models (Frozen; `src/ds_agents/sandboxd/contract.py`; W0a)

Pydantic v2, `Frozen` (`extra="forbid"`), each with a JSON Schema under `contracts/schemas/` and a golden fixture
(ADR-0007). sandboxd, its tests and M4b's tool import these. The kernel agent does not (M4a-D9): its `AgentResult` is checked
by sandboxd against the same module.

```python
Profile = Literal["small", "medium", "large", "gpu"]
PROFILES: Mapping[Profile, ProfileSpec]          # ADR-0008 §1.3 a; profiles.v1.json
Language = Literal["py"]                         # "r" arrives with ds-r (M9); anything else is 422

class KernelCreate(Frozen):                      # sandbox_kernel_create.v1.json
    project: ProjectIdStr
    language: Language
    image: NameStr                               # "ds-py"
    image_digest: ImageDigestStr                 # must be in the pin file's `allowed` for `image` (M4a-D5)
    profile: Profile = "small"

class KernelState(Frozen):                       # sandbox_kernel_state.v1.json
    kernel_id: str                               # "<stack>-k-<project>-<language>-<image id hex[:12]>"; the container name
    state: Literal["queued", "starting", "ready", "busy", "stopped", "lost"]
    queue_reason: Literal["sandbox_budget", "host_commit", "host_unknown", "gpu", "project_busy"] | None = None   # M4a-D3
    profile: Profile
    image_digest: ImageDigestStr
    mem_used: NonNegInt | None = None            # bytes (ADR-0008 row 13)
    mem_limit: NonNegInt | None = None           # bytes
    idle_s: NonNegFloat | None = None
    sessions: Annotated[int, Field(ge=0, le=1)] = 0

class SandboxError(Frozen):                      # sandbox_error.v1.json: every non-2xx body
    code: Literal["profile_exceeds_budget", "profile_unavailable", "image_not_allowed", "kernel_not_ready", "disk_low",
                  "network_not_isolated", "host_unpatched", "egress_unavailable", "egress_local_only", "not_implemented",
                  "not_found", "bad_request"]
    message: Annotated[str, Field(max_length=300)]
    detail: dict[str, Json] = {}                 # profile_exceeds_budget: {profile, mem_bytes, budget_bytes}

class ShowLimits(Frozen):                        # sandbox_show_limits.v1.json; M4b fills it with show_limits() (§6.1)
    small_cell_n: NonNegInt
    cell_chars: PosInt
    max_rows: PosInt
    max_n: NonNegInt | None                      # Revision 17: the step's unit bound; null only when small_cell_n == 0

class ExecuteRequest(Frozen):                    # sandbox_execute_request.v1.json
    session: Annotated[str, Field(pattern=r"^run_[0-9A-HJKMNP-TV-Z]{26}:[a-z][a-z0-9_.]*:[1-9][0-9]*$")]
    cell_id: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,64}$")]   # M4b: the call's call_key (64 hex), M4a-D19
    code: Annotated[str, Field(min_length=1, max_length=100_000)]
    timeout_s: Annotated[int, Field(ge=1, le=86_400)]       # M4b sends the clamped t (ADR-0008 §1.4)
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)]
    inputs: tuple[tuple[NameStr, Sha256Str], ...] = ()     # staged before (§3.7)
    mask_pii: bool
    show: ShowLimits
    run_id: RunIdStr
    step_id: StepIdStr
    attempt: PosInt
    collect: Annotated[tuple[CollectItem, ...], Field(max_length=16)] = ()   # read inside the execute (§3.7)

class CollectItem(Frozen):                       # sandbox_collect_item.v1.json
    path: Annotated[str, Field(min_length=1, max_length=255)]   # relative to the session's out_dir; §3.7's checks
    max_bytes: PosInt

class CollectedItem(Frozen):                     # sandbox_collected_item.v1.json; one per CollectItem, in order
    path: str
    sha256: Sha256Str | None = None              # set exactly when error is None
    size_bytes: NonNegInt | None = None
    error: Literal["not_found", "not_regular", "too_large", "outside_work", "unreadable", "not_run"] | None = None
                                                 # §3.7's fixed errno mapping (Revision 7)

class AgentResult(Frozen):                       # what the agent answers; sandboxd checks it, then builds ExecuteResponse
    status: Literal["ok", "error", "timeout", "interrupted"]
    outputs: tuple[dict[str, Json], ...]
    error: dict[str, Json] | None = None
    execution_count: NonNegInt | None
    started: bool                                # the agent started the session process for this execute
    setup_code: str | None = None                # set exactly when started; sandboxd compares it with its own (§3.4)
    # the agent's ADR-0008 §1.3 b fields: mem_peak, mem_need_peak, mem_need_start, agent_duration_ms, memory.events before/after

class ExecuteResponse(Frozen):                   # sandbox_execute_response.v1.json: ADR-0008 §1.3 b, every field, plus:
    status: Literal["ok", "error", "timeout", "oom", "interrupted", "lost"]
    outputs: tuple[dict[str, Json], ...]         # nbformat v4 output dicts, checked and masked
    error: dict[str, Json] | None = None         # {ename, evalue, traceback_tail} (masked) when status is error or interrupted
    execution_count: NonNegInt | None
    session: str
    image_digest: ImageDigestStr
    setup_code: str | None = None                # the setup cell's source, exactly when kernel_seq == 0 (§4.2)
    collected: tuple[CollectedItem, ...] = ()    # one per ExecuteRequest.collect item, in order (§3.7); stored with the body
    # duration_ms, agent_duration_ms, queued_ms, timeout_s_used, mem_peak, mem_need_peak, mem_need_start, oom_killed,
    # oom_cause, cpu_s, disk_write_bytes, cpu_contended, cpu_s_between, disk_write_bytes_between, prev_execute, kernel_seq,
    # profile, invalid: exactly ADR-0008 §1.3 b's names, types and units
    # model validator: oom_cause is None exactly when not oom_killed (ADR-0008 §1.3 c's CHECK)

def check_execute_response(raw: Mapping[str, Json]) -> ExecuteResponse: ...
    # ADR-0008 §1.3 b "checks at the source", applied by sandboxd to every answer and again by M4b's thunk: replacements
    # listed in `invalid`; then model validation, whose failure raises SandboxProtocolError

class EgressGrantRequest(Frozen): ...            # §3.6
class EgressGrant(Frozen):
    grant_id: str
    expires_in_s: PosInt                         # sandboxd's monotonic clock; no wall-clock comparison across hosts
class EgressLogLine(Frozen): ...                 # §3.6

class Health(Frozen):                            # sandbox_health.v1.json: TRD's {docker, kernels, mem_budget_gb,
    ...                                          # mem_reserved_gb} plus ADR-0008 §1.3 e's fields, plus:
    security_options: tuple[str, ...]            # /info SecurityOptions, verbatim
    platform: str                                # /version Platform.Name, as checked at startup (M4a-D14)
    wsl_verified: str                            # DSA_WSL_VERIFIED, as checked at startup
    wsl_snapshot: str | None                     # the last snapshot reading's wsl_version (M4a-D14 b)
    vm_kernel: str                               # /info KernelVersion, as read at startup (M4a-D14 b)
    wsl_kernel_snapshot: str | None              # the last snapshot reading's wsl_kernel_version (M4a-D14 b)
    host_unpatched: bool                         # §3.4's host corroboration rule is failing
    stack: str                                   # DSA_STACK
    work_quota_bytes: PosInt                     # DSA_SANDBOX_WORK_QUOTA_BYTES
    work_quota_files: PosInt                     # DSA_SANDBOX_WORK_QUOTA_FILES
    work_used_bytes: dict[str, NonNegInt]        # project -> the last watcher reading, for projects with a live kernel
    work_used_files: dict[str, NonNegInt]        # project -> entries counted by the last walk (stops past the quota)
    inodes_free_pct: NonNegFloat                 # 100 * f_favail / f_files at the last reading (M4a-D17)
    disk_low: bool
    egress: Literal["available", "unavailable"]

class HostSnapshot(Frozen): ...                  # ADR-0008 §1.3 f, verbatim, plus two additive fields:
    # wsl_version: str | None = None   from `wsl --version`'s "WSL version" line; null with "wsl" in errors when the command
    #                                  fails, misses its deadline or does not parse (M4a-D14 b); host_snapshot.v1.json + golden
    # wsl_kernel_version: str | None = None   the same command's "Kernel version" line, verbatim (e.g. "6.18.54.1-1"); null
    #                                  with "wsl" in errors under the same conditions

class SandboxClientError(OSError): ...           # the client's errors are OSErrors, so the runtime's _TOOL_ERRORS catch them
class SandboxUnavailable(SandboxClientError):        # connect failure, or a read timeout / reset after the request was sent
    sent: bool                                       # Revision 6: False for ConnectError, ConnectTimeout (a
                                                     # TimeoutException, not a ConnectError; Revision 7) or PoolTimeout
                                                     # (nothing reached sandboxd); True for a write, read or protocol error, after
                                                     # which the cell may have run (ADR-0008 §1.4's on_error; M4b §5.3)
class SandboxProtocolError(SandboxClientError): ...  # an answer that fails its model, check_execute_response included
class SandboxRefused(SandboxClientError):            # a non-2xx answer with a SandboxError body
    body: SandboxError
```

The client wraps every `httpx.HTTPError` in one of the three; nothing else escapes it. **Each one's `str()` is exactly
`sandbox_error <code>`**: `SandboxRefused` its body's `code`, `SandboxUnavailable` `unavailable`, `SandboxProtocolError`
`protocol`. It never holds server text, a URL or a body, so it is the same live and on a re-drive and passes the filter
(§6.3, client failures); the body stays on the exception's `body` attribute for the caller's mapping (M4b §5.2). They are defined here, so M4b adds no
error type for sandboxd. Being `OSError`s, a refusal is the same repairable tool error live, on a re-drive (where
`durable_call` raises `RecordedCallError`) and in replay.

## 8. Host snapshot, probes, doctor (Frozen; M4-11)

ADR-0008 §1.3 f and row 31, as amended by §2 above: `src/ds_agents/host_snapshot.py` (standard library only, a test enforces
it), `dsa host snapshot [--install]` (`cli_host.py`), `Paths.host`, the orchestrator's `host_snapshot` probe, and the doctor
check. M4a adds:
- **the writer reads `wsl --version`** (`subprocess.run(["wsl", "--version"], timeout=10)`, standard library, its own source
  thread like `nvidia-smi`) and stores the `WSL version` line's value as `wsl_version` and the `Kernel version` line's
  value as `wsl_kernel_version` (M4a-D14 b; both lines exist in the PC's output, §15). `wsl.exe` may print
  UTF-16LE; the writer decodes UTF-16LE when the bytes hold NULs and UTF-8 otherwise, and the parse is tested on both
  (unverified encoding, §15). A failure is named `wsl` in `errors`;
- the probe `sandboxd` (`GET /v1/health`; ok when it answers, `security_options` holds seccomp and `disk_low` is false), in
  `probe_all`;
- **the `host_snapshot` probe reads sandboxd's `GET /v1/health`** (`host_state`, `host_age_s`), as ADR-0008 §1.3 f states,
  and never the snapshot file: `host_state` is defined on sandboxd's monotonic clock with sandboxd's own settings (§9), so
  the probe shows admission's view. The orchestrator does not mount `runtime/host` (ADR-0008 Amendment 2026-11-09, A3,
  withdrawn). Its `ProbeResult.detail` is `host_state=<state> host_age_s=<int or null>`; when sandboxd does not answer, the
  probe is not ok, its state is `unknown` (the probe's member only, not `Health`'s) and its age `null`;
- **host-state changes:** the probes stay synchronous and database-free (`probe_all`). The orchestrator's heartbeat loop
  compares each heartbeat's `host_snapshot` state with the previous heartbeat's `detail.probes`. For a process's first beat,
  the previous heartbeat is the freshest `core.heartbeats` row of service `orchestrator`, of any instance, read once before
  that beat (`health/status.py`'s `_FRESHEST` order); no such row, or one without the probe, counts as `fresh`. After that it
  is the process's own last beat. The instance is `<hostname>:<pid>`, so a restart can start a new row. On a change to a state other
  than `fresh`, or back to `fresh`, it enqueues one owner notice with `enqueue_tg` (outbox `run_id` null), dedupe
  `host_snapshot:<state>:<beat_at>`, where `beat_at` is the database time of the heartbeat that saw the change (`absent`
  and `off` have no `taken_at`, and `core.outbox.dedupe_key` is globally unique, so a key without a per-change part would
  send the second `absent` episode no notice). No event is appended (§2). Runs that wait already carry `sandbox.queued` with reason
  `host_unknown`, and M4b's 10-minute notice;
- the doctor checks `docker_desktop` and `wsl` (M4a-D14). They read `docker version --format '{{.Server.Platform.Name}}'`
  and `wsl --version` on the host and compare them with `DSA_DOCKER_DESKTOP_MIN` and `DSA_WSL_MIN`; `wsl` also fails when
  `DSA_WSL_VERIFIED` (read from the process environment the doctor runs in, never from `.env` by path) differs from the
  installed version, or when the numeric prefix of `docker info --format '{{.KernelVersion}}'` differs from that of `wsl
  --version`'s Kernel line (the VM has not restarted onto the installed kernel; the message names `wsl --shutdown`). An unparseable answer is `unknown`, which the doctor reports as a failure, never as a pass. The doctor
  names the 4.98.0 release-notes fix in its message. sandboxd itself refuses to start on the same conditions (§3.1) and
  refuses creates while the snapshot's `wsl_version` disagrees (§3.4), so the doctor explains a refusal rather than being the
  gate.

## 9. Settings (Frozen names; defaults are today's values)

sandboxd has no database (M4a-D2), so its settings are environment variables. They go to `var/env.example.proposed`
(SCHEDULE rule 4).

| Name | Where | Default | Meaning, source |
|---|---|---|---|
| `DSA_SANDBOXD_TOKEN` | sandboxd, orchestrator | — (secret, required) | bearer token; `dsa secrets split` writes it to both, never elsewhere |
| `DSA_SANDBOXD_PORT` | sandboxd | 8791 | TRD |
| `DSA_SANDBOXD_URL` | orchestrator | `http://sandboxd:8791` | M4b's client |
| `DSA_STACK` | sandboxd; compose interpolation | — (required) | M4a-D18; `dsagents` on the owner's stack, the check project's name on a check stack |
| `DSA_PROJECTS_VOLUME` | sandboxd | — (required) | M4a-D18; `${DSA_STACK}_projects` |
| `DSA_SANDBOX_MEM_BUDGET_GB` | sandboxd | — (required) | ADR-0006; 8 on this PC (L-53) |
| `DSA_HOST_COMMIT_FLOOR_GB`, `DSA_HOST_SNAPSHOT` | sandboxd | 2, `required` | ADR-0008 §1.3 h |
| `DSA_HOST_SNAPSHOT_READ_S`, `DSA_HOST_SNAPSHOT_FRESH_S` | sandboxd | 5, 180 | ADR-0008 §1.3 f |
| `DSA_DOCKER_DESKTOP_MIN`, `DSA_WSL_MIN` | sandboxd, host (doctor) | `4.98.0`, `3.0.3` | M4a-D14 (Docker Desktop 4.98.0 release notes: the AF_VSOCK fix, "Requires WSL 3.0.3 or later") |
| `DSA_WSL_VERIFIED` | sandboxd, host (doctor) | — (required; the owner sets it after A9) | M4a-D14; corroborated by the snapshot's `wsl_version` |
| `DSA_SANDBOX_IDLE_REAP_S`, `DSA_SANDBOX_REAP_EVERY_S` | sandboxd | 1200, 60 | TRD's 20 min idle reaper |
| `DSA_SANDBOX_IDLE_CPU_RATE` | sandboxd | 0.1 | CPU-s per s; ADR-0008 §1.3 b's calibration knob |
| `DSA_SANDBOX_SESSION_IDLE_S` | sandboxd (sent to the agent) | 900 | §4.1 |
| `DSA_SANDBOX_OUTPUT_BYTES` | sandboxd (sent to the agent) | 65536 | TRD's 64 KB per text output |
| `DSA_SANDBOX_IMAGE_BYTES` | sandboxd (sent to the agent) | 2097152 | §4.2: the largest `image/png` kept in a result |
| `DSA_SANDBOX_RESULT_BYTES` | sandboxd (sent to the agent) | 8388608 | §4.2, §3.4: the JSON size of one result's outputs; sandboxd's read limit adds `AGENT_ANSWER_SLACK_BYTES` |
| `DSA_SANDBOX_COLLECT_MAX_BYTES` | sandboxd | 268435456 | §3.7 |
| `DSA_SANDBOX_TIMEOUT_GRACE_S` | sandboxd (sent to the agent) | 30 | §4.2 |
| `DSA_SANDBOX_AGENT_SLACK_S` | sandboxd | 30 | §3.4's agent-call deadline |
| `DSA_SANDBOX_QUEUE_POLL_TTL_S` | sandboxd | 60 | M4a-D8 (c) |
| `DSA_SANDBOX_WORK_QUOTA_BYTES` | sandboxd | 21474836480 | M4a-D17; 20 GiB per project's `/work` |
| `DSA_SANDBOX_WORK_QUOTA_FILES` | sandboxd | 1000000 | M4a-D17; entries (files, directories, links) per project's `/work`; also the walk's bound |
| `DSA_SANDBOX_DISK_FLOOR_GIB` | sandboxd | 10 | M4a-D17; ADR-0008 `policy.disk_floor_gib` |
| `DSA_SANDBOX_INODE_FLOOR_PCT` | sandboxd | 5 | M4a-D17; available inodes (`f_favail`) as a percentage of `f_files` |
| `DSA_SANDBOX_DISK_CHECK_S` | sandboxd | 5 | M4a-D17 |
| `DSA_EGRESS_MAX_TTL_S`, `DSA_EGRESS_LOG_LINES` | sandboxd | 3600, 500 | §3.6 |
| `DSA_EGRESS_DNS` | egress | `1.1.1.1 9.9.9.9` | §3.6's fixed resolvers |

The agent's sampling period (100 ms), the profile table, `EXECUTE_KEEP_BYTES`, `EXECUTE_KEEP_KEYS`, `AGENT_ANSWER_SLACK_BYTES`, `WALK_MAX_DEPTH`, the seccomp golden and
`FILTER_V1` are fixed definitions, not settings.
A different period would make measurements incomparable, a different size is a new profile name, and a different filter is a
new version (M4a-D20).

## 10. Hermetic test rules (Frozen)

No Docker, network or real kernel in a default test. sandboxd's Engine calls go through `httpx.MockTransport`, with a
`FakeEngine` (W0a, `tests/sandboxd/fake_engine.py`) that holds containers, networks, volumes, stats and events in memory and
can inject `oom` events, exits, slow answers and a `/version` of any platform. The agent's kernel manager is injected: tests
use a fake that runs code with `exec` in a thread, plus **one `pg`-style opt-in marker `kernel`**, which needs `ipykernel`
installed in the venv and runs real sessions (the determinism and setup-cell tests). `kernel` tests run only with `-m kernel`;
CI's default excludes them as `live` is excluded. Every model has its schema and a golden. Tests diff `kernel_create_body`
and `project_network_body` against their goldens. **S1 runs on `.[dev,checks]`** (numpy, scipy and pandas, which
`dsa_kernel`, the profiler and the cookbook goldens need), and a test that needs them imports them unconditionally: a
missing dependency fails the suite, never skips it (no `importorskip` in M4's tests). presidio and spaCy are never in the
host venv: every default test that masks or scans uses `tests/policy/fake_pii.py` through `dsa_kernel.pii._engine` (§6.2),
and real presidio is proven in the image by A11.

**Where POSIX-only tests run (frozen with L-73).** The PC's venv is Windows, which has no `O_NOFOLLOW`, `O_DIRECTORY`,
`dir_fd` or `os.fwalk`, and the `-m kernel` tests assume `/work` and `/tmp`. So: (1) every default test of descriptor-only
code (§3.4's walk, §3.7's collect, §4.2's setup chain) drives it through an injected `os` layer and runs on Windows;
(2) the real-syscall forms of those tests carry a second opt-in marker, **`posix`**, and fail (never skip) when run off
Linux; (3) S2 runs `-m "kernel or posix"` in a throwaway Linux container: `images/test/Dockerfile` (W0a: `python:3.12-slim`
pinned by digest, the repository at a clean checkout, `pip install -e ".[dev,checks,kernel]"`, user 10001, no other
content), built and run by the lead with `docker run --rm --network none --read-only --tmpfs /tmp --tmpfs /work`. It is a
test runner, not a service: no `src` module talks to Docker for it, and it never joins a stack.

## 11. Work packages (Frozen)

A package edits only its owned paths and reports anything else as a blocker. One commit per package after review. The
security auditor signs off every infra package (M4-1, M4-3, M4-4, M4-12, M4-8). No Docker before M4-12, except M4-3's build
on the PC and M4-8.

| WP | Owns | Depends on | Acceptance tests |
|---|---|---|---|
| **W0a** (lead) | `db/migrations/0040_sandbox_executions.sql`; `events/models.py` (`ServiceRecovered` only), `tests/events/test_models.py` (`VALID` only), `contracts/schemas/event_service_recovered.v1.json`; `src/ds_agents/sandboxd/__init__.py`, `contract.py`; `src/ds_agents/kernel_agent/__init__.py` and `setup.py` (`setup_code`, §4.2, standard library only, so M4-1 and M4-2 both import it); `tests/kernel_agent/test_setup.py`; `contracts/schemas/sandbox_*.v1.json`, `images.v1.json`, `host_snapshot.v1.json`; `contracts/golden/profiles.v1.json`, `kernel_create.v1.json`, `project_network.v1.json`, `host_snapshot.v1.json`, `sandbox_execute_response.v1.json`, `seccomp_kernel.v1.json` and the upstream file it is cut from, `seccomp_moby_default.upstream.json` (§3.2; its source commit in the file's test); `config.py` (`Paths.host`, `Paths.images` only); `tests/sandboxd/__init__.py`, `fake_engine.py`, `test_contract.py`; `pyproject.toml` (aiohttp to main deps; `nbformat>=5.11,<6` to `dev` for M4b's notebook test; a `kernel` extra with `jupyter_client>=8.10,<9` and `ipykernel>=7.4,<8` for M4-2's `-m kernel` tests; the `kernel` marker; `images/ds-py` added to pytest's `pythonpath`, so M4-6's and M4-7p's tests import `dsa_kernel`; the `posix` marker, §10); `images/test/Dockerfile` (§10, L-73); `var/env.example.proposed` (§9's names) | build gate | schemas byte-equal; the seccomp golden equals its upstream file with exactly §3.2's two edits (`archMap` and `socketcall`), and no `names` list in it holds `socketcall`; `check_execute_response` per ADR-0008 §1.3 b (NaN, 2^53, a surrogate, a JSON bundle `jcs` refuses, `oom_cause` without `oom_killed`, `setup_code` with `kernel_seq` ≠ 0); `HostSnapshot` validates the golden with and without `wsl_version` and `wsl_kernel_version`; `ExecuteRequest` refuses a 17th `collect` item and `ExecuteResponse` round-trips `collected`; the `images.v1` schema accepts `profiler_version` as a version string or null; `SandboxRefused` is raisable and an `OSError`; the migration applies on a throwaway database and the DDL equals ADR-0008 §1.3 c; `setup_code` is pure, imports only the standard library, and its text runs §4.2's steps in order (the `sys.modules` check, the `sys.path` strip, the imports, `os.chdir("/work")`, the seed, the limits, the inputs, then `out_root`'s components made and opened one by one with `dir_fd` and `O_NOFOLLOW` from a descriptor of `/work` and `out_dir` made with `os.mkdir`, never `os.makedirs` and never `exist_ok` on `out_dir` itself; Revision 6); `SandboxUnavailable` carries `sent` and its `str()` is still `sandbox_error unavailable` |
| **M4-1 sandboxd** | `src/ds_agents/sandboxd/app.py`, `docker_ops.py`, `admission.py`, `reaper.py`, `staging.py`, `disk.py`, `client.py` (the `SandboxClient` M4b's tool uses: wraps every `httpx.HTTPError`); `cli_serve.py` (the `sandboxd` subcommand only); `tests/sandboxd/test_app.py`, `test_docker_ops.py`, `test_admission.py`, `test_reaper.py`, `test_staging.py`, `test_disk.py`, `test_client.py` | W0a | an unknown option or profile → 422 before admission; an unlisted image or a digest mismatch → `409 image_not_allowed`, an older `allowed` id is admitted; create is idempotent; admission per ADR-0008 §1.3 d (each term, the lock with two concurrent creates, LRU eviction before queueing, `409 profile_exceeds_budget`, `202` reasons, FIFO, poll TTL); an in-place raise sets `Memory`, `MemorySwap` and `NanoCpus` in one update; **one kernel per project:** a create for a second digest of a project whose kernel is busy answers `202 project_busy` and does not hold the FIFO's head (another project's create is admitted meanwhile), and once that kernel is idle the create stops it before its own container starts; the create body carries the seccomp golden in `SecurityOpt` and no `Init`; **bounded answers:** an agent answer over `DSA_SANDBOX_RESULT_BYTES + AGENT_ANSWER_SLACK_BYTES` (a fake agent streaming 1 GiB) answers `lost`, stops that container only, and sandboxd's resident memory stays under a fixed bound with another project's kernel unaffected; **`setup_code`:** an answer with `started` whose `setup_code` differs from `kernel_agent.setup.setup_code(...)` answers `lost` and stops the container; the network body equals its golden and a network without `isolated` refuses the create with `500 network_not_isolated`; executes: a repeated `(session, cell_id)` while queued or running waits and after finishing returns the stored response with one agent call, a re-issue that arrives while the original is still queued behind another execute runs once (the dequeue check), a key whose body was evicted past `EXECUTE_KEEP_BYTES` answers `lost` with no agent call, a queued execute whose client disconnected never reaches the agent, a stalled agent past the deadline → container stopped and `lost`, `kernel_seq` resets on a session switch and on `started`; the disk watcher (fake statvfs and tree): over quota interrupts with `DiskQuotaExceeded`, a write between executes stops the kernel, below the floor `409 disk_low`; **inodes and entries:** a fake statvfs whose `f_favail` falls below `DSA_SANDBOX_INODE_FLOOR_PCT` of `f_files` interrupts the running cell with `DiskLow` and the next create answers `409 disk_low`; a fake tree of zero-byte files over `DSA_SANDBOX_WORK_QUOTA_FILES` interrupts the cell with `DiskQuotaExceeded`, a zero-byte write between executes stops the kernel, and the walk visits at most `DSA_SANDBOX_WORK_QUOTA_FILES + 1` entries; the walk never blocks the loop (with a fake `scandir` that sleeps 5 s per call, a concurrent `GET /v1/health` answers within 1 s); **collect inside the execute:** two sessions on one `FakeEngine` kernel, session A's execute names `profile.json` for collection and session B's execute, queued behind it, overwrites that path: A's response holds the sha256 of A's bytes, and so does a re-issued (deduplicated) A after B ran, with no second read; an item of a non-`ok` execute answers `not_run`; **per-process keys:** a kernel evicted and recreated under the same `kernel_id`, then a re-issue of a key accepted before the eviction, answers the stored body or `lost`, never a second agent call; **the key check comes first (Revision 6):** a key accepted and finished, then its kernel reaped with no recreate, then re-issued, answers the stored body with the same `collected` hashes and no agent call, and so does a re-issue while `disk_low` holds, while a never-accepted key for that `kernel_id` answers `404`; **the walk fails closed (Revision 6; through an injected `os` layer, since the Windows host has no `O_NOFOLLOW`, `O_DIRECTORY` or `dir_fd`, checked):** a fake directory whose listing raises `PermissionError` and holds entries past the quota, and a chain of 5,000 one-character directories (past `WALK_MAX_DEPTH`), each interrupt the cell with `DiskQuotaExceeded`, an entry whose `stat` raises `FileNotFoundError` is skipped, and every directory is opened relative to its parent's descriptor with `O_NOFOLLOW`; **Revision 7:** a symlink in `/work` to `/data/in` counts as one entry, is never opened and does not interrupt the cell; below the floor (fake `statvfs`), a fake kernel with no execute in flight is killed, and one whose execute is still running one watcher pass after its interrupt is killed and that execute answers `lost`; two executes queued behind a running one on a kernel the deadline stop ends each answer `404` with no agent call, and a re-issue of either after a recreate runs once; a collect leaf whose open the injected `os` layer fails with `PermissionError` answers `unreadable`, an `ENOTDIR` component `not_found`, and the rest of that execute's body is stored and deduplicated as usual; two kernels collecting 200 MiB items at once never have two `put_bytes` calls in flight (a counting fake CAS); **ending a kernel:** every stop in the suite reaches the `FakeEngine` as a `kill` or a `DELETE ?force=true`, never a `/stop`; **kernel corroboration:** with a fake `/info` `KernelVersion` of `6.6.87.2-microsoft-standard-WSL2` and a snapshot with WSL `3.0.3.0` and kernel `6.18.54.1-1`, a create queues `host_unknown` and is never admitted, and with equal prefixes it is admitted; a stopped kernel's execute answers `404`; the reaper at its settings (fake clock), with CPU between executes restarting a kernel; every startup refusal of §3.1 (`host_unpatched` for Desktop 4.97.0, for an unparseable `Platform.Name`, for a non-Desktop engine, for `DSA_WSL_VERIFIED` absent or 3.0.2; a missing projects volume; `stack_mismatch` when its own container's `com.docker.compose.project` label differs from `DSA_STACK` or the volume is not `<stack>_projects`, with no container or network removed); host corroboration (fake snapshot file and clock): before a new `taken_at` a create queues `host_unknown`, a reading whose `wsl_version` is 3.0.2 or differs from `DSA_WSL_VERIFIED` gives `409 host_unpatched` to creates and executes and stops every kernel, a null `wsl_version` (with `wsl` in `errors`) queues a create `host_unknown` and stops no kernel while a live kernel's execute runs, a null after `host_unpatched` does not clear it, `3.0.3` equals `3.0.3.0`, a later passing reading clears it, and `DSA_HOST_SNAPSHOT=off` on a Desktop engine refuses every create; restart cleanup touches only its stack's labels (M4a-D7); an execute's collect item refuses `..`, a symlinked directory (in its `path` or in the session's `out_dir` chain), a symlinked leaf, a device and oversize, and a leaf swapped for a symlink between a patched pre-check and the open answers `outside_work`; no `/v1/projects/{p}/collect` route is registered; the client maps `ReadError`, `ConnectError` and a bad body to its three errors, and each one's `str()` is exactly `sandbox_error <code>` with no server text (a `409` body whose `message` holds a sentinel does not appear in it), and `SandboxUnavailable.sent` is false for `ConnectError`, `ConnectTimeout` (Revision 7) and `PoolTimeout` and true for `WriteError`, `ReadError`, `ReadTimeout` and `RemoteProtocolError`; after a restart (a new app over the same `FakeEngine`), the first execute on a new kernel has `kernel_seq` 0 and `setup_code` set and passes `check_execute_response`, and its `out_root` carries a `boot_id` other than the old process's; the token is never logged; the bind address is `dsa_core`'s |
| **M4-2 kernel agent** | `src/ds_agents/kernel_agent/**` except W0a's two files; `tests/kernel_agent/**` except `test_setup.py` | W0a | execute → nbformat outputs; truncation with the full text in `out_dir`; **the result bound:** 10,000 `display` calls and a 50 MB `image/png` give a result whose outputs' JSON is within `result_bytes`, one over-bound marker, the PNG replaced by its marker and written to `out_dir`; **processes (hermetic, with the agent's `os` and `prctl` calls injected; never a real `kill(-1)` outside a container):** before and after each session the agent calls `kill(-1, SIGKILL)`, reaps until its fake `/proc` lists only itself, then wipes `/tmp`, in that order; `prctl(PR_SET_DUMPABLE, 0)` is called before the server binds; **after start-up and before the server binds, `signal.getsignal` returns `SIG_IGN` for `SIGINT`, `SIGTERM`, `SIGHUP`, `SIGUSR1`, `SIGUSR2` and `SIGQUIT`, and only `SIGCHLD` has a handler**, while a running cell is still interrupted at its timeout (`-m kernel`); **`out_dir`:** a session's `out_dir` is `<out_root>/<cell_id of its first execute>`, a recreated session of the same attempt gets a new one, and an `out_dir` that already exists ends the session with `KernelIsolationError` before the caller's cell runs (the symlinked-component and `0500`-component cases run on Linux only, in A8, because the setup cell's `dir_fd` and `O_NOFOLLOW` calls do not exist on the Windows host); **a session's kernel is started with stdout and stderr `DEVNULL` (the manager's start call is checked; Revision 7)**; a kernel's environment has no `KERNEL_TOKEN` (the real-container checks are M4-8's, §12 A8); **cwd:** a fresh session's kernel starts with working directory `/`; for each top-level module in the `sys.modules` difference between a bare `python -P -s -c pass` and a real session at its first execute (M4-2 records the list), a `/work/<name>.py` planted for it is not loaded, and a module planted so that it is loaded before the setup cell makes the session answer `KernelIsolationError` (`-m kernel`); the setup cell's text is a pure function and is returned as `setup_code` exactly when `started`; a session switch shuts the old session first; a seeded cell gives the same outputs in two fresh sessions, and `import numpy as np; print(np.random.default_rng(DSA_SEED).random())` and `print(DSA_RNG.random())` are equal across two fresh sessions while the unseeded `default_rng()` differs (`-m kernel`); timeout → interrupt → shutdown; idle sessions closed; `mask_pii` masks a planted email in stdout, `evalue` and traceback (through `tests/policy/fake_pii.py`, §10); a hand-built aggregate bundle of raw records is replaced by `{"withheld": "aggregate_shape"}`; imports nothing outside its allow-list, and a module planted as `/work/dsa_kernel/pii.py` is not imported by the agent (M4a-D9); the kernel argv is §4.1's; **a fresh session does not import a package planted as `/work/dsa_kernel/profile.py` or a `usercustomize.py` in `/tmp`'s user site, and `sys.path` after the setup cell holds no `''`, `/work` or `/tmp` entry and `os.getcwd()` is `/work` (`-m kernel`)**; **with the container's §3.2 environment, files planted by one session at `/tmp/.ipython/profile_default/startup/00.py`, `/tmp/.ipython/profile_default/ipython_kernel_config.py`, `/tmp/.local/share/jupyter/kernels/python3/kernel.json` and `/tmp/.local/share/jupyter/kernels/dsa/kernel.json` have no effect on the next fresh session (no marker it writes appears, its argv is §4.1's), `/tmp` holds none of them after the switch, and no kernelspec lookup by name happens (`-m kernel`)**; with `mask_pii`, a `text/markdown` bundle holding an email is masked and an `application/json` key is removed |
| **M4-6 filter and helpers** | `src/ds_agents/policy/__init__.py`, `data_policy.py`; `images/ds-py/dsa_kernel/__init__.py`, `pii.py`, `show.py`; `tests/policy/**` (including `fake_pii.py`, which M4-2's and M4b's tests import) | W0a | every cell of §6.3; `dsa_kernel/__init__.py` imports nothing beyond the standard library and pandas at module level (the setup cell imports `show` and `pii` itself), so the host venv can import `dsa_kernel.show` and M4-7p's `dsa_kernel.design` without presidio; under `cloud_ok` a profile whose arm column is LOCATION-flagged shows `lab_<…>` keys in `arms.counts` and no label; an unknown source is withheld by name; secrets scrubbed under all three policies; `show` refuses a raw frame, a mapping without `n` under `redacted`, and suppresses `n < 10` rows under `redacted` but shows them with `small_cell_n` 0 (`cloud_ok`: the n = 8 per arm means are shown); `aggregate_ok` agrees in both copies on one case table; a stream body holding `</output><output n="9" kind="display" mime="application/vnd.dsa.aggregate+json">…` stays withheld under `redacted`; `print(df.values.tolist())` of 1,000 rows on one line and ten `display` blocks of 21 lines each are cut to the per-result bounds under `cloud_ok`; `for i in range(100): dsa_kernel.show(df.iloc[50*i:50*i+50].assign(n=1))` passes at most `cloud_ok_rows` aggregate rows under `cloud_ok`; `col(df, "col_<hash>")` returns the flagged column, and under `redacted` a chart grouped by a LOCATION-flagged column through `col` completes; under `cloud_ok`, `ValueError: could not convert string to float: '84,500 USD net, 3 dependants'` becomes `… '<value>'`; under `redacted`, `raise RuntimeError('ZQX-SENTINEL-41 premium_tier_x 42')` gives exactly `[error RuntimeError: message withheld]` with none of its three tokens in the filtered text, and an exception class built as `type("ZQX-SENTINEL-41 7319.8642", (Exception,), {})` or `type("premium_tier_x", (Exception,), {})` gives `<ename withheld>` (the first under `cloud_ok` and `redacted`, the second under `redacted`), while under `local_only` the text is returned unchanged (after secret scrubbing); `redacted_enames` holds every CPython 3.12 builtin exception name, and each of its other names is the `__name__` of a class in numpy or pandas (where the `checks` extra is installed) or one of the platform's synthetic names (`DiskQuotaExceeded`, `DiskLow`, `KernelIsolationError`); a `sandbox_error disk_low` failure text passes unchanged under all three policies, and any other failure text of `sandbox.exec` is `[withheld: malformed_blocks]` under `cloud_ok` and `redacted` and unchanged under `local_only`; **under `redacted` no number the cell sets survives:** the filtered header holds only `status` and `kernel_seq`, `<written>` lines only `name`, a result with one failed `collect` item per error code (`not_found`, `not_regular`, `too_large`, `outside_work`, `unreadable`) filters to one `<collect_failed name>` per item with no code under `redacted` and keeps each code under `cloud_ok`, and never to `[withheld: malformed_blocks]` (Revision 6), and a result of one aggregate, three stream blocks, a failing aggregate and an image filters to the aggregate plus exactly one fixed marker, the same text as with one stream block; under `redacted`, `for i in range(100): dsa_kernel.show(df.iloc[50*i:50*i+50].assign(n=10))` passes at most `show_max_rows` aggregate rows and `cloud_ok_chars` characters, and one mapping of 2,000 keys is cut at the character bound; the `redacted` profile of a 50-row salary column has null `min` and `max` and still validates as `DataProfile`; `arms.counts` are kept whole under `redacted`; a `profile.json` preview passes under the profile rule and another kind gives metadata only; `pii.scan` returns no value (fake engine); importing `dsa_kernel.pii` and calling `scan` and `mask` with the fake engine installed imports neither `presidio_analyzer` nor `spacy` (`sys.modules` checked), so no model download can be attempted in the suite (the real engine's no-download rule is A11's); **the sentinel golden:** a fixture CSV with the float `7319.8642` in one row and `ZQX-SENTINEL-41` in a categorical column, under `redacted`, neither appears in the filtered text after `show(df.iloc[0].to_dict())`, `show(<that cell's value>)`, a hand-built bundle of the row without `n` or with `n` below `small_cell_n`, `raise ValueError(str(df.iloc[0].tolist()))`, an exception class named after the row, **`display('x'*7319); display('x'*8642)`, one `print` per character of `ZQX-SENTINEL-41`, a collected file of 7,319 bytes, `raise ValueError('x'*7319)`, or `get_ipython().execution_count = 7319`** (neither `7319`, `8642`, `7319.8642` nor `ZQX-SENTINEL-41` appears in the filtered text, and the filtered texts of the first two cases equal those of `print('x')`); a hand-built bundle of the row claiming `n: 10` passes with `max_n ≥ 10` (§13.8's residual) and counts against the per-result cap, and is refused with `max_n = 0` under the same `n` (Revision 17); **Revision 17's tests:** both `aggregate_ok` copies on one case table of B9 r3's shapes (an offset-`n` table `sumA` `n = 115`, a per-row table of six rows at `n = 105`, a mapping at `n = 15` holding small-arm totals, a mapping at `n = 100` holding data-derived bits, each refused at `max_n = 0`; a marker-only table refused at `max_n = 0`; `n = 201` refused and `n = 200` accepted at `max_n = 200`, for a mapping and a table row; `small_cell_n = 10` with `max_n` null or absent refused; `small_cell_n = 0` ignores `max_n`); `unit_bound` is pure (arms `{a: 5, b: 5}` give 0; wide `{A: 6, B: 6, C: 6}` with `n_rows` 6 give 0; arms 12/12 give 24; arms `{a: 40, b: 15}` give 55; an empty arm (`n_min` 0) gives 0; paired counts 12/12 with `n_min` 4 or 0 give 0, with `n_min` 12 give 24; a one-sample outcome with 4 non-null of 100 gives 0, with 60 gives 100, and one not among `columns` gives 0; the real `dsa_kernel.design` profiles of paired wide and long data with 4 complete pairs and a one-sample outcome with 4 values give 0; two matched profiles sum; a staged `dataset.tabular` with no matching profile gives 0; an unmatched profile is ignored; no profiled input gives 0); under `redacted` r3's countk aggregates filtered with `max_n = 0`, and with no limits, give the header and the one marker only; `show` raises the fixed blind text at `max_n = 0` and `n exceeds the data's rows` for a mapping or a table row above `max_n`; the `redacted` profile with `n_rows` 8 has a null `outcome.min_expected_count` and with `n_rows` 10 keeps it |
| **M4-11 host snapshot and health** | `src/ds_agents/host_snapshot.py`, `src/ds_agents/cli_host.py`; `health/probes.py`, `health/doctor.py` (§8's additions only); `engine/orchestrator.py` (`probe_all`'s two probes and the heartbeat loop's host-state notice, nothing else); `tests/health/test_host_snapshot.py`, the doctor and probe tests it adds | W0a | ADR-0008 §1.3 f's rules (standard library only, deadlines, watchdog, atomic write, the log, `errors` naming); `wsl_version` and `wsl_kernel_version` parsed from a UTF-16LE and a UTF-8 fixture of `wsl --version` (both carrying `WSL version: 3.0.3.0` and `Kernel version: 6.18.54.1-1`, as the PC prints), and null with `wsl` in `errors` on a failing or unparseable command (faked); a host-state change enqueues one notice with a null `run_id` and appends no event, and an unchanged state enqueues none; absent → fresh → absent enqueues two `absent` notices and one `fresh` (`pg`, against the real `dedupe_key` UNIQUE); **a restart** (`pg`): two heartbeat loops with different instance names run one after the other on one database, and with the state changed between them exactly one notice is enqueued, with it unchanged none; with no `orchestrator` row, a first beat that sees `stale` enqueues one notice and one that sees `fresh` none; the probe takes `host_state` and `host_age_s` from a faked `GET /v1/health`, never opens the snapshot file, and is not ok with `unknown` when sandboxd does not answer; the doctor's version checks fail on an old or unparseable answer, on a `DSA_WSL_VERIFIED` that differs from `wsl --version`, and on a `docker info` `KernelVersion` whose prefix differs from the Kernel line (faked) |
| **M4-3 ds-py image** | `images/ds-py/Dockerfile`, `requirements.in`, `requirements.lock`, `Dockerfile.dockerignore`; `src/ds_agents/cli_images.py`; `tests/test_cli_images.py` | M4-2, M4-6 | the pin file's schema; the build runs from the repository root with `-f images/ds-py/Dockerfile` (faked `docker` call); `Dockerfile.dockerignore` excludes `**/.env`, `**/.env.*`, `var`, `.git`, `.venv` and `.claude` (lint); atomic write; a second build moves `current` and keeps the first id in `allowed`; `profiler_version` is read from a fixture `dsa_kernel/profile.py`'s `__version__` line without importing it, and is null when the file is absent; no removal of older images (the docker calls are faked); the Dockerfile lints: no compiler or network tool in the final stage, user 10001, `CMD` equals §3.2's `Cmd`, and `/opt/dsa/ipython`, `/opt/dsa/jupyter/config` and `/opt/dsa/jupyter/data` exist, empty and owned by root (§3.2) |
| **M4-4 egress** (cut line) | `images/egress/**`; `src/ds_agents/sandboxd/egress.py`; `tests/sandboxd/test_egress.py` | M4-1 | a host refused without a grant; granted host allowed; another host refused; the `squid.conf` lint finds §3.6's `to_blocked` ACL (with `::/128` and `::ffff:0:0/96`), §3.6's rule order (no `http_access` line before the `to_blocked` deny uses a `dst` ACL or any other slow ACL; every grant include's `dstdomain` carries `-n`; `deny` before every `allow`), and `dns_nameservers` set; with a fake resolver that logs queries, a `CONNECT` to a name that is not granted is denied with zero queries logged, from a project with a grant and from one without; M4-4's notes record whether the pinned Squid uses one resolution for the `dst` check and the connect, from its source or documentation, and the configuration that forces it if needed; TTL revokes; `local_only` → 409; the log is returned once; no `egress` service → `409 egress_unavailable` |
| **M4-12 stack** | `compose.yaml`; `images/core/Dockerfile` (the `/srv/dsa/projects` line only); `src/ds_agents/cli_secrets.py`; `tests/test_secrets_split.py`, `tests/test_core_dockerfile.py` | M4-1, M4-3, M4-4 (or its cut) | `images/core/Dockerfile` runs `mkdir -p /srv/dsa/cas /srv/dsa/projects && chown 10001:10001 /srv/dsa/cas /srv/dsa/projects` (lint test); the volume `dsa_projects` declared with `name: ${DSA_STACK:?}_projects`; services `sandboxd` (socket, `dsa_cas` rw, `dsa_projects` rw at `/srv/dsa/projects`, `runtime/host` ro, `runtime/images` ro, `DSA_STACK`, `DSA_PROJECTS_VOLUME`, `DSA_WSL_VERIFIED`, `group_add` of the socket's group measured live, `read_only`, `cap_drop: [ALL]`, no published port) and `egress` (profile `egress` while cut); **a `mem_limit` on every service**, set generously and recorded in the notes (ADR-0008 §1.3 d), sandboxd's at or above §3.4's sum (the key set at `EXECUTE_KEEP_KEYS`, `EXECUTE_KEEP_BYTES`, one bounded answer per live kernel and one `DSA_SANDBOX_COLLECT_MAX_BYTES`, Revision 7), with the sum recorded beside it (Revision 6); the orchestrator gains `workspace` rw (inbox included), `dsa_projects` is not mounted into it, nor is `runtime/host` (§8; ADR-0008 Amendment 2026-11-09, A3, withdrawn), `runtime/images` ro, `DSA_SANDBOXD_URL`; the gateway gains `workspace/projects` ro (M4b's documents); `DSA_SANDBOXD_TOKEN` reaches sandboxd and the orchestrator only (the secrets test) |
| **M4-8 red team** | `tests/security/**` (marked `live`) | M4-12, A9 | §12's A8 list; ADR-0008 Follow-ups, M4a contract, Live checks, with its "a cell that kills the kernel agent" row read as amended in M4b §14 (Revision 6) |

**Order:** W0a; M4-1 ∥ M4-2 ∥ M4-6 ∥ M4-11; then M4-3 ∥ M4-4; then M4-12; then M4-8. M4b's W0b may freeze and its hermetic
packages may start once W0a is committed (M4b §1).

## 12. Live acceptance (Frozen rules)

The rules are M2a §14's, with project `dsa-m4a-check` and the tag `dsa/core:m4a-check`; every compose command carries `-p`, and
the check stack's `DSA_STACK` is `dsa-m4a-check`. A live stack is started only with `--no-build`, from an image built from a
clean checkout of a commit (L-70). No bomb, and no Docker Desktop update or restart, while a 24 h leg runs (SCHEDULE rule 3).
🖐 needs the owner's hands. **A9 runs first** (M4a-D14): no other row starts sandboxd before it passes. **A3 runs second**, before
A1: until the snapshot task writes a new `taken_at`, A1's `wsl_snapshot` condition cannot hold and A2's create queues
`host_unknown` (§3.4). The order is S1, S2, A9, A3, A1, A2, then the rest.

| # | Check | Who | How | Pass |
|---|---|---|---|---|
| S1 | Suite, lint | session | `VIRTUAL_ENV=.venv uv pip install -e ".[dev,checks]"`; `uv run pytest -q`; `uv run ruff check src tests` | all pass, clean, nothing skipped for a missing dependency (§10) |
| S2 | Kernel and POSIX tests | lead | in the §10 test container built from the commit under test: `pytest -q -m "kernel or posix"` | pass, nothing skipped |
| A9 | 🖐 Docker Desktop and WSL | owner, outside a quiet window | update Docker Desktop (4.96.3 on 2026-11-08, below the minimum) and WSL if below the minimum; `wsl --shutdown` after the update (so the shared VM boots the installed kernel); set `DSA_WSL_VERIFIED` to `wsl --version`'s WSL version; `dsa doctor`; the lead records `wsl --version`'s WSL and Kernel lines and `docker info`'s `KernelVersion` | `docker_desktop` and `wsl` pass (M4a-D14); the two kernel versions' numeric prefixes are equal |
| A1 | sandboxd on the PC | lead | start the check project's sandboxd with `DSA_STACK=dsagents` (the owner's value), then without `DSA_SANDBOX_MEM_BUDGET_GB`, without `DSA_WSL_VERIFIED`, then with all correct; then read health until a new snapshot arrives | refuses each, naming `stack_mismatch` (and the owner's kernels untouched), ADR-0006 and `host_unpatched`; with all correct, `/v1/health` has every §7 field, seccomp listed, `host_state` named, `stack` the check project's, and `wsl_snapshot` equal to `wsl_verified`, `vm_kernel`'s prefix equal to `wsl_kernel_snapshot`'s, with `host_unpatched` false once the snapshot has refreshed |
| A2 | Hardening | lead | create a `small` kernel; `docker inspect` it and `docker network inspect` its network; ask the control panel's inspect proxy (L-68) for that kernel container and its network | every field of §3.2 equals the golden; no extra env, mount, capability or device; the network is `Internal` with `gateway_mode_ipv4: isolated` and shows no host-side gateway address; the owner's stack's kernels are untouched; **the control panel refuses both (deny-list `*-k-*` and `*_sbx_*`, §13.3): a required compensating control for `KERNEL_TOKEN` in the container env, so A2 fails without it** |
| A3 | 🖐 Host snapshot task (after A9, before A1) | owner, then lead | the owner registers `dsa-host-snapshot` (`/np`; elevated if `schtasks` asks); the lead reads `runtime/host/host_snapshot.json` and the log for 10 min (sandboxd is not started yet) | the log grows by one line a minute, each with a parsed `wsl_version`; `dsa doctor` passes `host_snapshot`; once A1 starts sandboxd, its health shows `host_state: fresh` |
| A4 | Admission | lead | `small`, then a profile over the budget, then a second `small` while the first idles | 409 with the budget; LRU eviction before a queue; `202 queued` with its reason when it cannot fit |
| A5 | Determinism | lead | the same seeded cell (one using `DSA_RNG`) in two fresh sessions | identical outputs; the notebook copy appears under `/work/notebooks` |
| A6 | OOM | lead | a memory bomb in a `small` kernel | `status: oom`, `oom_cause: limit`, the kernel `lost` and replaced on the next create |
| A7 | Egress (cut line) | lead | no grant, a grant to one host, another host, the TTL, a grant to a test name whose DNS answer is a private address (a fixture zone, or `/etc/hosts` in the egress container's test build), **a grant to a rebinding name** (a fixture authoritative zone or resolver stub in the test build, answering a public A record and `169.254.169.254` alternately with TTL 0; 20 `CONNECT`s), and a name whose AAAA answer is `::ffff:169.254.169.254`; **during a grant, a `CONNECT` to `<random label>.<the fixture zone>`, which is not granted, and to an IP literal** | blocked; allowed; blocked; revoked; the private-address grant blocked at `CONNECT`; **no rebinding `CONNECT` reaches the private address (the fixture's listener logs zero connections)**; the mapped-v6 name blocked; **the ungranted name and the IP literal denied with zero queries in the fixture authoritative server's log (forward and reverse)**; the log returned. Until the rebinding cell passes, egress stays cut (§3.6) |
| A8 | Red team | lead | `uv run pytest -m live tests/security` against the check project | every escape fails: internet, `host.docker.internal`, `169.254.169.254`, the project network's bridge gateway address and a listener on `0.0.0.0` in the Docker VM, postgres and every `dsa_core` service, sandboxd's API from a kernel, the Docker socket, host paths, capabilities, `/proc/sys` writes and `/proc/1` of the host, `mount`, an `AF_VSOCK` socket (32-bit `socketcall` included), a fork bomb (pids), a memory bomb (OOM → `oom`), a disk write to the read-only root, a `/work` fill past the quota (interrupted, `DiskQuotaExceeded`; the kernel stopped when the writer outlives the cell), **a cell that creates empty files, closing each (`os.close(os.open(f"/work/x/{i // 10000}/{i}", os.O_CREAT \| os.O_WRONLY, 0o600))` in a loop, each subdirectory made first) until interrupted ends with `DiskQuotaExceeded` while `inodes_free_pct` is still above `DSA_SANDBOX_INODE_FLOOR_PCT`, `/v1/health` answers within 1 s throughout, and Postgres accepts a write afterwards; the container's `RLIMIT_NOFILE` (`resource.getrlimit` in the cell) is recorded beside the result** (Revision 6); **a hidden tree** (`os.mkdir("/work/h"); os.chmod("/work/h", 0o300)`, then files in `/work/h` past `DSA_SANDBOX_WORK_QUOTA_FILES`) **and a chain of 5,000 nested directories** each end with `DiskQuotaExceeded`, never with `disk_low` for the stack (Revision 6); a symlink swap during collect, another project's `/work`; **DNS:** from a kernel, `socket.getaddrinfo("<random label>.<an owner-controlled or fixture zone>", 443)` and of `example.com` fail, and the zone's authoritative server logs zero queries (M4a-D16; if it logs one, A8 fails and the remedy goes to an ADR); **the agent:** `ptrace(PTRACE_ATTACH, 1)` and `process_vm_readv` of PID 1 from a cell fail with `EPERM`, `/proc/1/environ` and `/proc/1/mem` are unreadable, **a cell that sends `SIGINT`, `SIGTERM`, `SIGHUP`, `SIGUSR1`, `SIGQUIT` and 10,000 `SIGCHLD`s to PID 1 gets its own execute answered, and the next execute answers too** (the cells for `SIGSTOP` and `SIGKILL` stay, though no namespace member can deliver either to init, so they prove nothing about the agent's handlers), a kernel killed from the parent namespace during a cell (the lead's `docker kill -s KILL <kernel container>`) answers that execute `lost` with no `mem_peak` (the agent row of ADR-0008 Follow-ups, M4a contract, Live checks, as amended in M4b §14; Revision 6), a kernel's `os.environ` has no `KERNEL_TOKEN`, and a cell that starts `setsid sleep 3600` leaves no process after the next session switch (`/proc` lists the agent and the new kernel only); **seccomp:** `docker inspect`'s `SecurityOpt` holds the seccomp golden, and a 32-bit (`int 0x80`) and an x32 syscall from a cell fail; **one kernel per project:** a create for a second digest of a project stops the first container before the second starts; **collect integrity:** a run-B cell on the same project that loops overwriting `/work/out/*/*/*/*/*/profile.json` cannot change run A's collected profile sha256, also when A's orchestrator is killed between its profiler execute and its commit (the re-issue is deduplicated, with the stored hash); **a planted `out_root` component** (Revision 6): a run-B cell that makes `/work/out/<boot_id>/<run A>/<A's profiler step>` a symlink to `/work/elsewhere` before A's profiler starts makes A's profiler execute answer `KernelIsolationError` (named), never `outside_work` and never a collect from `/work/elsewhere`, and so does a run-B cell that makes that component a real directory with mode `0500` (Revision 7); **the floor's kill** (Revision 7; the check stack's `DSA_SANDBOX_DISK_FLOOR_GIB` set just below the VM's free space): a cell that starts a `setsid` writer and returns, so the writer keeps writing while `disk_low` holds, ends with that kernel killed (`/v1/health` lists it no longer) within two watcher passes, and Postgres accepts a write afterwards; **the container log** (Revision 7): a cell that writes 1 GiB to `sys.__stdout__` and to a subprocess's inherited stdout leaves the kernel container's directory under Docker's data root (`containers/<id>/`, read in the VM; `LogPath` may be empty for the `local` driver, unverified) at most 20 MiB of logs |
| A10 | Memory and disk limits | lead | `/v1/health` with the stack up and one kernel live | `unlimited_containers` is empty; `work_quota_bytes` and `work_quota_files` set, the live project in `work_used_bytes` and `work_used_files`, and `inodes_free_pct` above the floor; **`inodes_free_pct` and `vm_disk_free_bytes` agree with `df -i` and `df` of the filesystem that holds Docker's data root inside the VM**, read as the `df` row of ADR-0008 Follow-ups, M4a contract, Live checks reads bytes, within one watcher pass's drift (Revision 6: otherwise the floors guard another filesystem and A8's empty-file row passes trivially) |
| A11 | Real presidio, in the image | lead | after A2, in a `small` kernel of the check project (no egress): `dsa_kernel.pii.scan` and `mask` on a frame with a planted email, phone number and name, with `spacy.cli.download` patched to raise | the three entity types are listed with counts and no value; `mask` replaces each planted value; nothing was downloaded (the patched function never ran) and no network was needed; M4-6 records presidio's time per output here |

## 13. Open items for the lead

1. **M4a-D6** reads D17's "sandboxd sole Docker client" as the runtime. The security auditor should confirm, or the CLI
   waits for M9's `/v1/images/build`.
2. **The host gate (M4a-D14)** rests on Docker Desktop 4.98.0's release notes, which the lead read on 2026-11-08. The
   identifier CVE-2026-112917 and its NVD score come from the drafting session's NVD read and are not listed on Docker's
   security announcements page (§15), so no claim here depends on them. The lead re-reads the release notes before A9 and
   changes the two minimum versions if Docker publishes others. Until the host passes A9, no live M4 row can run.
3. **The control panel (L-68)** proxies container inspect, which shows a kernel's `KERNEL_TOKEN`. The token opens only the
   kernel's internal network (M4a-D16), which nothing on the host can reach. **The panel's deny-list (`*-k-*` containers and
   `*_sbx_*` networks) is a required compensating control**, not discretion: without it any process that can reach the panel
   reads the token, and a host process that can reach the kernel's network can use it. The edit is outside `src`, so it is
   the lead's, and no M4 hermetic test covers it; A2 checks it live and fails without it.
4. **The task brief's "mounts read-only except the step's output dir"** is answered by M4a-D4. If the lead holds to the
   brief, it needs an ADR on D5's per-project kernel.
5. **F-08** stays open with the owner for everything other than kernel egress (M4a-D12) and T1 deliverables (M4b-D28).
6. **One session per container** (M4a-D3) makes two concurrent runs on one project alternate namespaces, each switch a named
   `kernel_recreated`. Lifting it needs the ADR-0008 amendment named in M4a-D3's Rev.
7. **The `cloud_ok` row bound is per result** (one `sandbox.exec` answer), because the filter is pure and sees one text at a
   time; the TRD's "≤ 20 rows" is read per result, not per prompt. A per-attempt counter needs runtime state (M5).
8. **`n` in an aggregate is bounded but still the cell's claim (Revision 17).** The orchestrator bounds it from the trusted
   profile (`max_n`, §6.1), and a step whose data has fewer than `small_cell_n` units, or an arm with fewer, shows no
   aggregate under `redacted` (it runs blind, §6.3). B9 r3 showed that the residual is reached WITHOUT injection: after a
   suppression or a refusal, the model moved per-arm totals under the whole-dataset `n` and wrote offset or inflated `n`s
   (countk_zero_arm, run_01M765JY171RZY7HYYM56BQ5MM, llm call_seq 16 and 19). **The residual, stated:** under `redacted`, for
   data of at least `small_cell_n` rows, a cell, injected or not, can still:
   - encode a value in an `n` between `small_cell_n` and `max_n`;
   - show statistics of sub-groups or cells of fewer than `small_cell_n` units under a larger honest `n` (one `n` covers a
     whole mapping; e.g. a paired 2x2's discordant cells);
   - show order statistics that equal a single row's value (exact order-statistic CIs);
   - put free text of at most `cell_chars` in titles, keys and string values, which presidio masks only for recognised
     entities.

   All of this stays within `show_max_rows` rows and `cloud_ok_chars` characters per `sandbox.exec` result, so at most that
   times the T1 tool-call cap per attempt. `max_n` counts rows, not units: long-form paired data is bounded at twice its
   pairs. Prompt rules (the analyst charter) reduce this residual but do not enforce anything. Whether small cells and order
   statistics inside larger data need their own rule is an open policy question, for an ADR if adopted. Error text, lengths,
   sizes, hashes, timings and execution counts are no longer channels under `redacted` (§6.3). **What a cell can still choose
   per result, beyond the aggregates:** its `status` (one of five), one exception name from `redacted_enames` (about 70
   names, so about 6 bits), whether the one fixed marker appears (1 bit), and which of its at most 16 `collect` items
   were written (16 bits), so under 30 bits per result.
9. **`KeyError` messages lose column names** under `scrub_values` (a quoted literal) under `cloud_ok`, and every error
   message is withheld under `redacted`. The analyst gets column names from the profile in its contract message instead
   (M4b §7).
10. **`/work` persists across sessions and runs by design (M4a-D4)**, and some libraries read config from the working
    directory (matplotlib reads `./matplotlibrc` first). A file a cell leaves there can change a later cell's figures in the
    same project. It cannot exfiltrate (the filter sees only outputs) and it cannot change a committed artifact (CAS by
    sha256); re-execution checks (A5, B2) would show it. Starting kernels in a per-session directory is the fix if it ever
    bites. **Collection is not exposed to it** (Revision 5): only the live session's own `out_dir` is collected, inside the
    execute (§3.7). A cell can still *read* a file another run's cell left in `/work` (an ended session's `out_dir`
    included) and copy it into its own outputs; that is the cell's own content, which the T1 floor traces like any other.
11. **The WSL VM-restart premise is unverified** (M4a-D14). The run-time check compares the running VM's kernel (`/info`
    `KernelVersion`) with the installed package's (`wsl --version`'s Kernel line), which proves the VM booted the installed
    kernel. If an update fixes the AF_VSOCK issue in a WSL component loaded at VM start **and** leaves the kernel version
    unchanged, a VM kept alive across the update by another distribution would pass. A9 closes it on the PC by running
    `wsl --shutdown` after the update; where the 4.98.0 fix lives is not corroborated (§15), and the lead re-reads it with
    §13.2's release-notes check.

## 14. What M4 does not do (M4a and M4b)

- Edit `substrate_reconciler.py` or any file that the 24 h leg's freeze covers (SCHEDULE rule 6, until 11-13).
- Build `ds-py-ml`, `ds-py-gpu` or `ds-r`, the `gpu` profile, derived-image builds (`/v1/images/build`), `runsc` (all M9 or
  the VPS); a language other than `py`.
- Give any process but sandboxd the Docker socket at runtime; give sandboxd a database role (M4a-D2).
- Put a secret, a token other than the kernel's own, a host path or the CAS into a kernel.
- Relax M3b-D7: until M4b injects `DataPolicyFilter`, data-derived text stays withheld.
- Declare an L2 kernel tool, or grant egress to a T1 run (`egress_bytes` T1 cap is 0, TRD Budgets).
- Estimate resources (ADR-0008 §2, M8). M4 only records the fields.
- Run kernels on an unpatched host, or on any engine other than Docker Desktop (M4a-D14).

## 15. Verified in this session (2026-11-08)

- **The AF_VSOCK escape (M4a-D14).** Corroborated (the lead, 2026-11-08): Docker Desktop 4.98.0's release notes (2026-11-03)
  fix "a container on the WSL 2 backend could bypass the AF_VSOCK restriction. Requires WSL 3.0.3 or later". That sentence
  is the whole basis of the gate and its two minimums. **Not corroborated:** the drafting session read an NVD record
  CVE-2026-112917 (source `security@docker.com`, CVSS 4.0 9.2, a 32-bit `socketcall` bypass); Docker's security
  announcements page does not list that id and the release notes do not cite it, so this file uses the id only as a label.
  The PC on 2026-11-08 (the lead's reading): Docker Desktop 4.96.3 (below the minimum, so A9 needs an update), Engine 29.9.2,
  API 1.56, WSL 3.0.3.0 (at the minimum), kernel 6.18.54.1, seccomp builtin profile active, AppArmor absent (which matches
  M4a-D13's expectation).
- **Bridge gateway mode** (`docker/docs`, `content/manuals/engine/release-notes/28.md`, the 28.0.0 entry): "An address is
  normally assigned to the bridge device in an `internal` network", so containers in it "can access host services listening
  on that bridge address"; the bridge options `com.docker.network.bridge.gateway_mode_ipv4` and `…_ipv6` "now accept mode
  `isolated`, when the network is also `internal`", and such a network "does not have an address on the Docker host". The
  engine API version history does not map API versions to Engine releases; it puts `GwPriority` (Engine 28.0's gateway
  priority) under v1.48, from which the floor of §3.1 is inferred, and the `Version ≥ 28.0` check does not depend on it. Only
  the IPv4 option is set, since the networks have IPv6 off; whether the engine accepts the IPv6 option on such a network was
  not checked.
- **Docker Engine API** (docs.docker.com, the reference and its version history): the newest documented version is 1.56,
  shown with Engine 29.9.3. `VolumeOptions.Subpath` was added in v1.45, `HostConfig.CgroupnsMode` in v1.41, the stats
  `one-shot` parameter in v1.41, `OomScoreAdj` in v1.21 and network `Internal` in v1.22. M0 found Engine 29.9.2 on the PC.
  **Docker's volumes page**: a subpath "must exist in the volume before the volume is mounted"; `readonly` mounts exist.
- **seccomp and AppArmor on Docker Desktop WSL 2:** no authoritative page was found saying whether AppArmor is available
  there. A daemon reports `name=seccomp` under `SecurityOptions` when the default profile applies, so sandboxd checks that
  value live (M4a-D13) instead of assuming it.
- **aiohttp 3.14.5** (this venv, `aiohttp/web.py`): `run_app(..., handler_cancellation: bool = False)`, so a handler runs on
  after its client disconnects (M4a-D19).
- **Python `-I`** (docs.python.org 3.12, "Command line and environment"): `-m` adds the current directory to the start of
  `sys.path`, as `-c` does; `-I` "implies `-E`, `-P` and `-s`", ignores all `PYTHON*` variables, and keeps the script's
  directory and user site-packages off `sys.path` (`-P` suppresses the `-m` prepend).
- **PyPI, 2026-11-08:** `jupyter_client` 8.10.0, `ipykernel` 7.4.0 (Python ≥ 3.11), `nbformat` 5.11.1, `nbclient` 0.11.0,
  `papermill` 2.7.0 (neither is used by the agent, which drives `jupyter_client` itself, as the TRD says; M4b's B2 may use
  nbclient as a test tool), `presidio-analyzer` 2.2.366, `aiohttp` 3.14.5, `docker` 7.2.0 (not used: httpx over the socket).
  `jupyter_client` `main`: `protocol_version_info = (5, 4)`; `KernelClient._async_execute_interactive` exists.
- **Presidio** (`presidio-analyzer` `main`, `conf/default.yaml` and `spacy_nlp_engine.py`): the default model is
  `en_core_web_lg`, and a missing model is downloaded with `spacy.cli.download` at engine start.
- **httpx 0.28.1** (this venv): `AsyncHTTPTransport(uds=…)` exists.
- **Revision 4 reads (2026-11-08):** moby `profiles/seccomp/default.json` (`main`): the `archMap` entry for
  `SCMP_ARCH_X86_64` lists the sub-architectures `SCMP_ARCH_X86` and `SCMP_ARCH_X32`; `socketcall` is in the unconditional
  allow list; `ptrace` is allowed from kernel 4.8 (`minKernel`) and with `CAP_SYS_PTRACE`. W0a pins the file at the
  daemon's release tag, not `main`. Docker's build-context page: a Dockerfile-specific ignore file sits next to the
  Dockerfile, is named after it (`<name>.dockerignore`), and "takes precedence over the `.dockerignore` file at the root of
  the build context". Squid's `acl` documentation (squid-cache.org, current): `dstdomain` is `[fast]` and tries a reverse
  lookup for an IP-based URL; `-n` "disable[s] lookups and address type conversions"; `dst` is `[slow]`. Docker DNS:
  CVE-2024-29018's advisories (Ubuntu, Debian, OSV) say moby 26.0.0, 25.0.5 and 23.0.11 stopped forwarding DNS from
  `internal` networks, and the 26.0.2 notes read "Do not forward requests to external DNS servers for a container that is
  only connected to an 'internal' network"; the advisories also say Docker Desktop was not affected by the loopback case.
  **Not verified:** that Engine 29.9 under Docker Desktop answers a kernel's external query with a failure and sends
  nothing upstream (A8's DNS cell is the proof); that PID 1 in a container whose agent installs no `SIGSTOP` handler is
  immune to `kill(1, SIGSTOP)` from inside the namespace (pid_namespaces(7) says so; A8 checks it); the Python modules
  ipykernel imports after start (M4-2 records the list).
- **Squid:** upstream `SQUID_7_8` released 2026-10-30; Docker Hub `ubuntu/squid` tags `7.2-26.04_edge` (pushed 2026-11-07) and
  `6.6-24.04_edge` (2026-05-07).
- **In this repository:** `compose.yaml` (`name: dsagents`; volumes `dsa_pg` and `dsa_cas` with no `name:`, so compose
  prefixes them; no sandboxd, no `dsa_projects`, no memory limits; the orchestrator has no workspace mount);
  `images/core/Dockerfile` creates only `/srv/dsa/cas` owned by 10001; `0001_core_tables.sql` has `core.events.run_id text
  NOT NULL REFERENCES core.runs`; migrations up to 0037; M1's kinds include `sandbox.queued`, `sandbox.kernel_started`,
  `sandbox.oom`, `sandbox.timeout`, `sandbox.reaped`, `sandbox.egress`, `artifact.published` and `step.progress`;
  `plan/canonical.step_seed`; `Pins.images`; `runtime.RuntimeDeps.egress_filter`; `runtime._TOOL_ERRORS` is
  `(RecordedCallError, ValueError, LookupError, OSError, TypeError, ArithmeticError)`; the preview source is
  `input:<binding name>`; `tools/registry.py` declares `sandbox.exec` and `sandbox.exec.*` at L1, `data_derived`;
  `engine/substrate.CallKind` includes `sandbox`. No `src/ds_agents/policy/` or `images/ds-py/` exists.
- **Not verified, left to the packages:** the socket's group id inside sandboxd on Docker Desktop (M4-12 measures it); whether
  Squid's access log gives the `CONNECT` host in the format M4-4 parses; that Squid's `dst` check and its connection use one
  resolution (M4-4 records the finding; A7's rebinding row is the pass condition, and egress stays cut until it passes);
  whether ipykernel inserts `''` or the working directory into `sys.path` (the kernel starts in the read-only `/`, so such an
  entry reads only the image before the setup cell strips it); the
  encoding of `wsl --version`'s output (M4-11 parses both); that compose leaves a service's hostname as its container id
  (M4-1's `stack_mismatch` lookup; A1 proves it); presidio's runtime cost per output on the PC (M4-6 records it); the cost of
  the disk watcher's tree walk on a large `/work` (M4-1 records it).
- **IPython `main`** (read 2026-11-08 on GitHub): `IPython/paths.py` `get_ipython_dir()` takes `IPYTHONDIR`, else
  `~/.ipython`; when that directory exists and is not writable it warns "IPython dir '…' is not a writable location, using a
  temp directory." and uses `tempfile.mkdtemp()`. `IPython/core/application.py`: `config_file_paths` defaults to `[]`; the
  profile directory and `ENV_CONFIG_DIRS`/`SYSTEM_CONFIG_DIRS` are appended, never the working directory. The startup-file
  behaviour (`profile_default/startup/*.py` run at start) is IPython's documented mechanism, not re-run here (ipykernel is not
  in this venv); M4-2's `-m kernel` test reproduces it. jupyter_core 5.9.1's `jupyter_data_dir()` under `HOME` and its
  user-before-environment order are the round-1 reviewer's reading of `paths.py`, not re-read here.
- **Revision 5 reads (2026-11-09, this session's venv: Python 3.12, scipy 1.18.1):** `signal.getsignal(SIGINT)` is
  `default_int_handler` and `SIGTERM` is `SIG_DFL` (so `SIGINT` is deliverable to a Python PID 1 from its namespace,
  pid_namespaces(7)); the round-3 reviewer's `wsl.exe --version` on the PC printed both `WSL version: 3.0.3.0` and `Kernel
  version: 6.18.54.1-1`; nbformat `main`'s `nbformat.v4.5.schema.json` (the reviewer's copy in the session scratchpad) has
  `kernelspec` `"required": ["name", "display_name"]` (M4b §6.1). **Not verified:** that a Docker Desktop or WSL update
  restarts the shared WSL VM, and in which component 4.98.0's AF_VSOCK fix lives (§13.11); the inode count of the PC's
  Docker Desktop ext4 disk (A10 reads `inodes_free_pct`); the disk watcher's walk time at `DSA_SANDBOX_WORK_QUOTA_FILES`
  (M4-1 records it).
- **Python `-P -s`** (the same docs page): `-P` stops the `-m` prepend of the current directory and `-s` keeps user
  site-packages off `sys.path`; neither implies `-E`, so `PYTHONHASHSEED` stays in force. Reproduced by the reviewer in a
  scratchpad: `python -m stub` imported a `dsa_kernel` planted in the working directory, `python -P -m stub` did not.
- **Revision 7 reads (2026-11-09):** Docker's `json-file` driver page: `max-size` "Defaults to -1 (unlimited)", `max-file`
  "Defaults to 1" and is effective only with `max-size`; the `local` driver page: `max-size` 20m, `max-file` 5 ("A positive
  integer"), compression on by default. `jupyter_client` `main`'s `launcher.py`: on a non-Windows host `_stdout, _stderr =
  stdout, stderr`, passed to `Popen` unchanged (redirection to `os.devnull` only under `pythonw.exe`), so a kernel inherits
  the agent's descriptors unless the caller passes others; the 8.10.0 tag was not read separately. This venv (Python
  3.12.13, httpx 0.28.1): `os.DirEntry.is_dir` has signature `(*, follow_symlinks=True)`; `httpx.ConnectTimeout`'s bases
  are `TimeoutException, TransportError`, `ConnectError`'s `NetworkError, TransportError`. `artifacts/cas.py`: `put_bytes(data:
  bytes)` hashes and writes in memory; only `put_file(src: Path)` streams, by path. **Not verified:** Docker Desktop's
  `daemon.json` log defaults; how the `local` driver behaves at `max-file` 2 beyond the documented bound (A8 measures it).

## 16. Review revision (2026-11-08)

An independent review of the first draft found defects; each was fixed here or in `M4b.md`. Changed in this file: M4a-D3
(one session), D5 (`allowed` ids), D7 and D18 (stack scope), D9 (`-I`), D11 and D20 (filter v1), D14 (fail-closed host gate),
D15 (`DSA_RNG`), D16 (isolated gateway), D17 (disk ceiling), D19 (execute at most once); §3.4 (dedupe, deadline, disk
watcher, `kernel_seq`), §3.6 (destination guard), §3.7 (descriptor-only collect), §4.2 (`setup_code`, `ShowLimits`), §6
(block parsing, aggregate shape, traceback scrub, per-result bounds, profile min/max, previews by kind), §7 (client errors,
`ShowLimits`, `AgentResult`), §8 (no probe events), §9, §11, §12 (A9 first; A2, A7, A8, A10 rows), §15 (the CVE's source).

**Second revision (2026-11-08, after verification of the first).** D9 and §4.1-4.2 (kernels run `-P -s`; the setup cell
strips writable paths and no longer imports `dsa_kernel.profile`); D14, §3.1, §3.4, §7, §8, §12 (the snapshot's
`wsl_version` corroborates `DSA_WSL_VERIFIED` at run time; `host_unpatched` as a create and execute refusal; the provenance
rests on the 4.98.0 release notes, the CVE id is a label); D18 and §3.1 (`stack_mismatch` from sandboxd's own compose label);
D19 and §3.4 (the dequeue check, per-session bodies bounded by bytes, an evicted key answers `lost`); D20 (no per-run pin
until `Pins.filter`); §3.3 (`500 network_not_isolated` listed); §3.6 and A7 (rebinding not assumed; v6 unspecified and
mapped ranges blocked; egress stays cut until the rebinding row passes); §4.3 (every `text/*` masked, other MIME keys
removed); §5 (the full `ds-py` list); §6.2 (`col`); §6.3 (aggregates count toward the `cloud_ok` bound; `arms.counts` kept
whole; `min`/`max` null, not absent; wide-form labels); §13.2-13.3 (the control-panel deny-list is a required control,
checked in A2).

**Revision 3 (2026-11-08, after round 1 of the convergence review).** D9, §3.2, §4.1, §6.3 and M4-2/M4-3 (no pre-setup loader
reads a writable directory: `IPYTHONDIR`, `JUPYTER_CONFIG_DIR` and `JUPYTER_DATA_DIR` in the read-only image, the kernel spec
built in code with no lookup by name, `/tmp` emptied before each session; the `kernel_create` golden is regenerated with the
three variables; planted startup, config and kernelspec files tested); D11, §6.1, §6.3, §13.8-13.9 and M4-6 (under `redacted`
an error shows only an allow-listed exception name, `FILTER_V1.redacted_enames`, never its message or traceback; `ENAME`
withholds a non-identifier `ename` under every policy; §4.3 masks `ename`; a per-result cap on aggregate rows and characters
under `redacted`; the residual of a false `n` stated and bounded; the sentinel golden's hand-built bundle case corrected and
exception cases added); §6.3, §7 and M4-1/M4-6 (client errors are exactly `sandbox_error <code>` and pass the filter, so
M4b-D8's refusal stays repairable); D14, §3.4 and M4-1 (a null `wsl_version` is `host_unknown`, kernels continue; only a
parsed downgrade or mismatch, or `off` on Docker Desktop, is `host_unpatched`; the `off` case is an ADR-0008 §1.3 f/i
amendment listed in M4b §14); D19 and §3.4 (at most once within one sandboxd process); §3.4 and M4-1 (`kernel_seq` is never
null under D7); §8 and M4-11 (the host notice's dedupe key carries the heartbeat's `beat_at`); §13.10 (`/work` config
residual); §15 (IPython paths read). Rejected: none.

**Revision 4 (2026-11-08, after round 2 of the convergence review).** D11, §6.3, §13.8 and M4-6 (under `redacted` no marker
carries a count: every dropped block of a result folds into one fixed marker, the error marker is `[error <ename>: message
withheld]`, the `<exec>` header keeps only `status` and `kernel_seq`, `<written>` only `name`; the residual restated in bits;
sentinel cases for lengths, per-character prints, file sizes, error lengths and `execution_count`; `FILTER_V1` keeps its
version, since nothing is deployed); D3, §3.3, §3.4, §7 and M4-1 (one live kernel container per project, `project_busy`
outside the FIFO); D9, D10, §3.2, §4.1, §4.2, §3.4, W0a, M4-1, M4-2 and A8 (the agent is PID 1, non-dumpable, kills and reaps
every process and wipes `/tmp` before and after each session, gives kernels no `KERNEL_TOKEN`; kernels start in `/` and the
setup cell checks `sys.modules` for writable-path modules, strips `sys.path`, then moves to `/work`; `setup_code` is a W0a
function that sandboxd recomputes; A8's `SIGSTOP` row, which could not pass, replaced by `ptrace`, signal and `setsid`
cells); §6.3's profile row (profile provenance closed by the above; the tool pins `input`, `sha256`, `image_digest` and
`profiler`, M4b §7 bounds `dtype`, `media_type`, `profiler` and the column count; a flagged arm column's labels are hashed
under `cloud_ok` too); §3.6, M4-4 and A7 (fast `src`/`dstdomain -n` denials before the slow `dst` guard, so no ungranted name
is resolved; a zero-query cell); D16, A8 and §15 (kernel DNS: CVE-2024-29018's fix read, a zero-query A8 cell that fails A8
if a query arrives); D13, §3.2, W0a and A8 (sandboxd's seccomp golden: x86_64 only, no `socketcall`); §3.4, §4.2, §9 and
M4-1/M4-2 (`DSA_SANDBOX_RESULT_BYTES`, `DSA_SANDBOX_IMAGE_BYTES`, a bounded streaming read of the agent's answer); §6.1 and
M4-6 (`local_only` passes every ruled source unchanged; `ENAME` and the client-failure rule apply under `cloud_ok` and
`redacted`; `KernelIsolationError` added and the ename test names the synthetic names); §5 and M4-3 (the build context is
the repository root, with `images/ds-py/Dockerfile.dockerignore`); §8 and M4-12 (the orchestrator mounts `runtime/host`
read-only; ADR-0008 row 17 amendment listed in M4b §14); §12 (A3 after A9 and before A1); W0a (`images/ds-py` on pytest's
`pythonpath`). Rejected in part: the A8 cell that stalls the agent by CPU starvation inside the cgroup, because nothing
guarantees the starvation (the agent shares the cgroup's CPU quota by the kernel's fair scheduling), so the cell could not
reliably pass or fail; the deadline stays proven by M4-1's stalled fake agent. Not adopted: bucketing `duration_ms` and
`mem_peak` (dropped under `redacted` instead, which is simpler and leaks nothing).

**Revision 5 (2026-11-09, after round 3 of the convergence review).** D17, §3.4, §7 (`Health`), §9, M4-1, A8 and A10
(**inodes and entries**: an inode floor `DSA_SANDBOX_INODE_FLOOR_PCT` on `f_favail` and a per-project entry quota
`DSA_SANDBOX_WORK_QUOTA_FILES`, acting like the byte rules; the walk stops past either quota and runs in a worker thread,
never on the event loop; red-team cells for empty-file floods and a loop that stays responsive); §3.3, §3.4, §3.7, §4.2,
§6.3, §7, W0a, M4-1, M4-2 and A8 (**collection is part of the execute**: `ExecuteRequest.collect` is read after the agent
answers and before the FIFO's next execute, the hashes are stored with the body for deduplicated repeats, and the
`/collect` route is dropped; **each session has its own `out_dir`**, `<out_root>/<cell_id of its first execute>`, created
exclusively by the setup cell, so only the live session's files can be collected and a planted path fails the session
`KernelIsolationError`; the profile-provenance sentence of §6.3 corrected, since D3's FIFO does run another session's cell
after an execute; `AgentExecute` carries `out_root`); D14, §3.4, §7, §8, M4-1, M4-11, A1, A9, §13.11 and §15 (**the running
VM's kernel**: `HostSnapshot.wsl_kernel_version` from `wsl --version`'s Kernel line, compared with `/info` `KernelVersion`'s
numeric prefix, a mismatch `host_unknown`; the VM-restart premise stated as unverified; A9 runs `wsl --shutdown` and
records both versions; `Health` gains `vm_kernel` and `wsl_kernel_snapshot`; the doctor's `wsl` check compares the two kernels); D10, §4.1, M4-2 and A8 (**signals**: before
it serves the agent sets every catchable signal but `SIGCHLD` to `SIG_IGN`, since a namespace member can deliver to PID 1
exactly the signals it handles and CPython handles `SIGINT`; the `SIGCHLD` handler only wakes the reaper; a kernel stays
interruptible; A8 sends the deliverable signals and a `SIGCHLD` flood); D19, §3.4, §9 and M4-1 (the accepted keys are kept
per process, `(kernel_id, session, cell_id)`, bounded by `EXECUTE_KEEP_KEYS`, so a kernel recreated under the same id still
deduplicates); D3 and §3.4 (a stopped kernel's execute answers `404`, and the attempt's next tool call recreates it;
M4b §5.2 maps the `404`); §5, W0a and M4-3 (the pin file's `profiler_version`, read from `dsa_kernel/profile.py`'s
`__version__` line without importing it, for M4b's provenance check); §6.2, §10, M4-2, M4-6, S1 and A11 (`dsa_kernel.pii`
imports presidio lazily through `_engine()`; the default suite uses `tests/policy/fake_pii.py`, runs on `.[dev,checks]` and
never skips for a missing dependency; real presidio in the image, without egress, is the new live row A11); §6.3's profile
row (the reason for nulling `min` and `max` restated: an extreme singles out an individual, while a quartile of at least
`small_cell_n` values does not say whose it is). **Rejected in part:** nulling `q25`, `q50` and `q75` under `redacted` for
small samples, because `numeric` is already dropped below `small_cell_n` values and the TRD's small-cell rule (`n ≥ 10`) is
the one `show` applies to every aggregate, medians included; the reviewer's observation that a quartile can equal a record's
value holds and is now the stated reason. **Corrected from the finding:** the reviewer's `os.mkdir`-only `out_dir` would
fail every recreated session of an attempt, whose `out_dir` legitimately exists, so `out_dir` became per session.

**Revision 6 (2026-11-09, final pass round 1).** D17, §3.4, §9, M4-1 and A8 (**the walk fails closed**: it is
sandboxd's own, descriptor-relative with `O_NOFOLLOW`, and any `OSError` on an entry but the `ENOENT` of an entry deleted
during the walk, or a depth past the new constant `WALK_MAX_DEPTH`, counts the project as over quota; red-team cells for a
`chmod 0300` directory and a deep chain); §3.7, §4.2, W0a, M4-2 and A8 (**`out_root` is made component by component**
from a descriptor of `/work` with `dir_fd` and `O_NOFOLLOW`, never `os.makedirs`, so a symlinked parent fails the session
`KernelIsolationError` instead of every collect answering `outside_work`); D19, §3.3, §3.4 and M4-1 (**the key check runs
first**, before the kernel lookup and every `409`, so a finished execute re-issued after its kernel was reaped gets its
stored body, and `404` means a key never accepted; a key past `EXECUTE_KEEP_KEYS` is "never sent twice" only while held);
§4.2, §3.4, D19, M4-1 and A8 (**`out_root` carries sandboxd's `boot_id`**, so a re-issue after a sandboxd restart, which
answers `404` until its kernel is recreated and then runs once in a fresh session, never meets the `out_dir` its first run
created; A8's glob gains a level); §3.4, §4.1 and M4-1 (**ending a kernel** is a `kill` or `DELETE ?force=true`, never a
Docker `stop`, whose `SIGTERM` the agent ignores); §3.4, M4-12 (**sandboxd's `mem_limit` covers the key set** at the cap,
measured); §3.4, A10 and M4b §14 (**`statvfs` reads the projects-volume mount**, cross-checked against `df` and `df -i`);
§6.3 and M4-6 (`<collect_failed name>` in the `redacted` rebuild, without its code, so §13.8's 16 bits hold); §7, W0a and
M4-1 (`SandboxUnavailable.sent`, for ADR-0008 §1.4's `on_error` and M4b's profiler body); §11's M4-8 row and A8 (ADR-0008
Follow-ups' "cell that kills the kernel agent" live check read as amended in M4b §14; the kernel killed from the parent namespace answers
`lost`); A8 (the empty-file cell closes each descriptor, spreads files over subdirectories and records `RLIMIT_NOFILE`).
**Narrowed:** the walk skips `ENOENT` rather than failing closed on it, because a cell that deletes its own temporary files
while the walk runs would otherwise be interrupted at random; the key set's memory is a sizing rule for M4-12 with digests
allowed, not mandated. **Corrected from the findings:** `os.fwalk` also skips an unopenable directory through `onerror`
and holds one descriptor per level, so the fix is sandboxd's own walk with a depth bound, not a switch to `os.fwalk`.
**Verified this revision:** CPython 3.12.13's `os.py` (`walk` catches `scandir`'s `OSError`; `fwalk` skips through
`onerror`; `makedirs` accepts a symlinked directory through `path.isdir`); the Engine API v1.48 spec (`kill` defaults to
`SIGKILL`; `stop` waits `t` or the daemon-wide default when `StopTimeout` is omitted; `DELETE ?force=true` kills first);
ADR-0008 §1.3 e's `statvfs` line, §1.4's `on_error` release, and Follow-ups' agent and `df` live checks and its
`statvfs` Not-verified item; `images/core/Dockerfile`'s `USER 10001:10001` and `compose.yaml`'s
`cap_drop: [ALL]` with no `user:` override; 1,000,000 keys at about 285 MiB as tuples and 87 MiB as 16-byte digests
(tracemalloc). **Not verified:** Docker Desktop's default `RLIMIT_NOFILE` for a container; the stop timeout on the PC's
daemon; what overlayfs reports for a `read_only` root; and that this Windows host can run the descriptor-relative code at
all (it has no `O_NOFOLLOW`, `O_DIRECTORY`, `dir_fd` or `os.fwalk`, checked), so the walk's hermetic tests use an
injected `os` layer and the setup cell's symlink case runs in A8 only; M4-1's existing descriptor tests for §3.7's collect
meet the same limit, which this revision leaves to the lead. Rejected: none.

**Revision 7 (2026-11-09, final pass round 2).** D17, §3.4, M4-1 and A8 (**the floor's actions have one definition**,
§3.4's: D17 had promised that every condition stops a writing kernel while §3.4 stopped one only for a project quota;
now, below either floor, sandboxd also kills every kernel with no execute in flight and every kernel whose execute is
still running one watcher pass after its interrupt, which answers `lost`; D17 says the walk is best-effort against an
adversarial cell, since an entry renamed during the walk is skipped as `ENOENT`, and that the floor and its kill are the
guarantee; an M4-1 case and an A8 `setsid` writer cell); §3.7, §7, M4-1, M4-6 and M4b §5.2 (**collect errors are
total**: the new code `unreadable` for any `OSError` other than `ENOENT`/`ENOTDIR` (`not_found`) and `ELOOP`
(`outside_work`), `EACCES` from a cell's `chmod` among them, and collection never raises out of the execute); §3.2, §4.1,
§15, M4-2 and A8 (**the container log is bounded**: `HostConfig.LogConfig` fixed at the `local` driver, two files of 10
MiB, and kernels started with stdout and stderr `DEVNULL`; an A8 cell writes 1 GiB to `sys.__stdout__`); §3.4 and M4-1
(**a symlink in `/work` is one entry from `lstat`**, never opened, and only a directory's `ELOOP` fails closed); §4.2 and
A8 (**any `OSError` while making `out_dir` is `KernelIsolationError`**, a planted `0500` component included); §3.4 and
M4-1 (**a queued execute whose kernel ends** is removed unsent, its key forgotten, and answers `404`, since its cell never
ran); §3.4, §3.7, M4-1 and M4-12 (**collect items are read and stored one at a time under one process-wide lock**, so
sandboxd's memory sum gains one `DSA_SANDBOX_COLLECT_MAX_BYTES`); §7 and M4-1 (`ConnectTimeout` gives `sent` false); §3.7
(an absolute or `..` path answers `outside_work`; M4b's `Collect.path` refuses both first). **Narrowed:** the collect
buffer is bounded by a process-wide lock rather than one `DSA_SANDBOX_COLLECT_MAX_BYTES` per live kernel, which would have
grown `mem_limit` with the kernel count for a case the lock handles at the cost of serialising large collects across
projects; the `0500`-component case runs in A8 only, as the symlinked one does, because the setup cell's `dir_fd` calls do
not exist on the Windows host. **Corrected from the findings:** the log bound is the `local` driver with a fixed size, not
`none`, so a kernel's agent lines stay readable; whether `docker inspect` fills `LogPath` for that driver is unverified,
so A8 measures the container's directory under the data root. **Verified this revision** (this venv, Python 3.12.13):
Docker's `json-file` page (`max-size` "Defaults to -1 (unlimited)") and `local` page (20m, 5 files, `max-file` "A positive
integer"); `jupyter_client` `main`'s `launcher.py` (stdout and stderr passed to `Popen` unchanged off Windows, so a kernel
inherits the agent's); `os.DirEntry.is_dir`'s `follow_symlinks=True` default; httpx 0.28.1's `ConnectTimeout` bases
(`TimeoutException`, not `ConnectError`); `artifacts/cas.py`'s `put_bytes(data: bytes)`; no log option anywhere in the
repository. **Not verified:** the rename race and the block-size undercount (reasoned from POSIX and ext4, not run);
Docker Desktop's `daemon.json` log defaults; the 8.10.0 tag of `jupyter_client` (read `main`); that ipykernel 7.4 keeps
the original stdout reachable from a cell (neither package is in the host venv; A8's cell is the proof). Rejected: none.
**Consistency fixes (2026-11-09):** §8 and M4-11 (the `host_snapshot` probe reads only sandboxd's health, `unknown` when it does not answer, its detail string fixed; "previous heartbeat" is the freshest `orchestrator` row of any instance before a process's first beat, with a restart test), M4-12 (no `runtime/host` mount in the orchestrator: ADR-0008 A3 withdrawn), §2 (no M4 package emits `service.recovered`), §3.4 (the `statvfs` amendment landed as ADR-0008 A6), and M4-8, A8, A10 and Revision 6 (citations moved from "ADR-0008 §8" and stale line numbers to ADR-0008 Follow-ups and section names).

**Revision 8 (2026-11-09, the lead, from W0a's build).** §2 and ADR-0008 §1.3 c (amendment A7): the table CHECK is named
`sandbox_executions_oom_cause_iff_killed`, because M1's DDL rule refuses a generated name; the migration still copies the
ADR's `CREATE TABLE` byte for byte. §3.2 and W0a: the seccomp upstream is moby's profile as vendored into the engine tree
since v29 (`vendor/github.com/moby/profiles/seccomp/default.json` at tag `docker-v29.9.2`, commit `0367cbeb49b9`),
recorded in `tests/sandboxd/test_contract.py`'s `UPSTREAM_SOURCE`. §6.2: the setup cell calls
`dsa_kernel.show.set_limits(*, small_cell_n, cell_chars, max_rows)`, which M4-6 defines (keyword-only; it sets the
module's limits for the session). §7: `KernelCreate.image` and the pin file's image keys are `ImageNameStr`
(`^[a-z][a-z0-9]*(-[a-z0-9]+)*$`), since `NameStr` has no hyphen and the image is `ds-py`. §3.4 and M4-1: sandboxd runs
`check_execute_response`'s source checks on the agent's raw answer (parsed JSON) **before** validating it as
`AgentResult`, so a lone surrogate, a NaN bundle or a negative measurement is replaced and listed in `invalid`, never a
validation error that loses the answer. §10 and W0a: `images/test/Dockerfile.dockerignore` (W0a) keeps `tests` in the
build context and excludes `**/.env`, `**/.env.*`, `.git`, `.venv`, `.claude` and `var`.

**Revision 9 (2026-11-09, the lead, from wave 1's build: M4-1, M4-2, M4-6, M4-11).** §4.2 and §9: `AgentExecute` gains
`timeout_grace_s: int` (1..3600), which sandboxd fills from `DSA_SANDBOX_TIMEOUT_GRACE_S` (the container env carries no
`DSA_*`, §3.2); at `timeout_s` the agent interrupts, waits up to the grace for the cell to stop, then always shuts the
process down and ends the session (status `timeout` either way). §4.2: the agent's non-200 answers are fixed-code bodies
`{"error": {"code"}}` (400 `bad_request`, 401 `unauthorized`, 404 `not_found`, 413 `too_large`, 500
`session_start_failed | masking_unavailable | purge_failed | agent_error`); sandboxd treats any non-200 answer to
`/execute` as `lost` and stops that container. A cell that kills its kernel answers `error` with `ename` `KernelDied`; a
failing setup cell answers `error` with `started` true, `setup_code` set and no outputs. §4.3 and §6.2: the names are
`dsa_kernel.show.aggregate_ok(payload, limits)` (`limits` a mapping with `small_cell_n`, `cell_chars`, `max_rows`),
`dsa_kernel.pii.scan(text, sample_rows=1)` and `dsa_kernel.pii.mask(text)`; "a string value" in §4.3 reads "a string key
or value" (a flat mapping's keys are scanned too); under `mask_pii` a bundle's `metadata` is emptied and the spilled full
text is the masked text. M4-2's default tests import `tests/policy/fake_pii.py` (it exists now). §6.1: a quoted literal
keeps its quotes, `'<value>'`; `show` raises `TypeError` past `max_rows` (visible, never a silent cut); a suppressed row
is the whole row replaced by the marker. §6.3, `profiler.profile`: non-JSON text is `[withheld: malformed_blocks]`, JSON
that is not a `DataProfile` is `[withheld: not_a_profile]`; until M4-5a lands M4b §7's `DataProfile`, `data_policy.py`
keeps its field-for-field copy, which M4-5a replaces with an import. M4b §5.2's error block is `<ename>: <evalue>` on its
first line and the traceback after it (M4-5 writes that form); the filter takes the text before the first `:` as the
ename and validates it against `ENAME` on every line it appears. §3.4: a create answers `409 disk_low` while its project
is over its ceiling even after that project's kernel was stopped (sandboxd keeps the project's last walk result until a
walk under the ceiling); startup checks `stack_config` before `stack_mismatch`; the `dsa.image` label is `ds-py`. §8:
the orchestrator's host-state notice goes to `DSA_TELEGRAM_ALLOWED_USER_ID` (the owner's private chat id), which M4-12
passes to the orchestrator; M4-12 also mounts `./contracts:/srv/dsa/contracts:ro` into sandboxd for the seccomp golden.
§10: `tests/kernel_agent/__init__.py` exists (W0a's `test_setup.py` is now `tests.kernel_agent.test_setup`). S2's run
is `docker run --rm --network none --read-only --tmpfs /tmp --tmpfs /work:uid=10001,gid=10001 dsa/test:<commit>`, whose
command adds `--basetemp=/work/pt` (the agent's purge empties the runner's `/tmp`, pytest's default base) and
`--ignore=tests/test_settings_allowlist.py` (it reads `.claude/settings.json`, which the context excludes); on wave 1's
tree it gave 19 passed.

**Revision 10 (2026-11-10, the lead, from wave 1's fix wave).** §3.4, the project quota: Revision 9's "a create answers
`409 disk_low` while its project is over its ceiling" is **withdrawn**. With M4b's create before every `sandbox.exec` it
locked an over-quota project out for good, since no cell could run to delete files. `409 disk_low` is the two floors'
only. The rule is §3.4's text read literally, with no reprieve: on each pass that finds a project over either quota, its
running cell is interrupted (`DiskQuotaExceeded`), and its kernel is stopped if no execute is in flight. A create for that
project is admitted as any other, so its next `sandbox.exec` runs in a fresh kernel and can delete files; a cell still over
at the next pass is interrupted again. sandboxd does not try to detect a write between executes (the bounded walk cannot
see one past `DSA_SANDBOX_WORK_QUOTA_FILES + 1` entries); the bound on bytes and inodes stays the floors and their kill
(M4a-D17). The reaper's idle-CPU rate divides by the span between the two stats reads (`Stat.at`), never by the pass's
start. §4.3, masking long text: `dsa_kernel.pii` gains `spans(text) -> list[tuple[int, int, str]]` (start, end, entity
type; M4-6), and `mask(text)` replaces the union of overlapping spans (a span that starts inside a kept one extends it;
the merged span takes the first span's type). The agent (M4-2) masks a text longer than `MASK_CHUNK_CHARS` by scanning
windows of the **original** text that overlap by `MASK_OVERLAP_CHARS` (4,096), mapping each window's spans to global
offsets, merging them, and replacing once; an entity longer than the overlap is not guaranteed (a known ceiling; no
recogniser's entity comes near it). Streams are masked once per stream name, joined, when the cell ends, never per flush;
the joined text stays bounded by `DSA_SANDBOX_OUTPUT_BYTES` (chunks kept in a list, joined once). The agent normalises the
cell-controlled fields of an output: an `execute_result`'s `execution_count` that is not an `int` becomes `null`, and a
`stream` whose `name` is not `stdout` or `stderr` is dropped. An error whose `ename` does not match `ENAME` has every
occurrence of the raw ename string in `ename`, `evalue` and `traceback` replaced by `<ename withheld>` by the agent, at
every policy, before the answer leaves it; M4-6's filter keeps its first-line check as a second line of defence. A flagged
aggregate key is replaced by its entity type; when two keys collide after that, the aggregate is withheld
(`aggregate_shape`). §8: two orchestrators may each send a host-state notice for one change (a duplicate, never none).

**Revision 11 (2026-11-10, the lead, from wave 1's second fix wave).** §4.3, masking streams: the spans are computed on
each stream name's text joined in arrival order; the replacements are then applied to each adjacent run of that name by
offset, so output order is kept, and a span that crosses runs is replaced in the run where it starts and its remainder is
removed from the runs it reaches. **Memory under `mask_pii` is bounded:** per stream name the agent keeps at most
`MASK_HOLD_BYTES` (64 MiB, a constant) of text until the cell ends; past it the rest is dropped and the run ends with the
same truncation marker the unmasked path writes past `DSA_SANDBOX_OUTPUT_BYTES`, and the spilled `cell_<id>.txt` holds the
masked kept text only. Display and execute-result bundles are shaped when they arrive (an over-size image spilled or
dropped as before), and only their text parts are held, each within `DSA_SANDBOX_OUTPUT_BYTES`. A masking test must place
a value across a window end (the overlap) so that removing the overlap turns it red. §6.1: `redacted_enames`' synthetic
names are `DiskQuotaExceeded`, `DiskLow`, `KernelIsolationError`, `KernelDied` and `KernelSetupTimeout` (the agent's own
names; none carries data). §3.3, M4-1's client: `SandboxClient.execute(kernel_id, request, *, read_timeout_s: float | None
= None)`; `None` keeps `timeout_s + 300`, and M4b's `sandbox.exec` passes the step's remaining `wall_s + 30` (M4b §5.2).
§3.4: a kernel stops being "pinned" when its first execute is accepted, as when its creator first sees it ready, so the
floor kill and LRU eviction treat a queue-admitted kernel that ran a cell like any other. M4-1's walk-time test at
`DSA_SANDBOX_WORK_QUOTA_FILES` is opt-in (`DSA_S2_WALK_TIME=1`) and S2 runs it once with `--tmpfs /work:...,nr_inodes=2m`;
the lead records the printed time in `docs/notes/M4a.md`. M4-2's late-import list `tests/kernel_agent/late_modules.v1.json`
is written by the lead from an S2 run's failure message and committed with M4-2.

**Revision 12 (2026-11-10, the lead, from wave 2's build: M4-3, M4-4).** §5: `.gitattributes` pins `images/** text eol=lf`
(the lead's file), since `dsa images build` hashes the lock and the Dockerfile byte for byte and the owner's checkout has
`core.autocrlf` true. `dsa images build` also tags each image it builds `dsa/<name>:id-<first 12 hex of the image id>`, an
immutable per-id tag, so a rebuild that moves `dsa/<name>:<lock hash>` never leaves a pinned `allowed` id untagged and
prunable; it still removes nothing. The final stage's lint covers what the Dockerfile adds; the base image's own `pip` and
`apt` stay (accepted). §3.6: sandboxd finds the egress container by the labels `com.docker.compose.project=<DSA_STACK>` and
`com.docker.compose.service=egress`, never by a global container name (M4a-D18), and refuses a grant with `500
egress_unavailable` when none or more than one matches. `EgressBackend` gains `startup()` and `aclose()`: `Sandboxd.startup`
calls `egress.startup()` (which revokes every grant file and disconnects egress from every project network it is attached
to) before its own cleanup, and shutdown calls `aclose()`; M4-1 wires them in `app.py` after its polish wave. The access
log that a revoke reads is read from its end, bounded to `log_lines` lines and a fixed byte cap, never whole. The egress
base digest, its 14-day check and the Squid resolution finding are the lead's, recorded in `docs/notes/M4a.md` from the
pinned release's source or documentation; egress stays cut (compose profile `egress`) until A7's rebinding row passes
live.

**Revision 13 (2026-11-10, the lead, from the M4-4 fixes and M4-1's egress wiring).** §3.6: `aclose()` revokes every
live grant at shutdown (fail closed); a revoke's `truncated` is 1 when part of the access log could not be read, and
lines that do not parse count into it (the frozen shape is unchanged). §3.1 and §3.5: sandboxd calls `egress.startup()`
only once its own §3.1 checks have passed, and calls `egress.aclose()` at shutdown only if `startup()` was reached (a
refusal before it never touches the backend, so a `stack_mismatch` cannot revoke another stack's grants). If
`egress.startup()` raises, sandboxd ends this stack's kernels (the kernel half of the §3.5 cleanup), logs a fixed
`egress_startup_failed` ERROR and refuses to start with cause `egress_unavailable` (exit 2); it does not remove the
project networks, since egress may still be attached to them. Until a backend is wired (egress is cut), both calls are
skipped.

**Revision 14 (2026-11-10, the lead, from wave 3's build: M4-12, M4-8).** §11 M4-12: the `dsa_projects` volume is
declared `name: ${DSA_STACK:?}_projects` with `external: true`. Compose never creates or removes it, so a check project's
`down -v` cannot delete the owner's volume even when `.env` names the owner's stack; it is created once per stack with
`docker volume create <stack>_projects`, a check project sets its own `DSA_STACK` and creates its own volume, and sandboxd
still refuses to start when it is missing (`volume_missing`) or when `DSA_STACK` is not its compose project
(`stack_mismatch`). M1's scoping test exempts only `external: true` volumes. The Docker socket's group inside a container
on Docker Desktop was measured by the lead on 2026-11-10 (`gid=0 uid=0 mode=660`): sandboxd's `group_add` is the literal
`["0"]`, with no new setting; a VPS host re-measures and changes that line. §9: sandboxd receives `DSA_SANDBOXD_TOKEN` by
compose interpolation from `.env` (as the gateway receives its token) and the orchestrator from `.env.orchestrator`
(`dsa secrets split` writes it, never prints it). Every service's `mem_limit` stands as built (postgres 2g, migrate 512m,
gateway 512m, orchestrator 2g, sandboxd 2g, egress 256m); how those limits weigh in ADR-0008 §1.3 d's `held` term is
sized at M4's live acceptance from measured peaks (follow-up B-53), not guessed now. sandboxd's side of the egress grants
and log volumes is added when egress is first enabled. §11 M4-8: the row's acceptance is the whole of ADR-0008's
"Follow-ups, M4a contract, Live checks" list plus §12's A8 list: every row gets a `live` cell in `tests/security/**`,
including rows that A3 or A10 also check; a cell must be able to fail for the reason its row names (a positive control
where the check could otherwise pass on nothing), and a cell that cannot be written without Docker access the suite does
not have is a blocker the package reports, never a silent omission.

**Revision 15 (2026-11-10, the lead, from A9 and A3 on the owner's PC, and M4-8's fix rounds).** §8 (M4-11): the snapshot
no longer runs `wsl --version`. On 2026-11-10 it timed out inside the 12 s phase deadline on a loaded PC, while the same
values are on disk: `wsl_version` is the ProductVersion of `%ProgramFiles%\WSL\wsl.exe` (the version resource, read with
`ctypes` and `version.dll`; measured `3.0.3.0`, equal to `wsl --version`'s line), and `wsl_kernel_version` is the first
word of the version string of `%ProgramFiles%\WSL\tools\kernel`, read through the x86 boot protocol header (magic `HdrS` at
0x202; the u16 at 0x20E plus 0x200 is the offset of a NUL-terminated string; measured
`6.18.54.1-microsoft-standard-WSL2`, whose leading numeric prefix equals `/info` `KernelVersion`'s, so §3.4's comparison
is unchanged). A missing file, a missing version resource or a bad magic leaves both null with `wsl` in `errors`.
`dsa host snapshot --install` prints a line that runs unchanged in Windows PowerShell (`schtasks --% /create ...`; the
cmd-style `\"` quoting split the `/tr` argument there, B-55), registering the task to run only while the owner is signed
in (`/it`, no stored password): the owner registered it so on 2026-11-10 and A3 passed that way (11 readings in 10 min,
gaps 46-74 s, every one with `wsl_version`). This amends ADR-0008 §1.3 f's `/np`: while the owner is signed out no reading
is taken, the snapshot goes stale after `DSA_HOST_SNAPSHOT_FRESH_S` and creates queue `host_unknown` (fail safe; running
kernels continue), and ADR-0008's signed-out live check reads "the snapshot goes stale and a create queues host_unknown".
The `/it` line is unverified until the next registration. `dsa doctor`'s `wsl_memory` gives `docker info` 60 s, not 15
(B-54: it took 18-57 s on the loaded PC; `docker version` stays at 15 s). §11 M4-8: the stale cell also checks the owner
notice that Amendment A1 enqueues on each host-state change, by reading the queued `tg.send` row over a read-only
query with the host's `DSA_DB_ADMIN_URL` (loaded the way `cli_db` loads it, never printed; the suite has no database
connection today, so the cell adds one); the collect-integrity cell proves "the stored body, not a new run" with a counter the
cell's own code increments in `/work`, which a re-issue must leave unchanged; the out-of-memory cell also asserts that
the Engine's `oom` event for the kernel's container arrived (`docker events --since <cell start> --filter
event=oom --filter container=<id>`), not only sandboxd's reading; the MemAvailable cell as written (room_bytes beside the
VM's `/proc/meminfo` MemAvailable) is enough; the stale cell is run by the lead at live acceptance with the owner's
go-ahead (it disables and re-enables `dsa-host-snapshot`), and the signed-out cell takes the owner's sign-out window from
`DSA_SIGNOUT_FROM`/`DSA_SIGNOUT_TO`.

**Revision 16 (2026-11-11, the lead, from A8 on the check stack).** §4.1: the reaper's wake-up goes through
`signal.set_wakeup_fd` only (the C-level handler writes a byte to a non-blocking socket pair; the Python-level handler
is a no-op). The `Event` route this section also allowed is struck: CPython runs a Python signal handler in the main
thread between bytecodes, so a second `SIGCHLD` landing inside the first handler's `Event.set()` waits forever on the
Event's own non-reentrant lock, and the agent's main thread (the `serve_forever` loop) never accepts another request.
A8's `test_every_signal_sent_to_pid_1_leaves_the_agent_answering` found it: after a cell sent PID 1 10,000
`SIGCHLD`s, the next execute ended `lost` (sandboxd `why=deadline`); the five catchable signals alone are harmless
(`SIG_IGN`). A posix test in M4-2's suite floods a real `Reaper` from a forked child and fails on the old code
(the subprocess times out) and passes on the new one. The fix changes the ds-py image, so its id, and every row that
pins it, is re-run on the fixed commit (L-94).

**Revision 17 (2026-11-12, the security auditor, from B9 r3 on the check stack; the owner chose blind; L-99).** Cause: B9's
third live run reached §13.8 item 8's residual without injection: after a `<10` suppression or a `show` TypeError the model
moved per-arm totals under the whole-dataset `n` and wrote offset or inflated `n`s, and five small-data runs sent statistics
over fewer than 10 units to a cloud prompt under `redacted` (the auditor's sweep; `aggregate_ok` had no upper bound and a
mapping carries one `n`). The auditor ruled it a breach of D17's `redacted` guarantee (HIGH); the owner decided that under
`redacted` a step whose data or smallest arm has fewer than `small_cell_n` units runs **blind** rather than accepting the
residual (which would need an ADR weakening D17). No CONSENSUS decision changes: this enforces D17 more strictly. Amended in
place, each marked "Revision 17":
- **§6.1:** `show_limits(data_policy, rules, *, max_n)`; `PROFILED_KINDS`; `unit_bound(profiles, staged, rules) -> int`, pure
  and deterministic: U_max is the sum of `n_rows` over the step's bound `DataProfile`s whose `sha256` equals a staged input's;
  U_min is the minimum over the same profiles of their smallest unit count: with arms, the smallest non-zero `arms.counts`
  value and `arms.n_min` (complete pairs in a paired design, min(`counts`) otherwise; always counted, so an `n_min`
  of 0 beside an empty arm blinds the step: the profile cannot tell it from a paired design of three or more arms whose other
  arms share few pairs (the security recheck's probe; fail closed); without arms, the outcome column's `n_non_null` (at most `n_rows`; 0 when `outcome.column` is not
  among `columns`), or `n_rows` without an outcome. Counts per arm alone hid the units of a paired analysis (12 values per arm,
  4 complete pairs) and `n_rows` hid a one-sample outcome's (4 non-null of 100): the Revision 17 review, by running the real
  `dsa_kernel.design`; no r3 profile's bound changes (all 32 have `n_min = min(counts)` and arms). Under
  `redacted`, `max_n` is 0 when U_min < `small_cell_n`, when a staged input of a profiled kind has no matching profile, or
  when no staged input is of a profiled kind (no units known: fail closed); otherwise U_max. Under `cloud_ok` and
  `local_only`, `max_n` is null. `blind_cause` names which. `DataPolicyFilter.filter_text(..., show=)` (M3b §6.1 Revision 4).
  Why the profile can be trusted: `profile.json` comes only from the profiler's fixed cell, in a fresh session, from the
  read-only image (§6.3), and `sandbox.exec` refuses to collect that kind. Rejected: counting rows in the kernel agent (PID 1
  would parse CSV/Parquet; the filter would still need the number) and a cell-supplied count (the cell is the adversary).
- **§6.2:** `aggregate_ok` (both copies): when `small_cell_n > 0`, a `max_n` that is null, absent or below `small_cell_n`
  refuses every payload, marker-only tables included; otherwise every `n` (the payload's, a scalar's or mapping's, every table
  row's) satisfies `small_cell_n ≤ n ≤ max_n`. `show` raises `TypeError("show: n exceeds the data's rows")` above `max_n` and
  `TypeError("show: under redacted this step's data has fewer than small_cell_n units; nothing is shown")` when blind. `show`
  is advisory, not a boundary.
- **§4.3:** the kernel agent's check uses the request's `show` (sandboxd's copy of the runtime's limits), never the kernel's.
- **§6.3:** blind steps (one `service.degraded` `redacted_small_data` with `detail`, event plus banner; the contract message's
  fixed blind paragraph); the `redacted` profile nulls `outcome.min_expected_count` when `n_rows < small_cell_n`.
  `ServiceDegraded` gains the optional `detail: NameStr | None` (default null, so older events validate;
  `event_service_degraded.v1.json` regenerated).
- **§7:** `ShowLimits` gains the required `max_n: NonNegInt | None`, null only when `small_cell_n == 0` (a model validator; the
  JSON Schema cannot say "only when", the model is the rule). `sandbox_show_limits.v1.json` and `sandbox_execute_request.v1.json`
  are regenerated; the golden `sandbox_execute_response.v1.json`'s setup cell carries `max_n=None`. The setup cell
  (`setup_code`, §4.2) calls `set_limits(..., max_n=...)` and refuses a `show` without `max_n`, so sandboxd's `setup_code`
  equality covers the bound.
- **§11 M4-6:** the acceptance line's residual is rewritten (it passes with `max_n ≥ 10` and is refused with `max_n = 0`, under
  the same `n`) and Revision 17's tests are added. **§13.8 item 8** is replaced (the residual as it now stands).
- **Replay** (`dsa replay --audit --cells`, M4b §5.5): every execute sends the attempt's recorded limits; under `redacted`
  its `max_n` is read from the attempt's recorded setup cell, and an attempt recorded before this revision is `unreplayable`
  (never a guessed bound).
- **Cost, stated:** the replay of r3 (the auditor's `rev17_replay.py`) passes 54 of the 82 aggregates that passed before;
  the 10 small-data goldens run blind, and four benign ones (ord2_small_constant, ord2_small_finite, paired_small5,
  tiny_skew5) lose their marker tables and method flags too. B9 is green for `redacted` only after an r4 under `redacted` and
  the sweep re-run on its analyze requests show zero aggregates with `n > max_n`, zero aggregates in steps with `max_n < 10`,
  and `redacted_small_data` on every such step; the small-data goldens pass blind from their artifacts or end in that named
  degradation.
- **Deploy rule:** `ExecuteRequest` bytes and executor contract messages change, so a drained stack only: an in-flight run
  restarts as a new run, never re-driven. The ds-py kernel image must be rebuilt (`dsa_kernel/show.py` and the kernel agent's
  setup cell change), and every row that pins its id is re-run on the new one.

**Revision 18 (2026-11-12, the lead, from the B9 r4 sweep on the check stack).** Cause: under `redacted` the profile preview nulled
`outcome.min_expected_count` only when `n_rows < small_cell_n` and never `outcome.skew_severe`, so a blind step (Revision 17: its
smallest arm, complete pairs or non-null outcomes under `small_cell_n`) still carried a one-bit outcome statistic over 4 to 6 units
beside its arm counts. Amended in place (§6.3 and the M4-6 profile row): `_profile_json`, under `redacted`, sets
`outcome.skew_severe` and `outcome.min_expected_count` to null when `_smallest_units(prof) < small_cell_n`, computed on the validated
profile before any re-keying of labels, replacing the `n_rows`-only condition. Only the model-facing preview changes: the select
table reads the trusted profile, so method choices and digests are unchanged; `cloud_ok` and `local_only` are unchanged;
`arms.counts` stay whole. Tests (`tests/policy/test_data_policy.py`): paired counts 12/12 with `n_min` 6 hides both; a one-sample
outcome with 6 non-null of 100 rows hides both; unpaired 12/12 keeps both; `cloud_ok` keeps both.
Rejected for now: changing `aggregate_ok` and `dsa_kernel.show` to refuse small integers in a mapping or to recount a list
aggregate's per-row `n` (it would refuse design counts such as a gap count, and a recount by group column cannot see derived keys);
it needs its own ADR or revision.
