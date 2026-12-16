from datetime import datetime, timedelta, timezone

import pytest
from pydantic import BaseModel

from pomogi.llm.base import (
    AllProvidersUnavailable,
    AuthError,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
)
from pomogi.llm.router import LLMRouter
from tests.conftest import FakeProvider, run


class Out(BaseModel):
    x: int


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.t


async def nosleep(_: float) -> None:
    return None


def router(providers, clock=None, **kw):
    return LLMRouter(providers, now=clock or Clock(), sleep=nosleep, **kw)


def test_primary_used_when_healthy():
    a, b = FakeProvider("gemini", ["hello"]), FakeProvider("deepseek", ["unused"])
    text, name = run(router([a, b]).generate_text(system="s", user="u"))
    assert (text, name) == ("hello", "gemini") and not b.calls


def test_failover_on_rate_limit_and_primary_disabled_afterwards():
    a = FakeProvider("gemini", [RateLimited("429", 30)])
    b = FakeProvider("deepseek", ["from deepseek", "from deepseek 2"])
    r = router([a, b])
    assert run(r.generate_text(system="s", user="u"))[1] == "deepseek"
    assert run(r.generate_text(system="s", user="u"))[1] == "deepseek"
    assert len(a.calls) == 1  # во втором запросе gemini не дёргали: он «остывает»
    assert r.status()["gemini"]["available"] is False


def test_rate_limit_backoff_expires_and_streak_grows():
    clock = Clock()
    a = FakeProvider("gemini", [RateLimited("429"), RateLimited("429"), "ok"])
    b = FakeProvider("deepseek", ["g1", "g2", "g3"])
    r = router([a, b], clock)
    run(r.generate_text(system="s", user="u"))
    clock.t += timedelta(seconds=61)  # первая пауза 60 с
    run(r.generate_text(system="s", user="u"))  # снова 429 → пауза 120 с
    clock.t += timedelta(seconds=61)
    assert r.available("gemini") is False
    clock.t += timedelta(seconds=61)
    assert run(r.generate_text(system="s", user="u"))[1] == "gemini"


def test_quota_exhausted_disables_until_utc_midnight():
    clock = Clock()
    a = FakeProvider("gemini", [QuotaExhausted("daily"), "next day"])
    b = FakeProvider("deepseek", ["g"])
    r = router([a, b], clock)
    assert run(r.generate_text(system="s", user="u"))[1] == "deepseek"
    clock.t = datetime(2026, 12, 8, 23, 59, tzinfo=timezone.utc)
    assert r.available("gemini") is False
    clock.t = datetime(2026, 12, 9, 0, 1, tzinfo=timezone.utc)
    assert run(r.generate_text(system="s", user="u"))[1] == "gemini"


def test_auth_error_disables_provider_for_a_day():
    clock = Clock()
    a = FakeProvider("gemini", [AuthError("403")])
    r = router([a, FakeProvider("deepseek", ["g", "g"])], clock)
    run(r.generate_text(system="s", user="u"))
    clock.t += timedelta(hours=23)
    assert r.available("gemini") is False


def test_retries_transient_errors_with_exponential_backoff():
    sleeps: list[float] = []

    async def sleep(d: float) -> None:
        sleeps.append(d)

    a = FakeProvider("gemini", [ProviderUnavailable("503"), ProviderUnavailable("503"), "ok"])
    r = LLMRouter([a], now=Clock(), sleep=sleep, base_delay=1.0)
    assert run(r.generate_text(system="s", user="u"))[0] == "ok"
    assert sleeps == [1.0, 2.0]


def test_falls_over_after_attempts_exhausted():
    a = FakeProvider("gemini", [ProviderUnavailable("x")] * 3)
    b = FakeProvider("deepseek", ["backup"])
    assert run(router([a, b]).generate_text(system="s", user="u"))[1] == "deepseek"


def test_all_unavailable_raises_so_job_is_deferred():
    a = FakeProvider("gemini", [QuotaExhausted("d")])
    b = FakeProvider("deepseek", [RateLimited("429")])
    with pytest.raises(AllProvidersUnavailable) as ei:
        run(router([a, b]).generate_text(system="s", user="u"))
    assert ei.value.provider_errors == [
        ("gemini", "quota", "исчерпана бесплатная квота"),
        ("deepseek", "rate_limit", "429"),
    ]


def test_all_unavailable_provider_errors_categories():
    """Каждая категория ошибки попадает в provider_errors с правильной категорией."""
    a = FakeProvider("gemini", [AuthError("403")])
    b = FakeProvider("deepseek", [ProviderUnavailable("503")] * 3)
    with pytest.raises(AllProvidersUnavailable) as ei:
        run(router([a, b]).generate_text(system="s", user="u"))
    cats = {name: cat for name, cat, _ in ei.value.provider_errors}
    assert cats["gemini"] == "auth"
    assert cats["deepseek"] == "unavailable"


def test_own_daily_budget_stops_calls_before_provider_quota():
    a = FakeProvider("gemini", ["1", "2", "3"])
    b = FakeProvider("deepseek", ["g"])
    r = router([a, b], budgets={"gemini": 2})
    names = [run(r.generate_text(system="s", user="u"))[1] for _ in range(3)]
    assert names == ["gemini", "gemini", "deepseek"]


def test_initial_usage_counts_toward_budget_and_resets_next_day():
    clock = Clock()
    a = FakeProvider("gemini", ["x", "y"])
    b = FakeProvider("deepseek", ["g"])
    r = router([a, b], clock, budgets={"gemini": 5})
    r.apply_usage({"gemini": 5})
    assert run(r.generate_text(system="s", user="u"))[1] == "deepseek"
    clock.t = datetime(2026, 12, 9, 0, 5, tzinfo=timezone.utc)
    assert run(r.generate_text(system="s", user="u"))[1] == "gemini"


def test_invalid_json_goes_to_next_provider():
    a = FakeProvider("gemini", ["not json at all"])
    b = FakeProvider("deepseek", ['```json\n{"x": 5}\n```'])
    assert run(router([a, b]).generate_model(Out, system="s", user="u")).x == 5


def test_schema_violation_goes_to_next_provider():
    a = FakeProvider("gemini", ['{"x": "oops"}'])
    b = FakeProvider("deepseek", ['{"x": 1}'])
    assert run(router([a, b]).generate_model(Out, system="s", user="u")).x == 1


def test_usage_sink_called_for_success_and_failure():
    calls: list[tuple[str, bool]] = []

    async def sink(name: str, ok: bool) -> None:
        calls.append((name, ok))

    a = FakeProvider("gemini", [RateLimited("429")])
    b = FakeProvider("deepseek", ["ok"])
    run(router([a, b], usage_sink=sink).generate_text(system="s", user="u"))
    assert calls == [("gemini", False), ("deepseek", True)]


def test_no_providers_configured():
    with pytest.raises(AllProvidersUnavailable):
        run(router([]).generate_text(system="s", user="u"))
