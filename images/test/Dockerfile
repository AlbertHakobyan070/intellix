# dsa/test: a test runner, not a service (docs/contracts/M4a.md §10, L-73). It runs the POSIX-only and kernel tests that the Windows
# venv cannot (`-m "kernel or posix"`): O_NOFOLLOW, dir_fd, os.fwalk, prctl, a real ipykernel. No `src` module talks to Docker for
# it, and it never joins a stack.
#
# Build from the repository root with a CLEAN CHECKOUT as the context (a `git archive` or a fresh clone), never the working tree:
# `COPY . /repo` copies whatever the context holds, and a working tree can hold a .env.
#   docker build -f images/test/Dockerfile -t dsa/test:<commit> <clean checkout>
# Run it with no network and a read-only root (the lead's command):
#   docker run --rm --network none --read-only --tmpfs /tmp --tmpfs /work:uid=10001,gid=10001 dsa/test:<commit>
# (Git Bash: prefix MSYS_NO_PATHCONV=1.) pytest's temp tree lives under /work, because the kernel agent's purge empties /tmp;
# tests/test_settings_allowlist.py is not collected, because .claude is not in the context (M4a Revision 9).
#
# python:3.12-slim-bookworm, the digest that images/core/Dockerfile pins (index digest verified 2026-11-03; see there for the request).
# The contract names python:3.12-slim; the repository's verified pin is this variant of the same image.
FROM python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337

# user and group 10001, as the kernels run (M4a §3.2), no home, no shell
RUN groupadd --gid 10001 dsa \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin dsa

WORKDIR /repo
COPY . /repo
# the only step that needs a network: the build, never the run
RUN pip install --no-cache-dir -e ".[dev,checks,kernel]"

# a read-only root and a tmpfs /tmp: nothing the tests write may land anywhere else
ENV HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "kernel or posix", "--basetemp=/work/pt", \
     "--ignore=tests/test_settings_allowlist.py"]
