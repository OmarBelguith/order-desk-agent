import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import sqlalchemy as sa

from orderdesk.gateway import CapReached, Gateway, ModelUnavailable
from orderdesk.store import Store, log


def test_the_log_shows_changes_and_deletions(store):
    for i in range(5):
        store.write_log("agent", "did something", i, amount=i)
    assert store.verify_log() is None
    with store.engine.begin() as c:
        c.execute(log.update().where(log.c.seq == 3).values(actor="somebody else"))
    assert store.verify_log() == 3
    with store.engine.begin() as c:
        c.execute(log.update().where(log.c.seq == 3).values(actor="agent"))
        c.execute(sa.delete(log).where(log.c.seq == 4))
    assert store.verify_log() == 5


def test_log_entries_written_at_once_still_form_a_chain(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/t.db")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: store.write_log("agent", "x", i), range(60)))
    assert store.verify_log() is None and len(store.read_log()) == 60


def test_parallel_calls_cannot_overshoot_the_cap(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/t.db", monthly_cap_usd=1.0)

    def reserve(_):
        try:
            return store.reserve(0.3)
        except CapReached:
            return None
    with ThreadPoolExecutor(8) as pool:
        got = [r for r in pool.map(reserve, range(12)) if r]
    assert len(got) == 3
    store.settle(got[0], 0.01)
    assert store.reserve(0.3) and store.spent() == pytest.approx(0.91)


def gateway(answers, store=None):
    answers = iter(answers)
    return Gateway("anthropic/claude-haiku-5.5", store, api_key="k", client=httpx.Client(transport=httpx.MockTransport(lambda _: next(answers))))


def ok(text="{}", **more):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": {"cost": 0.002}} | more)


MESSAGES = [{"role": "user", "content": "hi"}]


def test_the_real_cost_replaces_the_reservation(store, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    assert gateway([httpx.Response(503), ok('{"a":1}')], store).complete(MESSAGES, "s", {}).text == '{"a":1}'
    assert store.spent() == pytest.approx(0.002)


@pytest.mark.parametrize("answer", [httpx.Response(401), ok(""), httpx.Response(200, text="<html>"), httpx.Response(200, json={}),
                                    ok(choices=[{"message": {"content": "{"}, "finish_reason": "length"}])])
def test_bad_answers_are_one_kind_of_error(answer, store):
    with pytest.raises(ModelUnavailable):
        gateway([answer], store).complete(MESSAGES, "s", {})


def test_no_call_without_budget(store):
    store.set_cap(0)
    with pytest.raises(CapReached):
        gateway([], store).complete(MESSAGES, "s", {})


def test_the_request_is_strict(store):
    from orderdesk.domain import ReadOrder
    from orderdesk.reader import strict_schema
    schema = strict_schema(ReadOrder)
    assert set(schema["required"]) == set(ReadOrder.model_fields) and schema["additionalProperties"] is False
    assert '"default"' not in json.dumps(schema)


def test_without_a_key_the_message_says_what_to_do(monkeypatch):
    for name in ("ORDERDESK_MODEL_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    refused = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(401)))
    with pytest.raises(ModelUnavailable, match="Set OPENROUTER_API_KEY"):
        Gateway("anthropic/claude-haiku-5.5", client=refused).complete([{"role": "user", "content": "x"}], "s", {})
    with pytest.raises(ModelUnavailable, match="HTTP 401"):
        Gateway("anthropic/claude-haiku-5.5", client=refused, api_key="wrong").complete([{"role": "user", "content": "x"}], "s", {})
