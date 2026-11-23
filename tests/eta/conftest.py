"""Markers of tests/eta (docs/contracts/M8.md section 12.1)."""


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: timing checks run only in M8-1 live row (DSA_ETA_TIMING=1)")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _forget_beyond_support():
    """`service._BEYOND` is module state (the beyond-support steps already counted); each test starts empty."""
    from ds_agents.eta import service
    service._BEYOND.clear()
    yield
    service._BEYOND.clear()
