# ADR-0008: Pre-execution resource estimation and compute placement

| | |
|---|---|
| Status | Section 1 (§1.1 to §1.5, and the §8 rows for section 1) accepted by the owner on 2026-11-04, in chat; the accepted text is e04222e. Sections 2 to 7 and the owner readings listed in the Decides row stay Proposed. Section 1 was amended 2026-11-09 without the owner (Amendment 2026-11-09, at the end; owner review open). |
| Date | 2026-11-03 (revised 2026-11-04; amended 2026-11-09) |
| Decides | The owner's request of 2026-11-02 (`docs/notes/M0.md`, lead state item 1). It refines D3, D5, D8, D12, D17, D19 and D22 at the level of the TRD and changes no CONSENSUS decision. Readings that go to the owner: that "VM" in the request means this PC's WSL2 VM, a rented cloud VM being covered as an offload target (Context; §3 rule 3, §4); whether creating a rented machine is L3 rather than one of D17's L2 "paid calls", and whether releasing it counts as L4 under D17 and SPEC §10 (§6.1, §6.3); what the TRD's "1 MB" and "input bytes" in the size bucket mean (§2); whether a T1 run with a blocking verdict opens a plan gate (§2); whether `cloud_ok`, the default for new projects, lets an approved gate copy every row of a project's inputs, unmasked, to an AWS, Azure or Hetzner machine (§5); and whether vast.ai Secure Cloud, whose machines a vast.ai datacenter partner runs, is admitted with its gate's operator line alone or only in projects the owner marks (§5) |

## Context

### The request
Before a run starts (at its plan gate, and again on every new plan revision), DS Agents must state what the run needs per
step, per agent and in total:
- memory (peak RSS);
- CPU (cores and CPU-seconds);
- disk (scratch, artifacts, published copies);
- GPU (count, VRAM, compute capability);
- wall time;
- money (LLM spend plus any paid compute).

It must then say whether the PC, the VM or a VPS is sufficient or insufficient, or would need or benefit from extra
compute of a stated size, including mixes of the PC and the cloud. This ADR reads "VM" as the PC's WSL2 VM (the Docker
VM, capped by `.wslconfig`) and covers a rented cloud VM as an offload target (§3 rule 3, §4); that reading goes to
the owner (header, decision 90). `sandboxd` measures every step from M4 on. The fields it measures into must therefore
exist before M2b and M4a freeze: history that goes unrecorded then cannot be rebuilt later.

In this ADR a **lease** is a compute lease: a cloud machine that DS Agents creates through the outbox for one run and
releases by its deadline at the latest (§6). It is unrelated to ADR-0001's run lease and to `core.outbox.lease_until`.

### Constraints
- **CONSENSUS.**
  - D3: resource gates `sandbox_mem_gb` and `gpu=1`.
  - D5: the LLM names a profile; memory admission control; one retry on a larger profile after an OOM; kernels are caches.
  - D8: escalate when an estimate is over its cap.
  - D12: the ETA key `(cookbook step, agent, engines profile/tier, size bucket)`, lognormal NIG, p50/p80, "from N past runs" or "prior" (which TRD ETA item 8 shows as "rough estimate"), and a ledger that reserves before it spends.
  - D17: levels L0-L4, where L4 is "never pre-approved at a plan gate"; data policy `cloud_ok | redacted | local_only`.
  - D19: stages.
- **ADRs.**
  - ADR-0001 item 9: resource classes are global slots, not sizes.
  - ADR-0006 (Proposed): the cap rule, with the Noetrix reserve R still open. It also notes that a `large` 16 GiB kernel cannot be admitted on this host.
  - ADR-0007: a JSON Schema and golden fixtures for every cross-process contract.
  - ADR-0009: G: holds Docker's disk image; A: holds the workspace and backups.
- **The frozen M1 contract** (`claude/milestone-m1-7bda7d`, frozen at 8338b57; amended at 014e539 and 016b037, M1-D35 to M1-D40):
  - Frozen IR and type names: `ResourceClass`, `Capacity`/`DEFAULT_CAPACITY`, `Budget.sandbox_cpu_s`, `RetryPolicy.larger_profile_on_oom`, `EtaPrior`. `GatePolicy.auto_approve_max_level` is at most `L2`.
  - The plan digest is computed over `model_dump(exclude_defaults=True)`. §2.4 gives "ADR-0008's resource fields" as the reason, and §13 leaves room for them.
  - The step key: `STEP_KEY_EXCLUDE = {title, eta_prior, resource}`. It covers the step's own dump, its pins, inputs and image (M1-D25).
  - `durable_call` (§9.2): the response body of an `ok` call is stored in the CAS. `CallHooks.on_commit` runs once per completed call, inside the fenced phase (c) transaction. A recorded `ok` row returns its response without calling the thunk or the hooks.
  - `start_step` (§9.4) inserts the attempt with `started_at = now()`, in the `status` it is given (`running` or `waiting_gate`, M1-D35), and appends `step.started` in the same transaction.
  - Kinds are added through per-piece files plus a migration (M1-D13). There is no `core.leases` table (ADR-0001).
- **The frozen M2a contract:** the progress-card fold maps `step.queued` to `queued` and `step.started` to `running`, and ignores kinds it does not read and fields it does not know (§8.3).
- **The M3a contract** (frozen at 7c7d08b and amended at b5dfad7 on `claude/milestone-m3a-e855a0`; its contract of record is the tip of `claude/m3a-wave1`, e0ea60b, until that branch merges, L-40): the applier calls `start_step` first and then launches the task. A gate-kind step's attempt is inserted `waiting_gate` and takes no slot. Any other attempt holds its slot only while `running`: it releases the slot at a gate and takes it again on return, and every acquisition also waits on the run's `Capacity.per_class` and `max_parallel_steps`, with `step.queued` while it waits (M3a-D31). So `started_at` includes slot waits, and nothing returns the card from `queued`. M3a also adds `StartStep.larger_profile`, C008 (a step granted `sandbox.exec*` authors `sandbox_cpu_s` above 0) and V011 (the steps' caps sum to at most 0.85 × the run's, §4.6); its migration range 0030-0034 stays unused. The M0 prototype takes the slot before `begin_step` (`proto_reconciler/kernel.py:301`, then `:319`), but M2-4 integrates M1's `start_step`.
- **TRD Sandbox:**
  - Profiles: `small` 2 CPU / 4 GB, `medium` 4 / 8, `large` 6 / 16, `gpu` = `large` plus a GPU.
  - Endpoints: execute returns `duration_ms` and `mem_peak` (no unit); `GET /v1/kernels/{id}` returns `mem_used` and `mem_limit`; health returns `mem_budget_gb` and `mem_reserved_gb`.
  - Admission stops idle kernels, least recently used first, and then queues the request with `sandbox.queued`.
- **SCHEDULE:**
  - M2b freezes about 11-04, after the reconciler's run (migrations 0015-0019). M4a waits for this ADR's acceptance
    (0040-0044). M2b and M4a freeze without it only if the owner agrees, its fields then arriving as additive
    migrations (Risks); M2b's contract waits on §1 (DECISIONS, Blockers).
  - The owner has one slot a day, 20:00-21:00 local (UTC+4). The basic version is due Sun 11-08 10:00 (UTC+4); M8 and
    later come after 11-13.
  - Migration numbers follow A3, and M1 §5.4 now points to A3 as well, settled on M1's branch at 014e539 (M1-D36,
    L-38).

### This PC (read-only readings)
| Fact | Value | Read |
|---|---|---|
| CPU | Intel Core i5-8400: 6 cores, 6 logical processors | CIM, lead session, 2026-11-03T14:34Z |
| RAM | 16 GB; 15.96 GiB visible | `GetPerformanceInfo` (ctypes), this session, 2026-11-03T17:58:53Z |
| Windows commit | 38.59 of 47.96 GiB used, so 9.37 GiB of headroom. The peak since boot is 47.96 GiB (the incident). About 15:00Z: 41.0 of 47.96 GiB used, so 6.95 GiB of headroom, with `vmmemWSL` private 3.51 GiB. 14:34Z: "8.1 GB of commit available" (unit not stated, no `vmmemWSL` reading) and 1.4 GB of physical memory free, with three build sessions and the reconciler's live run active | same; about 15:00Z, `memprobe.ps1` in the fact check (PowerShell's `1GB` is 2^30); 14:34Z, the lead's brief for this ADR (CIM) |
| Physical memory available | 1.95 GiB | same |
| Kernel paged pool; handles | 1.38 GiB; 292,783 | same |
| `vmmemWSL` private bytes | 3.63 GiB private (pagefile usage), working set 0.77 GiB, read with `NtQuerySystemInformation(SystemProcessInformation)`. `OpenProcess` on `vmmemWSL` fails unelevated with error 5 (access denied) | same |
| `.wslconfig` `[wsl2]` | `memory=6GB`, `swap=4GB`, no `processors` key | `configparser`, same time |
| GPUs | 2 × GeForce GTX 1070 Ti, 8192 MiB each, compute capability 6.1, driver 582.78 (CUDA 13.0). GPU 0 had 1,056 MiB used (it drives the display), GPU 1 had 1 MiB | `nvidia-smi --query-gpu=…,compute_cap,…`, same time |
| GPU known-answer test | GPU 0 (PCI 01:00.0) gave wrong results in 5 of 5 runs of a one-thread-per-element add kernel over 1,048,576 float32 values (70-100 wrong values per run), natively and in WSL2. GPU 1 (02:00.0) passed 5 of 5. A copy-only round trip was clean on both. The cause is unknown | a fact-check agent of this session, 2026-11-03 (read-only probe; not in the repository) |
| cgroup | v2: `docker info` gives CgroupVersion 2, driver `cgroupfs` (Docker Desktop's release notes: cgroup v2 since 4.3.0, 2021-12-02) | `docker info`, fact check, 2026-11-03 about 15:00Z |
| Disks | G: 743.0 of 1,863.0 GiB free (Docker's disk image); A: 836.9 of 3,717.1 GiB free (workspace, backups); C: 37.2 of 230.8 GiB free (the default `%Temp%\swap.vhdx`) | `shutil.disk_usage`, same time |
| Noetrix | native on Windows, about 2.6 GB private (one reading) | ADR-0006 |
| Incident | Orphaned processes held Windows at 47.9 of 48 GB commit. Process starts failed and Docker restarted at 12:23Z | L-15, `docs/notes/M0.md` |

What follows from these readings:
- On this PC the binding limits are the Windows commit charge and the WSL cap, not free RAM.
- A Linux container cannot read the Windows counters. This follows from the architecture, though no Docker or
  Microsoft page says it outright: a container sees the VM's kernel, and `docker info` gives the VM's `MemTotal`
  (6,216,093,696 bytes under `memory=6GB`, §3), not Windows' RAM.
- The VM's memory appears to be charged to Windows commit through `vmmemWSL`'s private bytes (3.63 GiB here).
  Microsoft maps a process's Private Bytes to its commit size (below), but no Microsoft page says how the WSL VM is
  charged or whether that memory is pageable. ADR-0006's owner step 4 checks it, with the readings this ADR adds to it
  (Follow-ups); until then the commit term of §1.3 d rests on it (Not verified).
- Reading the 17:58:53Z values took 0.044 s in one process.

### Verified documentation (read 2026-11-03 unless an item gives another date)
- **Microsoft Learn, WSL config** (ms.date 2026-10-16, commit 50342fc): the defaults are:
  - `processors`: "The same number of logical processors on Windows";
  - `memory`: 50%;
  - `swap`: 25%;
  - `swapFile`: `%Temp%\swap.vhdx`.
- **WSL's source** (`microsoft/WSL` `master`, `src/shared/inc/stringshared.h`, read 2026-11-04): `ParseMemorySize` reads a
  base-10 integer and an optional case-sensitive suffix `B`, `K`/`KB`, `M`/`MB`, `G`/`GB` or `T`/`TB`, with the factors
  1 and 2^10 to 2^40. Any other value does not parse.
- **Microsoft Learn, "Memory Performance Information"** (updated 2025-04-15): Committed Bytes is `CommitTotal` and
  Commit Limit is `CommitLimit` (`GetPerformanceInfo`); a process's Private Bytes (`PrivateUsage`) is its commit size,
  Task Manager's "Commit Size". The page says nothing about the WSL VM.
- **Microsoft Learn, "How to manage WSL disk space"** (ms.date 2025-02-05, read 2026-11-04): a WSL 2 virtual disk has
  a maximum size of its own (§3, Disk on this PC).
- **Microsoft Learn, `schtasks create`** (updated 2025-10-22): `/sc minute /mo` accepts 1-1439; `/it` runs only while the user is logged on; `/np` stores no password and runs the task non-interactively as the given user, with local resources only.
- **Python 3.12 command line** (docs.python.org, read 2026-11-04): `-I` implies `-E`, `-P` and `-s`, ignores every
  `PYTHON*` variable and keeps the script's directory off `sys.path`; `-S` skips the `site` module and its changes to
  `sys.path`.
- **joblib's documentation** (read 2026-11-04): `cpu_count()` takes the container's CFS quota into account, and
  `Parallel(n_jobs=-1)` starts that many workers (§2, Keys).
- **docs.kernel.org, cgroup v2:**
  - `memory.current`, page cache included;
  - `memory.peak`, which is reset per file descriptor by a write;
  - `memory.max` limits that usage, and the OOM killer runs only when usage at the limit "can't be reduced", so page cache is reclaimed first;
  - `memory.events`: `oom` counts the times the cgroup reached its limit, and `oom_kill` the processes killed by any OOM killer, a VM-wide one included;
  - `memory.stat` `active_file`, `inactive_file`, `file_dirty` and `file_writeback`;
  - `cpu.stat` `usage_usec`;
  - `io.stat` `wbytes`. cgroup writeback exists only on ext2, ext4, btrfs, f2fs and xfs; elsewhere it is charged to the root cgroup.
- **Docker Engine API** (moby `master` `api/swagger.yaml`, API 1.57):
  - `cpu_usage.total_usage` is in nanoseconds.
  - On cgroup v2, `blkio_stats` holds only `io_service_bytes_recursive`, and `percpu_usage`, `max_usage` and `failcnt` are not set.
  - The CLI's used memory is `usage - stats.inactive_file`. On cgroup v2, `memory_stats.stats` holds all of `memory.stat`.
  - `one-shot` gives "a single stat instead of waiting for 2 cycles".
  - `State.OOMKilled` is true once any process in the container was OOM-killed since the container last started.
  - For `CgroupnsMode`, "the daemon default is used" when it is not set.
  - `OomScoreAdj` exists.
  - `/info` returns `MemTotal` (bytes) and `NCPU`.
  - moby's `UpdateContainer` (`daemon/container/container_unix.go`, `master`, read 2026-11-04) refuses an update that
    raises `Memory` above the container's `MemorySwap` without setting `MemorySwap`; `MemorySwap` changes only when the
    update sets it.
- **NVIDIA:**
  - The CUDA Features Archive §3.3.2 (updated 2026-10-12): "Offline compilation and library support for these architectures [Maxwell, Pascal, Volta] have been removed in CUDA Toolkit 13.0".
  - The toolkit archive lists 12.9.2 as the last 12.x release, and no 13.x release targets Pascal (above), so CUDA
    12.9 is the newest toolkit that targets compute capability 6.x.
  - The NVIDIA Technical Blog, "Navigating GPU Architecture Support" (2025-08-04): R580 is the final driver branch for
    GPUs below compute capability 7.5, an LTS branch supported until mid-2028; it advises staying on R580 and CUDA 12.9.
  - NVIDIA's driver notes for 580.178.04 (Linux) and 582.78 (Windows) place this PC's driver, 582.78, in Release 580.
  - The CUDA GPUs page gives these compute capabilities: L4 8.9, T4 7.5, A10 8.6, RTX 4090 8.9.
  - The CUDA Programming Guide (v13.4.2, §1.3.4.1): a cubin for X.y runs on X.z when z ≥ y, never across major versions.
  - The CUDA on WSL guide (v13.4, updated 2026-10-12): only `--gpus all` works and GPUs cannot be filtered by index
    (§5.1), so a container here always sees both GPUs (measured); `CUDA_VISIBLE_DEVICES` masks devices per process
    without isolating them (the Programming Guide, §5.2). Full managed memory is unavailable and pinned host memory is
    limited (§5.1), and NVML does not answer active-process queries (§5.2).
  - Per-process GPU memory is not available under WDDM: `nvidia-smi --help-query-compute-apps` (driver 582.78) says so,
    the host shows `[N/A]` and a container's query returns no rows, while device-level `memory.used` and in-process
    `cuMemGetInfo` work (measured in the fact check).
  - RAPIDS' install docs: compute capability 7.0 or later (Pascal was dropped in 24.02). XGBoost's install page: the
    default Linux wheel is built with CUDA 13.x; whether `xgboost-cu12` carries Pascal code is unverified.
- **PyTorch dev-discuss notice** (2026-09-04):
  - "PyTorch 2.14 is the last release to ship any CUDA 12.x wheels"; 2.15 drops Pascal (`sm_60`).
  - The install line is `pip3 install torch==2.14.0 torchvision==0.29.0 --index-url https://download.pytorch.org/whl/cu126`.
  - The notice does not name `sm_61`.
- **PyTorch releases and wheel index:** 2.14.1 (2026-09-30) is on the cu126 index. At tag v2.14.1 its Linux x86-64
  cu126 build list is `sm_50`, `sm_60`, `sm_70`, `sm_75`, `sm_80`, `sm_86` and `sm_90`, with no PTX, so a 6.1 card runs
  its `sm_60` code (the cubin rule above). A plain `pip install torch` has had no Pascal kernels since 2.11, and 2.15
  ships only CUDA 13 wheels.
- **Hetzner:**
  - The general-purpose page lists: CCX13 2 dedicated vCPU / 8 GB / 80 GB, CCX23 4/16/160, CCX33 8/32/240, CCX43 16/64/360, CCX53 32/128/600, CCX63 48/192/960.
  - Billing is hourly with a monthly cap, and "Each server is billed until you delete it". The billing FAQ: hours are
    rounded up, and a powered-off server is billed until it is deleted. There is no spending limit, only cost alerts,
    which the FAQ calls a convenience feature.
  - The Cloud API's server create request has no expiry or TTL field (its OpenAPI spec: an absence, not a statement).
  - The servers FAQ: CX, CPX and CAX share the host's CPU, with a baseline plus temporary burst; CCX gets its vCPUs exclusively, one vCPU being one thread of a physical core. The Cloud API's server types carry `cpu_type` (`shared | dedicated`) and `architecture` (`x86 | arm`); CAX is Arm. CPX52 is 12 shared vCPU / 24 GB. On 2026-11-03 every CX and CAX plan carried a "not available" badge, which may not reflect stock.
  - The dedicated GPU line: GEX45 has 1 × RTX PRO 4000 Blackwell SFF, 24 GB. Dedicated servers are billed by the hour
    up to a monthly cap, plus a one-time setup fee, and are ordered and cancelled through Robot, not the Cloud API (the
    GPU matrix page; Robot's cancellation doc, changed 2026-08-06).
  - API tokens are bound to one project and are Read or Read & Write only, with no finer scope.
- **AWS:**
  - m7i: `.large` 2/8 GiB, `.xlarge` 4/16, `.2xlarge` 8/32, `.4xlarge` 16/64.
  - m7i's instance storage is "EBS-Only" (its product page, read 2026-11-04).
  - g6: `.xlarge` 4 vCPU, 16 GiB, 1 × L4 (22 GiB in the docs table, 24 GB on the product page), 250 GB of instance store; `.2xlarge` 8/32, 450 GB.
  - Instance-initiated shutdown behaviour: `shutdown` or `poweroff` with the attribute set to `terminate` terminates the instance; "The **halt** command doesn't initiate a shutdown". So with `InstanceInitiatedShutdownBehavior=terminate`, a timed shutdown in the guest is an end that the guest enforces, not AWS: `shutdown -c` cancels it (systemd's `shutdown` page).
  - A stopped instance pays nothing for compute but still pays for its EBS volumes and Elastic IPs; the auto-assigned public IPv4 is released at stop.
  - Budgets actions: an IAM policy, an SCP, or "specific Amazon EC2 or Amazon RDS instances". Budgets data is updated a few times a day: up to three, typically 8-12 h apart (the Budgets overview; its best-practices page says at least once a day).
  - EC2 idempotency: `RunInstances` accepts a `ClientToken` of up to 64 ASCII characters, whose idempotency holds per Region, or per Availability Zone when the request names an AZ or a subnet (the EC2 idempotency guide, read 2026-11-03 in the review); `TerminateInstances` is idempotent by default.
- **Azure:**
  - Dsv6 (updated 2026-10-27): D4s 4 vCPU / 16 GiB, D8s 8/32, D16s 16/64, no local disk; "Disk storage is billed separately from virtual machines" (read 2026-11-04).
  - NCasT4_v3 (updated 2026-07-28): NC4as 4 vCPU / 28 GiB / 1 × T4 16 GB.
  - NVadsA10_v5 (updated 2026-08-20): NV36ads 36 vCPU / 440 GiB / 1 × A10 24 GB.
  - Both GPU pages give accelerator memory in GB, and the A10 page's introduction calls the same memory a 24-GiB frame buffer (read 2026-11-04).
  - RBAC lists `virtualMachines/deallocate/action`, `virtualMachines/delete` and `virtualMachines/write` (create or update) as separate permissions (Azure permissions for Compute, updated 2026-07-01, read 2026-11-04).
  - States and billing: a shutdown from inside the guest gives `Stopped (Allocated)`, which is billed.
- **vast.ai:**
  - The billing guide: at a balance of zero or below, instances are "stopped automatically" and storage keeps billing. Without a saved card, "instances and stored data will be destroyed" after a short grace period, sized from average daily spend, with no length given. With a card, the card is charged. Its billing FAQ says instead that such instances are stopped, not destroyed (both read 2026-11-03).
  - The `vastai create instance` reference has no TTL, end-date or auto-destroy option, which is an absence, not a statement. The instance templates' Docker-environment page: each instance gets `CONTAINER_API_KEY` and `CONTAINER_ID`, and can stop or destroy itself with them. The key's scope is undocumented, and whether VM instances get it is unverified (read 2026-11-03).
  - API keys have full access by default, credit transfer (`billing_write`) and key management (`user_write`) included. A key can be constrained by permission category; its pages disagree on whether the console can do that or only the CLI and API (read 2026-11-03).
  - Secure Cloud machines are run by vetted datacenter partners, not by vast.ai. vast.ai's pages give four different bars for them (fetched 2026-11-03 in the fact check):
    - the find-and-rent page: a datacenter with a Tier 2/3 rating or ISO 27001;
    - the security FAQ: ISO 27001 plus Tier 3/4;
    - the host datacenter-status page: one active third-party certificate (ISO/IEC 27001 is the only one listed) and a signed Datacenter Hosting Agreement;
    - the compliance page: ISO 27001 or SOC 2 is encouraged but not strictly required.
  - The Managing Instances page says hosts can technically access the files on their machines, and recommends verified datacenters and encryption for sensitive data.
  - Via search extracts:
    - the security FAQ says individual hosts "may have less formal security measures";
    - the virtual-machines guide covers VM instances (`vms_enabled=true`), which run systemd and Docker inside.
- **Tailscale, auth keys** (read 2026-11-04 in the review): a key made in the console expires after 1 to 90 days, and
  a key can be one-off.

## Decision

### 1. The fields that M2b, M4a and M4b freeze

#### 1.1 Where estimates live (determinism, step keys, replay)
- **The estimate is never part of the IR.**
  - A pure function, `estimate(plan, history, sandbox_health, catalogue) -> ResourceEstimate`, runs after compile stage 9 (freeze). It is built in M8. `sandbox_health` is the health of §1.3 e, named apart from M1's `Capacity`, the slot counts that `schedule()` takes.
  - Its result is stored beside the revision with its own `estimate_sha256` (§2).
  - `plan_digest` and every `step_key` are therefore independent of history, health readings and prices. Carry-over and fork reuse are unchanged, and `STEP_KEY_EXCLUDE` stays `{title, eta_prior, resource}`.
- **No IR field is added.**
  - The per-step request is the sandbox tool's `profile` argument (D5: the LLM names a profile), typed by M4a's `Profile`, and the profile used is recorded on every execute.
  - An authored per-step floor comes later, as a defaulted field, if a cookbook needs one.
  - M1 §13's reserved room is left unused.
- **The kernel profile is a scheduling fact, like `resource`.**
  - It is not part of the step key. It is recorded per execute (§1.3 b).
  - `dsa replay --audit` creates each kernel with the recorded profile. An attempt retried on a larger profile after an OOM therefore replays as it ran.
  - Replay reproduces a step exactly only under its recorded profile, quota, image, CPU model and GPU model: thread
    counts, BLAS kernels and GPUs change floating-point detail. The offload milestone records the host and its CPU and
    GPU models on every execute; PC rows carry a fixed host id.
  - Carry-over may reuse an output that was computed under another profile, as it already may under another resource class.
- **The estimate is deterministic too.** The record carries every value the estimator read, and the same values give
  the same `estimate_sha256` (§2, record):
  - `run_id`, `revision` and the plan digest (the plan also fixes the tier, the data policy and the budgets);
  - the step instances used, by their attempts' ids per key: their `core.sandbox_executions` rows, committed `llm_usd`
    and `exa_usd`, and registered outputs, rows that never change once written;
  - the ETA's inputs: the `core.step_stats` values read (key, n, mu, kappa, alpha, beta), since that table is updated in
    place; any prior or tokens-per-second figure taken from outside the plan (TRD ETA items 2 and 5); and `last_seq`,
    which with `run_id` seeds the Monte Carlo (item 7);
  - the `sandbox_health` values read;
  - the estimates of the other unfinished runs that the disk check subtracts (§3), by run, revision and
    `estimate_sha256`, records that never change once written;
  - the catalogue (`sha256`, `as_of`), whose `pc` block also carries the RAM, R, G and O of `B_max` (§2, §4).

  Two runs of one plan digest can therefore differ, since `run_id` seeds their draws. Computed floats go through
  `round_computed`, and `ln` and `exp` through `decimal` (M1 §2.4). A hermetic test, beside the plan-determinism gate,
  recomputes the estimate from the record's values and gets the same `estimate_sha256`.
- **The plan gate payload embeds the estimate's summary and `estimate_sha256`**, so `payload_sha256` binds the owner's
  decision to what the owner was shown. A plan gate with a blocking verdict is never approved automatically (§2), so
  that decision is the owner's.
- **A suggestion never edits the IR.** Suggestions are a larger start profile, an offload target or less data.
  - Choosing `reduce_data` is an owner plan edit: a new revision and a new estimate. After the pre-registration lock,
    it and any other method change made to fit the machine are a `plan.deviation`, which the owner must acknowledge.
  - A larger start profile or an offload target edits no IR field. The estimate offers it as a verdict option
    (`start_profile(profile)`, `offload(target, max_usd)`, §3), inside the record and its digest. The owner picks it on
    the plan gate (`GateDecision` `choose`, M1), and `gate.decided` records it.
  - The choice is applied as a scheduling fact outside the plan digest, the step's placement `{profile_min?, target?}`:
    the sandbox tool takes `profile_min` as a floor, as it takes an OOM retry's (§1.4), and the lease manager reads
    `target`. M8's contract names the field that carries `profile_min` to the tool (not M3a's OOM-retry
    `StartStep.larger_profile`), and the offload milestone's contract names the one that carries `target`.
  - An offload still needs its own `approve_l3` gate: the lease's (§6.1), or for a `manual` target the run's transfer
    gate (§5). If that gate is rejected or expires, the step stays on the
    PC under its PC verdict, and `on_exhausted` applies if the PC cannot run it.
  - With no IR field to check, the refusal of off-PC placement under `local_only` and `redacted` (§5) is run by the
    estimator, the scheduler and the lease manager, not by a compile-time validator code.

#### 1.2 M2b (M2-4; M2-5 and M2-7 need nothing)
These rules hold for every resource class: ADR-0001 item 9 gives `interactive`, `batch`, `gpu` and `argus` one slot
mechanism, and a milestone that puts a class to use keeps them. An attempt's **slot events** are the `step.queued` and
`step.slot_acquired` events with its `step_id` and `attempt` columns (M3a keeps attempt numbers unique per run and
step, across revisions).
- **When an attempt takes a slot** (ADR-0001 item 9 as amended, L-31):
  - An attempt holds a slot only while it is `running`. A gate-kind step's attempt is inserted `waiting_gate`
    (`start_step(..., status="waiting_gate")`, L-32) and never takes one, so it appends neither slot event.
  - A non-gate attempt releases its slot once its `waiting_gate` status commits. After the decision, once `running`
    commits, it takes one again as a new start does. One attempt can therefore wait for a slot several times.
  - Every acquisition (a new start, a return from a gate, a re-drive after a takeover) makes three checks, in this
    order: fewer than the run's `Capacity.max_parallel_steps` of its attempts hold a slot; fewer than its
    `Capacity.per_class[resource]` hold a slot of the class; and a slot of the class is free. The run's single driver
    counts the first two. The attempt waits until all three pass.
- **`step.queued` data** = `{revision: int, attempt: int, resource: ResourceClass, reason: "max_parallel_steps" |
  "per_class" | "global_slot"}`, with the event's `step_id` and `attempt` columns set.
  - It is appended in a fenced transaction (M1 §5.6) when an acquisition fails a check and the attempt's latest slot
    event is not a `step.queued`. So it is appended once per wait, even when a crash cuts the wait and the re-driven
    attempt must wait again. (The prototype emits `{step, class}`.)
  - `reason` names the check that failed first when the wait began, in the order above: `max_parallel_steps`,
    `per_class`, or `global_slot` when every slot of the class is held. A change of the binding check during the wait
    appends nothing. M8 reads it to tell which cap binds.
  - M2-4 builds the class slots and appends `global_slot`. M3-7 adds the run's own counts (L-31) and appends the other
    two reasons under the same rule.
- **A new kind, `step.slot_acquired`**, with data `{revision: int, attempt: int, resource: ResourceClass}` and the
  event's `step_id` and `attempt` columns set.
  - It is appended in the fenced transaction that takes the slot whenever the attempt's latest slot event is a
    `step.queued`: after every wait, a return from a gate included. That also covers a re-driven or resumed attempt
    that takes a slot without waiting: the dead worker's slots end with its sessions (ADR-0001 item 9), and M1's
    `start_step` appends nothing for an existing attempt (§9.4). A session lock outlives a rollback, so a taker that
    the fence refuses unlocks the slot.
  - It is added through `src/ds_agents/events/kinds.d/M2b.json` plus one `INSERT INTO core.event_kinds` in 0015-0019.
  - Both kinds take the actor and level of `step.started`. M2b gives each a pydantic model and a JSON Schema (M1 §8.3).
- **How a wait ends** (L-31). A slot wait runs from a `step.queued` to the attempt's next `step.slot_acquired`, or to
  its terminal event when none follows:
  - a cancel or a supersede stops the wait, and the attempt's `step.cancelled` ends it;
  - under a drain, the wait of a new start or of a return from a gate ends the attempt as `drained`. A re-driven
    attempt's wait goes on until it takes its slot, and the attempt finishes, as a drain lets running attempts finish
    (M3a-D29);
  - under `paused`, the wait goes on, so the paused time inside it counts as wait, not execution;
  - a wait cut by a crash ends at the re-driven attempt's `step.slot_acquired`.
- **M2a's fold gains one row:** `step.slot_acquired` with `step_id` sets that step's chip to `running`, with `attempt`
  from the row. `step.queued` keeps its row, `queued`, whatever its `reason`, a field the fold ignores (M2a §8.3). A
  return from a gate that waits therefore shows `waiting_gate`, then `running` (`gate.decided` or `gate.expired`
  restores it), then `queued`, then `running`. M2b takes `gateway/cards.py` from the closed M2a under SCHEDULE rule 6.
- **Why a pair of events:**
  - M1's `start_step` writes `started_at` and `step.started` when it inserts the attempt, and the slot is taken after
    that and again on each return from a gate. Waits therefore sit inside the attempt, several of them.
  - Both events carry database-clock timestamps, so every wait is measurable.
  - Execution time is `finished_at - started_at` minus the time inside the attempt's waits, each instant counted once: every slot wait, whatever its `reason`; admission waits (§1.4); kernel waits (`queued_ms`, §1.3 b); and owner waits, from `gate.opened` to `gate.decided` or `gate.expired`, and from `question.asked` to `question.answered` or `question.defaulted`. A wait still open when the attempt ends stops there.
  - No event bounds the outage when a crash hits a running attempt. M8 therefore leaves out of wall-time history an attempt that spans a re-drive: one with a `call.reissued_uncommitted`, or whose journal rows carry more than one `epoch` (M1 §5.3).
  - The prototype's slot-before-start order would contradict M1 §9.4 and miss waits after a gate. A single `slot_acquired_at` column holds only one wait. Both lose against the pair.

#### 1.3 M4a (M4-1 sandboxd, M4-2 kernel agent, M4-3 images, M4-8 red team; DDL in 0040-0044)

**a. Profiles in bytes.** `Profile = Literal["small", "medium", "large", "gpu"]` and
`PROFILES: dict[Profile, {cpus: int, mem_bytes: int, gpus: int}]`, with the golden file `contracts/golden/profiles.v1.json`.

| Profile | cpus | mem_bytes | gpus |
|---|---|---|---|
| `small` | 2 | 4 GiB = 4,294,967,296 | 0 |
| `medium` | 4 | 8 GiB = 8,589,934,592 | 0 |
| `large` | 6 | 16 GiB = 17,179,869,184 | 0 |
| `gpu` | reserved: M9-3 sizes it. Until then `sandboxd` answers `409 profile_unavailable` | | 1 |

- Docker's `4g` means 4 × 2^30 bytes (ADR-0006, go-units `binaryMap`).
- `large` stays in the table, so the profiles remain portable to a VPS or a lease. This PC refuses it (§1.3 d). That closes ADR-0006's follow-up on `large`.
  On a lease, the kernel gets its profile's memory and a CPU quota of max(`cpus(p)`, vCPU - 1) (§4's lease quota), so
  `dsa replay --audit` reproduces a step exactly only under its recorded profile, quota, image, CPU model and GPU
  model (§1.1).
- A profile's values never change: a different size is a new profile name in a new golden version. A row's `profile`
  therefore always gives the memory limit it ran under, and on the PC its CPU quota (the offload milestone records a
  lease's quota on every execute).
- The TRD's `gpu`, which is `large` plus a GPU, could never be admitted here.
- `POST /v1/kernels` with a `profile` outside `Profile` answers `422`, before admission.

**b. The `POST /v1/kernels/{id}/execute` response.** It keeps `status`, `outputs[]`, `error?`, `execution_count`,
`duration_ms` and `mem_peak`. It defines their units and adds the fields below. `sandboxd` holds one queue per kernel
and sends the kernel agent one execute at a time, first in, first out. Its two Docker one-shot stats reads therefore
bracket the cell's run: the first just before it sends the cell, the second just after the answer. A queued execute
whose caller has disconnected is dropped before it reaches the kernel.

| Field | Type, unit | Measured by | Definition |
|---|---|---|---|
| `status` | `ok \| error \| timeout \| oom \| interrupted \| lost` | sandboxd | Every execute that reached the kernel answers 200 with one of these, `oom` and `lost` included. The call is then journaled `ok` and its measurements survive a failed attempt |
| `duration_ms` | int, ms | sandboxd | Wall time of the cell on `sandboxd`'s monotonic clock: from sending it to the kernel agent to the agent's answer, or to seeing the kernel gone |
| `agent_duration_ms` | int, ms, or null | kernel agent | The agent's own timing of the cell (the notebook's `duration_ms`), kept for comparison with `duration_ms`; nothing reads it |
| `queued_ms` | int, ms | sandboxd | The time the execute waited in the kernel's queue while earlier executes, cells of other step attempts, ran; 0 when it did not wait. These kernel waits are excluded from execution time (§1.2) |
| `timeout_s_used` | int, s | sandboxd | The timeout `sandboxd` applied to the cell: the execute's `timeout_s`, which the M4b tool sets to the clamped `t` (§1.4). Replay sends it again |
| `mem_peak` | int, bytes, or null | kernel agent | The maximum, over the samples, of `memory.current - memory.stat inactive_file`: the Docker CLI's cgroup-v2 "used memory", the working set that cAdvisor and containerd also report. It includes child processes such as loky workers. `memory.max` limits `memory.current`, page cache included, and the kernel reclaims page cache before it invokes the OOM killer, so this value can approach the limit with no OOM risk. It is kept for display and comparison |
| `mem_need_peak` | int, bytes, or null | kernel agent | The maximum, over the same samples, of max(0, `memory.current - memory.stat active_file - inactive_file`): anonymous memory, shmem and tmpfs, and kernel memory, which nothing can reclaim with swap off (`memswap_limit = mem_limit`, TRD). §2 sizes memory from it. It does not depend on how the kernel splits active and inactive pages. It is a lower bound: hot mapped file pages (shared libraries, mmap'd data) can be reclaimed but thrash when evicted, which is why `mem_peak` stays recorded |
| `mem_need_start` | int, bytes, or null | kernel agent | The quantity of `mem_need_peak` at the first sample, taken before the cell starts: what earlier cells left in the kernel |
| `oom_killed` | bool | sandboxd | An OOM kill happened in the kernel's cgroup during the execute. `sandboxd` sets it from any of: the Engine API's `oom` event for the container while the execute was in flight; `State.OOMKilled` on a container that exited; a rise in the agent's `memory.events` `oom_kill` |
| `oom_cause` | `limit \| vm \| unknown`, or null | kernel agent; sandboxd | Null exactly when `oom_killed` is false. From the agent's `memory.events`, read before the cell starts and after it ends: `limit` when `oom` and `oom_kill` both rose (the cgroup reached its own `memory.max`); `vm` when `oom_kill` rose and `oom` did not (the VM's OOM killer chose the kernel, §1.3 g); `unknown` when no valid agent reading explains the kill (the agent or its container went away) |
| `cpu_s` | float, CPU-seconds, or null | sandboxd | The change in `cpu_stats.cpu_usage.total_usage` (ns) / 1e9 between the two stats reads. Kernel code cannot rewrite the counter, so it is the number the ledger charges. Null when the container is gone at the second read |
| `disk_write_bytes` | int, bytes, or null | sandboxd | From the same two reads: max(0, the change in `blkio_stats.io_service_bytes_recursive` entries with op `write`, summed over devices, plus the change in `memory_stats.stats` `file_dirty + file_writeback`). These are the bytes the cell dirtied: data still in the page cache at the second read counts in its own window, with no sync. It counts rewrites and excludes tmpfs. Null when the container is gone at the second read |
| `cpu_contended` | bool | sandboxd | True when, at some moment while the cell ran, the `cpus` of this `sandboxd`'s kernels with an execute in flight, this one included, summed to more than `vm_cpus` (Docker `/info` `NCPU`, e). §3 judges CPU saturation only on executes where it is false: on 6 CPUs, contention hides it |
| `cpu_s_between`, `disk_write_bytes_between` | as `cpu_s` and `disk_write_bytes` | sandboxd | The same two quantities from the kernel's previous read (when it became ready, or the second read of its previous execute) to this execute's first read: work that a cell left running between executes. Null when `sandboxd` holds no previous read (it restarted since) |
| `prev_execute` | `{run_id, step_id, attempt}`, or null | sandboxd | The attempt that sent the kernel's previous execute, from that execute's request (TRD); null when the kernel ran none since it became ready, or since `sandboxd` restarted |
| `kernel_seq` | int, or null | sandboxd | The number of executes since the kernel's process last started, before this one: 0 means a fresh namespace. `/restart` and recreation reset it. Null when `sandboxd` did not see the process start (it restarted since) |
| `profile` | `Profile` | sandboxd | The kernel's profile when the execute ends (a limit raised in place during it counts) |
| `invalid` | `[{field: str, value: str}]` | sandboxd | Every agent value that the checks below replaced, with the raw value as ASCII text cut to 64 characters; empty when none |

- **Status members.** `ok`: the cell finished. `error`: the cell raised, with no OOM kill. `timeout`: the cell still
  ran after `timeout_s_used` seconds and was stopped. `oom`: an OOM kill happened in the kernel's cgroup during the
  execute (`oom_killed`) and the cell did not finish `ok`. `interrupted`: `POST /v1/kernels/{id}/interrupt` stopped
  the cell before its timeout. `lost`: the kernel or its agent went away during the execute without an OOM kill (its
  container exited, or was removed or restarted, or the agent stopped answering).
- **Samples.** The agent reads its own cgroup at `/sys/fs/cgroup` (`CgroupnsMode=private`): `memory.current` and
  `memory.stat` just before the cell starts, every 100 ms while it runs, and once when it ends; `memory.events` before
  and after. Its fields are null when it gave no answer (the agent or its container went away).
- **What kernel code can steer.** The agent shares the kernel's container, user and `KERNEL_TOKEN`, so kernel code can
  steer what it reports: `mem_peak`, `mem_need_peak`, `mem_need_start`, `agent_duration_ms`, `oom_cause` and its
  `oom_kill` reading. These never feed the ledger, but they feed verdicts and offload offers. So `sandboxd` times each
  execute itself, and the memory readings are bounded by the kernel's limit (below). A kill that the agent invents adds
  nothing that kernel code could not cause by allocating, and a kill that Docker reports cannot be hidden. §2 shows a
  memory need that rests on one run's observations as "from 1 run", naming that run. Every other measurement is
  `sandboxd`'s own or Docker's cgroup accounting, which kernel code cannot rewrite; it can only move work outside an
  execute (Between executes, below).
- **Checks at the source.** Phase (c) of `durable_call` canonicalises the thunk's result before its transaction
  (M1 §9.2), and `jcs` refuses NaN, infinity, an integer beyond 2^53 - 1 and a lone surrogate (M1 §2.4). Such a value
  would leave a completed call `issued` and re-issue the cell. So `sandboxd` builds every response with one function of
  the M4a contract package, and the M4b tool's thunk applies the same function before it returns:
  - a measurement becomes null unless it is a number of its field's type with 0 <= x <= 2^53 - 1, a float also below
    10^10 (the columns' `numeric(16, 6)`). The agent's memory readings must also be at most the memory of the
    response's `profile`: usage passes the limit only briefly, and an OOM kill is recorded without them;
  - in `outputs[]`, a JSON MIME bundle that `jcs` refuses is replaced by its `text/plain` form, a lone surrogate in any
    string becomes U+FFFD, and an `execution_count` outside 0 to 2^53 - 1 becomes null;
  - each replacement is listed in `invalid`. `on_commit` appends one `sandbox.measurement_invalid {kernel_id, invalid}`
    event at level `warn` when the list is not empty (a kind in M4b's kinds file), so no replacement is silent;
  - the thunk then checks the response against the frozen M4a model, including every CHECK of §1.3 c (`oom_cause` is
    null exactly when `oom_killed` is false). A response that fails it (version skew: a `status` or `profile` outside
    its list, a missing field) raises the tool's typed protocol error, which phase (c′) records as `error`, so the
    call is never re-issued.

  No value can then fail phase (c)'s canonicalisation or `on_commit`'s INSERT, and the row copies the journaled body
  unchanged.
- **Between executes.** A cell can leave work running after it returns: a thread, a subprocess, loky workers still
  busy. That CPU falls outside every execute's window, so `cpu_s_between` records it in the kernel's next execute,
  against `prev_execute`, and §1.4 never charges it to another run. The reaper never counts CPU use as activity. At each
  pass it reads the CPU of every kernel with no execute in flight, and restarts one that used more than 0.1 CPU-seconds
  per second since the later of its last execute and the previous pass (kernels are caches; the constant is a
  calibration knob of the M4a contract). These reads never move the start of `cpu_s_between`'s window. Such work
  therefore lasts at most one pass. What a kernel uses after its last execute is read when the reaper stops it, and
  reaches only `sandboxd`'s log.
- `GET /v1/kernels/{id}` keeps its fields and defines `mem_used` and `mem_limit` as int bytes.

**c. Storage: `core.sandbox_executions`** (one migration in 0040-0044). It has one row per committed execute call:

```sql
CREATE TABLE core.sandbox_executions (
    call_key          text PRIMARY KEY REFERENCES core.journal (call_key),
    run_id            text NOT NULL,
    revision          integer NOT NULL,
    step_id           text NOT NULL,
    attempt           integer NOT NULL,
    kernel_id         text NOT NULL,
    profile           text NOT NULL CHECK (profile IN ('small', 'medium', 'large', 'gpu')),
    image_digest      text NOT NULL CHECK (image_digest ~ '^sha256:[0-9a-f]{64}$'),
    status            text NOT NULL CHECK (status IN ('ok', 'error', 'timeout', 'oom', 'interrupted', 'lost')),
    duration_ms       bigint NOT NULL,
    queued_ms         bigint NOT NULL,
    cpu_s             numeric(16, 6),              -- NULL in a measurement column: not measured, or replaced (§1.3 b)
    cpu_s_between     numeric(16, 6),
    cpu_contended     boolean NOT NULL,
    mem_peak          bigint,
    mem_need_peak     bigint,
    mem_need_start    bigint,
    oom_killed        boolean NOT NULL,
    oom_cause         text CHECK (oom_cause IN ('limit', 'vm', 'unknown')),
    disk_write_bytes  bigint,
    disk_write_bytes_between bigint,
    prev_execute      jsonb,                       -- {run_id, step_id, attempt} of the kernel's previous execute, or NULL
    kernel_seq        bigint,
    input_bytes       bigint NOT NULL,             -- sum of size_bytes of the inputs the task was launched with: StartStep.inputs
                                                   -- for a new attempt; on a resume (StartStep.inputs is ()), the inputs
                                                   -- M3a's applier rebuilds and checks against the step key
    inputs            jsonb NOT NULL,              -- [[name, sha256], ...] sorted; rows and columns come from these artifacts
    measured_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT sandbox_executions_oom_cause_iff_killed CHECK ((oom_cause IS NULL) = (NOT oom_killed)),
    FOREIGN KEY (run_id, revision, step_id, attempt) REFERENCES core.step_attempts (run_id, revision, step_id, attempt)
);
```

- **Writer:** M4b's sandbox tool, in `CallHooks.on_commit` inside `durable_call` phase (c). It is fenced and runs
  exactly once per completed call; it never runs for a replayed `ok` row. The response's columns copy the journaled
  body, which the thunk has checked against every CHECK above (§1.3 b, checks at the source), and `image_digest`
  comes from the kernel's create response, which the M4a model types as `sha256:` plus 64 hex digits. So the INSERT
  cannot fail on a value, which would roll phase (c) back and re-issue the cell.
- **Readers:** M8's estimator (per attempt: the sums of `cpu_s`, `duration_ms`, `queued_ms` and `disk_write_bytes`;
  the peak increments `mem_need_peak - mem_need_start`, with `kernel_seq`; the `oom_cause` of any OOM kill;
  `cpu_contended`, for saturation; never the `_between` columns) and M8-2's `v_sandbox`.
- **Why a table** rather than the journal bodies alone: the bodies hold the same numbers (M1 §9.2 stores them), but
  folding them means one CAS read per execute. A table also keeps `input_bytes` and `inputs` for failed and OOM-killed
  attempts, which register no outputs; those attempts are the most valuable memory history.

**d. Admission (`sandboxd`), in bytes.** Each decision reads its values once, under the admission lock (below):

```text
B      = DSA_SANDBOX_MEM_BUDGET_GB × 2^30          ADR-0006's budget (required)
K      = sum of mem_bytes of the live kernels       listed from Docker by label at every decision, never a counter
M      = MemTotal from Docker /info                 the guest's usable memory
W_max  = max(M, cap)                                the VM's size. cap = the snapshot's wslconfig.memory, parsed as WSL
                                                    parses it (GB = 2^30), or 50 % of ram_total_bytes when the key is absent
H      = commit_limit_bytes - commit_used_bytes    host snapshot (f)
V      = vm_private_bytes                          the same snapshot; null is read as 0
F      = DSA_HOST_COMMIT_FLOOR_GB × 2^30           default 2: a commit margin (h)
held   = sum, over the live containers c, of max(0, L_c - min(u_c, s_c))
           L_c: c's memory limit;  u_c: its memory_stats.usage now (Docker one-shot stats);
           s_c: its usage at the snapshot's reading (below)

room_budget = B - K
room_host   = 0                    when DSA_HOST_SNAPSHOT=required and the snapshot is stale or absent (reason host_unknown)
            = infinite             else when DSA_HOST_SNAPSHOT=off, or W_max - V <= H - F
            = 0                    else when a live container has no memory limit (reason host_commit)
            = (H - F) - held       otherwise
admit profile p  <=>  mem_bytes(p) <= min(room_budget, room_host), and for gpu a free device
```

- **Live containers** are every container Docker lists that has not exited: kernels, services and anything else on the
  engine. A kernel counts in K and in `held` from its create call until Docker reports it exited, a kernel being
  stopped included.
- **Usage at the reading.** `sandboxd` reads the snapshot file every 5 s and, at each read, samples the usage of every
  live container. `s_c` is the minimum of c's samples since `sandboxd` first saw the previous new `taken_at` (since it
  started, if it has seen none), and 0 for a container created since then. The writer reads the commit counters and V
  last, just before it writes (f). So while `sandboxd` sees each file before the task writes the next one (an M4a live
  check), the reading falls inside that window, and `s_c` is at most c's usage at the last sample before the reading.
- **Why the rule has this shape.**
  - The VM can add at most `W_max - V` to the Windows commit charge. When that fits above the floor, nothing in the VM
    can push Windows to its limit, and the term is off.
  - `W_max` uses the cap, not `MemTotal` alone: `MemTotal` sits about 0.21 GiB below the cap (§3), memory the VM still
    backs. Taking the larger of the two counts a `.wslconfig` edit not yet applied with `wsl --shutdown` at about the
    VM's old size, and health flags it (`vm_cap_mismatch`, e). When the cap cannot be read (a `memory` value that WSL's
    rule cannot parse, or a null source it needs), `W_max` is unknown and the term stays on.
  - Otherwise every live container can still grow up to its limit. Its growth up to the reading is already in H, and
    `held` keeps back the rest: from its usage at the reading, or from its usage now when that is lower. Growth since
    the reading is not in H yet, so it stays held back until the next reading moves it into H. Taking usage now alone
    would release that growth from `held` while H still counts it as free, crediting it twice. Each container counts on
    its own, so one that is briefly above its limit, which cgroup v2 allows, offsets no other's growth.
  - A container with no memory limit could fill the VM, so while the term is on it stops admission, and health names it
    (`unlimited_containers`, e). M4a's compose edit gives every service a memory limit, set generously: a limit turns a
    service's overgrowth into an OOM kill inside that service's own cgroup.
  - An image build that `sandboxd` runs (`POST /v1/images/build`) counts in `held` as a live container with usage 0 and
    a fixed limit, a calibration constant of the M4a contract set from a measured `ds-py-ml` build: its build steps run
    in containers that Docker does not list.
  - The floor F covers only what no container accounts for: dockerd, BuildKit outside `sandboxd`'s builds, the
    `docker-desktop` distribution, page cache outside container cgroups, and growth on the Windows side during the
    snapshot's age (at most 180 s, f). Swap is a VHDX file on C:, so it costs disk, not commit.
  - The rule is conservative for containers only. Its last line ignores memory the VM has already committed and could
    reuse, but growth outside containers beyond F goes unseen.
  - It replaces a per-kernel check of `limit + floor <= headroom`, which double-counted what the VM already holds.
- **One decision at a time.** Admission decisions, idle-kernel evictions and in-place raises run under one lock in
  `sandboxd`, held from the Docker listing until the create, stop or update returns. Two creates that arrive together
  are therefore decided in turn, each against the other's limit.
- **If a profile can never fit:**
  - `mem_bytes(p) > B` answers `409 profile_exceeds_budget {profile, mem_bytes, budget_bytes}` and is never queued. An OOM retry onto such a profile therefore fails at once and the step's `on_exhausted` applies.
  - `gpu` before M9-3 answers `409 profile_unavailable`.
- **If it can fit later:**
  - Idle kernels are stopped first, least recently used first (the TRD rule; kernels are caches), and the room is recomputed once Docker reports them exited.
  - If it still does not fit, the answer is `202 queued {reason}`, where `reason` is the binding term: `sandbox_budget`, `host_commit`, `host_unknown` or `gpu`.
    *Amended 2026-11-09: `reason` also takes `project_busy` (Amendment 2026-11-09, A5).*
  - Running kernels are never stopped because of host pressure.
  - M4a's contract states how a queued create completes (for example, the tool polls `GET /v1/kernels/{id}` until
    `state` leaves `queued`), the order in which the admission queue admits requests, and what a `sandboxd` restart
    does to that queue. §1.4 records the wait whatever it chooses.
- **Kernels during a wait** (§1.2, L-31). An attempt that waits at a gate or for a slot keeps its kernel: releasing a
  slot stops nothing, and while the container lives it counts in K and in `held`, so its memory stays reserved.
  `sandboxd` sees only executes, so with none in flight the kernel is idle like any cache: the idle reaper (TRD: after
  20 min), the reaper's CPU rule (b) or an eviction for a create (above) can stop or restart it during the wait, and
  it can be lost. Recreating it when the attempt goes on is a named degradation, with an event and a banner (L-31),
  which M4a's and M3b's contracts name.
- **At startup,** `sandboxd` refuses to start, with a typed error naming ADR-0006, when `DSA_SANDBOX_MEM_BUDGET_GB` is unset or above `M - 1 GiB`.
  It also refuses, naming this ADR, when Docker's `/info` gives a `CgroupVersion` other than 2: every measurement of
  §1.3 b is defined on cgroup v2.
- **A request for a larger profile than the live kernel's** (the same project, language and image): the M4a contract
  decides whether `sandboxd` raises the limits in place (the Engine API's `ContainerUpdate` changes a container's
  configuration "without having to recreate it") or recreates the kernel. Admission counts the larger limit either way.
  A kernel in which a cell of another step attempt runs or waits is never recreated, since that cell would end `lost`:
  its limits are raised in place. An in-place raise sets `Memory` and `MemorySwap` to the new limit in the same
  `ContainerUpdate`, so the kernel keeps no swap (TRD hardening: `mem_limit = memswap_limit`). Docker refuses a raise of
  `Memory` alone above the old `MemorySwap` (Context).

**e. `GET /v1/health` gains:**
- `host` (`HostSnapshot` or null);
- `host_state` (`fresh | stale | absent | off`, f) and `host_age_s` (int s, or null until `sandboxd` has seen a
  `taken_at`): the time since it last saw a new `taken_at`, on its monotonic clock;
- `vm_mem_total_bytes` (M) and `vm_cpus` (`NCPU`);
- `vm_cap_mismatch` (bool): the snapshot's `memory` value does not parse, or `MemTotal` is above the parsed cap or more
  than 1 GiB below it, as after a `.wslconfig` edit not yet applied with `wsl --shutdown` (d); false when the snapshot
  is not `fresh`;
- `unlimited_containers` (`[str]`): the names of the live containers with no memory limit (d);
- `room_bytes` (`min(room_budget, room_host)`);
- `room_max_bytes` (int bytes): the same minimum with no kernel live (K = 0 and no kernel in `held`), the most room
  that DS Agents' own kernels can free by finishing, idling or being stopped (§3, rule 5);
- `room_reason` (`sandbox_budget | host_commit | host_unknown`);
- `vm_disk_free_bytes` (int bytes, or null when the read fails): the free space of Docker's data filesystem in the VM,
  which holds the kernels' scratch, the CAS and Postgres, from `os.statvfs` (`f_bavail × f_frsize`) on `sandboxd`'s
  own root, whose writable layer lives on it. That filesystem has a maximum size of its own, so it can fill while G:
  has room (§3, Disk on this PC). *Amended 2026-11-09: read from the projects-volume mount `/srv/dsa/projects` (Amendment 2026-11-09, A6).*

`mem_budget_gb` (B) and `mem_reserved_gb` (K) stay as they are, in GiB. The estimator copies these values and never
re-implements the rule.

**f. The host snapshot: how a Linux container learns the Windows commit charge.**
- **Contract:** `HostSnapshot` (`contracts/schemas/host_snapshot.v1.json` plus a golden fixture):

  ```text
  schema_v: 1
  taken_at: str                    ISO-8601 UTC, host clock; for display and change detection only
  writer_sha256: str               sha256 of the writer file that wrote it (below)
  cpu_model: str | None            registry ProcessorNameString
  logical_processors: int | None
  ram_total_bytes, ram_available_bytes: int | None
  commit_limit_bytes, commit_used_bytes: int | None   GetPerformanceInfo CommitLimit, CommitTotal × PageSize
  kernel_paged_bytes: int | None; handles: int | None  the L-15 failure mode
  vm_private_bytes: int | None                      vmmemWSL PrivatePageCount, from NtQuerySystemInformation
  wslconfig: {memory, swap, processors: str | None} | None   the raw [wsl2] values; a key is None when absent
  disks: [{name: "A:", total_bytes: int | None, free_bytes: int | None}]   the drives named on the command line
  gpus: [{index, name, vram_total_bytes, vram_used_bytes, compute_cap: "6.1", driver}] | None
  errors: [str]                    every source that failed or missed its deadline, by name (never silent)
  ```

  A field is null when its source is named in `errors`.
  *Amended 2026-11-09: two additive fields, `wsl_version` and `wsl_kernel_version` (Amendment 2026-11-09, A4).*
- **Writer:** one standard-library file, `host_snapshot.py`.
  - It uses the standard library only: ctypes, winreg, shutil, configparser, threading, hashlib, json, and subprocess for `nvidia-smi --query-gpu=index,name,memory.total,memory.used,compute_cap,driver_version --format=csv,noheader,nounits`. It imports nothing outside the standard library, so it needs no package and no checkout.
  - `dsa host snapshot --install` copies it to `runtime/host/bin/host_snapshot.py` and prints the task's `schtasks`
    line; `dsa host snapshot` runs the copy once, the way the task does, for a reading by hand. Each snapshot records
    the copy's sha256 as `writer_sha256`.
  - The task runs the copy with the base interpreter (the venv's `pyvenv.cfg` `home`) in isolated mode,
    `pythonw.exe -I -S <copy> --drives A: C: G:`, so no `site-packages`, `.pth` file, `PYTHON*` variable or editable
    checkout is loaded (Context, Python). A broken branch or a dependency's start-up hook cannot stop or join the writer.
  - Every source runs in its own thread with a deadline (`nvidia-smi` through `subprocess.run(timeout=10)`), and a
    watchdog thread ends the process with `os._exit` after 30 s, since `schtasks /create` sets no per-run limit (Task
    Scheduler's default stops a run only after 72 h). A source that fails or misses its deadline is named in `errors`,
    its fields are null, and the snapshot is still written.
  - It reads the commit counters and `vmmemWSL` last, one right after the other, just before it writes, so the reading
    is no older than the file (d).
  - It writes `host_snapshot.json` in `runtime/host`, the parent of its `bin` directory, through a temporary file and
    `os.replace`, and appends the same record to `runtime/host/log/<UTC date>.jsonl`, kept 30 days (the cut line's
    readings, i).
  - `vmmemWSL` must be read with `NtQuerySystemInformation`, because `OpenProcess` is denied unelevated (measured).
- **Schedule:** the owner registers the task `dsa-host-snapshot` to run every minute whether or not anyone is signed in:
  `schtasks /create /tn dsa-host-snapshot /sc minute /mo 1 /ru <owner> /np /tr "<the command above>"`. `/np` stores no
  password and runs the task non-interactively, with local resources only (Context). That is all the writer reads:
  A:, C: and G: are local disks (ADR-0002, ADR-0009). So the snapshot stays fresh at the sign-in screen, where ADR-0002's
  Mode 2 leaves the PC after a reboot; a task registered with `/it` would stop there. If `schtasks` needs an elevated
  prompt for `/np`, the owner creates the task from one. M4a checks both live.
- **Delivery:**
  - Compose mounts the directory `${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/runtime/host` read-only at `/srv/dsa/host`, into `sandboxd` only, with the default that every TRD mount uses.
    *Amended 2026-11-09, then withdrawn the same day: `sandboxd` only, as written (Amendment 2026-11-09, A3).*
  - It mounts the directory, not the file: an atomically replaced file under a file mount can keep showing old content.
  - `Paths` gains `host`, as an addition to M1's `config.py` handed to M4a: host view `home/runtime/host`, container view `home/host`.
- **Staleness:**
  - `sandboxd` reads the file every 5 s. The snapshot is fresh while a new `taken_at` has been seen within the last 180 s of `sandboxd`'s monotonic clock, and stale otherwise.
  - After a restart, `sandboxd` treats it as stale until it sees the first change, which takes at most a minute while the task runs.
  - It is absent when no usable snapshot exists: no file, one that fails the schema, or one whose commit counters are null.
  - No clock on Windows is compared with a clock in the VM.
- **Fail closed:**
  - With `DSA_HOST_SNAPSHOT=required` (the default), a stale or absent snapshot gives `room_host = 0` and reason `host_unknown`. Running kernels continue.
  - A snapshot can stop changing for several reasons: commit exhaustion (on 2026-11-03 process starts failed), a task
    that runs only while someone is signed in, a source that hangs, or a writer that fails. Each fails closed with
    `host_unknown`, and each is named (below).
  - With `off`, the term is skipped, health shows `host_state: off`, and the estimate carries a banner. This is for a Linux host (a VPS or a lease), whose budget comes from its own memory, for the cut line (i), or while the owner has not registered the task.
    *Amended 2026-11-09: on a Docker Desktop engine `off` gives `host_unpatched` and no kernel runs; it stays for a Linux host (Amendment 2026-11-09, A2).*
- **Made visible** (M2a §10's mechanisms; `health/probes.py` and `health/doctor.py` pass from M2a under SCHEDULE rule 6):
  - The orchestrator's probes gain `host_snapshot`, which reads the PC's `sandboxd` health: ok while `host_state` is
    `fresh`, with `host_state` and `host_age_s` in its detail. `/status` lists it with the other probes.
    *Amended 2026-11-09: it never reads the file; when `sandboxd` does not answer it is not ok with `host_state` `unknown` (Amendment 2026-11-09, A1 and A3).*
  - Each time `host_state` changes to a state other than `fresh`, the orchestrator appends
    `service.degraded {service: host_snapshot, reason: stale | absent | off}` with that state and enqueues a Telegram
    notice; when it returns to `fresh`, it appends `service.recovered` and a notice. It compares with the latest such
    event, so a restart neither repeats nor forgets one.
    *Amended 2026-11-09: no event is appended; the heartbeat records the change and an owner notice is enqueued (Amendment 2026-11-09, A1).*
  - `dsa doctor` gains the check `host_snapshot`: the task exists, `taken_at` lies within the last 2 min of the host
    clock (both on Windows), and `writer_sha256` matches the repository's `host_snapshot.py`, so an updated writer is
    never left uncopied.

**g. Hardening additions:**
- `CgroupnsMode=private`: the daemon default varies, and with it set the kernel agent reads only its own cgroup at `/sys/fs/cgroup`.
- `OomScoreAdj=1000`: if the whole VM runs out of memory, the kernel OOM killer takes a kernel, which is a cache, before it takes Postgres. Such a kill is recorded as `oom_cause` `vm`, which is no memory observation (§2) and retries on the same profile (§1.4).

**h. Environment** (non-secret; added to `var/env.example.proposed` under SCHEDULE rule 4):
- `DSA_SANDBOX_MEM_BUDGET_GB`: required int GiB, set from ADR-0006;
- `DSA_HOST_COMMIT_FLOOR_GB`: int GiB, default 2, a calibration knob: the commit margin F for growth that no container
  accounts for (d). The default reuses the number of ADR-0006's floor for Windows (`16 - cap - R >= 2`), which is a
  floor of physical RAM, not a measured commit margin; the snapshot log can set it later (Follow-ups);
- `DSA_HOST_SNAPSHOT`: `required | off`, default `required`.

**i. Cut line.**
- If M4a runs late, the commit term moves to M4b, and `sandboxd` runs with `off`, shown as a named state (f). If M4b
  cannot take the term and still close for the basic version (Sun 11-08 10:00), the term moves after 11-08 and the
  basic version ships with `off` in the same way. The measurement fields and the table never move.
  *Amended 2026-11-09: this cut line is withdrawn for kernels on Docker Desktop (Amendment 2026-11-09, A2).*
- The snapshot writer stays in M4a either way: it is one standard-library file (f), and its log holds the readings that
  the cap rule below needs. If the writer is late too, a session runs it by hand under the usual load, or the lead's
  commit-charge watcher (`docs/notes/M0.md`) supplies the readings, if it records `vmmemWSL` private bytes with each one.
- *Amended 2026-11-09: on Docker Desktop the term is never off while kernels run, so this rule applies only if a later ADR reinstates `off` there (Amendment 2026-11-09, A2).*
- While the term is off, the WSL cap is the only guard of the commit charge. The owner keeps the largest cap with
  `W_max <= H - F + V` at every reading of a window of at least 24 h taken while the usual Windows load runs (build
  sessions, Noetrix), with H and V from the same reading. Until such a window exists, the readings on record decide. On
  2026-11-03 the 15:00Z reading allows 8.46 GiB, so the cap is 8 GB and B = floor(8 - 1.222 - 1) = 5 GiB with O = 0
  (4 GiB while O is between 0.778 and 1.778 GiB): one `small` either way (§3). The 14:34Z reading has no V, so it tests
  nothing. Out of date: these readings were taken under the old 48 GB commit limit, so the cap is to be
  re-measured at ADR-0006's slot.

#### 1.4 Rules handed to M4b (named here; the M4b contract freezes them)
- **The tool's `profile` argument is `Profile`, with default `small`.**
  - An attempt started with `StartStep.larger_profile` gets a profile floor, read from the step's previous attempt's
    `core.sandbox_executions` rows with an OOM kill: the largest, over those rows, of the profile after the row's
    `profile` when its `oom_cause` is `limit` or `unknown`, and of the row's `profile` itself when it is `vm` (small,
    then medium, then large; M9-3 places `gpu`). A VM-wide kill therefore retries once on the same profile, which
    admission checks again. Every kernel request of the attempt uses the larger of the agent's profile and the floor.
  - When the floor would lie above `large`, no larger profile exists: the tool refuses the request with its typed
    error at once, the attempt ends, and `on_exhausted` applies.
  - A 409 is a typed error to the agent. On an OOM retry it ends the attempt, and `on_exhausted` applies.
- **The `sandbox_seconds` ledger and the execute's timeout `t`.**
  - `CallSpec.request` keeps the requested `timeout_s`, never `t`. A re-driven attempt therefore rebuilds every
    execute's request unchanged, so no recorded execute raises `JournalDivergence`, and a recorded `ok` call returns
    its response without the thunk or the hooks: it is never re-issued or re-charged.
  - `on_issue` runs after the journal's request-hash check (M1 §9.2, phase a). It computes
    `t = min(timeout_s, floor(remaining / cpus))`, where `remaining` is the smaller of the step's and the run's
    remaining `sandbox_seconds`, and reserves `t × cpus`. The step's remaining needs a step-scoped
    `PgLedger.remaining`, an addition handed to M4b (M1's takes only `run_id`). The phase's fence (M1 §5.6)
    serialises the read and the reservation with the run's other fenced transactions.
  - The thunk reads `t` from the tool's hooks object and sends it as the execute's `timeout_s`. `sandboxd` echoes it
    as `timeout_s_used` (§1.3 b), so the journaled response holds the timeout that applied.
  - If `t < 1`, `on_issue` raises `CapExceeded` (`budget.exhausted`, then `on_exhausted`).
  - `on_reissue(uncommitted=True)` releases the lost issue's reservation, as M1 §8.5's `LedgerEventHooks` do, before
    `on_issue` computes a new `t`. The CPU of a lost issue therefore goes uncharged: the overrun is at most one
    reservation per lost issue, and each is marked by `call.reissued_uncommitted`. `on_reissue(uncommitted=False)`
    does nothing, since `on_error` settled that issue.
  - `on_commit` commits `cpu_s`, or, when `cpu_s` is null, the whole reservation flagged `estimated`. It adds
    `cpu_s_between` when `prev_execute` names this run or is null; the row keeps the split. When `prev_execute` names
    another run, it charges nothing for it and, when it is above 0, appends `sandbox.cpu_unattributed {kernel_id,
    cpu_s_between, prev_execute}` (M4b's kinds file), so no run pays for another run's work and none goes unrecorded.
  - `on_error` releases the reservation after a connect error or any non-200 answer, because every execute that
    reached a kernel answers 200 (§1.3 b). It commits the whole reservation, flagged `estimated`, only when the
    request was sent and the answer was lost (a read timeout or a reset connection), or when a 200 answer failed the
    thunk's model check (§1.3 b), since the cell ran.
  - A step granted `sandbox.exec*` must author `sandbox_cpu_s` above 0 (M3a's C008), and the run's cap is the tier's
    (M3a §4.6), so no kernel step has a cap of 0. V011 keeps the steps' caps within 0.85 × the run's, so on T1
    (600 CPU-s) a `medium` execute is clamped to at most floor(510 / 4) = 127 s instead of being refused.
- **The row in `core.sandbox_executions` and the ledger commit happen in `on_commit`.** The tool raises its typed `KernelOOM` or `KernelLost` only after the call has committed, so the measurement outlives the failed attempt.
- **A `gpu` kernel requires `Step.resource == "gpu"`,** so the global `gpu` slot serialises GPU use while each `gpu`
  kernel's attempt runs. One that waits releases the slot while its kernel keeps the device (§1.2, §1.3 d), so
  ADR-0001 item 9's amendment re-decides `gpu` when M9-3 makes its profile runnable.
- **Admission waits are recorded as a pair, like slot waits (§1.2).** An attempt's admission events are the
  `sandbox.queued` and `sandbox.kernel_started` events with its `step_id` and `attempt` columns. The tool appends
  each in a fenced transaction.
  - When a create answers `202 queued` and the attempt's latest admission event is not a `sandbox.queued`, the tool
    appends `sandbox.queued` with `sandboxd`'s reason, and a `step.progress` note naming it, so the card shows it.
  - When a create is admitted and the attempt's latest admission event is a `sandbox.queued`, the tool appends
    `sandbox.kernel_started`. That includes a re-driven or resumed attempt whose create is admitted at once.
  - An admission wait runs from a `sandbox.queued` to the attempt's next `sandbox.kernel_started`, or to its terminal
    event when none follows.
  - A queued create waits at most the step's remaining `Budget.wall_s`. The step runtime's wall-time stop then ends the
    attempt (TRD, step runtime, item 5), and `on_exhausted` applies. No admission timeout is added.
  - A create still queued after 10 min with reason `host_commit` or `host_unknown` makes the tool enqueue one owner
    notice through the outbox, deduplicated per attempt: the step waits on Windows memory or on the snapshot, which DS
    Agents cannot free itself (§3, rule 5). The 10 min is a calibration constant of the M4b contract.
- **The `sandbox.*` data.** These are M1 kinds, and M4b, the first milestone that emits them, gives their models
  (M1 §8.3). Each event has the attempt's `step_id` and `attempt` columns set. `mem` is the profile's `mem_bytes`.
  `host` is a catalogue target id, absent for the PC's own `sandboxd`; the offload milestone sets it.
  - `sandbox.queued`: `{kernel_id: str | null, profile: Profile, mem: int, reason: sandbox_budget | host_commit | host_unknown | gpu, host?: str}`.
    *Amended 2026-11-09: `reason` also takes `project_busy` (Amendment 2026-11-09, A5).*
  - `sandbox.kernel_started`: `{kernel_id: str, profile: Profile, mem: int, host?: str}`.
  - `sandbox.oom`: `{kernel_id: str, profile: Profile, mem: int, mem_peak: int | null, oom_cause: limit | vm | unknown, next_profile: Profile | null, host?: str}`, appended in `on_commit` for a `status` of `oom`. `next_profile` is this kill's floor for the retry: `profile` itself for `vm`, otherwise the profile after `profile` (null after `large`, and for `gpu` until M9-3 places it).
- **Under `dsa replay --audit`, the tool creates each kernel with the profile in the journaled response and sends each
  execute with its journaled `timeout_s_used`,** never a `t` computed from the replay's ledger.

#### 1.5 Named here, owned later
- **M6-5:** the ledger kind `exa_usd` (USD) that ARGUS_INTEGRATION §4 records, through its kinds file and migration
  (M1-D13); §2 estimates Exa spend from it.
- **M8:** `ResourceEstimate` and its parts (§2), `core.plan_revisions.estimate`, the kind `plan.estimated`,
  `config/compute_catalogue.json` (§4), `src/ds_agents/eta/resources.py`, M8-2's `v_sandbox`, which reads
  `core.sandbox_executions`, and the field that carries a chosen `profile_min` to the sandbox tool (§1.1).
- **M9-3:**
  - the size of the `gpu` profile;
  - `gpu_mem_peak` (int bytes, null default), as an addition to the response and a column added to the table. Under
    WDDM, `nvidia-smi` reports no per-process GPU memory, on the host or in a container (Context). So it can come
    only from inside the kernel (the framework's own peak counter, or `cuMemGetInfo`), which kernel code can steer like
    `mem_peak` (§1.3 b), or from the selected device's `memory.used` minus its idle baseline, which counts whatever
    else holds that device: a local model, or another `gpu` kernel (§1.4). M9-3's contract picks one and states its
    limits;
  - each GPU image's `cc_min`, recorded at image build: the highest minimum compute capability over its CUDA
    libraries (§3, rule 2);
  - a known-answer test of each GPU when `sandboxd` starts. A device that fails it is not used, and health gains
    `gpus[].kat_ok` (bool) and `gpus[].kat_at` (when the test ran), which rule 2 reads (§3).
- **The offload milestone** (work packages M10-6 onward, §7):
  - the ledger kind `compute_usd` and the settings `budget.compute_daily_usd` and `budget.compute_monthly_usd`;
  - `core.compute_leases`, named apart from ADR-0001's run lease;
  - the outbox kinds `compute.lease_create` and `compute.lease_release`;
  - the refusal of off-PC placement under `local_only` or `redacted` in the scheduler and the lease manager (§1.1);
  - the field that carries a chosen `target`, and the host and its CPU and GPU models on every execute (§1.1);
  - a remote `sandboxd`, reachable only over a private path, with the catalogue's refusal `target_not_private` (§6.5);
  - transfers under §5's gates. The offload contract sets their side-effect level; at L3, M1 §9.2 already sends them
    through the outbox;
  - the variables `DSA_TARGET_<ID>_TOKEN` (§6.7), `DSA_LEASE_TOKEN_KEY` and the Tailscale credential that mints join
    keys (§6.5), which `dsa secrets split` writes to `.env.orchestrator` only;
  - the CHECK that makes every `approve_l3` gate owner-only (§6.1).

M2b, M4a and M4b include no estimate output field. The inputs of an estimate are recorded with each measurement:
`input_bytes`, and `inputs`, from which rows and columns follow. The outputs are M8's.

### 2. The estimator (M8; names fixed here, frozen by M8's contract)
- **Keys.**
  - The compute history key is `<cookbook.step>|<agent>|<size_bucket>`, where `<cookbook.step>` is `Step.origin` (`cookbook.step`), as in D12's ETA key.
  - Free steps, which have no origin, have no history and use rules.
  - The kernel profile, the image digest and the engines profile are covariates on each row, not key atoms: a key must gather history from few personal runs, and total CPU-seconds depend little on the core count.
  - Memory can depend on it. `joblib.Parallel(n_jobs=-1)` takes its worker count from `cpu_count()`, which reads the
    container's CFS quota (joblib's documentation, read 2026-11-04), so the pool grows with the profile's `cpus`. For a
    step whose measured parallelism (Cores row) exceeds 1.5, the memory need at a profile therefore comes from its rows
    with that profile's `cpus`, or, without such rows, from the largest increment per CPU of its other rows times that
    profile's `cpus`. A cookbook that sets `n_jobs` explicitly makes the need predictable.
  - Time and money use D12's ETA key with this section's size bucket.
- **Size bucket.**
  - `size_bucket(b) = min(12, max(0, (b >> 20).bit_length() - 1))`, where `b` is the sum of `size_bytes` of the run's input artifacts (the `_run` aliases).
  - It is the integer form of the TRD's floor(log2(bytes / 1 MiB)), clipped to 0-12. It is known before execution and needs no float log (M1 §2.4).
  - The bucket is `?` instead, a key value of its own that never pools with a numbered bucket, when `b` is 0 or when
    the step or one of its ancestors holds an acquisition grant: `data.fetch_url`, `data.api_pull`, `data.sql_read` or
    an egress grant (TRD Security, L2). `b` then says nothing about the step's data. Each row's `input_bytes` (§1.3 c)
    stays recorded, so M8 can later key such steps by their own input size.
  - This reads the TRD's "1 MB" as 1 MiB and its "input bytes" as the run's, which is put to the owner. No `step_stats` rows exist yet, so nothing stored changes.
- **History.**
  - The unit is the **step instance**: one step's attempts in one run. The window is the last 50 instances per key.
    Each `Need`'s `n` counts the distinct runs whose instances gave it a value, observed or censored, as D12's "from N
    past runs" counts runs.
  - **CPU-seconds, LLM USD, Exa USD and disk** are summed over all of an instance's attempts, failed ones included,
    since the step and run caps count every attempt (M1 §7.3). An instance whose last attempt succeeded or was degraded
    is an observation. One whose last attempt ended in a timeout or `CapExceeded` is right-censored at what it
    consumed; one retried after a timeout that then completed is not censored. Instances that failed otherwise are
    left out.
  - **Memory** is read per attempt within those instances. An attempt that succeeded or was degraded is an observation. An attempt is censored when it did not succeed and one of its executes has `oom_cause` `limit`, or `unknown` with `mem_peak` at least 0.9 × its profile's `mem_bytes`: its need is above the limit it died at. A `vm` kill is no memory observation (§1.3 b).
  - **Quantiles.** p50 and p80 come from the Kaplan-Meier estimate over the instances (Kaplan and Meier, 1958), in
    exact fractions: the smallest value at which the estimated share of instances at or below it reaches 0.5 or 0.8, a
    censored instance still counting as at risk at its own value. Without censoring this is the inverse of the
    empirical distribution (Hyndman and Fan's type 1). When censoring keeps the estimate below a quantile, that
    quantile is shown as "more than" the largest value. M8's contract gives a golden fixture.
  - **Sources:** `core.sandbox_executions`; `core.ledger` (committed `llm_usd` and `exa_usd`, by run and step); and the
    instances' `artifact.registered` events, which hold the size of every binding (`core.artifacts` keeps only an
    alias's latest binding, M1 §6.3).
- **Each quantity is a `Need`:** `{value: float | None, p50: float | None, p80: float | None, more_than: p50|p80|None, unit: bytes|cpu_s|s|usd, basis: history|prior|rule|none, n: int, confidence: history|rough|none}`. `more_than` names the lowest quantile that censoring makes a lower bound.
  - `history` means n ≥ 3; below that the estimate carries D12's label "prior", shown as "rough estimate" (TRD ETA item 8).
  - Basis `none` is shown as "no estimate", never as a number.

| Quantity | With history | Without history |
|---|---|---|
| Memory (peak RSS) | 1.25 × (the step's peak increment, the maximum of `mem_need_peak - mem_need_start` over its executes, plus the kernel's memory when the step starts, below). When an attempt is censored, at least the profile above the one it died in. The maximum rather than p80, because underestimating means an OOM; the next run still exceeds the maximum of n runs with probability about 1/(n + 1) before the headroom, which the headroom and the OOM retry cover. A need that rests on one run's observations is shown as "from 1 run", naming that run (from `observations`) | The start profile's `mem_bytes` (rule), labelled "rough: no memory history". When the bucket is numbered and `b` exceeds it, the verdict also carries an advisory ("inputs are X GiB; the step may need a larger profile") and the `start_profile` option (§1.1). No blocking verdict rests on this rule alone |
| Cores; CPU-seconds | The profile's `cpus`, and the measured parallelism `cpu_s / duration`; p50 and p80 of the instance's sum of `cpu_s` | `Budget.sandbox_cpu_s`, as "up to" (rule) |
| Disk: scratch, artifacts, published copies | p80 of the instance's sum of `disk_write_bytes`; p80 of its registered output bytes; p80 of its published bytes | none (checked against floors at run time) |
| GPU | Count from the profile; VRAM from `gpu_mem_peak` (M9-3); `cc_min` from the image | VRAM none |
| Wall time | p50 and p80 from M8-1's ETA, with slot, admission, kernel and owner waits excluded, and attempts that span a re-drive left out (§1.2). The ETA's Monte Carlo includes slot contention under the run's own `Capacity` and the class capacities (§1.2), gate contention (TRD ETA item 7) and kernel sharing (below) | The ETA prior |
| LLM USD | p50 and p80 of the instance's committed `llm_usd`, per ETA key | "up to" the step's `Budget.usd` (rule) |
| Exa USD | p50 and p80 of the instance's committed `exa_usd`, per ETA key: the Exa spend of ARGUS research steps, which DS records (ARGUS_INTEGRATION §4) | "up to" the run's `argus_runs` cap × the catalogue's `argus.exa_usd_per_run`; "price unknown" while that figure is null |
| Compute USD | The billed hours of (the step's wall p80 on the target, with `t_PC` replaced by its time there (§3, rule 6), + both transfers + the target's `setup_s` + `policy.idle_release_s` on a lease) × the target's hourly rate, plus the p80 input and output GiB × `transfer_usd_per_gib`, plus `setup_fee_usd` on a lease (§6.1) | "price unknown" when a field of the target's `price` is null, and "unknown" when a time it needs is null; never guessed |

- **Per step:** `StepEstimate {step_id, agent, key, kernel: bool, profile, mem, cores, cpu_s, wall, scratch, artifacts, published, gpu: {count, vram, cc_min} | None, llm_usd, exa_usd, compute_usd, verdict}`.
- **Per agent:** steps grouped by `Step.agent`; steps without an agent are grouped as `services`.
- **Kernel sharing in the ETA.** Steps of one project, language and image share a kernel, whose cells run one at a time
  (§1.3 b), and kernel waits are left out of learned durations (§1.2). M8's Monte Carlo therefore also models each
  kernel as a capacity-1 resource for its steps' kernel time, the sum of their executes' `duration_ms`. Without it, a
  run whose concurrent steps share a kernel gets too short an ETA.
- **Total.** Run totals come from the ETA's seeded Monte Carlo (TRD ETA item 7), each of whose draws gives a schedule
  within the run's own `Capacity` and the class capacities (§1.2), never from adding the steps' quantiles, which do
  not add:

| Quantity | Run total |
|---|---|
| Memory | The largest, over the draws' schedules, of the peak sum, over the kernels in use at once, of each kernel's need: the largest need among its steps then running. The same peak of the kernels' profile `mem_bytes` is compared with `B` (below) |
| Cores; GPU | The largest, over the same schedules, of the peak sum of `cpus` and of the GPU count, the latter at most 1 (the `gpu` slot) |
| Wall time | The run ETA's p50 and p80 (D12), never a sum |
| CPU-seconds, LLM USD, Exa USD, compute USD; artifacts and published bytes | p50 and p80 of the run's total over the draws. A sum of p50s is never shown |
| Scratch | p80, over the draws, of the peak sum of the scratch of the steps running at once |

- **Draws.** For the sums, each draw takes a step's value from its history's Kaplan-Meier distribution, or at its cap
  when its basis is a rule, and the total names those steps ("up to"). A step with basis `none` is left out, and the total says it is
  partial. A p80 total reads "likely at most". Mass that censoring leaves above a step's largest value is drawn at that
  value, so a total's quantile is shown as "more than" when a draw at or below it used such mass.
- **A kernel's memory.** A step's need starts from the kernel's memory when the step starts: the image's fresh base
  (`mem_need_start` at `kernel_seq` 0) plus the residues of the kernel's other steps that can run before it ends, that
  is, every step on the kernel that is not its descendant (the cautious side for steps that may run beside it). A
  step's residue is the sum, over its executes, of the next execute's `mem_need_start` on that kernel (the same
  `kernel_id`, `kernel_seq` one higher) minus the execute's own, so the cells of steps that share a kernel at once each
  count once; an execute with no such next one gives none. Each kernel is taken as fresh when the run starts. This
  holds unless the step runtime resets the namespace at an attempt's start, which M4b's contract states.
- **Against `B`.** When the run's peak of profile `mem_bytes` is above `B`, its kernels cannot all be admitted at once
  (§1.3 d), and the run's verdict is at least `fits_after_queueing(sandbox_budget)`.
- **`B_max`'s inputs** come from the catalogue's `pc` block (§4), since rule 1 needs `B_max` without health:
  `ram_bytes`, the RAM Windows reports (15.96 GiB here, Context), not the nominal 16 GB; R as `noetrix_reserve_bytes`,
  null until ADR-0006 is accepted; G as `guest_base_bytes` (ADR-0006's 1,251 MiB); and O as `kernel_overhead_bytes`,
  null until ADR-0006's owner step 4 measures it and read as 0 while null, so every B is an upper bound. While R is
  null, `B_max` is unknown and only its value at R = 0 bounds it: a step whose `mem_bytes(p)` is above that bound
  fails rule 2, every other kernel step is `unknown(capacity)`, and `raise_wsl_cap` is not offered.
- **Record and storage.**
  - `ResourceEstimate {schema_v, run_id, revision, plan_digest, estimate_sha256, inputs: {run_input_bytes, size_bucket, rows, cols}, observations: {key: [attempt id, ...]}, eta_inputs: {last_seq, step_stats: [{key, n, mu, kappa, alpha, beta}], other}, sandbox_health: <the health values read> | null, other_runs: [[run_id, revision, estimate_sha256], ...], catalogue: {sha256, as_of}, steps, per_agent, total, verdict}`. An attempt id is `[run_id, revision, step_id, attempt]`, the key of `core.step_attempts`. `other` holds any prior or tokens-per-second figure the ETA took from outside the plan (§1.1). `other_runs` names the other unfinished runs' estimates that the disk check subtracts (§3).
  - `sandbox_health` is null when health was unavailable (rule 1). Otherwise it holds only what the rules read:
    `mem_budget_gb`, `room_bytes`, `room_max_bytes`, `room_reason`, `host_state`, `vm_disk_free_bytes`, the
    snapshot's `gpus`, M9-3's known-answer results (§1.5), and the snapshot's `disks` as
    `{role, total_bytes, free_bytes}` through `pc.drive_roles`. It leaves out `taken_at`, `host_age_s`,
    `vm_cap_mismatch` and `unlimited_containers`, which no rule reads, so a new reading that changes nothing a rule
    reads changes no digest.
  - It is stored in `core.plan_revisions.estimate` (jsonb, NULL until computed; a migration in M8's range), with one estimate per revision.
  - `estimate_sha256` is `canonical.digest` of the record minus itself.
  - Drive letters never enter it; the catalogue's drive roles do.
- **Event:** `plan.estimated {revision, estimate_sha256, verdict}`, from M8's kinds file plus its migration.
- **Gates.**
  - The plan gate payload gains a `resources` section.
  - A verdict other than `fits`, `fits_after_queueing` and `benefits_from_offload` is **blocking**: the estimate cannot
    show that the run will fit. A verdict added later is blocking unless it is listed here.
  - A T1 run without a plan gate whose verdict is blocking opens a plan gate instead of starting. This is a reading put
    to the owner, not D8's "estimate over cap": the TRD opens a T1 plan gate only for L2 and above (Gates and
    questions).
  - No plan gate is approved automatically while its verdict is blocking: not by `settings.gates.auto_approve`, not by
    its timeout default, and not by a D22 hook's identical plan digest. It stays open for the owner at every tier. A
    hook's later run is approved automatically only with a verdict no worse, in §3's order, than the one its first run
    was approved with. The estimate stays one per revision (decision 16).
  - D8's own trigger is separate, and it is checked first, since escalation replaces the plan: an LLM-USD p80 or a
    wall-time p80 above the tier's caps escalates a T0 or T1 run one tier, where it is compiled again, never twice in a
    row automatically.
  - T0 runs get an estimate of time and money only.
- **Display.** M8's contract freezes how the estimate is shown, reusing the ETA's plain-words rule (TRD ETA item 8). The
  estimate is one line on the plan gate and on the run's first progress card (M8 adds the fold row for
  `plan.estimated`), so runs that start without an owner gate show it too. Owner-facing sizes use one stated unit (the
  owner and Hetzner write GB; profiles are in GiB). The binding steps come first, within the card's 4,096 characters
  (M2-2), and the per-step and per-agent table is in the Mini App. The wording above for basis `none`, basis `rule` and
  a null price stays.
- **The estimator calls no LLM and holds no rows.**

### 3. Verdicts and the arithmetic on this PC

**Rules.** Caps apply to every step. Placement applies per step with a kernel, that is, a step with a `sandbox.exec*`
grant; a step without a kernel is placed `fits`, with time and money only. In the placement ladder the first match
wins. Disk is checked per run (below).
- `p` is the smallest profile whose `mem_bytes` is at least the step's memory need at that profile (§2: a step whose
  parallelism exceeds 1.5 needs more at more `cpus`). Until M9-3 sizes `gpu`, `p` ranges over `small`, `medium` and
  `large`.
  - A need with basis `rule` is the start profile's `mem_bytes`, shown "rough: no memory history" (§2). It blocks only
    through that profile itself, never through its advisory.
  - When no profile reaches the need, `p` is `large` if the window holds a success in `large`, and the verdict says
    that the headroom is short. Otherwise the step is **`insufficient(no_profile)`**, with `reduce_data`, whatever the
    rules below give: a kernel gets its profile's memory on every host (§4). An attempt censored in `large` puts the
    need above every profile.
- `B_max` is ADR-0006's budget at the largest cap that passes its check. Its inputs come from the catalogue's `pc`
  block (§2, `B_max`'s inputs), so rule 1 needs no health for it; only its last bound reads health:
  - `cap_max = floor(RAM - R - 2)`, where RAM is `ram_bytes`, the RAM Windows reports, and R is
    `noetrix_reserve_bytes`, both in GiB;
  - `B_max = floor(cap_max - (G + O) - 1)` (ADR-0006's rule), where G is `guest_base_bytes`, the guest's base use, and
    O is `kernel_overhead_bytes`, from ADR-0006's owner step 4. O is unmeasured and read as 0, so every B in this
    section is an upper bound, computed with O = 0;
  - while R is null, `B_max` is unknown, and only its value at R = 0 bounds it (§2);
  - while `sandboxd` runs with `off` (`host_state` `off`), `B_max` is at most B: §1.3 i already keeps the cap at the
    largest that the readings allow, so no larger cap is offered; *amended 2026-11-09: not on Docker Desktop, where `off` runs no kernel (Amendment A2);*
  - on a `sandboxd` host other than this PC, which has no WSL cap and runs with `off` (§1.3 f), `B_max` is its health's
    `mem_budget_gb`, and unknown without health.

**Caps.** CPU-seconds and money do not change with the host, so every step is checked against its budget, and the run
against its caps (M1 §7.2), whatever the placement. A p80 above its cap, or shown as "more than" (§2: censored by a
timeout or `CapExceeded`), gives **`over_cap(kind, p80, cap)`**, with the options `raise_cap(kind, value)` and
`reduce_data`:
- per step: `cpu_s` against `Budget.sandbox_cpu_s` (kind `sandbox_seconds`), `llm_usd` against `Budget.usd`
  (`llm_usd`), and wall time against `Budget.wall_s` (`wall_s`);
- per run: the totals of §2 against the run's `sandbox_cpu_s` and `usd`, the caps its ledger enforces. Its wall time
  is left to D8's trigger.

D8's own trigger (§2, Gates) is checked first and may escalate the run instead. The account's `budget.daily_usd` and
`budget.monthly_usd` are left to each reservation, since they depend on other runs' spend. A step's verdict is the
worse, in the run's order below, of its placement and any `over_cap`; both are shown.

**Placement.**

1. **Without health.** A step that fails a test that needs no health goes to rule 3: `mem_bytes(p) > B_max` (at
   R = 0 while R is null), or a GPU need while `gpu` is unsized (before M9-3) or for more than one GPU. Any other step
   is **`unknown(capacity)`** while `sandboxd`'s health is unavailable (it is down, or its budget is unset) or R is
   null, since the remaining tests need health or R.
2. **PC check.** `PC_ok` holds when both of these hold:
   - `mem_bytes(p) <= B_max`;
   - any GPU need fits one device that `sandboxd`'s health reports as having passed its known-answer test (M9-3):
     VRAM ≤ that device's `vram_total_bytes` minus 1 GiB (7 GiB on GPU 1 here), and `cc_min` ≤ its `compute_cap`
     (the snapshot's `gpus`). `cc_min` is the image's, recorded at build (M9-3): the highest, over the image's CUDA
     libraries, of the lowest compute capability each carries code for.
3. **When the PC cannot run the step:**
   - `local_only` or `redacted` gives **`cannot_run_under_policy`**;
   - `cloud_ok` gives **`needs_offload(target)`** to the smallest datacenter target meeting §4's sizing rule;
   - if no target fits, **`insufficient(no_target)`**.
4. **`needs_larger_vm`**: `PC_ok`, but `mem_bytes(p) > B`. The verdict carries the cap and budget that fit, by
   ADR-0006's arithmetic, as `raise_wsl_cap(cap, budget)`, and offers offload as well under `cloud_ok`.
5. **Waits**, when `mem_bytes(p) > room_bytes` now (§1.3 e):
   - **`unknown(host)`** when `room_reason` is `host_unknown`: admission stays stopped until the snapshot is fresh
     again (§1.3 f);
   - **`fits_after_queueing(room_reason)`** when `mem_bytes(p) <= room_max_bytes`: the room comes once DS Agents' own
     kernels finish, idle or are stopped. When the benefit test in rule 6 passes, it also carries an `offload(target)`
     option;
   - **`blocked_by_host(host_commit, short_bytes)`** otherwise, with `short_bytes = mem_bytes(p) - room_max_bytes`:
     even with no kernel live the commit term leaves too little room, which only Windows can free (programs outside
     the VM ending, or the owner closing them). It carries `free_host_memory(short_bytes)`, and `offload(target)`
     under `cloud_ok`. A live container with no memory limit gives it too (`room_host` 0, §1.3 d); health names that
     container.

   A busy GPU is no wait here: the global `gpu` slot serialises GPU use (§1.4; M9-3 re-decides it), and the ETA models
   slot waits under the run's own `Capacity` and the class capacities (§2).
6. **`fits`** otherwise. The step becomes **`benefits_from_offload(target, saving_s)`** instead when all of these hold:
   - the policy is `cloud_ok` and n ≥ 3;
   - `t_PC`, the p80 of an attempt's summed `duration_ms` over the history's succeeded or degraded attempts on the PC,
     is at least 2 h. It is sandbox time only: LLM time between cells is the same on any host;
   - the step is CPU-saturated: over its executes with `cpu_contended` false (§1.3 b), the summed `cpu_s` over the
     summed `duration_ms` in seconds is at least 0.8 × `cpus(p)`. Contention hides saturation, so with no such execute
     no benefit is claimed;
   - an allowed target saves at least 30 min. The saving is `t_PC` minus the time on the target:
     `t_PC × cpus(p) / quota` (§4's lease quota), plus `in × 8 / uplink` and `out × 8 / downlink`, plus the target's
     `setup_s`. Here `in` and `out` are the p80s of the step's `input_bytes` and of its registered output bytes, in
     bytes, and N Mbit/s is N × 10^6 bit/s;
   - if the uplink, the downlink or `setup_s` is null, no benefit is claimed. This verdict is advice only.

   The time on the target is a best case: perfect scaling, and one vCPU counted as one of this PC's cores, which are 6
   cores without SMT, while a vCPU can be one thread of a core (Hetzner's servers FAQ, for CCX).

**Disk** is checked per run and per drive role, not per step, since artifacts and published copies accumulate:
- For each role, the p80 over the draws (§2, Total) of what the run writes there must be at most the role's free space
  minus 10 GiB (`policy.disk_floor_gib`), minus the same p80 of every other unfinished run, taken from its own estimate
  and counted in full (the cautious side). The run writes its artifacts and its peak scratch to `docker_image`, and its
  published copies to `workspace`.
- A shortfall makes the run's verdict at least **`needs_disk(role, bytes)`**, with `free_disk(role, bytes)`. Offload
  is never offered for artifacts or published copies, which Stage 1 copies back to the PC (§4). When the role's need
  without scratch fits, `offload(target)` for the steps with the most scratch is an option under `cloud_ok`, never the
  verdict.
- Without a disk reading (health unavailable, or a null free space), the estimate shows the check as not made.

**The run's verdict** is the worst, in this order, of its steps' verdicts and its own: `over_cap` on its caps,
`needs_disk`, and `fits_after_queueing(sandbox_budget)` when its kernels' peak profile memory exceeds B (§2,
Against `B`). The order is `insufficient` > `cannot_run_under_policy` > `needs_offload` > `over_cap` >
`needs_larger_vm` > `needs_disk` > `blocked_by_host` > `unknown` > `fits_after_queueing` > `benefits_from_offload` >
`fits`. Every verdict is listed with its options.

**Options** are attached to verdicts and never applied automatically:
- `raise_wsl_cap(cap, budget)`: the owner edits `.wslconfig` and runs `wsl --shutdown`, since a change applies only
  once the VM stops (ADR-0006, owner step 6). That stops every container and every run on the PC, so the owner applies
  it while no run is active. It is offered only for a cap that passes ADR-0006's check, and never while `sandboxd`
  runs with `off` (`B_max`, above; *amended 2026-11-09: on Docker Desktop `off` runs no kernel, Amendment A2*);
- `offload(target, max_usd)`;
- `start_profile(profile)`: the step starts on that profile; like `offload`, it is chosen on the plan gate and applied outside the digest (§1.1);
- `raise_cap(kind, value)`: an owner plan edit, with a new revision and estimate, that raises the binding cap to at
  least `value`. The steps' caps stay within V011's 0.85 of the run's, and a run's caps are at most its tier's
  (M3a §4.6), so beyond them it takes a higher tier, which the owner chooses (D8), or new default caps (TRD, Budgets);
- `reduce_data`: an owner plan edit, and after the lock a `plan.deviation`;
- `free_disk(role, bytes)`;
- `free_host_memory(bytes)`: the owner frees that much Windows commit outside the VM, which DS Agents cannot do;
- `change_policy`: by the owner, recorded;
- `add_ram`.

**The WSL VM.** G = 1.222 GiB (ADR-0006), B = floor(cap - (G + O) - 1), shown with O = 0. The VM gets all 6 logical
processors (the `.wslconfig` read at 2026-11-03T17:58:53Z has no `processors` key; `TELEGRAM_PC_LINK.md` §2's `processors=8` is dropped on acceptance,
Consequences).

| `.wslconfig` cap | B | Admissible | Note |
|---|---|---|---|
| 6 GB (read 2026-11-03T17:58:53Z) | 3 GiB | none (`small` is 4 GiB) | `DSA_SANDBOX_MEM_BUDGET_GB` is unset, so `sandboxd` does not start. M4a's live checks need ADR-0006 first |
| 7 GB | 4 GiB | one `small` | passes ADR-0006's check for any R ≤ 6.96; B ≤ 3 if O is above 0.778 GiB |
| 8 GB | 5 GiB | one `small` | passes ADR-0006's check for any R ≤ 5.96; still one `small` while O ≤ 1.778 GiB; the cut line's cap on 2026-11-03's readings (§1.3 i) |
| 9 GB / 10 GB | 6 / 7 GiB | one `small` | the largest caps if R = 4.2 / 3.3 |
| 11 GB | 8 GiB | one `medium` or two `small` | passes ADR-0006's check only if R ≤ 2.96 (measured 2.6); B ≤ 7 if O is above 0.778 GiB |
| ≥ 19 GB | 16 GiB | `large` | more than the PC's 16 GB of RAM: never |

These limits on R use the 15.96 GiB that Windows reports (§2, `B_max`'s inputs); ADR-0006's nominal 16 gives 7, 6
and 3. So with O = 0, `B_max` is 8 GiB if 1.96 < R ≤ 2.96, 7 if R = 3.3 and 6 if R = 4.2 (9 or more if R ≤ 1.96).
`small` fits the PC for any R ≤ 6.96, `medium` only when R ≤ 2.96, and `large` never fits. An O between 0.778 and
1.778 GiB takes 1 GiB off every B, so cap 7 admits nothing, cap 8 still one `small`, and `medium` needs R ≤ 1.96.
While `sandboxd` runs with `off`, the cut line's cap also bounds `B_max`: 5 GiB on 2026-11-03's readings. *Amended 2026-11-09: not on Docker Desktop, where `off` runs no kernel (Amendment A2).*

**Windows commit.** The term is off when `W_max - V <= H - F` (§1.3 d), with H and V from the same reading and
F = 2 GiB; `W_max` is the cap. The readings on record, all from 2026-11-03 (Context):

| Reading | H | V | `H - F + V`: the largest `W_max` with the term off | Largest cap with the term off |
|---|---|---|---|---|
| About 15:00Z, `memprobe.ps1` | 6.95 GiB (41.0 of 47.96 GiB used) | 3.51 GiB | 8.46 GiB | 8 GB |
| 17:58:53Z, `GetPerformanceInfo` | 9.37 GiB (38.59 of 47.96 GiB used) | 3.63 GiB | 11.00 GiB | 11 GB, exactly at the boundary |
| 14:34Z, the lead's brief | "8.1 GB of commit available", unit not stated | not read | none: without V it tests nothing | none |

| Cap | B (O = 0) | `W_max - V` at 15:00Z; at 17:58Z | Term at 15:00Z (H - F = 4.95 GiB) | Term at 17:58Z (H - F = 7.37 GiB) |
|---|---|---|---|---|
| 6 GB | 3 GiB | 2.49; 2.37 GiB | off | off |
| 7 GB | 4 GiB | 3.49; 3.37 GiB | off | off |
| 8 GB | 5 GiB | 4.49; 4.37 GiB | off | off |
| 11 GB | 8 GiB | 7.49; 7.37 GiB | on | off, at exactly the boundary |

- **At cap 11 under the 15:00Z reading**, the term is on: `W_max - V` = 7.49 GiB is above H - F = 4.95 GiB.
  - With no kernel running, `room_host` = 4.95 GiB - S, where S is what the other live containers hold back (each one's
    limit minus its usage, §1.3 d). That assumes each has a memory limit: today Postgres has none, so the term would
    stop admission. A `small` fits while S ≤ 0.95 GiB, and a `medium` waits with reason `host_commit`.
  - With one `small` admitted, `room_host` falls by 4 GiB, to 0.95 GiB - S, whatever that kernel uses. As its usage
    rises, its commit rises with it: the next reading lowers H by about as much as it raises the kernel's usage at the
    reading, so `room_host` stays put. A second `small` therefore waits with `host_commit` until commit outside the VM
    is freed (or the VM reuses memory it already holds, which the rule does not count).
  - So under that afternoon's load, cap 11 runs one `small` at a time, and `medium` waits until commit outside the VM
    is freed. ADR-0006's physical check is necessary but not sufficient here.
- **After the L-15 clean-up** (24.3 GB committed), H - F was about 21.7 GiB, and the term was off at every cap whatever
  V, since `W_max - V` is at most the VM's size, below 16 GiB. That headroom lasted under 3 h: about 15:00Z it was
  6.95 GiB.
- **WSL reads GB as 2^30 bytes.** Its parser is 1024-based (Context), and this PC agrees: under `memory=6GB` the guest's
  `MemTotal` was 6,216,093,696 bytes, above 6 × 10^9 and 0.21 GiB below 6 GiB (most likely the guest kernel's own
  reservations). So "11GB" is 11 GiB, not 10.24. The rule uses the cap: with `MemTotal`, the term would turn off with
  up to 0.21 GiB of the VM's possible growth unseen at 6 GB.

**CPU.** Profiles are CFS quotas (`nano_cpus`), not reservations. Three `medium` kernels ask for 12 CPUs of 6, so they
stretch wall time, which the ETA models, and they hide saturation, so rule 6 reads only uncontended executes. CPU
contention never blocks a verdict; CPU-seconds can, through their cap (Caps).

**GPU.**
- CUDA 13 cannot target compute capability 6.1; CUDA 12.9 is the newest toolkit that can. PyTorch 2.14.1 from the cu126
  index is the newest official wheel that runs here: its Linux build carries `sm_60` binaries, which run on 6.1. That is
  read from the build list, not run (M9-3). RAPIDS needs compute capability 7.0 (its install docs, read 2026-11-03:
  Pascal was dropped in 24.02) and cannot use these GPUs. The default `xgboost` Linux wheel is built with CUDA 13.x
  (its install page, read 2026-11-03), so it cannot either; whether `xgboost-cu12` carries Pascal code is unverified
  (M9-3). An image's `cc_min` (rule 2) covers all of these.
- Under WSL2, CUDA has no full managed (unified) memory and limits pinned host memory (NVIDIA's CUDA on WSL guide §5.1,
  read 2026-11-03). A step that relies on either can fail here although it passes rule 2, which cannot see it.
- R580 is the last driver branch for Pascal, supported until mid-2028.
- GPU 0 failed a known-answer test (Context), so only GPU 1 counts. A GPU counts only after it passes a known-answer test
  when `sandboxd` starts (M9-3).
- Under WSL2 a container always sees both GPUs. The kernel agent selects GPU 1 with `CUDA_VISIBLE_DEVICES`, which hides
  GPU 0 from ordinary code but does not isolate it: kernel code can reset the variable.
- Rule 2 reads total VRAM, not free VRAM: what a local model or another `gpu` kernel holds when the estimate is made is
  freed later. Under `local_only`, though, a model that the same run's LLM calls keep loaded may never free it, which
  M9-3's `gpu` admission must check.
- A GPU step fits this PC only with an image whose `cc_min` is at most 6.1 (a CUDA 12.x stack, such as torch 2.14.1
  from the cu126 index), VRAM ≤ 7 GiB on GPU 1 (GPU 0 also drives the display), and a `gpu` profile whose host memory
  fits B. Otherwise the step needs offload.

**Disk on this PC.**
- G: (`docker_image`) holds Docker's disk image: the CAS, the projects, Postgres and kernel scratch. The disk check
  takes the smaller of the drive's free space and that of Docker's data filesystem inside the image
  (`vm_disk_free_bytes`, §1.3 e). That filesystem has a maximum size of its own and fails writes when it is full,
  however much the drive has free (Microsoft Learn, "How to manage WSL disk space", read 2026-11-04).
- A: (`workspace`) holds the published copies. C: (`wsl_swap`) holds only `swap.vhdx`, which no run writes.
- Free space is read from the snapshot when the estimate is made. At 2026-11-03T17:58:53Z it was 743.0 GiB on G:,
  836.9 on A: and 37.2 on C: (Context), so above the 10 GiB floor disk rarely binds here.

**Worked examples.** They assume fresh kernels (no other step's residue, §2) and `DSA_HOST_SNAPSHOT=required` with a
fresh snapshot, unless a bullet says otherwise.
1. **A step that needs `large`.** History shows `limit` OOM kills in `medium` in each of n = 4 runs, so the need is
   above 8 GiB, at least `large` (§2). That exceeds `B_max` even at R = 0 (10 GiB), so rule 1 decides it without
   health. No larger need can be observed here: a `medium` kernel's readings stop at 8 GiB, and `large` never runs on
   this PC.
   - Under `cloud_ok`: `needs_offload` to the smallest target with at least 6 vCPU and 20 GiB: Hetzner CCX33 (32 GB,
     29.8 GiB), ahead of AWS m7i.2xlarge and Azure D8s_v6 (32 GiB). 4-vCPU types fail the vCPU rule.
   - Under `local_only` or `redacted`: `cannot_run_under_policy`, with the options `reduce_data` and `add_ram`. No WSL
     cap reaches 19 GB.
2. **A step that needs `medium`.** History shows a maximum of 5.2 GiB for the step's peak increment plus the kernel's
   memory when it starts, so the need is 1.25 × 5.2 = 6.5 GiB, which means `medium`.
   - Today (cap 6 GB, `DSA_SANDBOX_MEM_BUDGET_GB` unset so `sandboxd` does not start, R null): `unknown(capacity)`,
     since 8 GiB is within `B_max` at R = 0.
   - Once R is entered and `sandboxd` runs at today's cap (B = 3): `needs_larger_vm`, with
     `raise_wsl_cap(11 GB, 8 GiB)`, if R ≤ 2.96 (and O ≤ 0.778 GiB). A larger R gives rule 3.
   - At cap 11 under the 15:00Z reading, once every service has a memory limit (M4a's compose edit):
     `blocked_by_host(host_commit, 3.05 GiB + S)`. With no kernel live, `room_max_bytes` is H - F - S = 4.95 GiB - S,
     where S is what the other containers hold back, below `medium`'s 8 GiB. Under `cloud_ok` it also carries
     `offload`.
   - While `sandboxd` runs with `off` at the cut line's cap (8 GB on 2026-11-03's readings, B = 5): `B_max` is at most
     5 GiB, so the PC cannot run it (rule 3). *Amended 2026-11-09: not on Docker Desktop, where `off` runs no kernel (Amendment A2).*
   - If R = 3.3: `B_max` = 7 GiB, so the PC cannot run it. Under `cloud_ok` that is `needs_offload` to the smallest
     target with at least 4 vCPU and 12 GiB: Hetzner CCX23 (16 GB, 14.9 GiB), ahead of m7i.xlarge and D4s_v6
     (16 GiB).
3. **A GPU step needing 12 GiB of VRAM, or `cc_min` 7.5**, once M9-3 has sized `gpu` as it recommends, `medium` + GPU
   (4 CPU, 8 GiB on the host side). The GPU check fails: GPU 1 allows 7 GiB of VRAM and has compute capability 6.1.
   Under `cloud_ok` the step needs offload to AWS g6.xlarge (16 GiB; L4, 22 GiB in AWS's docs table, 8.9), ahead of
   Azure NC4as_T4_v3 (28 GiB; T4 16 GB, 7.5). Before M9-3, rule 1 sends every GPU step to rule 3.
4. **A step that would benefit.** A `medium` step, n ≥ 3, on a PC where it fits (rules 1-5 give no other verdict, as at
   cap 11 under the 17:58:53Z reading), has a `cpu_s` p80 of 28,800 and a `t_PC` of 7,200 s, with 4.0 CPUs busy on
   its uncontended executes: it is saturated.
   - Under the TRD's default caps it is first `over_cap(sandbox_seconds, 28,800, c)`, where its own cap c is at most
     12,240 CPU-s: V011 keeps the steps' caps within 0.85 of T3's 14,400, and CPU-seconds are the same on any host.
     Raising it takes new default caps: under V011 a step cap of 28,800 needs a run cap of at least 33,883. Under the
     default caps no saturated `medium` step reaches `benefits_from_offload` (2 h at 0.8 × 4 CPUs is at least 23,040
     CPU-s); a `small` one can, at T3 (from 11,520).
   - With the caps raised, on a CCX43 lease the kernel keeps `medium`'s memory limit and gets 15 of the 16 vCPUs
     (§4's lease quota). It takes at best 7,200 × 4 / 15 = 1,920 s, plus 800 s to send 2 GB (2 × 10^9 bytes) at a
     20 Mbit/s uplink, plus a `setup_s` of 300 s, plus 960 s to copy back 6 GB at a 50 Mbit/s downlink: 3,980 s. The
     owner would have entered the uplink, the downlink and `setup_s`; all three are null today.
   - That saves at most 3,220 s, so the verdict is `benefits_from_offload`. For a step whose wall time is all sandbox
     time, the lease bills 3,980 s plus the 600 s idle tail before release: 4,580 s.

### 4. PC + cloud mixes and target sizes

| Stage (D19, `TELEGRAM_PC_LINK.md` §9) | Kernels run on | Offload |
|---|---|---|
| 1 PC (now) | the PC | Optional burst targets, per step. The PC's orchestrator stays the only driver. Inputs are copied from the PC's CAS, and outputs are copied back and registered on the PC (Postgres and the CAS remain the truth). Never under `local_only` or `redacted` |
| 2 VPS control plane + PC workers | the PC | The VPS runs no kernels unless the owner adds a `sandboxd` there as a manual target. The orchestrator, and so the lease reaper (§6.4), stays on the PC (D19), so Hetzner and Azure stay manual or BYO (below). Whether `local_only` text may sit in a VPS Postgres is the Stage-2 ADR's question (M10-5) |
| 3 AWS | EKS or ECS pools | Catalogue AWS targets become node types. `local_only` and `redacted` steps stay on a PC worker or do not run |

**No always-on reaper in Stage 2.** D19's Stage 2 moves only Postgres, the gateway, the API and cloudflared to the VPS
(`TELEGRAM_PC_LINK.md` §9). The orchestrator, which runs the reaper and alone holds the provider credentials (§6.4,
§6.5), stays on the PC. A reaper on the VPS would hold provider credentials on the internet-facing host, which §6.5
forbids, and it would still not be an end that the provider enforces (decision 20). Hetzner and Azure leases therefore
stay manual until the Stage-2 ADR (M10-5) decides where a reaper runs and gives it a credential limited to the leases'
own project. That ADR would annotate D19 and amend §6.4, §6.5 and decisions 20 and 21, and its acceptance includes:
the VPS environment holds no credential that can create a server. No Hetzner token meets that today: tokens are per
project and Read or Read & Write only (Context), so a reaper's token could also create servers and, in a shared project,
delete the VPS. Azure can meet it: RBAC grants delete and deallocate apart from create (Context).

**Sizing rule.** A target must have:
- vCPU ≥ `cpus(p)`, and dedicated vCPUs (`cpu` `dedicated`: Hetzner CCX; not CX, CPX or CAX, which share the host's
  CPU with a baseline plus burst, Context);
- the kernel images' architecture (`arch`; x86-64 today: `dsa images build` builds them on this PC, and plans pin them
  by digest);
- RAM ≥ `mem_bytes(p)` + 4 GiB, for the guest OS, Docker, `sandboxd` and the kernel agent;
- GPU count ≥ 1, VRAM ≥ the need, and compute capability ≥ `cc_min`;
- disk (`disk_bytes`) ≥ inputs + scratch + artifacts + 20 GiB.

Units apply as the provider states them: Hetzner's GB is taken as 10^9 bytes, and AWS's and Azure's GiB as 2^30. VRAM
comes from the provider's docs table in GiB or from `nvidia-smi` on the target, never from a product page's GB: AWS's
docs table gives the L4 22 GiB, its product page 24 GB (the fact check, 2026-11-03). Azure's GPU tables give GB
(Context), which is read as 10^9 bytes, the lower of its two readings, until `nvidia-smi` `memory.total` on the target
replaces it. Only datacenter-trust targets qualify. The smallest RAM wins, then the fewest vCPU; price breaks ties only
once one has been entered.

**Lease quota.** A lease runs one kernel at a time. Its `sandboxd` gives the kernel the profile's memory limit and a CPU
quota of max(`cpus(p)`, vCPU - 1), leaving a core for the guest and `sandboxd` where there is one to spare. The offload
milestone's contract records the quota on every execute; rows from the PC carry the profile's `cpus`. A different quota
can change floating-point detail in parallel code, so `dsa replay --audit` reproduces a step exactly only under its
recorded profile, quota, image, CPU model and GPU model (§1.1).

**Sizes, verified 2026-11-03 (sizes only; prices are kept out of this text):**

| Need | Hetzner | AWS EC2 | Azure | vast.ai |
|---|---|---|---|---|
| `medium` kernel (≥ 4 vCPU, ≥ 12 GiB) | CCX23: 4 dedicated vCPU, 16 GB, 160 GB NVMe | m7i.xlarge: 4 vCPU, 16 GiB, EBS only | D4s_v6: 4 vCPU, 16 GiB, no local disk | — |
| `large` kernel (≥ 6 vCPU, ≥ 20 GiB) | CCX33: 8, 32 GB, 240 GB | m7i.2xlarge: 8, 32 GiB | D8s_v6: 8, 32 GiB | — |
| 16-vCPU speed-up | CCX43: 16, 64 GB, 360 GB | m7i.4xlarge: 16, 64 GiB | D16s_v6: 16, 64 GiB | — |
| GPU beyond the PC | The GEX dedicated line (GEX45: 1 × RTX PRO 4000 Blackwell SFF, 24 GB): billed hourly up to a monthly cap plus a one-time setup fee, and ordered through Robot, not the Cloud API, so manual only | g6.xlarge: 4 vCPU, 16 GiB, 1 × L4 22 GiB (8.9), 250 GB instance store; g6.2xlarge: 8, 32 GiB, 450 GB | NC4as_T4_v3: 4, 28 GiB, 1 × T4 16 GB (7.5); NV36ads_A10_v5: 36, 440 GiB, 1 × A10 24 GB (8.6) | Secure Cloud VM offers (`vms_enabled=true`), sized per offer |
| Stage-2 control plane | CCX13: 2 dedicated vCPU, 8 GB, 80 GB. A shared plan may cost less; verify at M10-5 | — | — | — |

m7i and the D*s_v6 types have no local disk, so a lease requests a volume (`disk` `requested`, below). vast.ai has no
CPU rows because it is considered for GPU steps only (§7). Its GPU offers are sized per offer, and whether any Secure
Cloud VM offer passes this rule awaits a dated offer search (§7, Not verified).

**The catalogue: `config/compute_catalogue.json`** (M8). The owner edits it; it is dated, and mounted read-only like
`ds_agents_engines.json`.
- `as_of`.
- `policy`: `mem_headroom` 1.25, `disk_floor_gib` 10, `target_overhead_gib` 4, `target_disk_margin_gib` 20, `benefit_min_pc_s` 7200, `benefit_min_saving_s` 1800, `uplink_mbps` null, `downlink_mbps` null, `idle_release_s` 600 (the reaper's idle release, §6.4).
- `pc`:
  - `drive_roles`: `docker_image` G:, `workspace` A:, `wsl_swap` C:;
  - the inputs of `B_max` (§2): `ram_bytes`, the RAM Windows reports; `noetrix_reserve_bytes` (R, null until ADR-0006
    is accepted); `guest_base_bytes` (G); `kernel_overhead_bytes` (O, null until ADR-0006's owner step 4 measures it).
- `argus`: `exa_usd_per_run` and its `as_of`, both null until the owner enters them (§2's Exa USD).
- `targets.<id>`:
  - `provider`;
  - `kind` (`vps | cloud | marketplace`), `trust` (`datacenter | community`), `provisioning` (`manual | lease`). A
    `marketplace` target's machine is run by a third party under the marketplace's agreement, not the owner's (§5);
  - `vcpu`, `cpu` (`dedicated | shared`), `arch` (`x86_64 | arm64`), `ram_bytes`. `cpu` and `arch` are as the provider
    states them (Hetzner's API: `cpu_type`, `architecture`);
  - `disk_bytes` and `disk` (`included | instance_store | requested`), the disk the target's `sandboxd` writes to.
    `included` comes with the type (Hetzner's NVMe). `instance_store` does too, but its data is lost when the instance
    stops, and Docker's data root must be placed on it (g6's NVMe). `requested` is a volume of `disk_bytes` that the
    lease asks for at creation, for a type with no local disk (m7i, D*s_v6), billed apart at
    `price.storage_usd_per_gib_hour`;
  - `setup_s`: the seconds from the create request to a `sandboxd` that answers, null until the owner enters it (§3, rule 6);
  - `gpu {model, count, vram_bytes, compute_cap} | null`;
  - `safety {provider_end, prepaid, billed_while_stopped}`;
  - `price {usd_per_hour: null, ip_usd_per_hour: null, storage_usd_per_gib_hour: null, transfer_usd_per_gib: {in: null,
    out: null}, billing_increment_s, setup_fee_usd: null, as_of: null}`, in USD as the owner enters them: converted at
    entry, with VAT where it is charged. `usd_per_hour` is the instance and whatever its hourly price includes,
    `ip_usd_per_hour` its public address, `storage_usd_per_gib_hour` storage billed apart per GiB-hour (a `requested`
    disk), and `transfer_usd_per_gib` the bytes copied in and out (§6.1);
  - for a `manual` target, `url`, `token_env` and `max_hours` (§6.7). `token_env` names the environment variable that
    holds its token; no catalogue field holds a secret;
  - `spec_source`, `spec_as_of`.

Every price stays null until the owner enters it with its `as_of`, and the owner enters 0 for a charge the target does
not have. A target counts as priced only once every field of its `price` is entered, so one with a `requested` disk
needs `storage_usd_per_gib_hour` as well as `usd_per_hour`; a null field gives `price_unknown` (§6.1).

### 5. Data policy for compute (D17 applied to placement; a reading put to the owner)

D17 sets each project's data policy where data enters a prompt (at most 20 masked rows, none, or local models only)
and in the engine facade. It names no rule for where a kernel runs, and this section applies it to placement.
`local_only` and `redacted` never leave the PC. Under `cloud_ok`, the default for new projects (TRD), a step placed off
the PC gets its inputs whole: every row, PII columns unmasked, on a machine that someone else runs. That reaches further
than D17's prompt rule, so it is a reading put to the owner (header). If the owner refuses it, the `cloud_ok` row below
becomes "The PC only", as for the other two, and D17 is unchanged either way.

| Policy | Where its steps may run |
|---|---|
| `local_only` | The PC only. The estimator shows no cloud target. At the offload milestone four checks refuse it: the estimator, the scheduler for any off-PC placement (no IR field holds one, §1.1), the lease manager at creation, and every transfer |
| `redacted` | The PC only, as for `local_only`. `redacted` allows no sample rows in prompts, and a remote kernel would see every row; offloading a masked copy would change the analysis silently. The owner can switch the project to `cloud_ok`, which is recorded |
| `cloud_ok` | Datacenter-trust targets of AWS, Azure and Hetzner; vast.ai Secure Cloud is put to the owner (below). Data leaves the PC only under an approved `approve_l3` gate that lists it (below). If the owner refuses this reading: the PC only, as for the other two |

- **Transfers and their gates.** Every off-PC placement, on a lease or a `manual` target, is covered by an
  `approve_l3` gate for that run and target:
  - a lease's gate is its creation gate (§6.1); a `manual` target has no lease, so the run's first placement on it
    opens a transfer gate;
  - each gate lists every artifact to be copied (alias, sha256, bytes, the PII-flagged columns from its profile),
    states that every row of them is copied unmasked, and defaults to reject. It is owner only and never approved
    automatically (`GatePolicy` stops at L2, M1), so a hook's later run (D22) gets gates of its own;
  - a transfer is allowed only if the artifact's sha256 is on an approved gate's list for that run and target. An
    artifact on no list, such as a later step's input on a reused lease or reference data under `/data/ro`, opens a
    new `approve_l3` gate that lists it, and is not copied until that gate is approved;
  - every transfer also reads the project's current `data_policy`, and is refused when the project has since moved to
    `redacted` or `local_only` (the TRD copies the policy to the run).
- **vast.ai Secure Cloud is a reading put to the owner.** A vast.ai datacenter partner runs the machine under vast.ai's
  agreement, not the owner's. vast.ai's pages give four different certification bars and say that hosts can
  technically access the files on their machines (Context). The catalogue marks it `kind` `marketplace`, `trust`
  `datacenter` (§4).
  - This ADR proposes it under `cloud_ok` on the same gates. Each of its gates then names the operator ("a vast.ai
    datacenter partner, not vast.ai"), gives the bars as vast.ai's pages state them, and states that the operator can
    technically read every file copied.
  - The other answers: only in projects that the owner marks, the mark recorded; or not at all until a later ADR, with
    GPUs from AWS or Azure (§7).
- **Marketplace community hosts are never used in v1.** vast.ai's own FAQ says those hosts "may have less formal security measures". A per-project opt-in would need a later ADR.
- **vast.ai Docker instances are never used.** They are unprivileged containers, so they can run no `sandboxd`, no Docker and no internal network. Only VM instances qualify.

### 6. Money

**6.1 Approval.**
- `compute.lease_create` is an L3 outbox action (consumer `orchestrator`). Each lease needs its own `approve_l3` gate: owner only, default reject, never auto-approved. D17 places paid calls at L2, so creation at L3 is a reading that goes to the owner with §6.3's (header, decision 87).
  - `GatePolicy` stops at L2, and the TRD gives `approve_l3` a default of reject.
  - D22's hooks auto-approve only an identical plan digest, and a lease is not in the digest.
  - The database enforces it as well. The offload milestone's migration adds a CHECK on every `approve_l3` gate, as M1's three CHECKs do for `confirm_l4`: its default is `reject`, and it is `approved` or `edited` only with `decided_by` like `owner:%`. A bug in an auto-approval path then cannot approve a lease's gate or a `manual` target's transfer gate (§5, §6.7).
- **The gate shows:**
  - the target, its region and its subnet;
  - why (the verdict and its arithmetic);
  - the data list (§5);
  - the maximum hours, from which `deadline_at` is fixed on the database clock when the lease is created (§6.2);
  - the maximum USD (below), with the price's `as_of`;
  - the provider-side end;
  - what is lost at the deadline (outputs not yet copied back);
  - the run's total estimate against its caps.
- **The maximum USD** is the billed hours × the hourly rate, plus the transfer fees, plus `setup_fee_usd` (§4's `price`):
  - the hourly rate is `usd_per_hour` + `ip_usd_per_hour` + `disk_bytes` in GiB × `storage_usd_per_gib_hour`;
  - the billed hours are the maximum hours rounded up to `billing_increment_s`;
  - the transfer fees are the listed inputs' GiB × `transfer_usd_per_gib.in` plus the outputs' GiB × `transfer_usd_per_gib.out`. Outputs count at the step's p80 of registered output bytes (§2), or at `disk_bytes` without history. That is the only estimated term, and the release commits the bytes actually copied (§6.2).
- No lease gate, and no transfer gate for a `manual` target (§6.7), can open while a field of the target's `price` is null (`price_unknown`) or while the compute day or month cap is 0 (§6.2). A lease gate also needs the target's `setup_s`.
- **Creation happens at most once:**
  - the dedupe key is `lease:<id>:create`;
  - a `compute.lease_create` row is sent only within 10 min of its gate's decision, a calibration constant of the offload contract; a later one is settled dead with no provider call, and the step opens a new lease gate. A row whose run or step is no longer live is settled dead the same way (the TRD's cancellation check before every fenced write). Dead is M2a-D7's: `failed` with `next_attempt_at` = 'infinity'. A plain `failed` row is due again (the TRD's `outbox_due` index), which would be the blind re-create this list forbids;
  - the row is attempted once. Any error settles it dead, except an ambiguous one (a timeout, the connection lost after the request was sent, or a provider error that does not rule out a launch), which makes it `unknown`;
  - on AWS, `ClientToken` is the lease id, which must be at most 64 ASCII characters. `RunInstances` idempotency is per Region, or per Availability Zone when the request names an AZ or a subnet (the EC2 idempotency guide), so the same token launches again in another AZ. The gate fixes the region and the subnet, and no request under a lease's token changes either. `InsufficientInstanceCapacity` launches nothing, so it settles the row dead; another placement needs a new lease id and its own gate;
  - an `unknown` row is reconciled by the provider's idempotency key and the tag together, both set in the create request (AWS: the `ClientToken`, found with the `DescribeInstances` filter `client-token`, and the tag `dsa-lease=<id>`, set through `TagSpecifications`). A resource that matches both is adopted with its timer and counts as created by the lease (§6.3). If none matches, the row is settled dead and never sent again, and a new lease needs a new `approve_l3` gate. The row is never re-sent: the TRD forbids a blind re-create of an `unknown` row, and how long a `ClientToken` stays valid is unverified;
  - a provider whose create takes no idempotency key cannot be reconciled this way. It stays manual unless its contract names a creation record instead: a unique lease label set in the create request and matched by exactly one resource created after the request was sent.

**6.2 Caps, with default deny.**
- A new ledger kind, `compute_usd` (USD), with tier caps of 0, 0, 0 and 0.
- New settings `budget.compute_daily_usd` = 0 and `budget.compute_monthly_usd` = 0, counted per UTC day and month (M1-D23).
  - They are separate from the LLM caps `budget.daily_usd` and `budget.monthly_usd`.
  - `PgLedger` gains their day and month checks as an addition. They count the commits whose `ts` falls in the day or month, as M1's scopes do, and every open compute reservation whatever its `ts`. A lease that crosses 00:00 UTC or a month end therefore counts against each day and month it is open in, and its commit lands on the release day.
- **A compute reservation belongs to the lease,** under a ledger key derived from `lease:<id>` (for a `manual` target, from `manual:<target id>:<run id>`, §6.7), never under a step call key. M1-D29's `release_calls` therefore never closes it, even when the attempt ends with `lease_expired` or any failure while the release is still pending: it closes only at the release's commit.
- Approving a lease raises that run's compute cap by the lease's maximum USD (§6.1).
- **Before the create is sent,** the lease's hours are clamped to the smaller of the approved hours and what the remaining run, day and month compute caps buy at the hourly rate once the transfer fees and `setup_fee_usd` are taken off, rounded down to `billing_increment_s`. The cost of those hours is reserved. When they are below one billing increment plus the target's `setup_s`, the create is refused with `CapExceeded` before any provider call.
- `deadline_at` = the creation time + those hours. The provider-side end is set to the same instant, which only a provider whose create request takes its end as an instant can do (AWS, §6.4); decision 20 already requires that of every automatic lease.
- At release, the hours billed so far (the elapsed time rounded up to `billing_increment_s`) × the hourly rate, the bytes actually copied × their transfer prices, and `setup_fee_usd` are committed, flagged `estimated` until checked against the provider's bill.

**6.3 Teardown and D17 (a reading put to the owner).**
- **Releasing a lease is the same lease's L3 lifecycle, not L4.**
  - It is authorised by that lease's `approve_l3` decision, whose payload states the release conditions: the deadline, `policy.idle_release_s` idle, run end or cancel.
  - It deletes only provider resources that carry its tag `dsa-lease=<id>` and whose ids were recorded from that lease's create response, or adopted by its reconciliation (§6.1), which counts as created by the lease.
  - It destroys no data of record: inputs are copies from the CAS, and outputs are registered on the PC before an early release.
  - It stops spending.
  - The hard end is executed by the provider, from the create request the owner approved.
- **Release goes through the outbox** (`lease:<id>:release`). An `unknown` row is reconciled by the recorded id: gone means done; present means release again (`TerminateInstances` is idempotent).
- **After each release,** a read-only check by the tag `dsa-lease=<id>` reports anything still billing to the owner. It deletes nothing.
- **Release never deletes by filter or by tag alone.** Deleting anything the system did not create and record stays L4: per action, owner only, never pre-approved. A resource found by tag alone, such as a tagged instance with another client token, is never adopted or deleted automatically: it goes to the owner as a `confirm_l4` item.
- **If the owner reads L4 as any deletion** (SPEC §10's L4 row: delete, never pre-approved), a provider-side terminate scheduled in the create request is a pre-approved deletion too. The provider-side end must then be a stop: AWS `InstanceInitiatedShutdownBehavior=stop`, or a `StopInstances` scheduled on the provider side (unverified), and the reaper stops instead of terminating. A stop ends compute billing but leaves EBS storage billing until each termination is confirmed through `confirm_l4`; the auto-assigned public IPv4 is released at stop, and no Elastic IP is used (§6.4). Spending is then bounded by the stop plus storage until the owner confirms. The remedy for automatic deletion is an ADR that annotates D17 and SPEC §10, not a weaker cap.

**6.4 Safety nets that survive an orchestrator crash, a sleeping PC and a lost Telegram link.** They cover leases; a
`manual` target has none that DS Agents runs (§6.7).

| Layer | Mechanism |
|---|---|
| Provider-side end inside the create request (required for automatic leases) | **AWS:** `InstanceInitiatedShutdownBehavior=terminate` plus a boot-time `shutdown -P +<minutes>` from user data (`halt` would not trigger it), and every block device, a `requested` volume included (§4), set to `DeleteOnTermination`. That end is run by the guest, not by AWS: `shutdown -c` cancels it and a hung guest never runs it. Automatic leases on AWS therefore also need a timer that AWS itself runs. The candidates are an EC2 Fleet of type `request` with `ValidUntil` and `TerminateInstancesWithExpiration`, or a one-time provider-side schedule that calls `TerminateInstances`, both unverified (offload milestone). **vast.ai:** no end in the create request: `vastai create instance` has no TTL, end-date or auto-destroy option (Context). Prepaid credit with no saved card and autobilling off bounds the account's compute, not a lease's end. At zero balance instances stop and storage keeps billing below zero; its billing guide says they are then destroyed after a short grace period, its billing FAQ that they are not, so the loss is the balance plus storage until the instance is destroyed. vast.ai is therefore a manual or BYO target, like Hetzner and Azure, until an ADR accepts its in-instance `vastai destroy instance $CONTAINER_ID` as a lease's end. The owner destroys, never just stops, a vast.ai instance when done. **Hetzner:** billed until deleted, whatever the power state, and there is no provider-side end, so it is a manual or BYO target until a reaper runs on an always-on host, which D19's Stage 2 does not provide (§4). **Azure:** a shutdown from the guest leaves `Stopped (Allocated)`, which is billed, so it is manual or BYO |
| Row-driven reaper (orchestrator) | Releases at `deadline_at`, after `policy.idle_release_s` idle, and at run end or cancel. It is re-driven from rows after a restart and never waits on Telegram |
| Account-level nets the owner sets up once | **AWS:** a Budgets action that applies a deny-`RunInstances` IAM policy at a threshold (a late backstop: Budgets data refreshes a few times a day, typically 8-12 h apart; Budgets actions on EC2 stop rather than terminate, and must name specific instances, so they cannot cover leases), low vCPU quotas, and the IAM policy of §6.5. **vast.ai** (a manual target): autobilling off and no saved card |

- **Nothing outlives the instance.** The create request makes no resource that outlives it: every block device has `DeleteOnTermination`, there is no Elastic IP, and no snapshot is taken. Transfers go directly between the PC and the remote `sandboxd`, never through provider object storage. After release, the read-only check by tag (§6.3) reports anything still billing.
- **A lost Telegram link** means no approval, so no new spend. Releases and the reaper do not wait for it, and notices queue in the outbox.
- **A sleeping PC:**
  - the provider-side end fires;
  - outputs not yet copied back are lost;
  - the attempt fails with `lease_expired`;
  - an approved create not sent within 10 min of its decision is settled dead, and the step opens a new lease gate (§6.1);
  - nothing is re-provisioned without a new gate.

**6.5 Credentials and remote hosts.**
- Provider credentials live only in the orchestrator's environment (`.env.orchestrator`, written by `dsa secrets split`), the service that consumes the lease outbox kinds.
- **Each provider credential is the narrowest the provider offers.** AWS is the only lease provider this ADR allows (§6.4, §7). Its IAM policy:
  - allows `RunInstances` only for the catalogue's instance types, one region, a pinned AMI, default tenancy, volumes of a stated type and maximum size, IMDSv2 with a hop limit of 1, no instance profile, and the request tag `dsa-lease`;
  - allows `CreateTags` only with `ec2:CreateAction=RunInstances`, so no existing resource can be tagged, and `TerminateInstances` only on resources tagged `dsa-lease`;
  - allows the read-only `Describe` calls that reconciliation and the check after release need (§6.1, §6.3);
  - allows nothing else, and denies `iam:PassRole` and `AllocateAddress` explicitly. Where IAM has no condition key (possibly `DeleteOnTermination`, and the absence of extra volumes), the adapter's request validator enforces the rule. The offload milestone verifies each condition key.
- DS Agents holds no vast.ai, Hetzner or Azure credential while they stay manual (§4, §6.4). An ADR that admits one names its narrowest credential. For vast.ai, whose keys have full access by default (Context), that is a key constrained to `instance_read` and `instance_write`, without `billing_write` or `user_write`.
- **A remote `sandboxd` is never reachable from the internet.** It listens only on a private, encrypted path that the orchestrator authenticates: its tailnet address (Tailscale, as Stage 2 uses, `TELEGRAM_PC_LINK.md` §9), or 127.0.0.1 behind an SSH tunnel that the orchestrator opens.
  - The provider firewall or security group has no inbound rule for its port.
  - The tailnet ACL lets only the PC reach `<host>:8791`, and lets the remote host reach nothing in the tailnet (Stage 2 puts Postgres there).
  - A lease host joins with a single-use, ephemeral, tagged key. The orchestrator mints it when it sends the create, with a Tailscale credential held only in `.env.orchestrator`, and writes it to no row, payload or log. Once the host has joined, the key is worthless, and an unused one is revoked at release.
  - A `manual` target whose `url` host is neither a tailnet address or MagicDNS name nor a loopback address (an SSH tunnel's local end) is refused when the catalogue loads, with `target_not_private`.
- **A remote host keeps the PC's isolation.** A remote `sandboxd` runs the TRD's hardening list unchanged: per-project internal networks, so a kernel has no route to the metadata service or the internet; egress only through an egress proxy that holds the step's approved allow-list; a kernel environment of only `KERNEL_TOKEN`, `DSA_SEED` and `HTTPS_PROXY`; and `runtime=runsc`, as on the VPS. A lease host has no instance role or other provider credential.
- **Tokens.** A remote `sandboxd` holds only the sha256 of its token and accepts a bearer whose sha256 matches. The bearer travels only over the private path, never in cleartext across the internet.
  - A lease's token is HMAC-SHA256(`DSA_LEASE_TOKEN_KEY`, lease id), with the key only in `.env.orchestrator`. The host receives only the token's sha256, in its user data. No token is stored in Postgres, the outbox, a gate payload, the journal or the CAS: a restarted orchestrator derives it again, and destroying the host ends it.
  - A `manual` target's token is `DSA_TARGET_<ID>_TOKEN` in `.env`, which `dsa secrets split` passes to the orchestrator only. The catalogue names the variable (`token_env`), never the value (§4, §6.7), so M1's scrubber redacts the token by value (`secret_values`).
- Kernels get nothing.
- Only each host's own `sandboxd` talks to its Docker.

**6.6 Cost shown before approval.** The plan gate shows:
- the LLM p50 and p80 from history, or "up to" the step caps;
- the expected and maximum compute cost per offered target, with each price's `as_of`; for a `manual` target, its maximum for `max_hours` and the line of §6.7;
- the run, day and month caps.

**6.7 The first offload step is a BYO worker.**
- The owner provisions a machine in the provider's console, starts a `sandboxd` on it under §6.5 (the TRD's hardening list, `runsc`, a private path), and registers it as a `manual` catalogue target (§4) with:
  - its `url`, refused with `target_not_private` unless it is on that private path;
  - `token_env`, naming `DSA_TARGET_<ID>_TOKEN`. The owner puts the token in `.env`, `dsa secrets split` passes it to the orchestrator only, and the catalogue never holds the value;
  - its price with `as_of` (§4), and `max_hours`, the most hours one run may use it.
- Each off-PC placement on it is covered by an `approve_l3` gate that lists every artifact to be copied (alias, bytes, PII-flagged columns) and defaults to reject: the run's transfer gate (§5). Every transfer is checked against that list. The gate also shows what a lease's gate shows (§6.1), with the maximum USD for `max_hours` and, in place of a provider-side end, the line below.
- **DS Agents cannot stop or delete the machine,** since it holds no cloud credential for it. Its caps bound what it books for its own use (below), never the machine's bill, and no provider caps spending per run, day or month. Each provider's own control differs:
  - vast.ai: the prepaid balance, with autobilling off, stops instances at zero, account-wide, while storage keeps billing below zero; destroy, never just stop, an instance when done;
  - AWS: a Budgets action can deny launches or stop, never terminate, a named instance, on billing data refreshed a few times a day;
  - Hetzner: cost alerts only, which its FAQ calls a convenience feature rather than a spending limit, and a server bills until it is deleted, whatever its power state;
  - Azure pay-as-you-go: no spending limit, which exists only on credit-based subscriptions; budgets alert and can trigger a runbook that stops VMs, on cost data up to 72 h late; a guest shutdown stays billed, and deallocating ends compute billing while disks bill until deletion.
- **A BYO worker has no automatic teardown.** The owner owns its lifetime and its bill, and ends its spend by deleting it. Every plan gate that offers a `manual` target, and its transfer gate, carries the line "still billing; not bounded by DS Agents".
- **DS Agents' own use of it is capped like a lease.** Approving the run's first transfer gate for the target raises the run's compute cap by that maximum and reserves the cost of `max_hours`, clamped to the remaining caps as a lease's hours are (§6.2). DS Agents books the run's elapsed billing units on the target, from its first transfer there to the end of its last step there, × the hourly rate, plus its transfers, into `compute_usd`, flagged `estimated`. Runs that use the target at once each book their own time, which counts the overlap twice, the cautious side. The scheduler places no further step of the run on the target once its time there would pass `max_hours` or a cap: such a step stays on the PC under its PC verdict, and `on_exhausted` applies if the PC cannot run it. The compute caps default to 0, so a BYO worker serves no run until the owner raises them.
- DS Agents posts an idle notice through the outbox, for example "manual target idle for 30 min, still billing", and repeats it, at an interval the offload contract sets, until the owner confirms the machine is deleted. The notice needs the PC and the gateway, so none is sent while the PC sleeps.

### 7. What is built when (the basic version and the prototype do not move)
| Milestone | Builds |
|---|---|
| M2b (freezes about 11-04, after the reconciler's run) | §1.2: the `step.queued` data with `reason` (M2-4 appends `global_slot`), the `step.slot_acquired` kind, one fold row |
| M3b (M3-7) | the run's own counts, which append `step.queued` with `reason` `max_parallel_steps` or `per_class`, and the gate wait, after which an attempt takes its slot again with §1.2's pair (§1.2, L-31) |
| M4a (after §1 is accepted, or without it if the owner agrees: header) | §1.3 (a) to (i) and §8's M4a rows; a memory limit on every compose service; the `host_snapshot` probe and `dsa doctor` check, with `health/probes.py` and `health/doctor.py` handed from M2a. Only the commit term is the cut line (i): the snapshot writer and its log stay in M4a (*amended 2026-11-09: the cut line is withdrawn for kernels on Docker Desktop, Amendment A2*) |
| M4b | §1.4 and §8's M4b rows (15, 33-35): the profile floor, the clamped `sandbox_seconds` reservation with the step-scoped `PgLedger.remaining`, the admission events and the 10 min owner notice, the `sandbox.*` data models, and the kinds `sandbox.measurement_invalid` and `sandbox.cpu_unattributed` (0045-0049) |
| M6-5 | the ledger kind `exa_usd` (§1.5) |
| M8 (after 11-13) | §2 and §3, the catalogue, the gate section, `plan.estimated`, `core.plan_revisions.estimate`, `v_sandbox` |
| M9-3 | the `gpu` size, `gpu_mem_peak`, the image's `cc_min`, the known-answer test and its health field, the torch and driver pins |
| Offload milestone: M10's work packages from M10-6 on (after M8; never before 11-13) | The BYO worker first (§6.7): a remote `sandboxd` on a private path, its token through `token_env`, its use booked into `compute_usd`, and §5's transfer gates. Then automatic leases for one provider the owner picks, once an end that the provider itself enforces is verified for it. Of §4's providers only AWS can qualify (a fleet expiry or a provider-side schedule), since vast.ai's create request takes no end (§6.4). GPUs come from vast.ai Secure Cloud VMs, as a manual target, only if the owner admits vast.ai (§5) and a dated offer search finds Secure Cloud VM offers that pass §4's sizing rule; otherwise from AWS g6 (a lease once AWS's end is verified, a manual target before), or Azure NC4as_T4_v3 as a manual target. Hetzner and Azure stay manual, through Stage 2 as well (§4) |

### 8. Item-1 fields (what the M2b, M4a and M4b contracts must include)

| # | Name | Type and unit | Writer | Reader | Where stored | Contract | Migration range |
|---|---|---|---|---|---|---|---|
| 1 | `step.queued` data | `{revision: int, attempt: int, resource: ResourceClass, reason: max_parallel_steps \| per_class \| global_slot}`; event columns `step_id` and `attempt` set; appended in a fenced transaction when an acquisition (a new start, a return from a gate, a re-drive) fails a check and the attempt's latest slot event is not a `step.queued`: once per wait, and one attempt can wait several times; `reason` is the check that failed first when the wait began, in the order the run's `max_parallel_steps`, its `per_class[resource]`, a free slot of the class; never for a gate-kind attempt; the actor and level of `step.started`; a pydantic model and a JSON Schema (M1 §8.3) | M2-4 substrate, the slot taker of every resource class (`global_slot`); M3-7's run counts (`max_parallel_steps`, `per_class`; L-31) | M2a fold (`queued`; it ignores `reason`); M8 (slot wait, and which cap binds) | `core.events.data` (kind since M1) | M2b | none |
| 2 | `step.slot_acquired` (new kind) | `{revision: int, attempt: int, resource: ResourceClass}`; event columns `step_id` and `attempt` set; `ts` on the database clock; appended in the fenced transaction that takes the slot whenever the attempt's latest slot event is a `step.queued`: after every wait, a return from a gate and a re-driven or resumed attempt included; the actor and level of `step.started`; a pydantic model and a JSON Schema (M1 §8.3) | M2-4 substrate, the slot taker of every resource class | M2a fold (`running`, one added row); M8 | `core.events`; `events/kinds.d/M2b.json` plus a `core.event_kinds` row | M2b | 0015-0019 |
| 3 | `Profile`, `PROFILES` | `Literal["small","medium","large","gpu"]`; `{cpus: int, mem_bytes: int bytes, gpus: int}` = 2/4 GiB/0, 4/8 GiB/0, 6/16 GiB/0; `gpu` reserved (409 until M9-3); values never change (a new size is a new name) | M4a contract | sandboxd, M4b tool, M8 | code; `contracts/golden/profiles.v1.json` | M4a | none |
| 4 | Per-step kernel request: `POST /v1/kernels` `profile` | `Profile` (unknown → 422) | M4b tool, from the agent's argument (D5) | sandboxd | request body (exists) | M4a | none |
| 5 | Execute `status` | `ok \| error \| timeout \| oom \| interrupted \| lost`, each defined in §1.3 b, all with HTTP 200 | sandboxd | M4b tool, M8 | response body in the CAS (`core.journal`); `core.sandbox_executions.status` | M4a | 0040-0044 |
| 6 | Execute `duration_ms` | int, ms; `sandboxd`'s monotonic time from sending the cell to the agent to its answer, or to seeing the kernel gone | sandboxd (checked as row 30) | M8 | same | M4a | 0040-0044 |
| 7 | Execute `mem_peak` | int bytes or null; max over the samples of `memory.current - inactive_file`, the working set: it can approach the limit with no OOM risk; for display | kernel agent (checked as row 30) | M4b tool (`sandbox.oom` data), M8 (display; censoring an `unknown` kill) | same | M4a | 0040-0044 |
| 8 | Execute `oom_killed` | bool; an OOM kill in the kernel's cgroup during the execute: the Engine API's `oom` event while it was in flight, `State.OOMKilled` on an exited container, or a rise in the agent's `oom_kill` | sandboxd (checked as row 30) | M4b (retry, with row 25), M8 | same | M4a | 0040-0044 |
| 9 | Execute `cpu_s` | float CPU-s or null; Δ `total_usage` / 1e9 between the two Docker one-shot stats reads that bracket the cell's run | sandboxd (checked as row 30) | M4b (`sandbox_seconds`), M8 | same; `core.ledger` | M4a | 0040-0044 |
| 10 | Execute `disk_write_bytes` | int bytes or null; max(0, Δ `io_service_bytes_recursive` write + Δ `memory_stats.stats` `file_dirty + file_writeback`) over the same reads: the bytes the cell dirtied | sandboxd (checked as row 30) | M8 (scratch) | same | M4a | 0040-0044 |
| 11 | Execute `profile` | `Profile`; the kernel's profile when the execute ends | sandboxd | M4b (replay), M8 | same | M4a | 0040-0044 |
| 12 | `core.sandbox_executions` | table of §1.3 c: `call_key` PK → `core.journal`; attempt FK; `kernel_id`; `image_digest`; rows 5-11, 22-28 and 32; `input_bytes` bigint (the inputs the task was launched with, rebuilt on a resume); `inputs` jsonb `[[name, sha256]]`; `measured_at` timestamptz on the database clock; CHECK `oom_cause` null exactly when not `oom_killed` | M4b tool `on_commit`, phase (c), once per committed call, from the checked body | M8 estimator, M8-2 `v_sandbox` | `core` | M4a | 0040-0044 |
| 13 | Kernel `mem_used`, `mem_limit` | int bytes (units fixed) | sandboxd | M4b, Ops | `GET /v1/kernels/{id}` | M4a | none |
| 14 | Admission outcomes | `409 profile_exceeds_budget {profile, mem_bytes, budget_bytes}`; `409 profile_unavailable`; `202 queued {reason: sandbox_budget \| host_commit \| host_unknown \| gpu}` (*amended 2026-11-09: also `project_busy`, Amendment A5*), with the contract stating how a queued create completes, the order of the admission queue and what a `sandboxd` restart does to it (§1.3 d); the startup refusals: `DSA_SANDBOX_MEM_BUDGET_GB` unset or above `M - 1 GiB`, or a `CgroupVersion` other than 2 | sandboxd | M4b tool, M8 | response | M4a | none |
| 15 | `sandbox.queued`, `sandbox.kernel_started` and `sandbox.oom` data | as §1.4 (*amended 2026-11-09: `sandbox.queued`'s `reason` also takes `project_busy`, Amendment A5*): `{kernel_id: str \| null, profile, mem: int bytes, reason, host?}`; `{kernel_id, profile, mem, host?}`; `{kernel_id, profile, mem: limit bytes, mem_peak: bytes \| null, oom_cause: limit \| vm \| unknown, next_profile: Profile \| null (the same profile for `vm`), host?}`, where `host?` is a `str` catalogue target id, absent on the PC; event columns `step_id` and `attempt` set; `sandbox.queued` on a `202` when the attempt's latest admission event is not one, `sandbox.kernel_started` on an admission when it is one, `sandbox.oom` in `on_commit` for `status` `oom` | M4b tool, from sandboxd's answer | card (via `step.progress`), M8 (admission waits, OOM censoring) | `core.events.data` (kinds since M1) | M4b | none |
| 16 | Health additions | `host: HostSnapshot \| null`; `host_state: fresh \| stale \| absent \| off`; `host_age_s` (int s \| null, `sandboxd`'s monotonic clock); `vm_mem_total_bytes`, `room_bytes`, `room_max_bytes` (int bytes; the last with no kernel live); `vm_disk_free_bytes` (int bytes \| null, `statvfs` of Docker's data filesystem); `vm_cpus` (int); `vm_cap_mismatch` (bool); `unlimited_containers` (`[str]`); `room_reason` (`sandbox_budget \| host_commit \| host_unknown`) | sandboxd | M8 (copied into the estimate), Ops, the orchestrator's `host_snapshot` probe (row 31) | `GET /v1/health` | M4a | none |
| 17 | `HostSnapshot` (`host_snapshot.v1`) | the fields of §1.3 f, in bytes; `taken_at` ISO UTC on the host clock (display and change detection only); `writer_sha256`; a field is null when its source is named in `errors` | `host_snapshot.py`: one standard-library file, copied to `runtime/host/bin/` and run by the base interpreter's `pythonw.exe -I -S` every minute from the task `dsa-host-snapshot` (`/np`); each source under a deadline, a 30 s watchdog; commit counters and V read last; temp file + `os.replace` | sandboxd (admission and health), `dsa doctor`, the owner (the cut line's cap, from the log) | `DS_AGENTS_HOME/runtime/host/host_snapshot.json` and `runtime/host/log/<UTC date>.jsonl` (30 days); directory mounted read-only into sandboxd only; schema + golden fixture (*amended 2026-11-09: Amendment A3's orchestrator mount withdrawn the same day, so sandboxd only; two additive fields `wsl_version` and `wsl_kernel_version`, Amendment A4*) | M4a | none |
| 18 | `Paths.host` | host view `home/runtime/host`; container view `home/host` | M4a (addition to M1's `config.py`, handed over) | `dsa host snapshot --install`, `dsa doctor`, sandboxd (the writer finds its paths from its own location) | code | M4a | none |
| 19 | Environment | `DSA_SANDBOX_MEM_BUDGET_GB` (int GiB, required); `DSA_HOST_COMMIT_FLOOR_GB` (int GiB, default 2, the commit margin F); `DSA_HOST_SNAPSHOT` (`required \| off`, default `required`) | owner (`.env`; `var/env.example.proposed`) | sandboxd | container env | M4a | none |
| 20 | Hardening additions | `CgroupnsMode=private`; `OomScoreAdj=1000`; an in-place raise sets `Memory` and `MemorySwap` together | sandboxd create and update arguments | kernel agent; M4-8 red team | the hardening list | M4a | none |
| 21 | Execute `timeout_s_used` | int, s; the timeout `sandboxd` applied: the execute's `timeout_s`, which the M4b tool sets to the clamped `t` (never in `CallSpec.request`) | sandboxd | M4b (replay), M8 | response body in the CAS (`core.journal`) | M4a | none |
| 22 | Execute `queued_ms` | int, ms, never null; the time the execute waited in `sandboxd`'s queue for the kernel while earlier executes, cells of other step attempts, ran; 0 when it did not wait | sandboxd (checked as row 30) | M8 (kernel waits) | response body in the CAS; `core.sandbox_executions.queued_ms` | M4a | 0040-0044 |
| 23 | Execute `mem_need_peak` | int bytes or null; max over the samples of max(0, `memory.current - active_file - inactive_file`): anonymous, shmem/tmpfs and kernel memory; a lower bound of the need | kernel agent (checked as row 30) | M8 (memory need) | response body in the CAS; `core.sandbox_executions.mem_need_peak` | M4a | 0040-0044 |
| 24 | Execute `mem_need_start` | int bytes or null; the same quantity at the first sample, before the cell starts | kernel agent (checked as row 30) | M8 (peak increment, residues) | response body; `core.sandbox_executions.mem_need_start` | M4a | 0040-0044 |
| 25 | Execute `oom_cause` | `limit \| vm \| unknown` or null, null exactly when `oom_killed` is false; `limit`: `memory.events` `oom` and `oom_kill` rose; `vm`: `oom_kill` rose and `oom` did not; `unknown`: no valid agent reading explains the kill | kernel agent; sandboxd | M4b (retry floor, `sandbox.oom`), M8 (censoring) | response body; `core.sandbox_executions.oom_cause` with its CHECKs | M4a | 0040-0044 |
| 26 | Execute `cpu_s_between`, `disk_write_bytes_between` | float CPU-s or null; int bytes or null; rows 9 and 10 over the window from the kernel's previous read to this execute's first read; null when `sandboxd` holds no previous read | sandboxd (checked as row 30) | M4b (charged to this run unless `prev_execute` names another, then `sandbox.cpu_unattributed`), M8-2 `v_sandbox`; never M8's history | response body; `core.sandbox_executions` | M4a | 0040-0044 |
| 27 | Execute `prev_execute` | `{run_id, step_id, attempt}` or null; the attempt of the kernel's previous execute, from its request | sandboxd | M4b (charging), M8-2 | response body; `core.sandbox_executions.prev_execute` (jsonb) | M4a | 0040-0044 |
| 28 | Execute `kernel_seq` | int or null; executes since the kernel's process last started (0 = fresh), reset by `/restart` and recreation; null after a `sandboxd` restart | sandboxd | M8 (fresh base) | response body; `core.sandbox_executions.kernel_seq` | M4a | 0040-0044 |
| 29 | Execute `agent_duration_ms` | int, ms, or null; the agent's own timing of the cell | kernel agent | nobody (compared with row 6) | response body in the CAS | M4a | none |
| 30 | Execute `invalid` and the response checks | `[{field: str, value: str}]`. One function of the M4a contract package, applied by `sandboxd` to every response and again by the M4b thunk: a measurement is null unless 0 <= x <= 2^53 - 1 (a float also below 10^10), agent memory readings at most the profile's memory; a JSON MIME bundle `jcs` refuses becomes its `text/plain` form; a lone surrogate becomes U+FFFD; an `execution_count` outside 0 to 2^53 - 1 becomes null; each replacement listed. A response that fails the frozen model is a recorded `error` | sandboxd; M4b thunk | M4b (`sandbox.measurement_invalid` in `on_commit`), M8 | response body in the CAS | M4a | none |
| 31 | The snapshot's probe and events | probe `host_snapshot` in the orchestrator's heartbeat `detail.probes` (`ProbeResult`, ok while `host_state` is `fresh`; detail: `host_state`, `host_age_s`); `service.degraded {service: "host_snapshot", reason: stale \| absent \| off}` each time `host_state` changes to a state other than `fresh`, `service.recovered` (with the reason it recovers from) when it returns, each compared with the latest such event; `dsa doctor` check `host_snapshot` (*amended 2026-11-09: no event is appended; the heartbeat loop compares with the previous heartbeat's `detail.probes` and enqueues an owner notice, Amendment A1*) | the orchestrator (`health/probes.py`, handed from M2a); `dsa doctor` (`health/doctor.py`, handed from M2a) | `/status`, Telegram notice (outbox), Ops | `core.heartbeats.detail`; `core.events.data` (kinds since M1) | M4a | none |
| 32 | Execute `cpu_contended` | bool; true when, at some moment while the cell ran, the `cpus` of `sandboxd`'s kernels with an execute in flight, this one included, summed to more than `vm_cpus` | sandboxd | M8 (CPU saturation, §3 rule 6) | response body; `core.sandbox_executions.cpu_contended` | M4a | 0040-0044 |
| 33 | `sandbox.measurement_invalid` and `sandbox.cpu_unattributed` (new kinds) | `{kernel_id: str, invalid: [{field: str, value: str}]}` at level `warn`, when row 30's list is not empty; `{kernel_id: str, cpu_s_between: float, prev_execute: {run_id, step_id, attempt}}`, when `prev_execute` names another run and `cpu_s_between` is above 0; both appended in `on_commit` (§1.3 b, §1.4) | M4b tool | Ops | `core.events`; `events/kinds.d/M4b.json` plus `core.event_kinds` rows | M4b | 0045-0049 |
| 34 | The M4b tool's `profile` argument | `Profile`, default `small`; every kernel request of an attempt started with `StartStep.larger_profile` uses at least its floor, read from the previous attempt's rows (§1.4) | the agent (D5) | M4b tool | the tool call's arguments | M4b | none |
| 35 | Step-scoped `PgLedger.remaining` | an addition to M1 §7.3: a step's remaining `sandbox_seconds` beside the run's (M1's `remaining` takes only `run_id`); M4b's contract gives its signature | M4b | M4b tool `on_issue` (the clamp `t`, §1.4) | code | M4b | none |

## Consequences

**TRD edits made on acceptance.** The TRD is not edited while this ADR is Proposed. Each bullet names who makes the
edit. A piece that builds part of §1 (M2b, M3b, M4a, M4b) puts its edits in its contract and its Close doc sync, inside
its own TRD sections (SCHEDULE rule 4). The lead makes the rest once their part is accepted, outside the sections of
open pieces, as M2a §15 sends its own out-of-section edits to the lead.
- **Sandbox (M4a):**
  - the profile table in bytes, with `gpu` reserved until M9-3;
  - the execute fields, `status` members and their definitions; the per-kernel execute queue in `sandboxd`, the response checks and the reaper's CPU rule;
  - `mem_used` and `mem_limit` in bytes;
  - the health additions;
  - the admission rule, its lock, the 409s, the queue reasons, least-recently-used eviction first, and the startup refusals;
  - kernels during a wait, and the named degradation when one is recreated after the wait (§1.3 d);
  - a memory limit on every compose service, as M4a sets it (§1.3 d);
  - `CgroupnsMode` and `OomScoreAdj` in the hardening list, and an in-place raise that sets `Memory` and `MemorySwap` together;
  - the host snapshot, its isolated writer and its `/np` task;
  - later (the offload milestone): a lease's CPU quota of max(`cpus(p)`, vCPU - 1) in place of `nano_cpus=<profile>` (§4).
- **Database schema:** `core.sandbox_executions` (M4a); later `core.plan_revisions.estimate` (M8), and `core.compute_leases`, the outbox kinds `compute.lease_create` and `compute.lease_release`, and the owner-only CHECK on `approve_l3` gates (the offload milestone, §6.1).
- **Run substrate and Scheduling (M2b; M3b for the run's own counts and the gate wait):** slot waits as `step.queued`/`step.slot_acquired` pairs, one per wait and possibly several per attempt; `step.queued`'s `reason` names the binding cap (§1.2); `started_at` includes waits.
- **Events:** `step.queued` (with `reason`) and `step.slot_acquired` (M2b); the `sandbox.queued`, `sandbox.kernel_started` and `sandbox.oom` data, and the new kinds `sandbox.measurement_invalid` and `sandbox.cpu_unattributed` (M4b); `service.degraded` and `service.recovered` with `service: host_snapshot` (M4a); later `plan.estimated` (M8). *Amended 2026-11-09: the `host_snapshot` probe appends no event (Amendment A1).*
- **Budgets:** `sandbox_seconds` reserved with a clamped timeout from a step-scoped `PgLedger.remaining` and committed from `cpu_s`, plus `cpu_s_between` left by the same run (M4b); `exa_usd` as a ledger kind (M6-5); later `compute_usd`, its reservations keyed per lease or per `manual` target and run, which its day and month caps count whatever their `ts` (§6.2), and the compute caps (the offload milestone).
- **Journal, replay, fork (M4b):** `dsa replay --audit` creates each kernel with its journaled profile and sends each execute with its journaled `timeout_s_used` (§1.4); a step replays exactly only under its recorded profile, quota, image, CPU model and GPU model (§1.1).
- **Compiler and validator (M8):** the estimate runs after stage 9 (freeze), outside the IR, the plan digest and every step key (§1.1). No validator code checks placement, since no IR field holds it (§1.1).
- **ETA (M8):** the integer MiB size bucket over the run's input bytes, `?` where they say nothing about a step's data; the compute key; waits excluded from execution time; kernel sharing in the Monte Carlo; the resource estimator beside the ETA.
- **Gates and questions (M8; the offload milestone for compute):** the plan gate's `resources` section and `estimate_sha256`; a T1 plan gate on a blocking verdict, that is any verdict but `fits`, `fits_after_queueing` and `benefits_from_offload` (§2); no automatic approval of a plan gate (policy, timeout default, D22 hook) while its verdict is blocking; the `start_profile` and `offload` options chosen on the plan gate (§1.1, §2); later one `approve_l3` gate per lease, with its payload (§6.1), a `manual` target's transfer gate per run (§5, §6.7), `price_unknown`, and the cost lines of §6.6.
- **Data policy (M8; the offload milestone):** the placement table and the transfer gates (§5).
- **Security (the offload milestone):** lease creation is L3 and release is its own lifecycle; data leaves the PC only under `approve_l3` gates that list it (§5); credentials stay in the orchestrator, each the narrowest its provider offers (the IAM limits); a remote `sandboxd` only on a private path, under the hardening list with `runsc`, holding only its token's sha256; a `manual` target's token through `token_env` (§6.5).
- **Services and Storage layout (M4a):** `runtime\host\` (with `bin\` and `log\`) and `sandboxd`'s read-only mount; `Paths.host`. *Amended 2026-11-09, then withdrawn the same day: `sandboxd` only (Amendment A3).*
- **CLI (M4a):** `dsa host snapshot` and `--install`; the `host_snapshot` check of `dsa doctor`.
- **Observability (M4a):** the orchestrator's `host_snapshot` probe and its `service.degraded` events. *Amended 2026-11-09: heartbeat and owner notices instead of events (Amendment A1).*
- **Deployment (M8; the offload milestone):** the burst targets per stage and the catalogue; the Tailscale credential that mints join keys, in `.env.orchestrator` only (§6.5).
- **Windows host settings (M4a):** the snapshot task.
- **Pinned versions (M9-3):** torch 2.14.1 from the cu126 index, CUDA 12.x and driver branch R580 for Pascal; GPU 1 only, selected with `CUDA_VISIBLE_DEVICES`, after a known-answer test.
- **Open items (the lead):** ADR-0008 (Proposed) and ADR-0006's commit line.

**CONSENSUS on acceptance** (the lead). Annotations only; no decision changes:
- D3 and D5: the host-commit term, the refusal of profiles that cannot fit, and `gpu` reserved; D5's OOM retry stays on the same profile after a VM-wide OOM kill (`oom_cause` `vm`), which says nothing about the step's own need;
- D8 and D22: a plan gate whose verdict is blocking is never approved automatically, and a hook's later run needs a verdict no worse than its first run's; D8's "estimate over cap" reads the estimate's LLM-USD and wall-time p80s (§2); an `over_cap` verdict is blocking wherever D8's trigger does not act: on CPU-seconds, which D8's caps do not name, on a step's own caps, and on any cap once D8 cannot escalate the run again (§2, §3);
- D17: the readings of lease creation as L3 and of release as its lifecycle (§6.1, §6.3); and, if the owner confirms §5's reading, `cloud_ok` extends to compute placement on datacenter targets, behind per-lease or per-run `approve_l3` gates that list the data copied (§5), each owner-only by a database CHECK (§6.1);
- D19: burst targets as an optional mix within each stage, with Hetzner and Azure manual through Stage 2, which has no always-on reaper (§4); from Stage 3, `local_only` and `redacted` projects run only while a PC worker exists.

**Other docs:**
- `docs/TELEGRAM_PC_LINK.md` §2 gains a row for the snapshot task, and §9 gains the mixes (the lead). §2's `.wslconfig`
  row drops `processors=8`: this PC has 6 logical processors, and the default already gives the VM all of them.
- `var/env.example.proposed` gains §1.3 h's variables, `DSA_SANDBOX_MEM_BUDGET_GB` (required), `DSA_HOST_COMMIT_FLOOR_GB`
  and `DSA_HOST_SNAPSHOT`, from M4a under SCHEDULE rule 4; the offload milestone adds its own (§1.5).
- `docs/SPEC.md` §10 (the lead): its L4 row ("delete", "never pre-approved") contradicts §6.3's reading of release. If
  the owner confirms the reading, the row says that releasing what a lease created is that lease's L3 lifecycle.

**Contracts.** Additions only; no frozen text changes:
- M1 §4: `Paths.host` (M4a, §1.3 f);
- M1 §7.3: a step-scoped `PgLedger.remaining` (M4b, §1.4), and at the offload milestone the compute day and month
  checks (§6.2);
- M2a §8.3: the fold row for `step.slot_acquired` (M2b, §1.2).

**Implementation plan** (`docs/IMPLEMENTATION_PLAN.md`, the lead):
- M4's frozen-contract list adds the host snapshot and `core.sandbox_executions`;
- M3-7's row adds the run's own counts, with `step.queued`'s `reason` (§1.2, L-31);
- the offload work packages, M10-6 onward (§7, decision 84).

**Schedule:**
- **M2b's freeze waits on §1** (DECISIONS, Blockers): the owner accepts §1 and §8 at a slot, or agrees that M2b
  freezes without them, their fields then arriving as additive migrations (header; SCHEDULE, Risks). M4a, gated on this
  ADR's acceptance, has the same two paths.
- **A blocker for M4a's live checks:** ADR-0006 must be applied with a cap of at least 7 GB, for B ≥ 4 GiB. At 7 GB that
  holds only while O ≤ 0.778 GiB; 8 GB allows O up to 1.778 GiB. While `sandboxd` runs with `off`, the cap also stays
  within §1.3 i's rule: 8 GB on 2026-11-03's readings. Today's 6 GB cap gives B = 3 GiB, which admits no profile.
  *Amended 2026-11-09: on Docker Desktop `sandboxd` runs no kernel with `off` (Amendment A2).*
  SCHEDULE already places ADR-0006 (slot 2) before those checks.
- **Handovers under rule 6:** `gateway/cards.py`, `tests/gateway/test_cards.py` and `contracts/golden/progress_card.v1.json` from M2a to M2b's M2-4 (one fold row); `config.py` from M1 to M4a (`Paths.host`); `health/probes.py` and `health/doctor.py` from M2a to M4a (the `host_snapshot` probe and check); under the cut line (§1.3 i), `sandboxd/admission.py` from M4a to M4b. The orchestrator that runs the probes is M2b's (M2a §10.5), so M2b's contract either names `host_snapshot` among them or hands that file to M4a when M2b closes; the lead settles which. *Amended 2026-11-09: the cut line's `admission.py` handover is withdrawn for kernels on Docker Desktop (Amendment A2).*
- **Migration ranges:** settled on M1's branch at 014e539 (M1-D36). This ADR uses SCHEDULE A3 (M2b 0015-0019, M4a 0040-0044, M4b 0045-0049, M8 0080-0089), and M1 §5.4 takes its numbers from A3 (L-38), so the old table's overlaps are gone: under it, A3's 0040-0044 fell in M3's 0030-0049 and A3's 0080-0089 was M7's, and the runner refuses a duplicate version (M1 §5.2).

**What gets harder:**
- Sampling every 100 ms can miss short spikes. The OOM flag is exact, and the 1.25 headroom and the retry on a larger profile correct for it.
- `mem_need_peak` is a lower bound: a step whose hot mapped files thrash when evicted needs more than it shows.
- `disk_write_bytes` counts rewrites, and it needs cgroup writeback (the io controller, and ext4 under the
  `dsa_projects` volume), which is unverified here.
- CPU that a kernel uses after its last execute is bounded by one reaper pass and reaches only `sandboxd`'s log.
- Containers other than kernels have a memory limit only where one is set: M4a sets one for every service of the
  stack's compose file (§1.3 d), while the reconciler run, M3's detached leg and the build lanes' databases have one
  only if they set it themselves. While the commit term is off, such containers are bounded only by ADR-0006's G,
  which was measured with Postgres alone. If they fill the VM, its OOM killer takes a kernel (`oom_cause` `vm`), which
  retries on the same profile. M4a's live checks record the VM's `MemAvailable` beside each admission, so a VM term in
  admission can be judged later.
- The commit term is conservative for containers only, and it rests on two unverified premises: that the VM's memory
  is charged to Windows commit as `vmmemWSL` private bytes, and that it is committed as the guest touches it (Context,
  Not verified). Growth outside containers must fit in F.
- While the commit term is on, a live container with no memory limit stops admission, a build lane's database or a
  reconciler leg on the same engine included.
- A dead snapshot task stops new kernels until it is fixed or set `off`; the `host_snapshot` probe names it (§1.3 f).
  *Amended 2026-11-09: on Docker Desktop `off` gives `host_unpatched`, so the task must be fixed (Amendment A2).*
- A kernel step that waits for admission keeps its global resource-class slot (ADR-0001 item 9; M3a's task takes its
  slot before it runs). Steps queued with `host_unknown` or `host_commit` can therefore hold every `batch` slot and
  stall the non-kernel steps of every run, until each one's wall-time stop (§1.4).
- A kernel whose attempt waits at an owner gate longer than the idle reaper's 20 min can be stopped, so the step goes on
  in a recreated kernel, a named degradation (§1.3 d, L-31).
- `NtQuerySystemInformation` is a native API. If a Windows update breaks it, V is read as unknown, which is treated as 0, the cautious side.
- Two Docker stats calls per execute add latency, and sampling every live container every 5 s adds steady load; both
  are to be measured.
- `large` and `gpu` never run on this PC, and its GPU stack is frozen at torch 2.14.1 cu126 and driver branch R580.
- GPU 0 is out until it passes a known-answer test. Under WSL2, GPU selection is a per-process mask, so kernel code could
  still reach GPU 0.
- With few runs, estimates stay "rough" for weeks.
- A plan gate stays open for the owner whenever its verdict is blocking, so a T2 run or a hook's run that would have
  been approved automatically waits for the owner instead.
- A local LLM engine's memory (ollama or LM Studio, which serve every call under `local_only`) is outside the estimate.
  It is seen only at admission, through the commit term, and not at all while the term is off.
- A size bucket over the run's input bytes is coarse for steps that come after heavy filtering.
- The D17 readings may be refused: release (§6.3), and offload under `cloud_ok` (§5), which would keep every kernel step
  on the PC.
- Each offload asks the owner to read a data list per run and target, and again for each artifact that the list missed
  (§5).
- Provider facts drift; the catalogue is dated and must be re-verified at the offload milestone.
- A BYO machine bills until the owner deletes it. DS Agents caps only what it books for its own use, and its idle
  notice needs the PC awake. vast.ai GPUs come only as such a machine (§6.4).

## Alternatives considered

| Proposal (`adr-panel`) | Score | Taken from it | Not taken, and why |
|---|---|---|---|
| Simplicity-first: estimates beside the plan, measurements in the journal, one ordered rule list | 39.17 (base) | estimates beside the plan with their own digest; no IR field; refusing profiles that can never fit; a host-side snapshot with staleness on a monotonic clock; the integer size bucket; the verdict ladder; a dated catalogue with null prices; lease create as L3 and release as its lifecycle; zero caps; provider-side ends | The journal as the only store: it is verified sufficient but slow to fold and keeps no covariates, so a table replaces it. The profile in `ToolGrant.args`: it was untyped, sat in the step key, and an OOM retry contradicted it. Slot before start: it contradicts M1 §9.4 and M3a's applier and misses waits after a gate. A per-kernel commit check: it double-counted V. The key `<step_id>\|<bucket>`: `free.<n>` ids collide across plans. A worked example that offered 4-vCPU targets for a 6-CPU profile with RAM = need + 2 GiB |
| Risk-first: measure in M4a, admit against commit headroom, leases that end themselves | 38.83 | `room_host` with V and K - U (since widened to every live container's growth past the reading, decision 42); `OomScoreAdj`; the per-execute table; failing closed on a stale snapshot; refuse versus queue; the AWS Budgets limit; BYO first; release by recorded id plus tag; vast.ai details | A separate lease service (decision 21 below). A PowerShell probe. Freezing `gpu` as medium + GPU now, before any GPU image exists. Renames of `mem_peak` and the health fields (replacements, not additions). An unclamped `timeout_s × cpus` reservation, which exceeds T1's cap of 600 CPU-s. `slot_acquired_at`. A change to `start_step` for `inputs`. A per-project offload opt-in, since the per-lease gate and the zero caps already are the opt-in. An orphan sweep by tag |
| DS-quality-first: honest measurement, placement-invariant results | 37.5 | covariates on each measurement row; vast.ai VM instances only; a method change made to fit the machine only as an owner plan edit or a deviation | Placement invariance through pinned threads, which overstated what holds. `Step.compute`, not needed yet. CPU measured inside the container for the ledger. `history_cut` as a bigserial, which is not commit-ordered. Failing open on a stale snapshot. An opt-in for marketplace hosts |

**Decisions taken without the owner** (each with its alternatives):
1. **Estimates sit outside the IR, the digest and the step keys**, with their own sha256, bound through the gate payload. Alternatives: IR fields (history would enter the digest); extending `STEP_KEY_EXCLUDE` (changes a frozen constant).
2. **No IR field; the profile is the tool argument**, recorded per execute, and replay uses the recorded profile. Alternatives: `ToolGrant.args.profile`; `Step.compute.profile_min`.
3. **Slot waits are recorded as `step.queued` plus a new `step.slot_acquired`.** Alternatives: slot before `start_step`; a `slot_acquired_at` column.
4. **A per-execute table in M4a.** Alternatives: journal bodies only; a per-attempt column.
5. **Memory is sampled every 100 ms into two maxima: `mem_need_peak` (anonymous, shmem and kernel memory), which sizing uses, and `mem_peak` (the working set), kept for display.** Alternatives: `mem_peak` alone (it keeps active page cache, which the kernel reclaims before any OOM, so a step that reads a file twice looks a profile larger); `memory.peak` (lifetime value; its reset needs write access; it counts page cache); Docker stats (no maximum on cgroup v2); `VmHWM` (misses child processes).
6. **`cpu_s` and `disk_write_bytes` come from Docker stats read by `sandboxd`.** Alternatives: cgroup files read inside the kernel, which kernel code could alter; `statvfs` deltas, which carry filesystem-wide noise.
7. **Profiles that can never fit get a 409.** Alternatives: queue forever, as the TRD does today; shrink the profiles, which breaks portability.
8. **The commit term uses V and the live containers' room to grow past their usage at the reading (`held`, decision 42), fails closed on a stale snapshot, and has an explicit `off`.** Alternatives: a per-kernel limit plus floor; no term at all; failing open.
9. **A one-shot standard-library snapshot every minute, shared through a read-only directory mount.** Alternatives:
   - a long-running watcher, which needs restart and lock logic;
   - PowerShell with CIM: a CIM call took over 2 min under load, as a panel session observed;
   - an HTTP listener on the host, a new port;
   - reading from inside WSL, where the counters are not visible;
   - `OpenProcess`, which is denied (measured).
10. **`gpu` stays reserved until M9-3.** Alternatives: `large` + GPU, which this PC cannot admit; `medium` + GPU frozen now.
11. **`OomScoreAdj=1000` and `CgroupnsMode=private`.** Alternative: the daemon's defaults.
12. **The size bucket uses the run's input bytes, in MiB, with integer arithmetic (flagged for the owner), and is `?` when the run has no input or the step or an ancestor acquires data.** Alternatives: the step's own input, which is unknown before execution (each row keeps it for later); a float log2; MB as 10^6; bucket 0 for a run with no input, which pools a 3 GiB pull with a 300 KiB file; `?` only for a run with no input, which misses a small file plus a pull.
13. **The compute key is `<cookbook.step>|<agent>|<size_bucket>`.** Alternatives: `<step_id>|<bucket>`; D12's full key; a key that includes the profile.
14. **Memory is sized as max × 1.25 with OOM censoring; time and money as p50/p80.** Alternative: p80 or p95 for memory.
15. **The verdict ladder, with the constants and sizes in a dated catalogue and prices null.** Alternatives: a CSV decision table, which has no arithmetic; seeded prices.
16. **One estimate per revision, and a gate for an ungated T1 run with a blocking verdict** (flagged for the owner: the TRD gives T1 a plan gate only for L2 and above). Alternatives: an estimates table with re-estimates; failing at admission; calling the gate D8's escalation, whose response is a tier change.
17. **`redacted` means no offload; under `cloud_ok` an approved gate copies every row of its listed artifacts, unmasked, to AWS, Azure or Hetzner (flagged for the owner); community hosts are never used; vast.ai only through VM instances in Secure Cloud, and only if the owner admits it (flagged for the owner).** Alternatives: offloading a masked copy; an opt-in for community hosts; vast.ai Secure Cloud on the same footing as AWS, Azure and Hetzner, while a third party runs its machines and vast.ai's pages give four certification bars; a per-project mark for vast.ai, put to the owner as the other answer.
18. **Release is the lease's own L3 lifecycle** (flagged for the owner). Alternatives: L4 for every release, which keeps the meter running while it waits; pre-approved L4, which D17 forbids; L1, which would bypass the outbox.
19. **Separate compute caps, defaulting to 0.** Alternatives: sharing the LLM caps; non-zero defaults.
20. **Automatic leases only where the provider enforces the end.** Alternative: a delete token placed on the guest, which would be a credential outside the orchestrator. vast.ai places a per-instance key (`CONTAINER_API_KEY`) in its Docker instances anyway, and perhaps in its VM instances (Not verified); vast.ai stays manual (decision 76).
21. **Credentials live in the orchestrator.** Alternatives:
    - a separate lease service, which trusts the same database rows (gates, outbox), so it adds a process, not a trust boundary;
    - `sandboxd`, which has no database and is the service most exposed to kernels.
22. **A BYO worker comes before automatic leases.** Alternative: automatic leases first.
23. **A clamped `sandbox_seconds` reservation.** Alternatives: an unclamped `timeout_s × cpus`; no reservation, which lets in-flight executes overrun the cap.
24. **The TRD's "1 MB" is read as 1 MiB** (flagged for the owner). Alternative: 10^6 bytes.
25. **A lease's kernel gets its profile's memory and a CPU quota of max(`cpus(p)`, vCPU - 1).** Alternatives: the
    profile's own CPU count, which makes offload never faster; all vCPUs, which leaves none for the guest and `sandboxd`.
26. **A wait's closing event is keyed on the attempt's latest event, not on the task's memory.** `step.slot_acquired` follows whenever the attempt's latest slot event is a `step.queued`, and `sandbox.kernel_started` whenever its latest admission event is a `sandbox.queued`, a re-driven attempt included; an opening event is not repeated while its wait is open. Alternatives: closing only a wait the same task opened, which a crash loses, so the card stays `queued` and the resumed execution counts as waiting; ending an unclosed wait at the attempt's terminal event, which has the same effect.
27. **The clamped timeout `t` stays out of the journaled request.** `on_issue` computes it after the request-hash check, the thunk sends it, `sandboxd` echoes it as `timeout_s_used`, and replay sends the journaled value. Alternatives: `t` in `CallSpec.request`, which a re-driven attempt recomputes from a changed ledger, so a recorded call raises `JournalDivergence`; the thunk adding the field to its result, which mixes a tool field into `sandboxd`'s response.
28. **A lost issue's reservation is released at re-issue, and `on_error` commits only when the answer was lost**; a connect error or a non-200 answer releases. Alternatives: committing a lost issue's reservation flagged `estimated`, which leaves the re-issue at `t < 1` whenever the clamp reserved all of `remaining`, so a kill -9 during such an execute ends the step instead of resuming it; committing on every error, which charges a whole reservation for a refused connection.
29. **An OOM retry gets a profile floor from the failed attempt's rows, and a kernel running another attempt's cell is raised in place, never recreated.** Alternatives: a ceiling, which lets the agent spend D5's single retry on the same OOM; the `sandbox.oom` event's `next_profile`, which the tool derives from the same rows; recreating a shared kernel, which ends the other step's cell `lost`.
30. **Kernel waits are measured per execute (`queued_ms`) and excluded from execution time.** Alternatives: a per-project kernel slot, which changes M1's `DEFAULT_CAPACITY`; leaving them in, which learns contention as execution time.
31. **An attempt that spans a re-drive is left out of wall-time history.** Alternatives: an event when a task is re-attached, which still cannot date the crash; subtracting the gap between the two epochs' activity, which is a guess.
32. **`unknown(capacity)` applies only when a test that needs health cannot be read, or while R is null, and only to a step that passes the tests that need neither (`B_max` at R = 0, and for a GPU need a sized `gpu` profile and one device); an ungated T1 run with an `unknown` verdict opens a plan gate that is never auto-approved.** Alternatives: rule 1 first, which hides a step that can never fit; `cc_min` and the image's stack among the tests without health, while the device's compute capability comes from health; re-estimating when health returns, which contradicts decision 16 and would change `estimate_sha256` under an open gate.
33. **`sandboxd` holds the per-kernel execute queue, times each cell and measures `queued_ms` itself; the agent's timing is kept only as `agent_duration_ms`.** Alternatives: the queue in the kernel agent, whose timings kernel code can steer and whose waits `sandboxd`'s stats reads would include, so one cell's delta would carry the previous cell's tail; timing by the agent alone.
34. **An OOM kill is recorded as `oom_killed` plus `oom_cause` (`limit | vm | unknown`, null when no kill).** `oom_killed` is the OR of Docker's signal and the agent's `oom_kill`. `limit` and `unknown` retry on the next profile, `vm` on the same one. Only a failed attempt with `limit`, or with `unknown` and `mem_peak` at least 0.9 × its limit, is censored. Alternatives: `oom_killed` alone, which reads a VM-wide kill as a limit OOM and pins the need a profile higher; `limit | vm` with null for an unexplained kill, where null would mean both "no kill" and "cause unknown"; Docker's signal alone, which sees nothing if its `oom` event misses a child's kill (unverified), or the agent alone, which kernel code could silence; the same profile after `unknown`, which fails for certain after a limit OOM; censoring every `unknown`, which lets one VM-wide kill pin the need for 50 attempts.
35. **Memory history is kept as increments over the kernel's state (`mem_need_start`, `kernel_seq`).** Alternatives: the kernel's total, which mixes warm and fresh kernels and sizes some steps too large and others too small; adding the steps' peak increments in run order, which over-counts, since only what a step leaves behind accumulates.
36. **CPU used between executes is recorded per execute against `prev_execute` and charged only to that run; the reaper restarts a kernel that burns CPU with no execute in flight.** Alternatives: charging the next executor whatever its run, which bills one run for another's work; charging the previous run from this run's transaction, outside that run's fence; counting CPU use as activity, which would keep a runaway thread from ever being reaped.
37. **One check function in the M4a contract package, applied by `sandboxd` and again by the M4b thunk, makes every response `jcs`-safe; replaced values are listed in `invalid` and reported by `sandbox.measurement_invalid`; a response that fails the frozen model is a recorded `error`.** Alternatives: a NULL rule in `on_commit`, which runs after phase (c)'s `jcs`, so a bad value still re-issues the cell; the thunk alone, which leaves `sandboxd` sending numbers that are not JSON; nulling silently.
38. **`disk_write_bytes` adds the change in dirty and writeback pages, with no sync.** Alternatives: `os.sync()` after each cell, which is `sync(2)` and makes every answer wait for every container's writeback in the VM; `io.stat` alone, which moves bytes still in the page cache into a later execute, possibly another step's.
39. **A profile's values never change; a new size is a new profile name.** Alternative: `mem_limit_bytes` and `cpu_quota` columns on every row, two columns for values the name already fixes.
40. **`sandboxd` refuses to start unless Docker reports cgroup v2.** Alternative: running with null measurements, a silent degradation.
41. **`sandbox.measurement_invalid` and `sandbox.cpu_unattributed` are new kinds in M4b's kinds file (0045-0049).** Alternative: M4a's kinds file. M4a appends no events, and their only writer is M4b's tool, which also gives the other `sandbox.*` models.
42. **The commit term holds back every live container's growth past its usage at the snapshot's reading (`s_c`), each container on its own, and a container with no memory limit stops admission while the term is on.** `sandboxd` samples usage at each 5 s read of the snapshot and takes the minimum since it first saw the previous one. Alternatives: usage read only at the decision, which credits growth since the reading twice; sampling when a new `taken_at` is first seen, which comes after the reading by the polling lag; kernels alone, leaving Postgres and the other services (no compose limits) to F; `K - U` summed over kernels, where one kernel briefly above its limit offsets another's growth; ignoring containers with no limit, an unbounded hole.
43. **One admission lock covers decisions, idle-kernel evictions and in-place raises, and a kernel counts from its create call until Docker reports it exited.** Alternatives: no lock, where two creates read the same K and both pass; checking again after each create, which must then stop a kernel it has just created.
44. **The commit term's VM size is `W_max`: the `.wslconfig` cap parsed by WSL's own rule, or `MemTotal` when that is larger.** Alternatives: `MemTotal`, which sits 0.21 GiB below the cap at 6 GB, so the term turned off too early; the cap alone, which misses an edit not yet applied; GB read as 10^9 bytes, which WSL's parser and this PC's reading both contradict.
45. **While the term is off, the WSL cap must satisfy `cap <= H - F + V` at every reading of a 24 h window under the usual load, with H and V from the same reading. On 2026-11-03's readings that is 8 GB.** Alternatives: the last reading, which gave 11 GB and fails under 15:00Z's load; the lowest H paired with another reading's V, numbers no single moment had; the 14:34Z reading with a borrowed V. *Amended 2026-11-09: on Docker Desktop the term is never off while kernels run, so this applies only if a later ADR reinstates `off` there (Amendment A2).*
46. **Under the cut line only the commit term moves. The snapshot writer and its log stay in M4a, and the term moves past 11-08 if M4b cannot take it.** Alternatives: moving the writer with the term, which leaves no readings for the cap rule; readings taken by the owner by hand, at one slot a day; letting the cut line move the basic version. *Amended 2026-11-09: the cut line is withdrawn for kernels on Docker Desktop; the writer stays in M4a (Amendment A2).*
47. **The writer is one standard-library file, run from a copy under `runtime/host/bin/` by the base interpreter with `-I -S`, each source under a deadline and the whole run under a 30 s watchdog, from a task registered with `/np`.** Alternatives: `dsa host snapshot` from the project's venv, which runs every `.pth` file and the checkout's CLI each minute, so a broken branch stops admission; `/it`, which stops the snapshot at the sign-in screen of ADR-0002's Mode 2; a stored password (`/rp`), a credential outside `.env`; no deadline, where one hung `nvidia-smi` holds the task for Task Scheduler's 72 h default.
48. **On the PC, a snapshot that is not `fresh` is named: the orchestrator's `host_snapshot` probe in `/status`, `service.degraded {service: host_snapshot}` with a Telegram notice, `host_age_s` in health, and a `dsa doctor` check of the task and the writer's copy. `off` counts, since on the PC it removes a guard.** Alternatives: the step card's `host_unknown` note alone, which is per step and sends no notice; a `host_stale_since` timestamp, while staleness is defined on `sandboxd`'s monotonic clock; leaving `off` out, which would hide the cut line. *Amended 2026-11-09: no `service.degraded` is appended, an owner notice is (Amendment A1); on Docker Desktop `off` gives `host_unpatched` (A2).*
49. **A queued create waits at most the step's remaining `Budget.wall_s`.** Alternative: a new setting `sandbox.admission_max_wait_s`, which duplicates the wall-time stop.
50. **An image build that `sandboxd` runs holds back a fixed reservation, a calibration constant of the M4a contract.** Alternatives: no builds while the term is on, which stalls approved steps; the build's own memory limit, whose effect under BuildKit is unverified; leaving builds to F.
51. **The estimate record carries every value the estimator read, `run_id` and `last_seq` included, and `sandbox_health` keeps only what the rules read, with drives by role.** Alternatives: the plan digest, call keys and the catalogue's hash alone, which miss the ETA's `core.step_stats` (updated in place) and its seed; leaving `run_id` and `revision` out of the digest, while `run_id` seeds the draws; the whole health, which carries drive letters and a `host_age_s` that changes every second; the name `capacity`, which M1's `Capacity` (slot counts) already holds.
52. **`B_max`'s RAM, R, G and O come from the catalogue's `pc` block, with RAM as Windows reports it; while R is null, `B_max` is unknown.** Alternatives: the snapshot's `ram_total_bytes`, which rule 1 must do without; ADR-0006's nominal 16 GB, which Windows does not have (15.96 GiB), so cap 11's limit on R is 2.96, not 3; constants in the estimator's code, outside every digested input.
53. **A verdict other than `fits`, `fits_after_queueing` and `benefits_from_offload` is blocking; no plan gate with one is approved automatically, and a hook's later run needs a verdict no worse than its first run's. D8's own trigger, an LLM-USD or wall-time p80 above the tier's caps, escalates first.** Alternatives: gating only ungated T1 runs, which lets an auto-approved T2 gate, a timeout default or a hook start a run that cannot fit; naming the blocking verdicts, which lets a verdict added later pass; no D8 trigger, which leaves D8's "estimate over cap" without an input.
54. **The unit of history for summed quantities is the step instance, right-censored at what it consumed when it ended in a timeout or `CapExceeded`; p50 and p80 are Kaplan-Meier quantiles in exact fractions, and `n` counts runs.** Alternatives: successful attempts only, which miss the retries that the caps count and drop the instances the cap stopped, so p80 falls where the cap binds; Hyndman and Fan's type 7, which interpolates and has no form for censored data; every failed instance as censored, which mixes code errors with the cap; `n` as attempts, which counts a retried run twice.
55. **Run totals come from the ETA's Monte Carlo draws: concurrency peaks for memory, cores, GPU and scratch, the run ETA for wall time, and the draws' quantiles for sums; the peak of the kernels' profile memory is compared with `B`.** Alternatives: sums of step quantiles, which do not add, and a sum of p50s understates a skewed total's median; the sum over all of a run's kernels, which overstates kernels used one after another.
56. **A step's residue is summed per execute, and its start memory counts the residues of every step on its kernel that is not its descendant.** Alternatives: the next execute after the step's last one, which charges a step with the cells of steps that share its kernel at once; the order of one schedule, which a draw can change.
57. **For a step whose measured parallelism exceeds 1.5, memory history is taken per `cpus`; exact replay is also bounded by the CPU and GPU models.** Alternatives: one pooled maximum, which cannot follow a worker pool sized from the CPU quota; the profile as a key atom, which splits every step's history; skipping D5's retry when the next profile cannot fit, which the tool cannot tell from the failed attempt alone (its OOM gives only a lower bound) and D5 does not provide; the same profile and host for carry-over, which reuses a recorded output and recomputes nothing.
58. **A larger start profile or an offload target is chosen on the plan gate, recorded in `gate.decided` and applied as a placement outside the digest.** Alternatives: an owner plan edit, which has no IR field to change; M3a's `StartStep.larger_profile`, a one-step bump for OOM retries; an IR field, which would bring history into the digest (decision 1).
59. **The ETA's Monte Carlo models each kernel as a capacity-1 resource for its steps' kernel time.** Alternatives: kernel waits left in learned durations, which decision 30 rejects; nothing, which under-predicts runs whose concurrent steps share a kernel.
60. **Exa spend is estimated from `exa_usd`, a ledger kind M6-5 adds, and without history as "up to" a dated catalogue figure per ARGUS run.** Alternatives: no money for research steps; a price written into this text.
61. **A memory need without history only advises: it is labelled "rough", and inputs larger than the start profile add an advisory and the `start_profile` option, never a blocking verdict.** Alternatives: a `k × input bytes` rule on the ladder, which turns an uncalibrated guess into blocking verdicts and plan gates; no advisory, which shows a plain `fits` for a `small` step that reads a 6 GiB input.
62. **Caps are checked beside placement, on every step and on the run's ledger caps: a p80 above its cap, or shown as "more than", is `over_cap(kind, p80, cap)`, which ranks just above `needs_larger_vm` and is shown with the step's placement verdict.** Alternatives: leaving caps to the ledger, which stops a step only once it has spent its cap; a rung of the first-match ladder, where `needs_offload` would hide a cap that binds on every host; the account's daily and monthly caps, which depend on other runs' spend at each reservation; the run's `wall_s`, which D8's trigger already reads.
63. **A wait is `fits_after_queueing` only when DS Agents' own kernels can make the room, read from health's new `room_max_bytes`; otherwise it is `blocked_by_host(host_commit, short_bytes)`, or `unknown(host)` for `host_unknown`, and a create queued 10 min on either reason sends one owner notice.** Alternatives: `fits_after_queueing` for every wait, a promise DS Agents cannot keep; the estimator computing `H - F` itself, which re-implements admission and needs F, which health does not carry; the card note alone, which notifies no one; a `gpu` member of `room_reason`, while `room_bytes` is memory and a busy GPU is a slot wait.
64. **Disk is checked per run and per drive role, minus every other unfinished run's estimate counted in full, and `docker_image`'s free space is the smaller of its drive's and the Docker data filesystem's (`vm_disk_free_bytes`).** Alternatives: per step, which misses outputs that accumulate over a run; only the part of other runs' estimates not yet written, which needs each run's written bytes per role; offload for a shortfall in artifacts or published copies, which Stage 1 copies back to the PC; the drive alone, while that filesystem has a maximum size of its own.
65. **The benefit test uses sandbox time (`duration_ms`), judges saturation only on executes with the new `cpu_contended` false, and counts both transfers and the target's `setup_s`; Compute USD also counts the idle tail before release.** Alternatives: the ETA's wall p80, whose LLM time no vCPU shortens; every execute, where three kernels on 6 CPUs hide saturation; rebuilding contention from `measured_at`, a commit time that misses lost calls; a fixed setup time, which no source gives.
66. **While `sandboxd` runs with `off`, `B_max` is at most B, so `raise_wsl_cap` is offered only while the commit term is in force, for a cap within ADR-0006's check, and the owner applies it while no run is active.** Alternatives: a catalogue key for the cut line's cap, a second owner-entered copy of §1.3 i's figure; ADR-0006's `cap_max` alone, which can break the commit condition that guards Windows while the term is off; the option without its `wsl --shutdown`, which stops every run. *Amended 2026-11-09: on Docker Desktop `off` runs no kernel, so this applies only if a later ADR reinstates it there (Amendment A2).*
67. **When no profile reaches the memory need, `p` is `large` after a success in `large`, with the short headroom said, and otherwise the step is `insufficient(no_profile)`.** Alternatives: leaving `p` undefined; `needs_offload`, whose kernel gets the same profile memory; a lower headroom for such steps, applied silently.
68. **The GPU check reads health: a device that passed its known-answer test, its `vram_total_bytes` and `compute_cap`, against the image's `cc_min`, the highest minimum compute capability over the image's CUDA libraries.** Alternatives: this PC's values in the rule (6.1, 7 GiB, torch 2.14.1 cu126), which change and miss RAPIDS and CUDA 13 wheels; free VRAM, which a local model or another kernel frees later; the PC's GPU facts as catalogue inputs, a second copy of the snapshot.
69. **`step.queued` carries `reason`: the first of an acquisition's three checks that failed when the wait began, in the order the driver makes them, the run's own `max_parallel_steps`, its `per_class[resource]`, then a free slot of the class (`global_slot`). One event per wait, none when the binding check changes, and the card keeps one chip, `queued`.** The run's own counts come first, so an attempt never holds a global slot while its own run's count stops it. Alternatives: no field, where M8 cannot tell a wait that more global slots would shorten from one that only the run's own cap ends; a separate kind for a wait on the run's own cap, which needs a second opening event in decision 26's rule and a second fold row, and opens twice when a wait's binding check moves from one cap to the other; a distinct chip, which edits M2a's closed fold for a difference the card need not show; a new `step.queued` when the binding check changes, which breaks once per wait; the global slot first, which holds a slot another run could use while the attempt waits on its own run.
70. **Stage 2 adds no lease reaper. The orchestrator, its reaper and the provider credentials stay on the PC (D19), so Hetzner and Azure leases stay manual until the Stage-2 ADR (M10-5) places a reaper whose environment holds no credential that can create a server.** Alternatives: a reaper on the VPS from Stage 2, which puts provider credentials on the internet-facing host against §6.5, and with Hetzner's Read & Write tokens one that can create servers and delete the VPS; counting such a reaper as the end that decision 20 requires, while the provider does not run it.
71. **A `marketplace` target is told apart by `kind`, with no new `trust` value. Its gates name the operator and state that the operator can technically read every file copied.** Alternatives: a `partner` trust value, which the sizing rule must then either admit, so that it only repeats `kind`, or exclude, which drops vast.ai silently; requiring a per-project mark for it, which reverses the per-lease gate as the opt-in and is put to the owner instead.
72. **Data leaves the PC only under an approved `approve_l3` gate for that run and target whose list holds the artifact's sha256. A `manual` target gets a transfer gate per run, an artifact on no list opens a new gate, and every transfer also reads the project's current `data_policy`.** Alternatives: the lease gate alone, which leaves `manual` targets and artifacts created after the gate unlisted, and lets a hook's later run (D22) copy again unasked; a new gate for every placement, which asks again for artifacts already approved; refusing a sha256 that a `local_only` or `redacted` project also holds, which blocks shared public reference data, while identical bytes in a `cloud_ok` project were put there by the owner; the run's copy of the policy alone, which keeps copying after the owner tightens the project.
73. **The sizing rule admits only dedicated vCPUs and the kernel images' architecture, recorded as `cpu` and `arch`.** Alternatives: no such test, under which Hetzner CPX52 (12 shared vCPU, 24 GB) beats CCX33 for `large` and an Arm type can be picked for x86-64 images; ranking shared types last, which still lets a burst baseline serve a CPU-saturated kernel.
74. **`disk_bytes` is the disk the target's `sandboxd` writes to; for a type with no local disk it is a volume of that size that the lease requests, priced apart, and such a target is priced only once both prices are entered.** Alternatives: leaving it undefined for m7i and D*s_v6, where the disk test cannot pass; folding the volume into `usd_per_hour`, a cost the owner may leave out; sizing the volume to each lease's need, which makes the gate's maximum USD vary per lease.
75. **A GPU's VRAM given only in GB, as in Azure's tables, is read as 10^9 bytes until `nvidia-smi` on the target replaces it.** Alternatives: reading it as GiB, which overstates (AWS's docs table gives the L4 22 GiB against its product page's 24 GB); leaving such GPUs unsized until measured, which drops Azure from the GPU row.
76. **vast.ai is a manual or BYO target only, until an ADR accepts an end for it.** Its create request takes no end, and its prepaid balance stops compute at zero but not storage, which bills below zero until the instance is destroyed, and its pages disagree on whether that happens. Alternatives: an automatic vast.ai lease while the balance is at most the approved maxima of the open leases, or at most one lease's maximum with nothing else on the account, which bounds compute but neither time nor storage; its in-instance `vastai destroy instance $CONTAINER_ID` as the end, a guest-run end like AWS's `shutdown`, which decision 20 does not accept.
77. **A price is an hourly rate in parts (`usd_per_hour`, `ip_usd_per_hour`, and `storage_usd_per_gib_hour` × `disk_bytes`), transfer prices in and out, and `setup_fee_usd`, entered in USD with VAT where charged and 0 for a charge the target does not have. The gate's maximum counts outputs at their p80, or at `disk_bytes` without history.** Alternatives: one all-in `usd_per_hour`, which the owner can enter without the address or the storage; currency, exchange-rate and tax fields, three more values for leases that v1 runs only on AWS, in USD; a billing-minimum field, while AWS's 60 s minimum lies below a lease's setup time and Hetzner's whole hour is its increment; output transfer left out of the maximum, which understates it; a cap on what is copied back, which would lose outputs.
78. **A compute reservation is keyed by its lease, or by its `manual` target and run, never by a step call, and `compute_usd`'s day and month scopes count every open compute reservation whatever its `ts`.** Alternatives: a reservation under the step's call, which M1-D29 releases while the lease still bills; splitting a lease's reservation and commit across the days it spans, which M1's rows, scoped by `ts`, cannot express; M1's `ts` rule, under which a lease reserved before 00:00 UTC is invisible to the next day's checks.
79. **A lease create is sent at most once and only within 10 min of its gate's decision; an ambiguous outcome is reconciled by the idempotency key and the tag together, never re-sent, and a resource found by tag alone goes to the owner.** Alternatives: plain `failed`, which the outbox takes again; re-sending under the same `ClientToken`, whose lifetime is unverified; adopting by tag alone, which at release deletes by filter; no freshness limit, which sends at wake a create approved before the PC slept, at a price and run state the owner did not see.
80. **A remote `sandboxd` listens only on a private path (a tailnet address, or an SSH tunnel the orchestrator opens), keeps the TRD's hardening list with `runsc`, and holds only the sha256 of its token: derived per lease by HMAC, or read from `.env` for a `manual` target (`token_env`).** Alternatives: TLS on a public port, which leaves one bearer token as the only control over cells, image builds and egress grants; a per-lease token stored in Postgres or the outbox, which the nightly dumps copy; a `manual` target's token in the catalogue, a secret in a tracked config file.
81. **Each provider credential is the narrowest its provider offers. On AWS, IAM conditions hold where IAM has keys and the adapter's validator holds where it has none, checked live with `DryRun`.** Alternatives: the instance-type, region and tag limits alone, which leave volume size, tenancy, AMI, instance roles and the tagging of existing resources open; denying every other action, `Describe` included, which stops reconciliation; live tests without `DryRun`, which spend money when a control fails.
82. **DS Agents books a `manual` target's use per run, from the run's first transfer to its last step there, into `compute_usd` against the caps, with `max_hours` per run; it bounds only its own use, never the machine's bill.** Alternatives: booking nothing, so a BYO worker escapes every cap; booking the machine's whole life, which needs a run for idle hours (`core.ledger.run_id` is NOT NULL); `max_hours` over the target's life, which ends BYO for every later run; one run at a time per target, a scheduling rule nothing else needs.
83. **Every `approve_l3` gate is owner-only in the database: a CHECK that its default is `reject` and that it is `approved` or `edited` only by `owner:<id>`, added by the offload milestone's migration.** Alternatives: a new kind `approve_lease` with `confirm_l4`'s CHECKs, which changes M1's frozen `GateKind` and V007's rule; code paths alone, where one auto-approval bug can spend money; a marker in the payload, which a bug can omit.
84. **The offload milestone is M10's work packages from M10-6 on.** Alternatives: a new milestone M11, which annotates D20's build order; leaving it unnamed, which gives §1.5, §5 and §6 no owner in the plan.
85. **Every execute that reached the kernel answers 200 and is journaled `ok`, `oom`, `lost` and `timeout` included; the tool raises its typed error only after the call has committed.** Alternatives: a 4xx or 5xx answer journaled `error`, which keeps no measurements, since an `error` row stores only `{type, message}` (M1 §9.2), and so loses the memory history of the attempts that failed; `retryable`, which re-issues the cell inside the same attempt instead of D5's one retry on a larger profile.
86. **The sandbox tool's `profile` argument defaults to `small`.** Alternatives: no default, so an agent that names no profile gets an error instead of a kernel; `medium`, which no WSL cap below 11 GB admits (§3); a default from history, which the tool cannot read (M8 offers `start_profile` on the plan gate instead, §1.1).
87. **Creating a lease is an L3 outbox action with its own owner-only `approve_l3` gate** (flagged for the owner, with §6.3). Alternative: D17's L2 for paid calls, listed at the plan gate within budget. L2 has no outbox, so a crash during the create could launch a second machine, and a plan gate can be approved automatically up to L2 (`GatePolicy`, M1), so money would be spent with no owner decision.
88. **A lease is released after `policy.idle_release_s` (600 s) idle, as well as at its deadline and at run end or cancel.** Alternatives: release at each step's end, which makes every later step of the run on that target create a new lease, with its own gate and setup time; release only at the deadline or the run's end, which bills the idle hours between steps; an idle value on each lease's gate, one more number for the owner to set where one catalogue key serves.
89. **Running kernels are never stopped because of host pressure; the commit term only holds back new kernels.** Alternatives: stopping running kernels when the headroom falls, which ends their cells `lost` and their attempts' work; pausing them, which keeps their memory and frees nothing.
90. **"VM" in the owner's request is read as this PC's WSL2 VM, and a rented cloud VM is covered as an offload target (§3 rule 3, §4)** (flagged for the owner). Alternatives: a cloud VM that runs DS Agents, judged as a `vps` or `cloud` catalogue target with its own `sandboxd` health, while at D19's Stage 2 such a VM runs no kernels unless the owner adds a `sandboxd` there as a `manual` target, which §4's sizing rule already judges; both readings at once, which this one already covers through rule 3 and §4, with `B_max` from another host's own health (§3).

## Follow-ups
- **Owner, at the daily slots:**
  - Accept §1 and §8, with §7's rows for M2b, M3b, M4a and M4b, at the next slot (2026-11-04, 20:00-21:00 local), or
    agree that M2b and M4a freeze without them, their fields then arriving as additive migrations (header).
  - Register the snapshot task with `/np` (the `schtasks` line that `dsa host snapshot --install` prints, §1.3 f) next to
    ADR-0006 step 6. While `sandboxd` runs with `off`, keep the WSL cap within §1.3 i's rule: 8 GB on 2026-11-03's
    readings. *Amended 2026-11-09: on Docker Desktop no kernel runs with `off` (Amendment A2).*
  - Confirm the readings of the header's Decides row: the request's "VM" (Context, decision 90); lease creation at L3 and release under D17 and SPEC §10 (§6.1, §6.3); the size bucket's MiB and run input bytes, and the T1 plan gate on a blocking verdict (§2); and §5's two (whether `cloud_ok`, the default for new projects, lets an approved gate copy full, unmasked inputs to an AWS, Azure or Hetzner machine; whether vast.ai Secure Cloud is admitted, with its gate's operator line alone or only in projects the owner marks).
  - Later: pick the offload provider, set the compute caps, enter prices with `as_of`, and set up the provider's account-level nets.
- **ADR-0006:**
  - Add the commit condition to its check: while `sandboxd` runs with `off`, the cap must also satisfy
    `cap <= H - F + V` at every reading, with H and V from the same reading (§1.3 i). That allows 8 GB on 2026-11-03's
    readings, below the 11 GB its rule gives for one `medium`. *Amended 2026-11-09: moot on Docker Desktop, where no
    kernel runs with `off` (Amendment A2).*
  - Record that WSL reads GB as 2^30 bytes (§3), which settles its open unit question, and confirm it with one
    `MemTotal` reading at the new cap.
  - In owner step 4, record the Windows commit and `vmmemWSL` private bytes before and after the 4000 MiB allocation. This checks that the VM's memory is charged to Windows commit as `vmmemWSL` private bytes, as the guest touches it, and that V tracks it. The same step measures O, and every B in §3 is an upper bound until then.
  - Use the RAM Windows reports (15.96 GiB, Context) in its check, not the nominal 16: cap 11 then passes only if
    R ≤ 2.96. The catalogue's `pc.ram_bytes` holds the same figure (§2).
  - Its `large` follow-up is closed here.
- **M2b contract:** transcribe §1.2 and §8's M2b rows, and settle with the lead whether the orchestrator's probes name
  `host_snapshot` or that file passes to M4a (Consequences, Schedule). Tests:
  - a wait for a class slot appends both events, `step.queued` with `reason` `global_slot`, and the card goes `queued`,
    then `running`;
  - the worker is killed during a slot wait and the re-driven attempt finds a slot free: it appends `step.slot_acquired`, the card returns to `running`, and the wait ends at that event;
  - a re-driven attempt that must wait again appends no second `step.queued`, and one that held its slot before the crash appends nothing when it finds a slot free;
  - a gate-kind attempt, inserted `waiting_gate`, takes no slot and appends neither event;
  - a return from an in-step gate, with a test stub in place of M3-7's gate wait: with every slot of the class held,
    the attempt appends a second `step.queued`, then `step.slot_acquired`, and the card shows `waiting_gate`, `running`
    (restored by `gate.decided`), `queued` and `running`; with a slot free, it appends neither, and the card goes from
    `waiting_gate` back to `running`;
  - the ends of a wait (L-31): a cancel or a supersede ends it at `step.cancelled`; under a drain, a new start's wait
    and a return from a gate's wait end the attempt as `drained`, and a re-driven attempt's wait goes on until it takes
    its slot; under `paused` the wait goes on and appends nothing.
- **M3b contract (M3-7):** the run's own counts (L-31) append `step.queued` under §1.2's rule, with `reason`
  `max_parallel_steps` or `per_class`, checked before the class slot. Tests: an `interactive` attempt that returns from
  a gate while three `batch` attempts of its run hold slots waits with `max_parallel_steps`, although the `interactive`
  slot is free; with `per_class["batch"]` 2, a `batch` attempt that returns while two of the run's `batch` attempts hold
  slots waits with `per_class`, although a third `batch` slot is free. With M4a, name the degradation for a kernel
  recreated after its attempt's wait (§1.3 d). State which clock the step's `Budget.wall_s` stop reads (TRD, step
  runtime, item 5) and whether slot, admission and owner waits count in it, since a queued create waits at most that
  budget (§1.4). Name the events that bound a quota pause (L-41), which §1.2's execution time must then leave out like
  its other waits; until then a quota pause counts as execution.
- **M4a contract:**
  - Transcribe §1.3 and §8's M4a rows, and name the work packages that own the 0040-0044 migration,
    `dsa host snapshot`, the `host_snapshot` probe, the `dsa doctor` check and every service's memory limit in
    `compose.yaml`.
  - Give every compose service a memory limit, set generously, and record the limits in `compose.yaml` and the TRD
    (§1.3 d). Set the build reservation of §1.3 d from a measured `ds-py-ml` build.
  - Name, with M3b's contract, the degradation for a kernel stopped, restarted or lost during its attempt's wait and
    recreated when the attempt goes on (§1.3 d, L-31).
  - Hermetic tests:
    - the admission function, property-tested: it never admits above `room` and always names its reason; for any growth
      trace, 5 s sampling and a delivery lag shorter than the task's minute, the live containers' room to grow past
      their usage at the reading never exceeds H - F after an admission; N concurrent creates never leave K above B or
      that room above H - F; a live container with no memory limit stops admission while the term is on;
    - the cap parser against WSL's rule: `6GB`, `6G`, `6144MB` and a bare byte count parse; `6gb` and `1.5GB` do not;
    - the writer: run with `-I -S` and an empty `PYTHONPATH`, it writes a snapshot that passes the schema and imports
      only standard-library modules (`sys.stdlib_module_names`); a fake `nvidia-smi` that sleeps 60 s still leaves a
      snapshot written within 30 s, with `errors` naming it;
    - the snapshot parser against its golden fixture;
    - the sampler against a fake cgroup tree, including `mem_need_peak`, `mem_need_start` and each `oom_cause` from
      `memory.events`;
    - stats deltas through `httpx.MockTransport`, including the `_between` windows and a counter that goes backwards
      (null);
    - the response check, property-tested: for agent answers with 2^60, -1, null, strings, NaN and infinity in each
      measurement field, and NaN inside an `application/json` output, its result passes `jcs` and the frozen model and
      lists each replacement in `invalid`;
    - M4-8's red team against a fake agent: one that reports `mem_peak` above the kernel's limit gets null; one that
      reports a 1 ms cell that ran 10 s leaves `duration_ms` within 1 % of `sandboxd`'s wall time;
    - the startup refusal when `/info` gives `CgroupVersion` 1;
    - `cpu_contended` on a fake clock: overlapping executes in two kernels whose `cpus` sum above `NCPU` both get
      true, and the same executes one after the other get false; `room_max_bytes` equals the room computed with every
      kernel's share of K and `held` removed.
  - Live checks:
    - a memory bomb in `small` gives `oom`, `oom_killed`, `oom_cause` `limit` and `mem_peak` ≥ 0.9 × 4 GiB. This is
      M4-8's memory-bomb check in M4a; its `sandbox.oom` event is checked at M4b, whose tool is the only writer;
    - a cell that reads a 3 GiB file twice in `small` shows `mem_need_peak` below 1 GiB and no OOM;
    - a cell that kills the kernel agent gets `lost` and no `mem_peak` (M4-8);
    - the Engine API's `oom` event arrives for a child process's kill in a running kernel;
    - a CPU-bound cell's `cpu_s` falls within 10 % of wall time × busy cores;
    - a cell that leaves a thread burning CPU: the next execute's `cpu_s_between` shows it, and the reaper restarts
      the kernel within one pass;
    - a cell that writes 1 GiB to `/work` and returns at once shows `disk_write_bytes` within 10 % of 1 GiB;
    - the VM's `MemAvailable`, as `sandboxd` reads it, is recorded beside `room_bytes` at each admission;
    - a `large` request on this PC gets an immediate 409;
    - `vm_disk_free_bytes` agrees with `df` of Docker's data filesystem inside the VM;
    - a larger profile requested while another step's cell runs in the kernel raises its limits in place, and that cell completes;
    - after an in-place raise, `docker inspect` shows `MemorySwap` equal to `Memory`, and a cell that allocates the new
      limit plus 1 GiB is OOM-killed instead of swapping (M4-8);
    - the snapshot is seen fresh within 2 min, goes stale 180 s after the task stops, and a create then queues with
      `host_unknown`; the orchestrator then appends `service.degraded {service: host_snapshot, reason: stale}`, and
      `service.recovered` once the task runs again; *amended 2026-11-09: it enqueues an owner notice for each change
      instead, and appends no event (Amendment A1)*;
    - each new snapshot is first seen within 10 s of its write, well before the next one (the window of `s_c`, §1.3 d);
    - with the owner signed out, the snapshot stays fresh (`/np`); record whether creating the task needed an elevated
      prompt; *amended 2026-11-10 (M4a Revision 15): the owner runs the task only while signed in (`/it`), so while signed
      out the snapshot goes stale and a create queues `host_unknown`; running kernels continue. The snapshot reads the WSL
      and kernel versions from `%ProgramFiles%\WSL` instead of running `wsl --version`*;
    - the cgroup files are readable in a hardened kernel;
    - the latency of the two stats calls is recorded.
- **M4b contract:** transcribe §1.4 and §8's M4b rows, and state whether an attempt's start resets the kernel's namespace (§2, a kernel's memory). Set the tool's HTTP read timeout so that it covers `sandboxd`'s per-kernel queue wait as well as `t` (§1.3 b): a read timeout while the execute still waits would commit the whole reservation as an answer lost (§1.4), although `sandboxd` then drops the queued cell. Hermetic tests on `FakeSubstrate`: a row's `input_bytes` equals the sum of the `size_bytes` of the inputs the task was launched with, and its `inputs` are sorted; a re-driven `ok` execute returns its recorded response with no hook call and no `JournalDivergence`; a kill during phase (b) re-issues the same request with the prior reservation released; a connect error releases the reservation; a resumed attempt whose queued create is admitted at once appends `sandbox.kernel_started`; a create still queued when the step's `wall_s` runs out ends with the wall-time stop and `on_exhausted`; a create queued 10 min with `host_commit` enqueues one owner notice, and its re-driven attempt enqueues none; an OOM retry requests at least its floor, and a `vm` kill retries on the same profile; an execute after a resume records the same `inputs` and `input_bytes` as before the crash; `cpu_s_between` that another run left is not charged and appends `sandbox.cpu_unattributed`. A property test, `tests/sandbox/test_measurement_never_fails_commit.py`: for the agent answers of M4a's response-check test, `durable_call` returns `ok`, exactly one row is written, the ledger is committed, and a second invocation returns the recorded response without re-issuing the cell.
- **M6-5:** add the ledger kind `exa_usd` (§1.5).
- **M8:** §§2-4; the determinism test, which recomputes the estimate from the record's values; execution time for an attempt with two slot waits and a gate wait between them (§1.2); the Kaplan-Meier golden fixture; golden estimates for every verdict of §3, `over_cap`, `blocked_by_host`, `needs_disk` and `insufficient(no_profile)` included; `size_bucket` at its edges and its `?` cases; how the plan gate's `choose` options map to per-step placements; the display line and its fold row; `v_sandbox`; M4-8's case of a cell whose child is OOM-killed: the next plan gate shows the escalation as "from 1 run", naming that run; a `marketplace` target is labelled with its operator, and a target with shared vCPUs or another `arch` never meets §4's sizing rule; the catalogue's JSON Schema rejects any key that matches M1's `SECRET_NAME` (§4); a plan gate that offers a `manual` target carries the line "still billing; not bounded by DS Agents" (§6.7).
- **M9-3:**
  - Size `gpu`. The recommendation is `medium` + 1 GPU: GPU 1, selected with `CUDA_VISIBLE_DEVICES`, because WSL2 cannot
    give a container a single GPU.
  - Run a known-answer test on each GPU when `sandboxd` starts, and do not use a device that fails. Find the cause of
    GPU 0's wrong results with a burn-in.
  - Add `gpu_mem_peak`, choosing where it comes from (§1.5), the image's `cc_min` (§3, rule 2), and health's
    `gpus[].kat_ok` and `gpus[].kat_at` (§1.5). Decide how `gpu` admission treats VRAM that a local model holds (§3,
    GPU).
  - Re-decide the `gpu` slot during waits with ADR-0001 item 9's amendment: a `gpu` attempt that waits releases its
    slot while its kernel keeps the device (§1.4).
  - Pin torch 2.14.1 from the cu126 index and check that `torch.cuda.get_arch_list()` contains `sm_60`.
  - Keep the driver on R580.
- **Offload milestone (M10-6 onward, §7):**
  - its contract (`core.compute_leases`, `compute_usd`, the caps and their reservation keys (§6.2), the outbox kinds and the 10 min within which an approved create is sent (§6.1), the placement field and its refusals, the per-execute host and its CPU and GPU models (§1.1), remote `sandboxd` bootstrap on a private path (§6.5), the token variables, the `approve_l3` CHECK, transfers and their side-effect level, §5's transfer gates, the booking of `manual` targets and the interval of their idle notice (§6.7), one provider adapter);
  - hermetic tests:
    - a `manual` target with no transfer gate is refused; an artifact created after a gate opens a new
      gate and is not copied; a project switched to `local_only` mid-run has its next transfer refused; every gate
      states that rows are copied unmasked, and a `marketplace` target's gate names the operator and carries the operator
      line (§5);
    - a catalogue with a `manual` target at `https://203.0.113.5:8791` is refused with `target_not_private`; a log line
      that echoes a `manual` target's request has its `DSA_TARGET_<ID>_TOKEN` redacted;
    - a lease create with a fake `DSA_LEASE_TOKEN_KEY`: the derived token appears in no outbox payload, gate payload,
      journal body or captured log record, and a fake remote `sandboxd` accepts it and refuses any other;
    - approving an `approve_l3` gate with `decided_by` `auto:policy` violates the CHECK;
    - the fake provider times out after creating: the row becomes `unknown`, reconciliation by client token and tag
      adopts the instance, and the reaper later releases it. With nothing found, the row is settled dead and
      `outbox_take` never returns it. A tagged instance with another client token is not adopted, a `confirm_l4` gate
      opens, and no terminate call is made;
    - a create more than 10 min after its decision, or one whose run was cancelled while it was pending, is settled dead
      with no provider call;
    - `PgLedger`: an attempt that ends while its lease is open leaves the reservation open; the open lease counts in the
      next day's used amount; with a compute day or month cap of 0 no lease gate opens and the fake provider is not
      called; hours clamped below one billing increment plus `setup_s` are refused before the provider call;
    - the maximum USD includes the address, the storage and both transfer directions; the adapter's validator refuses a
      create with a block device that lacks `DeleteOnTermination`, a separately created volume or an Elastic IP;
    - a run on a `manual` target books its elapsed billing units, flagged `estimated`, and gets no further step there
      once `max_hours` or a cap is reached;
  - live checks:
    - from outside the private path, `sandboxd`'s port on a host's public IPv4 and IPv6 is refused or filtered, and the
      remote host reaches neither the PC's tailnet services nor Postgres;
    - from a remote kernel cell (M4-8's suite): `GET http://169.254.169.254/` fails, `GET https://example.com` fails
      without a grant, the environment holds only `KERNEL_TOKEN`, `DSA_SEED`, `HTTPS_PROXY` and standard variables, and
      the Docker socket is unreachable;
    - with the production AWS credential and `DryRun=true`: `RunInstances` with a 2 TiB volume, `RunInstances` with an
      instance profile, and `CreateTags` on an untagged instance each return `UnauthorizedOperation`;
  - before vast.ai serves GPU steps (§7): a dated offer search with the Secure Cloud and VM filters, listing each GPU
    model that §4's sizing rule would accept, with its VRAM and compute capability;
  - re-verify the provider facts in the catalogue, `cpu`, `arch` and `disk` included.
- **M10-5 (the Stage-2 ADR):** where a lease reaper runs, with what credential, and the amendments that needs (§4); its
  acceptance includes that the VPS environment holds no credential that can create a server. Also whether `local_only`
  text may sit in a VPS Postgres (§4).
- **Lead:**
  - Set SCHEDULE's M4a gate to "ADR-0008 §1 and §8 accepted" (or the owner's agreement to freeze without them,
    Risks), and add §1.3 i's cut line to SCHEDULE's basic-version cut lines. *Amended 2026-11-09: the cut line is withdrawn for kernels on Docker Desktop (Amendment A2).*
  - Hand over `cards.py` with its test and golden to M2b; `config.py`, `health/probes.py` and `health/doctor.py` to
    M4a; and, under the cut line, `sandboxd/admission.py` to M4b. Settle with M2b's contract who adds `host_snapshot`
    to the orchestrator's probes (Consequences, Schedule). *Amended 2026-11-09: the cut-line handover of `admission.py` is withdrawn for kernels on Docker Desktop (Amendment A2).*
  - Make the Implementation plan edits of Consequences, the offload work packages (M10-6 onward, §7, decision 84)
    among them.
  - Add this ADR's owner-free decisions to `docs/notes/DECISIONS.md` if that register is to carry them.
- **On acceptance** (Consequences): M2b, M3b, M4a and M4b make §1's TRD edits in their contracts and their Close doc
  sync, and M4a adds §1.3 h's variables to `var/env.example.proposed`. The lead makes the rest, outside the sections of
  open pieces: the TRD edits of §§2-6 once they are accepted, the CONSENSUS annotations, `TELEGRAM_PC_LINK.md` §2 and
  §9, and SPEC §10.

**Not verified**, each with the check that settles it:
- that the VM's memory is charged to Windows commit as `vmmemWSL` private bytes and grows as the guest touches it
  (ADR-0006 step 4, with the readings of Follow-ups);
- that the cgroup files are readable in a hardened kernel (M4a live check);
- the latency of Docker's one-shot stats on this PC, per execute and for the 5 s samples of every live container (M4a);
- that `os.statvfs` on `sandboxd`'s root reports Docker's data filesystem, which `vm_disk_free_bytes` needs (M4a live
  check); *amended 2026-11-09: the reading is of `/srv/dsa/projects` instead, which M4a A10 checks (Amendment A6);*
- that an atomically replaced file under a directory bind mount is seen within 10 s of its write, before the next
  write, which the window of `s_c` needs (M4a live check);
- growth outside containers (dockerd, BuildKit, the `docker-desktop` distribution), measured as rises in V that the
  containers' usage does not explain, which F must cover (M4a live checks, then the snapshot log);
- whether `schtasks /create /np` needs an elevated prompt for this owner, and that such a task reads every source at
  the sign-in screen (M4a live check);
- that `ContainerUpdate` raises a running kernel's memory and CPU limits without stopping its cell (M4a live check);
- that the Engine API's `oom` event fires once per OOM kill in a running kernel's cgroup, for a child process and for
  a VM-wide kill (M4a live check);
- that kernel cgroups have the io controller under Docker Desktop and that the `dsa_projects` volume's ext4 charges
  writeback to them (M4a live check);
- the measurement fields under `runsc` (gVisor), which the VPS and every remote host use (Stage 2, offload
  milestone), and `runsc` with a GPU on a lease or BYO host;
- that torch 2.14.1 cu126 runs on these GPUs: its build list carries `sm_60`, but it was not run (M9-3);
- the cause of GPU 0's wrong results (M9-3);
- whether vast.ai's Secure Cloud and VM filters both match any offers that pass §4's sizing rule (a dated offer search); whether it destroys zero-balance instances, since its billing guide and billing FAQ disagree (a live check on a small balance), and its grace-period length; that its create request takes no end, which rests on missing documentation; and whether its VM instances also get `CONTAINER_API_KEY`, and what that key may do, since its scope is undocumented (offload milestone);
- which certification bar vast.ai Secure Cloud applies, since its pages state four (Context): vast.ai's Datacenter Hosting Agreement or a written answer from vast.ai, before the owner admits it (§5);
- an end that AWS itself enforces: a fleet expiry or a provider-side schedule, and, under the strict L4 reading, a
  provider-side stop (§6.3) (offload milestone);
- how long an AWS `ClientToken` stays valid;
- the IAM condition keys of §6.5 (`ec2:MetadataHttpTokens`, `ec2:MetadataHttpPutResponseHopLimit`,
  `ec2:CreateAction`), and which rules IAM cannot express, such as `DeleteOnTermination` and extra volumes, which the
  adapter's validator then enforces (offload milestone);
- that the orchestrator's container reaches a tailnet address through the PC's Tailscale, and the shortest expiry a
  Tailscale join key can have: its console offers 1 to 90 days, and no API minimum was found (offload milestone live
  check);
- whether Hetzner's shared plans can be ordered for Stage 2: on 2026-11-03 every CX and CAX plan carried a "not
  available" badge, which may not reflect stock (M10-5).

## Amendment 2026-11-09 (M4, L-73)

Made by the lead, without the owner and without an `adr-panel` (owner review open). The M4 contracts list these changes
(`docs/contracts/M4b.md` §14; `docs/contracts/M4a.md` §2, §3.4, §8, M4a-D3 and M4a-D14). Each one is stricter than the
accepted §1 text, adds to it, or (A6) corrects which path a value is read from. No CONSENSUS decision changes: D3's resource gates, D5's admission control and D17's sole
Docker client and data policy are read exactly as before. The original text stays in place above, and each superseded
passage carries a one-line marker that points here. A1 to A6 are this amendment's items; A3 was withdrawn the same day.

**A1. Row 31 and §1.3 f "Made visible": the `host_snapshot` probe appends no event.**
- *What changes.* The probe stays as written: it is in the orchestrator's heartbeat `detail.probes`, reads `host_state`
  and `host_age_s` from `sandboxd`'s `GET /v1/health` and never the snapshot file, is ok while `host_state` is `fresh`,
  and its detail carries `host_state` and `host_age_s`. When `sandboxd` does not answer, the probe is not ok and its
  `host_state` is `unknown`, a member of the probe's detail only (M4a §8). `/status` lists it, and `dsa doctor`
  keeps its `host_snapshot` check. What goes is the append of `service.degraded {service: host_snapshot, reason}` and
  `service.recovered`. In their place, the orchestrator's heartbeat loop compares each heartbeat's `host_snapshot` probe
  with the previous heartbeat's `detail.probes`. When the state changes to anything other than `fresh`, or back to
  `fresh`, the loop enqueues one owner notice with `enqueue_tg`. The notice's outbox row has a null `run_id`, and its
  dedupe key is `host_snapshot:<state>:<beat_at>`, where `beat_at` is the database time of the heartbeat that saw the
  change (M4a §8). The probes stay synchronous and database-free. The current state is kept in `core.heartbeats.detail`,
  and each change in its notice's outbox row (`core.outbox.run_id` is nullable, `0001_core_tables.sql`), not in
  `core.events`. "Compares with the latest such event, so a restart neither repeats nor forgets
  one" now reads: compares with the previous heartbeat's stored `detail.probes`. For a process's first beat, the
  previous heartbeat is the freshest `core.heartbeats` row of service `orchestrator`, of any instance, read once before
  that beat (the order of `health/status.py`'s `_FRESHEST`); no such row, or one without the probe, counts as `fresh`.
  After that, the previous heartbeat is the process's own last one. The instance is `<hostname>:<pid>`
  (`health/heartbeats.py`), so a restarted orchestrator can start a new row, and the freshest row of any instance is what
  keeps a restart from repeating or forgetting a change. `service.recovered` keeps its run-event meaning: M4a W0a gives
  M1's kind a model, and no M4 package emits it.
- *Why.* `core.events.run_id` is `text NOT NULL REFERENCES core.runs (id)` (`0001_core_tables.sql`; no later migration
  alters it), and a host state belongs to no run. The original text could not be built as written.
- *No guarantee weakens.* The state change is still named (the probe and its `host_state`), recorded (the heartbeat row),
  and shown to the owner (`/status` and a Telegram notice through the outbox). Every run the state affects still carries
  its own event: a create that waits appends `sandbox.queued` with reason `host_unknown` and the card shows it (§1.4),
  and after 10 min M4b's owner notice follows. Admission still fails closed on a stale or absent snapshot (§1.3 f).

**A2. §1.3 f "Fail closed" and §1.3 i: `DSA_HOST_SNAPSHOT=off` is withdrawn for kernels on a Docker Desktop engine.**
- *What changes.* On a Docker Desktop engine, `off` no longer skips the commit term. It sets `host_unpatched`: every
  create and execute answers `409 host_unpatched`, every kernel of the stack is stopped (an execute in flight answers
  `lost`), and `sandboxd` logs it (M4a-D14, M4a §3.4). `off` stays the named mode for a Linux host (a VPS or a lease)
  whose budget comes from its own memory. M4a refuses every non-Desktop engine until the VPS milestone defines that
  host's gate, so `off` takes effect only from that milestone on. Consequences for the original text:
  - §1.3 f's "for the cut line (i), or while the owner has not registered the task" no longer applies on Docker Desktop.
    No kernel runs on this PC until the snapshot task is registered and its readings pass M4a-D14 b (M4a §12 runs A3
    before A1). A dead snapshot task is fixed, not set `off` (Consequences, "a dead snapshot task").
  - §1.3 i's cut line, under which the commit term moves to M4b or to after 11-08 and `sandboxd` runs with `off`, is
    withdrawn for kernels on Docker Desktop. The commit term ships with the first kernel that runs on this PC. The
    snapshot writer stays in M4a, as before.
  - On this PC the commit term is never off while kernels run, so the WSL cap is never the only guard of the commit
    charge. §1.3 i's cap rule for that case, and the Schedule and Follow-ups lines that depend on it ("while `sandboxd`
    runs with `off`"), apply only if a later ADR reinstates `off` on Docker Desktop.
  - The basic version is unaffected: it shipped the T0 path, which runs no kernel (DECISIONS L-63).
- *Why.* M4a-D14 b corroborates the owner's `DSA_WSL_VERIFIED` at run time with the snapshot's `wsl_version` (A4), so
  that the host gate for Docker Desktop 4.98.0's AF_VSOCK fix, which requires WSL 3.0.3 or later, catches a downgrade.
  Under `off` there is no reading to check, so the gate cannot pass, and M4a-D14 fails closed.
- *No guarantee weakens.* This is stricter: fewer configurations run kernels, and none runs more than before.
  `DSA_HOST_SNAPSHOT` keeps its name, values and default (`required`) (§1.3 h, row 19).

**A3. Withdrawn the same day: the orchestrator does not mount the snapshot directory.**
- *What it said.* Compose would mount `runtime/host` read-only at `/srv/dsa/host` into the orchestrator as well as
  `sandboxd`, and the `host_snapshot` probe and A1's owner notices would read the file through that mount.
- *Why withdrawn.* The probe reads `host_state` and `host_age_s` from `sandboxd`'s health (§1.3 f, A1). Those states are
  defined on `sandboxd`'s monotonic clock with `sandboxd`'s own `DSA_HOST_SNAPSHOT` and `DSA_HOST_SNAPSHOT_FRESH_S`
  (M4a §9), and `taken_at` is host clock, for display and change detection only. An orchestrator reading the file would
  compute a second state that can disagree with admission's. A1 compares probe results, not file contents, so nothing
  in the orchestrator reads the file. Row 17's "directory mounted read-only into sandboxd only" and §1.3 f "Delivery"
  stand as written.

**A4. §1.3 f "Contract" and row 17: `HostSnapshot` gains `wsl_version` and `wsl_kernel_version`.**
- *What changes.* Two fields with defaults, both `str | None = None`:
  - `wsl_version` is the value of the `WSL version` line of `wsl --version`;
  - `wsl_kernel_version` is the value of the same command's `Kernel version` line, verbatim (for example `6.18.54.1-1`).

  The writer runs `subprocess.run(["wsl", "--version"], timeout=10)` in its own source thread, like `nvidia-smi`. It
  decodes UTF-16LE when the bytes hold NULs and UTF-8 otherwise. When the command fails, misses its deadline or does not
  parse, both fields are null and `wsl` is named in `errors` (M4a §8). The writer still uses the standard library only,
  and the 30 s watchdog still bounds it. The schema stays `host_snapshot.v1` (`schema_v: 1`) with a golden fixture.
  Readers are `sandboxd`'s host corroboration (M4a §3.4), which `GET /v1/health` echoes (M4a §7). `dsa doctor`'s `wsl`
  check reads `wsl --version` on the host directly, not the snapshot (M4a §8).
- *Why.* M4a-D14 b needs the installed WSL version to corroborate `DSA_WSL_VERIFIED`. It also needs the kernel that the
  installed package ships, to compare against `/info` `KernelVersion`, the kernel the running VM booted.
- *No guarantee weakens.* The change is additive: a field with a default is what every frozen contract allows a later
  piece to add (M1 and M4a, header). A null reading is not evidence of a downgrade. A create then queues with
  `host_unknown` and running kernels continue (M4a §3.4), which is §1.3 f's fail-closed rule.

**A5. §1.3 d (admission), §1.4 and rows 14 and 15: `project_busy` joins `queue_reason` and `sandbox.queued`'s
`reason`.**
- *What changes.* The `202 queued {reason}` members become `sandbox_budget | host_commit | host_unknown | gpu |
  project_busy`, and so do `sandbox.queued`'s `reason` members. A project has at most one live kernel container
  (M4a-D3). A create for another (language, image digest) of the same project answers `202` with `project_busy` while
  the live kernel has an execute queued or running. Such an entry is polled like any queued create, sits outside
  M4a-D8's FIFO, never holds its head, and is dropped at `DSA_SANDBOX_QUEUE_POLL_TTL_S`. Once the live kernel has no
  execute, `sandboxd` stops and removes it under the admission lock, and the create joins the FIFO, decided by the
  unchanged rule (M4a §3.4). No term of the admission rule changes. `room_reason` keeps its members, since
  `project_busy` is not a memory term. M4b's 10 min owner notice still fires only for `host_commit` and `host_unknown`
  (M4b §5.2): a `project_busy` wait ends when DS Agents' own execute ends.
- *Why.* One session per container and one container per project keep §1.3 b's measurements exact: `mem_need_start`,
  `oom_killed` and `oom_cause` are read from the container's cgroup, and `kernel_seq` counts executes since the kernel's
  process last started. They also leave `/work` with one writer container at a time (M4a-D3).
- *No guarantee weakens.* An enum member is an addition the frozen contracts allow. The wait is recorded like every
  admission wait, as a `sandbox.queued`/`sandbox.kernel_started` pair (§1.4), so §1.2's execution time still leaves it
  out. The stopped kernel is a cache (D5), and its recreation is M4b's named `kernel_recreated` degradation.

**A6. §1.3 e: `vm_disk_free_bytes` is read from the projects-volume mount.**
- *What changes.* `vm_disk_free_bytes` comes from `os.statvfs` (`f_bavail × f_frsize`) of `sandboxd`'s mount of the
  projects volume, `/srv/dsa/projects`, not of `sandboxd`'s own root. The local volume driver keeps that volume under
  Docker's data root, the filesystem the field describes. M4a's inode floor (M4a-D17) reads `f_favail` and `f_files`
  from the same call (M4a §3.4).
- *Why.* M4-12 runs `sandboxd` with a `read_only` root, and what overlayfs reports for that root is unverified
  (Follow-ups, Not verified: "that `os.statvfs` on `sandboxd`'s root reports Docker's data filesystem"). The volume
  mount is a directory on the data filesystem itself.
- *No guarantee weakens.* The field's name, type, null-on-failure rule and meaning are unchanged; only the path read
  changes. M4a A10 checks both readings live against `df` and `df -i` of the filesystem that holds Docker's data root in
  the VM, and the floor fails closed as before (M4a §3.4).

### A7. §1.3 c: the table CHECK is named (2026-11-09, W0a)

- *What changes.* §1.3 c's table-level `CHECK ((oom_cause IS NULL) = (NOT oom_killed))` is now
  `CONSTRAINT sandbox_executions_oom_cause_iff_killed CHECK (...)`; the predicate is unchanged.
- *Why.* M1's DDL rule (`tests/db/test_ddl_behaviour.py`: every multi-column CHECK carries its own name) refused the
  generated name `sandbox_executions_check`, so the verbatim copy turned the default suite red.
- *No guarantee weakens.* The same rows are admitted and refused; only the constraint's name is fixed.
