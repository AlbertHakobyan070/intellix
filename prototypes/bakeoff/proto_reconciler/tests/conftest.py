"""`-m live` must not read as green when nothing ran (review finding 18; as proto_dbos/tests/conftest.py)."""


def pytest_sessionfinish(session, exitstatus):
    tr = session.config.pluginmanager.get_plugin("terminalreporter")
    expr = session.config.option.markexpr
    # any expression that selects live tests ("live", "live and not slow", ...), but not "not live"
    if tr is None or "live" not in expr or expr.replace(" ", "") in ("notlive", "(notlive)"):
        return
    if not tr.stats.get("passed") and (tr.stats.get("skipped") or session.testscollected == 0):
        tr.write_line("live criteria selected but none passed (all skipped): failing the run", red=True)
        session.exitstatus = 1
