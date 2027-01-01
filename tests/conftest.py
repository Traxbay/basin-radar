import pytest

from api import keys


@pytest.fixture(autouse=True)
def no_daily_limit_without_a_key(monkeypatch):
    # the suite asks many questions a day without a key; the tests of the limit set their own
    monkeypatch.setattr(keys, "ANONYMOUS_PER_DAY", 10**9)
