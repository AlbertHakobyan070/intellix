# The MacBook as a dev/test host: runbook (ADR-0012 phase 0)

> **Status:** phase 0, started 2026-11-10. Decision record: [`adr/0012-mac-dev-test-host.md`](adr/0012-mac-dev-test-host.md).
> The Mac is never production and never a failover; its results are advisory, and the PC's x86_64 runs are the run of record.

## Layout (all under the work root)

The work root is `~/DS/Toolkit/Big Projects/DS Agents/VPS imitation for DSA` (not iCloud-synced, not TCC-protected).

| Path | What |
|---|---|
| `repo/dsa.git` | bare repo; the PC pushes commits to it (no GitHub credential on the Mac) |
| `checkouts/<sha>/` | one clone per tested commit, with its own `.venv` |
| `cache/uv`, `cache/python`, `cache/tmp` | uv's cache, uv-managed CPython, `TMPDIR` |
| `bin/` | the job scripts, copied from [`tools/mac/`](../tools/mac/) |
| `results/<sha>/` | `status`, `env`, junit XML, `/usr/bin/time -l` output; the PC fetches them over SSH |
| `logs/` | one log per job and step |
| `lock` | exists while a job runs (atomic `mkdir`); one job at a time |

## Rules

- The PC drives every job over SSH (`ssh <mac-user>@<lan-ip>`, key auth, BatchMode); tools need `zsh -lc` for PATH.
- Nothing outside the work root is written. Never `find` or `du` from `/` or `~` (L-15 applies on the Mac).
- Caps: the work root stays at or below 10 GB; DSA's total on the Mac, Docker included, stays at or below 30 GiB. The job
  refuses to start below 60 GB free.
- `local_only` project data may be copied in only when a job needs it and is removed by that job (ADR-0012 §5).
- The Mac's own Noetrix and ARGUS are outdated: no job uses them.
- Docker is not started by DSA on the Mac in phase 0, so jobs deselect `pg` (and `live`, `kernel`, `posix`).

## Run a commit's hermetic suite

From the PC, in `A:/DS_Agents/app`:

```bash
R="/Users/<mac-user>/DS/Toolkit/Big Projects/DS Agents/VPS imitation for DSA"
SHA=$(git rev-parse HEAD)
git push -q "<mac-user>@<lan-ip>:$R/repo/dsa.git" "$SHA:refs/heads/main"
ssh -o BatchMode=yes <mac-user>@<lan-ip> "cat > '$R/bin/job_hermetic.sh'" < tools/mac/job_hermetic.sh
ssh -o BatchMode=yes <mac-user>@<lan-ip> \
  "zsh -lc 'cd \"$R\" && nohup caffeinate -i zsh bin/job_hermetic.sh $SHA > logs/$SHA-job.out 2>&1 &!'"
# later: the job is done when results/<sha>/status has a work_root_kb line and `lock` is gone
ssh -o BatchMode=yes <mac-user>@<lan-ip> "cat '$R/results/$SHA/status'; tail -1 '$R/logs/$SHA-hermetic.log'"
```

`DSA_NOFILE` sets the open-file limit (default 4096). macOS's default of 256 is what found B-58, below.

## Findings so far

| Date | Commit | Result | Finding |
|---|---|---|---|
| 2026-11-10 | `a72beaf` | at macOS's default 256 open files: the run died at its end (`Errno 24 Too many open files`, a tail of F/E) | **B-58:** the suite leaks file descriptors; the PC's and Linux's higher limits hide it. [`tools/mac/fdtrack.py`](../tools/mac/fdtrack.py) logs the fd count per test to find the leakers |
| 2026-11-10 | `a72beaf` | at 4096: 6290 passed, 1 failed, skills green; 2 min 47 s, peak RSS 0.78 GB, work root 0.74 GB | `test_install_copies_the_writer_and_prints_the_schtasks_line` checked `"/ru" not in out`, and the Mac's tmp path holds `/runtime`: the test now matches whole switches only |
| 2026-11-10 | `a72beaf` | the same run under `fdtrack.py`: the fd count goes from 13 to 276 | **B-58 located:** about 261 of the leaked descriptors are in `prototypes/bakeoff/proto_reconciler/tests` (the M0 bake-off harness), whose `ThreadWorker` freezes a killed worker's event loop forever to model `kill -9`, so its kqueue and socketpair are never closed. `tests/` gain 2, once, in `test_probe_all_reports_both_probes_beside_the_others`, then stay flat. No fix (frozen M0 prototype; L-80); the job keeps `DSA_NOFILE=4096` |
