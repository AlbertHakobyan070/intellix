"""B-58 probe (not part of the repo): log the open-fd count around each test, so the tests that leak descriptors show up.

Use: PYTHONPATH=<dir of this file> python -m pytest -p fdtrack ...; writes FDTRACK_OUT (default fdtrack.tsv) with
nodeid, fds before setup, fds after teardown, delta. POSIX only (/dev/fd).
"""
import os

_OUT = os.environ.get("FDTRACK_OUT", "fdtrack.tsv")
_fh = None


def _count() -> int:
    return len(os.listdir("/dev/fd"))


def pytest_sessionstart(session):
    global _fh
    _fh = open(_OUT, "w", encoding="utf-8")  # noqa: SIM115 - one fd held for the session on purpose


def pytest_runtest_setup(item):
    item._fd_before = _count()


def pytest_runtest_makereport(item, call):
    if call.when == "teardown":
        after = _count()
        before = getattr(item, "_fd_before", after)
        _fh.write(f"{item.nodeid}\t{before}\t{after}\t{after - before}\n")
        _fh.flush()


def pytest_sessionfinish(session, exitstatus):
    if _fh:
        _fh.close()
