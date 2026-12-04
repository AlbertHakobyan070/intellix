#!/bin/zsh
# ADR-0012 phase 0, job 1: the native hermetic suite of commit <sha> on the Mac (advisory; the PC's run is of record).
# usage (from the work root): nohup caffeinate -i zsh bin/job_hermetic.sh <sha> > logs/<sha>-job.out 2>&1 &
# One job at a time (mkdir lock); everything stays under the work root; no pg (Docker is not started by DSA on the Mac).
set -eu
R="$(cd "$(dirname "$0")/.." && pwd)"
SHA="$1"
mkdir "$R/lock" 2>/dev/null || { echo "another job holds $R/lock"; exit 3; }
trap 'rmdir "$R/lock"' EXIT
free_gb=$(df -g "$R" | awk 'NR==2{print $4}')
[ "$free_gb" -ge 45 ] || { echo "free ${free_gb} GB is below the 45 GB floor"; exit 4; }   # owner, 2026-12-03 (L-168)
export UV_CACHE_DIR="$R/cache/uv" UV_PYTHON_INSTALL_DIR="$R/cache/python" TMPDIR="$R/cache/tmp"
mkdir -p "$TMPDIR" "$R/results/$SHA"
CO="$R/checkouts/$SHA"
[ -d "$CO" ] || git clone -q --no-checkout "$R/repo/dsa.git" "$CO"
git -C "$CO" checkout -q --detach "$SHA"
cd "$CO"
UV_PROJECT_ENVIRONMENT="$CO/.venv" uv sync --frozen --extra dev --extra checks --python 3.12 > "$R/logs/$SHA-sync.log" 2>&1
OUT="$R/results/$SHA"
ulimit -n "${DSA_NOFILE:-4096}"     # macOS defaults to 256; the 256 run found B-58 (an fd leak)
echo "nofile $(ulimit -n)" > "$OUT/env"
set +e
nice -n 10 /usr/bin/time -l .venv/bin/python -m pytest -q -p no:cacheprovider -m "not live and not kernel and not posix and not pg" \
  --junitxml="$OUT/hermetic.xml" > "$R/logs/$SHA-hermetic.log" 2> "$OUT/hermetic.time"
echo "hermetic exit $?" > "$OUT/status"
# math.verify's domain tower exp(exp(exp(x))), x in [28, 29], asks mpmath for ~2**41 bits: Windows and Linux raise
# MemoryError (the pack's numeric_resource path), macOS grants it and SIGKILLs pytest (exit 137, 2026-11-17). Production
# kernels run Linux, so the Mac lane skips the two cases that build it (test_48 and the trap_exp_tower_domain golden).
MACSKIP="not test_48_a_memory_error_in_a_tier and not trap_exp_tower_domain"
nice -n 10 .venv/bin/python -m pytest -q -p no:cacheprovider skills -k "$MACSKIP" --junitxml="$OUT/skills.xml" \
  > "$R/logs/$SHA-skills.log" 2>&1
echo "skills exit $? (-k $MACSKIP: macOS)" >> "$OUT/status"
du -sk "$R" | awk '{print "work_root_kb " $1}' >> "$OUT/status"
