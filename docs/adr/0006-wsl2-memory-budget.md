# ADR-0006: WSL2 memory budget

| | |
|---|---|
| Status | **Accepted 2026-11-05.** Steps 1-6 run by the lead on the owner's request (DECISIONS L-53): cap `memory=11GB`, budget `DSA_SANDBOX_MEM_BUDGET_GB=8`; see Result |
| Date | 2026-11-02 |
| Decides | CONSENSUS §6 open measurement (WSL2 memory budget with Noetrix running) |

## Context
Spike: `docs/notes/M0-spikes/0006-wsl-memory.md`. Data: `docs/notes/M0-spikes/0006-wsl_memory.json`.
The rows come from two sessions. The script keeps one host block per file and overwrites `measured_at` on each write.

| state | guest used MiB (`free -m`) | `vmmem` MiB | first committed | measured at |
|---|---|---|---|---|
| idle | 995 | 3552.8 | 963c423 | 2026-11-01T18:42:08Z (`measured_at` in 963c423) |
| postgres | 1251 | 1548.9 | 7f60852 | 2026-11-02T01:00:52Z (`measured_at` in 7f60852) |
| noetrix | 1227 | 2043.0 | 7f60852 | 2026-11-02T01:00:52Z (`measured_at` in 7f60852) |

Repro: `git show 963c423:docs/notes/M0-spikes/0006-wsl_memory.json`. 7f60852 left the idle entry unchanged.
The 16 GB host with 2.3 GB free (commit 7f60852 message) applies to the postgres and noetrix rows only. Free memory
for the idle session is not recorded.

Units: `free -m` reports MiB. The script reads `vmmem` as `WorkingSet64 / 1MB` in PowerShell, which is also MiB
(`scripts/spikes/wsl_memory.py:12`). This ADR uses MiB and GiB (1 GiB = 1024 MiB) throughout.

- Noetrix runs natively on Windows (query API about 2.6 GB private memory, commit 7f60852 message). It is not in the VM.
  The "noetrix" row therefore shows the VM next to a running Noetrix, not Noetrix inside the VM.
- The postgres row also had a bake-off runner and FreeLLMAPI running (same message). The load is confounded.
- Cross-session deltas (idle is from another session, about 6 h earlier): guest use is 256 MiB higher with postgres
  (1251 - 995) and 232 MiB higher in the noetrix state (1227 - 995). These are not same-session growth figures.
- `vmmem` is not monotone: 3552.8, then 1548.9, then 2043.0. It does not track guest use (ratio `vmmem` / guest used:
  3.6, 1.2, 1.7; the idle ratio is from the other session). Why is not shown by the evidence. The script reads only
  the `WorkingSet64` of `vmmem*`, and the JSON does not separate cache from used memory. A reclaimable-cache effect is
  a guess, not a finding.
- No sandbox kernel was running in any state. TRD kernel profiles are `medium` 8 GB and `large` 16 GB (TRD, kernel
  profiles table). This ADR takes them as `docker --memory 8g` / `16g`. Docker parses `g` as 1024^3 bytes
  (`binaryMap` in `docker/go-units` `size.go`), so `medium` = 8 GiB. The TRD said ADR-0006 sets the budget with Noetrix's
  ~4.2 GB reserved (TRD, host settings; since the 2026-11-02 sync it says R is open) and sets `DSA_SANDBOX_MEM_BUDGET_GB`, the kernel admission budget (TRD,
  sandbox admission).
- The "about half of RAM" proposal came from `docs/debate/round2-fable.md:19` (attributed to Opus, with
  `autoMemoryReclaim=gradual`) and the `.wslconfig` row of `docs/TELEGRAM_PC_LINK.md` (since 2026-11-02 that row points
  here for the cap). CONSENSUS holds no cap value.

### Open input: the Noetrix reserve
The figure is not settled.

| Source | Noetrix memory |
|---|---|
| commit 7f60852 message (measured, private memory of the query API) | about 2.6 GB (Task Manager; taken as GiB) |
| `docs/debate/round2-fable.md:111` (D5, Q2) | 4.2 GB |
| `docs/debate/round2-fable.md:111` (D16, Q3) | about 3.3 GB |

That note says "one figure, measured at M0". The 2.6 GB figure is one reading of one process, not a peak. The rule below
takes the reserve as an input, `R` (GiB). Whether the rule passes depends on `R` (see Decision).

## Decision
No cap is chosen yet. The base services need little (guest used at most 1251 MiB). On the current numbers the rule
passes only if `R` is at most 3 GiB. It passes with the measured 2.6 and fails with 3.3 and 4.2. So the owner must
pick `R` before a cap is set. One sample per state, with `vmmem` 2003.9 MiB apart between idle and postgres
(3552.8 - 1548.9, cross-session), cannot support a `vmmem`-based figure.

Rule (units GiB, 1 GiB = 1024 MiB; `free -m` readings are MiB, so divide by 1024):

```
raw    = 8 + max(guest used)/1024 + 1           # 8 = medium profile (--memory 8g = 8 GiB), 1 = headroom
cap    = ceil(raw)                              # whole GB, rounded UP; the .wslconfig value
budget = floor(cap - max(guest used)/1024 - 1)  # whole GiB, rounded DOWN; = DSA_SANDBOX_MEM_BUDGET_GB
check  : 16 - cap - R >= 2                      # 16 = host RAM, 2 = floor for Windows
```

Why round the cap up to a whole GB: the Microsoft page's sample says memory "can be set as whole numbers using GB or
MB". It does not say whether `GB` is 1000^3 or 1024^3 bytes. Rounding up keeps the cap above `raw` either way:
11 GB read as 1000^3 bytes is 11e9 / 2^30 = 10.24 GiB, still above 10.22. Rounding down would put the cap below
8 GiB + guest use + headroom. The check uses the rounded cap as GiB, the worse case for Windows.

On the committed numbers, max guest used is 1251 MiB = 1251 / 1024 = 1.222 GiB:

| Step | Value |
|---|---|
| raw = 8 + 1.222 + 1 | 10.222 GiB |
| cap = ceil(10.222) | 11 (`memory=11GB`) |
| budget = floor(11 - 1.222 - 1) = floor(8.778) | 8 GiB (one `medium` kernel) |
| check with R = 4.2 (round2-fable.md:111; the TRD's figure until the 2026-11-02 sync): 16 - 11 - 4.2 | 0.8 GiB: FAILS the 2 GiB floor |
| check with R = 3.3 (round2-fable.md:111): 16 - 11 - 3.3 | 1.7 GiB: FAILS |
| check with R = 2.6 (commit 7f60852): 16 - 11 - 2.6 | 2.4 GiB: passes |
| largest R that passes: 16 - 11 - 2 | 3 GiB |

Note: guest used is a no-kernel reading. The true max with a kernel running is unmeasured (owner step 4), so
`cap` is a lower bound and the margins above are upper bounds.

Choices for the owner, now (not after owner step 4):
1. Measure Noetrix peak memory (owner step 3) and use that as `R`. If `R` is at most 3 GiB, the rule passes on current
   numbers.
2. If `R` stays above 3, drop the kernel profile to `small` (4 GiB): raw = 4 + 1.222 + 1 = 6.222, cap = 7,
   check = 16 - 7 - 4.2 = 4.8 GiB, passes. Budget = floor(7 - 1.222 - 1) = floor(4.778) = 4 GiB.
3. Or add RAM.

Evidence for a follow-up ADR, not decided here: a `large` kernel (16 GiB) cannot be admitted on a 16 GB host at all.
Admission control (`sandboxd` admits a kernel only if its profile's memory is free) must refuse it, or the profile
table must change. That is a TRD matter, not a CONSENSUS change.

## Consequences
TRD resource sizing stays provisional. `DSA_SANDBOX_MEM_BUDGET_GB` stays undefined until the owner sets it from the
rule. No CONSENSUS guarantee changes.

## Alternatives considered
| Option | Result |
|---|---|
| Keep the current cap (`memory=6GB`, see Owner steps) | Below the 11 the rule needs for one `medium` kernel; `vmmem` ranged 1548.9 to 3552.8 MiB with no kernel (two sessions); peak with a kernel unknown |
| Cap at half of RAM (8 GB) now | Taken from topic docs; below 11; not measured against a kernel; rejected until owner step 4 is done |
| Cap from the three states | Rejected: single samples, two sessions, confounded postgres row |

## Owner steps
Verified on 2026-11-02 against https://learn.microsoft.com/windows/wsl/wsl-config (page date 2026-10-16,
MicrosoftDocs/WSL commit 50342fc). The page says:
- `memory` is a `[wsl2]` key. Default: "50% of total memory on Windows". On this 16 GB host: 16 x 0.5 = 8 GB.
- `swap` is a `[wsl2]` key. Default: "25% of memory size on Windows rounded up to the nearest GB" (16 x 0.25 = 4 GB).
- `autoMemoryReclaim` is an `[experimental]` key, not `[wsl2]`. Values `disabled`, `gradual`, `dropCache`;
  default `dropCache`.
- Size values default to bytes; a unit can be appended, "e.g.: `8GB` or `512MB`". The sample file says memory "can be
  set as whole numbers using GB or MB". The page does not say whether GB is 1000^3 or 1024^3 bytes.
- Changes need the VM to stop: `wsl --shutdown` (the "8 second rule" section).

The default does not apply here. `C:\Users\<owner>\.wslconfig` already exists (file date 2026-10-13, read
2026-11-02; a host file, not committed). It holds `[wsl2]` `memory=6GB`, `swap=4GB`, `networkingMode=mirrored`.
So the committed readings (both sessions) most likely ran under a 6 GB cap. Owner: confirm with `wsl -e free -m`
("total" near 6000 MiB).

The postgres for every repeat is one pinned container, the same image as the committed reading:
`pgvector/pgvector:0.8.7-pg17@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8`
(`compose.yaml`, commit 963c423; the bake-off overlay reuses that `postgres` service). The committed row also had a
bake-off runner and FreeLLMAPI. The repeats drop them on purpose, and their rows replace the committed one.

The kernel-load image is pinned too:
`python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159`
(the local `python:3.12-slim` RepoDigest, read with `docker image inspect` on 2026-11-02; not a committed artifact).

Claude can run the commands of steps 1-5 in a session while the owner stops and starts their own services (Noetrix,
FreeLLMAPI), runs a heavy Noetrix query for step 3, closes other apps and does the Task Manager readings (Noetrix's
peak in step 3; available memory and `vmmem` in step 4); step 6 stays with the owner.

1. Stop the bake-off stack, the `dsagents` compose stack (`docker compose stop`, run from `A:\DS_Agents\app`; restart it
   after step 5 with `docker compose start`) and FreeLLMAPI. Check that `docker ps` shows no containers.
   Then re-measure idle in this session: run `python scripts/spikes/wsl_memory.py --state idle --json` and copy
   `docs/notes/M0-spikes/0006-wsl_memory.json` to `0006-wsl_memory.run1-idle.json`. All rows now share one session.
2. Start the throwaway postgres (no port, no volume; the password is a throwaway, not a secret):
   ```
   docker run -d --rm --name dsa-0006-pg -e POSTGRES_PASSWORD=throwaway-0006 pgvector/pgvector:0.8.7-pg17@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8
   docker exec dsa-0006-pg pg_isready -U postgres
   ```
   Repeat `pg_isready` until it says "accepting connections". Keep this container for every run below.
3. With only `dsa-0006-pg` running, run `python scripts/spikes/wsl_memory.py --state postgres --json` three times,
   a minute apart. Then start Noetrix, keep `dsa-0006-pg` running, and run `--state noetrix` three times the same way.
   The script keeps one entry per state and a re-run replaces it. After each run copy
   `docs/notes/M0-spikes/0006-wsl_memory.json` to `0006-wsl_memory.run<N>-<state>.json`. While Noetrix runs, read its
   peak private memory in Task Manager (Details, Private working set) during a heavy query. Record it as `R`.
4. Kernel load. The VM is capped at 6 GB (`memory=6GB` above), so an 8 GiB allocation cannot fit beside the
   1251 MiB of guest use. Allocate 4000 MiB instead (1251 + 4000 = 5251 MiB, under 6 x 1024 = 6144 MiB) and add the
   measured overhead to the rule. Stop Noetrix, close other apps, and check that Task Manager shows at least 5 GB
   available (the host had 2.3 GB free at the 7f60852 reading).
   Keep `dsa-0006-pg` running. Read `wsl -e free -m` used as `U0`. Then run:
   ```
   docker run --rm --memory 8g python:3.12-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159 python -c "import time; b = b'x' * (4000 * 1024 * 1024); time.sleep(120)"
   ```
   While it sleeps, read `wsl -e free -m` used as `U1`, and `vmmem` in Task Manager. Kernel overhead
   `O = U1 - U0 - 4000` (MiB). If `free -m` shows swap used above 0, the reading is not clean: close more apps and
   repeat. Record `docker image inspect --format '{{.Id}}' python:3.12-slim` next to `O`.
   (I did not run either `docker run` command; a bake-off run was in progress.)
5. Stop the postgres: `docker stop dsa-0006-pg` (`--rm` removes it and its anonymous volume).
6. Pick `R`. Apply the rule. Only if the check passes, edit `C:\Users\<owner>\.wslconfig`: change `memory`, keep
   the other keys, add the `[experimental]` section:
   ```
   [wsl2]
   memory=<cap>GB
   swap=4GB
   networkingMode=mirrored

   [experimental]
   autoMemoryReclaim=gradual
   ```
   `<cap>` is the rule's `cap`: `raw` rounded UP to a whole GB (for example 10.222 becomes 11). Never round down.
   Then run `wsl --shutdown` and restart Docker. Set `DSA_SANDBOX_MEM_BUDGET_GB=<budget from the rule>` in `.env`
   (the owner edits it, not this ADR). Record cap, budget, `O` and `R` in this ADR and set Status to Accepted.

Decision rule applied to the results (GiB): `G` is the largest guest-used reading from step 3, in MiB. `O` is in MiB.
`raw = 8 + (G + O)/1024 + 1`, `cap = ceil(raw)`, `budget = floor(cap - (G + O)/1024 - 1)` (at least 8).
Use the rounded `cap` in the check: accept only if `16 - cap - R >= 2`; otherwise take choice 2 or 3 above.

## Result (2026-11-05, one session, after a restart)

Readings (`docs/notes/M0-spikes/0006-wsl_memory.run1-idle.json` to `run7-noetrix.json`; guest used, MiB): idle 890;
postgres 958, 895, 860; noetrix 857, 906, 938. `G` = 958. Noetrix runs on Windows, so its state barely moves the guest.

`R`: Noetrix (`G:\Personal_Rag`) peak private memory during eight retrieval-only `/search` calls on the active vault
(`top_k` 50, both lane pools 200, parent and neighbour context): `serve_api` 2678 MB (Win32 PeakPageFileUsage since
start), plus `manage_api` 44 and two `mcp_server` 58 each, so `R` = 2838 MB = 2.77 GiB. Read by the lead with
PowerShell, not in Task Manager.

Kernel load (step 4): `U0` = 922, `U1` = 4831 at 10 s with swap 0, so `O` = 4831 - 922 - 4000 = -91, taken as 0.
From 20 s guest swap held 10 MiB (the guest was at its 6 GB cap), so the 10 s reading is the clean one. Host RAM free
was 3.5 GB, below step 4's 5 GB; it does not enter the guest reading. Image id
`sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159`.

Rule: raw = 8 + (958 + 0)/1024 + 1 = 9.94, so cap = 10 by the rule. The lead set **11**: the committed sessions read
`G` = 1251 (which gives 11) and the overhead of a full 8 GiB allocation is still unmeasured. Check: 16 - 11 - 2.77 =
2.23 >= 2, passes. Budget: floor(11 - 958/1024 - 1) = 9, kept at **8** (with `G` = 1251 it is 8), one `medium` kernel.
`.wslconfig` was backed up to `.wslconfig.bak-2026-11-05`, rewritten as in step 6, `wsl --shutdown` run and Docker
restarted; `free -m` then showed total 10956 MiB.

## Follow-ups
- Follow-up ADR or TRD edit for the `large` profile on a 16 GB host.
- Settle the Noetrix figure (2.6, 3.3 or 4.2 GiB) in the TRD after owner step 3.
- If Noetrix is ever containerised, its reserve must be inside the cap (round 2 note in `docs/debate/round2-fable.md`).
- Docs-keeper: the `.wslconfig` row of `docs/TELEGRAM_PC_LINK.md` put `autoMemoryReclaim` under `[wsl2]`; Microsoft's page
  puts it under `[experimental]`. Done 2026-11-02: the row shows it under `[experimental]` and points here for the cap.
- Script follow-up: append samples, keep a `measured_at` per state, and add a `kernel` state to
  `scripts/spikes/wsl_memory.py` (not in this ADR's files).
- Docs-keeper: update the ADR-0006 bullet in TRD Open items to say the states are measured once each, in two sessions,
  with repeats and a kernel-load run still open. Done 2026-11-02.
