"""The parts of the store that depend on the database's locking, on Postgres."""

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from orderdesk.gateway import CapReached
from orderdesk.store import Store, meta

URL = os.environ.get("ORDERDESK_TEST_POSTGRES")
pytestmark = pytest.mark.skipif(not URL, reason="needs a Postgres")


@pytest.fixture
def pg():
    store = Store(URL, monthly_cap_usd=1.0)
    meta.drop_all(store.engine)
    yield Store(URL, monthly_cap_usd=1.0)
    meta.drop_all(store.engine)


def test_chain_cap_claim_and_duplicates(pg):
    def reserve(_):
        try:
            return pg.reserve(0.3)
        except CapReached:
            return None
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: pg.write_log("agent", "x", i, amount=i), range(40)))
        assert sum(r is not None for r in pool.map(reserve, range(12))) == 3
        ids = list(pool.map(lambda _: pg.add_order("a.eml", b"x", "a@b", "s", "<same>"), range(8)))
        assert len({i for i, _ in ids}) == 1 and sum(new for _, new in ids) == 1
        assert sum(pool.map(lambda _: pg.claim(ids[0][0], {"received"}, "working"), range(8))) == 1
    assert pg.verify_log() is None and pg.file(ids[0][0]) == ("a.eml", b"x")
