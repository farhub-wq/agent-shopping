import json

import pytest
from harness.core.circuit import CircuitBreaker
from harness.core.llm import (
    FALLBACK_MESSAGE,
    CannedProvider,
    Decision,
    DeterministicPlanner,
    FailoverProvider,
    LLMProvider,
    OpenAICompatibleProvider,
    parse_decision,
)

SPECS = [
    {"name": "catalog_search"},
    {"name": "inventory_check"},
    {"name": "order_lookup"},
    {"name": "after_sales_draft"},
]

TOOLS = [
    {"name": "inventory_check", "input_schema": {"type": "object"}},
    {"name": "catalog_validate", "input_schema": {"type": "object"}},
]


class _FakeRedis:
    """熔断器依赖的最小 Redis 替身（get/set/delete/incrby/expire）。"""

    def __init__(self):
        self.store: dict[str, str] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = str(value)

    async def delete(self, key):
        self.store.pop(key, None)

    async def incrby(self, key, amount):
        self.store[key] = str(int(self.store.get(key) or 0) + amount)
        return int(self.store[key])

    async def expire(self, key, seconds):
        return None


def _breaker(**kwargs):
    return CircuitBreaker(_FakeRedis(), "test", **kwargs)


def test_parse_decision_no_tool_calls_is_final():
    decision = parse_decision({"content": "你好"}, TOOLS)
    assert decision.kind == "final"
    assert decision.content == "你好"


def test_parse_decision_single_tool_call():
    decision = parse_decision(
        {"tool_calls": [{"function": {"name": "inventory_check", "arguments": "{\"sku\": \"SKU-1001\"}"}}]},
        TOOLS,
    )
    assert decision.kind == "tool"
    assert decision.tool == "inventory_check"
    assert decision.args["sku"] == "SKU-1001"


def test_parse_decision_multiple_tool_calls_becomes_plan():
    calls = [
        {"function": {"name": "inventory_check", "arguments": "{}"}},
        {"function": {"name": "catalog_validate", "arguments": "{}"}},
    ]
    decision = parse_decision({"tool_calls": calls}, TOOLS)
    assert decision.kind == "plan"
    assert [step["tool"] for step in decision.steps] == ["inventory_check", "catalog_validate"]


def test_parse_decision_keeps_reasoning_content():
    """思考模式模型的 reasoning_content 必须保留，供下一轮回传上游。"""
    final = parse_decision({"content": "答案", "reasoning_content": "推理过程"}, TOOLS)
    assert final.reasoning == "推理过程"

    tool = parse_decision(
        {"tool_calls": [{"function": {"name": "inventory_check", "arguments": "{}"}}], "reasoning_content": "想想"},
        TOOLS,
    )
    assert tool.kind == "tool"
    assert tool.reasoning == "想想"

    # 非思考模型不带该字段，保持空串
    assert parse_decision({"content": "答案"}, TOOLS).reasoning == ""


def test_parse_decision_rejects_unknown_tool():
    from shop_common.errors import ApiError

    with pytest.raises(ApiError):
        parse_decision({"tool_calls": [{"function": {"name": "nope", "arguments": "{}"}}]}, TOOLS)


def test_parse_decision_rejects_bad_arguments_json():
    from shop_common.errors import ApiError

    with pytest.raises(ApiError):
        parse_decision(
            {"tool_calls": [{"function": {"name": "inventory_check", "arguments": "not json"}}]},
            TOOLS,
        )


@pytest.mark.asyncio
async def test_planner_routes_stock_question_to_inventory_tool():
    planner = DeterministicPlanner()
    decision = await planner.decide("system", [{"role": "user", "content": "SKU-1001 还有货吗？"}], SPECS)
    assert decision.kind == "tool"
    assert decision.tool == "inventory_check"
    assert decision.args["sku"] == "SKU-1001"


@pytest.mark.asyncio
async def test_planner_routes_refund_intent():
    planner = DeterministicPlanner()
    decision = await planner.decide(
        "system", [{"role": "user", "content": "订单 SO20260101123456 想申请退款，质量有问题"}], SPECS
    )
    assert decision.tool == "after_sales_draft"
    assert decision.args["reason"] == "quality_issue"
    assert decision.args["order_id"] == "SO20260101123456"


@pytest.mark.asyncio
async def test_planner_finishes_after_tool_observation():
    planner = DeterministicPlanner()
    observation = json.dumps({"status": "ok", "data": {"sku": "SKU-1001", "available": 12}})
    decision = await planner.decide(
        "system",
        [
            {"role": "user", "content": "SKU-1001 还有货吗？"},
            {"role": "assistant", "content": None},
            {"role": "tool", "tool_call_id": "call_1", "content": observation},
        ],
        SPECS,
    )
    assert decision.kind == "final"
    assert "SKU-1001" in decision.content


@pytest.mark.asyncio
async def test_planner_does_not_invent_when_no_tool_matches():
    planner = DeterministicPlanner()
    decision = await planner.decide("system", [{"role": "user", "content": "今天天气怎么样"}], [])
    assert decision.kind == "final"
    assert "库存" in decision.content


@pytest.mark.asyncio
async def test_planner_multi_intent_produces_plan():
    planner = DeterministicPlanner()
    tools = [
        {"name": "inventory_check"},
        {"name": "catalog_validate"},
    ]
    decision = await planner.decide(
        "system", [{"role": "user", "content": "SKU-1001 库存还有多少，合规性也查一下"}], tools
    )
    assert decision.kind == "plan"
    assert [step["tool"] for step in decision.steps] == ["inventory_check", "catalog_validate"]


@pytest.mark.asyncio
async def test_planner_asks_for_sku_instead_of_defaulting():
    planner = DeterministicPlanner()
    decision = await planner.decide(
        "system", [{"role": "user", "content": "这个还有货吗"}], [{"name": "inventory_check"}]
    )
    assert decision.kind == "final"
    assert "SKU" in decision.content


@pytest.mark.asyncio
async def test_planner_prefers_shipment_track_for_logistics():
    planner = DeterministicPlanner()
    decision = await planner.decide(
        "system",
        [{"role": "user", "content": "订单 SO20260101123456 的快递到哪了"}],
        [{"name": "shipment_track"}, {"name": "order_lookup"}],
    )
    assert decision.kind == "tool"
    assert decision.tool == "shipment_track"
    assert decision.args["order_id"] == "SO20260101123456"


@pytest.mark.asyncio
async def test_planner_asks_for_order_id_before_tracking():
    planner = DeterministicPlanner()
    decision = await planner.decide(
        "system", [{"role": "user", "content": "我的快递到哪了"}], [{"name": "shipment_track"}]
    )
    assert decision.kind == "final"
    assert "订单号" in decision.content


@pytest.mark.asyncio
async def test_planner_uses_aftersales_status_for_progress_question():
    planner = DeterministicPlanner()
    decision = await planner.decide(
        "system",
        [{"role": "user", "content": "我的售后审核到哪了"}],
        [{"name": "after_sales_status"}, {"name": "after_sales_draft"}],
    )
    assert decision.kind == "tool"
    assert decision.tool == "after_sales_status"


def test_decision_model_defaults_to_empty():
    assert Decision(kind="final").model == ""


@pytest.mark.asyncio
async def test_planner_decide_stream_chunks_final_answer():
    planner = DeterministicPlanner()
    frames = [
        item
        async for item in planner.decide_stream(
            "system", [{"role": "user", "content": "今天天气怎么样"}], []
        )
    ]
    assert len(frames) >= 2  # 至少一帧 delta + 一帧 terminal
    assert all(item.kind == "delta" for item in frames[:-1])
    assert frames[-1].kind == "final"
    assert "".join(item.content for item in frames[:-1]) == frames[-1].content


@pytest.mark.asyncio
async def test_planner_decide_stream_tool_decision_is_single_frame():
    planner = DeterministicPlanner()
    frames = [
        item
        async for item in planner.decide_stream(
            "system",
            [{"role": "user", "content": "SKU-1001 还有货吗？"}],
            [{"name": "inventory_check"}],
        )
    ]
    assert len(frames) == 1
    assert frames[0].kind == "tool"


def test_openai_provider_stores_timeout():
    provider = OpenAICompatibleProvider("http://x", "k", "m", timeout=3.0)
    assert provider.timeout == 3.0


def test_openai_stream_delta_extracts_content():
    from harness.core.llm import _openai_stream_delta

    chunk = {"choices": [{"delta": {"content": "你好"}, "finish_reason": None}]}
    assert _openai_stream_delta(chunk) == ("你好", [])


def test_openai_stream_delta_extracts_tool_call():
    from harness.core.llm import _openai_stream_delta

    chunk = {"choices": [{"delta": {"tool_calls": [{"function": {"name": "echo", "arguments": "{\"x\":"}}]}}]}
    assert _openai_stream_delta(chunk) == ("", [(0, "echo", "{\"x\":")])


def test_openai_stream_delta_tolerates_missing_fields():
    from harness.core.llm import _openai_stream_delta

    assert _openai_stream_delta({}) == ("", [])
    assert _openai_stream_delta({"choices": [{"delta": {}}]}) == ("", [])
    assert _openai_stream_delta({"choices": []}) == ("", [])


def test_openai_stream_delta_multiple_tool_calls_by_index():
    from harness.core.llm import _openai_stream_delta

    chunk = {"choices": [{"delta": {"tool_calls": [
        {"index": 0, "function": {"name": "echo", "arguments": "{\"x\":"}},
        {"index": 1, "function": {"name": "check", "arguments": "{\"y\":"}},
    ]}}]}
    content, deltas = _openai_stream_delta(chunk)
    assert content == ""
    assert deltas == [(0, "echo", "{\"x\":"), (1, "check", "{\"y\":")]


def test_settings_have_failover_defaults():
    from shop_common.config import ServiceSettings

    s = ServiceSettings()
    assert s.llm_timeout_seconds == 15.0
    assert s.llm_failure_threshold == 3
    assert s.llm_cooldown_seconds == 300
    assert s.llm_fallback_base_url == ""


def test_build_provider_returns_failover_when_configured(monkeypatch):
    from harness.core.llm import build_provider
    from shop_common.config import get_settings

    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:1")
    monkeypatch.setenv("LLM_API_KEY", "k")
    get_settings.cache_clear()
    try:
        assert isinstance(build_provider(_FakeRedis()), FailoverProvider)
    finally:
        get_settings.cache_clear()


def test_build_provider_returns_planner_without_config(monkeypatch):
    from harness.core.llm import build_provider
    from shop_common.config import get_settings

    # 置空而非 delenv：环境变量优先级高于 .env 文件，置空可覆盖本机可能存在的 .env 配置
    monkeypatch.setenv("LLM_BASE_URL", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    get_settings.cache_clear()
    try:
        assert isinstance(build_provider(_FakeRedis()), DeterministicPlanner)
    finally:
        get_settings.cache_clear()


def test_build_provider_uses_canned_without_fallback_endpoint(monkeypatch):
    from harness.core.llm import build_provider
    from shop_common.config import get_settings

    # 仅主模型：生产降级必须落到固定话术，而不是关键词规划器冒充模型。
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:1")
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_FALLBACK_BASE_URL", "")
    monkeypatch.setenv("LLM_FALLBACK_API_KEY", "")
    get_settings.cache_clear()
    try:
        provider = build_provider(_FakeRedis())
        assert isinstance(provider, FailoverProvider)
        assert isinstance(provider.fallback, CannedProvider)
    finally:
        get_settings.cache_clear()


def test_build_provider_uses_openai_fallback_when_configured(monkeypatch):
    from harness.core.llm import build_provider
    from shop_common.config import get_settings

    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:1")
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_FALLBACK_BASE_URL", "http://localhost:2")
    monkeypatch.setenv("LLM_FALLBACK_API_KEY", "k2")
    get_settings.cache_clear()
    try:
        provider = build_provider(_FakeRedis())
        assert isinstance(provider, FailoverProvider)
        assert isinstance(provider.fallback, OpenAICompatibleProvider)
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_canned_provider_never_calls_tools():
    # 降级终点恒为 final：kind 决定运行时不触发任何工具调用，宕机期不会有即兴动作。
    provider = CannedProvider()
    decision = await provider.decide("s", [{"role": "user", "content": "SKU-1001 还有货吗"}], SPECS)
    assert decision.kind == "final"
    assert decision.content == FALLBACK_MESSAGE
    assert decision.model == "unavailable"


@pytest.mark.asyncio
async def test_canned_provider_stream_is_single_terminal_frame():
    provider = CannedProvider()
    frames = [item async for item in provider.decide_stream("s", [], [])]
    # 契约：0 个 delta + 恰好一帧 terminal，与离线规划器的 tool 决策帧形态一致。
    assert len(frames) == 1
    assert frames[0].kind == "final"
    assert frames[0].model == "unavailable"


class _EchoProvider(LLMProvider):
    name = "echo"

    def __init__(self, text: str):
        self.text = text
        self.called = False

    async def decide(self, system, messages, tools):
        self.called = True
        return Decision(kind="final", content=self.text)


class _RaisingProvider(LLMProvider):
    name = "raising"

    def __init__(self):
        self.called = False

    async def decide(self, system, messages, tools):
        self.called = True
        raise RuntimeError("boom")


@pytest.mark.asyncio
async def test_failover_uses_primary_when_healthy():
    primary, fallback = _EchoProvider("A"), _EchoProvider("B")
    provider = FailoverProvider(primary, fallback, _breaker())
    decision = await provider.decide("s", [], [])
    assert decision.content == "A"
    assert decision.model == "echo"
    assert fallback.called is False


@pytest.mark.asyncio
async def test_failover_switches_on_primary_exception():
    fallback = _EchoProvider("B")
    provider = FailoverProvider(_RaisingProvider(), fallback, _breaker())
    decision = await provider.decide("s", [], [])
    assert decision.content == "B"
    assert decision.model == "echo"


@pytest.mark.asyncio
async def test_failover_skips_primary_when_circuit_open():
    breaker = _breaker(failure_threshold=1, cooldown_seconds=60)
    await breaker.record_failure()  # 预置为熔断态
    primary, fallback = _RaisingProvider(), _EchoProvider("B")
    provider = FailoverProvider(primary, fallback, breaker)
    decision = await provider.decide("s", [], [])
    assert decision.content == "B"
    assert primary.called is False  # 熔断期间不碰主模型


@pytest.mark.asyncio
async def test_failover_canned_when_both_fail():
    provider = FailoverProvider(_RaisingProvider(), _RaisingProvider(), _breaker())
    decision = await provider.decide("s", [], [])
    assert decision.kind == "final"
    assert decision.model == "unavailable"
    assert FALLBACK_MESSAGE in decision.content


class _StreamProvider(LLMProvider):
    name = "stream"

    def __init__(self, frames, fail_after=None):
        self.frames = frames
        # fail_after：0 表示首帧前失败；N 表示发出第 N 帧后失败；None 表示不失败
        self.fail_after = fail_after
        self.emitted = 0

    async def decide_stream(self, system, messages, tools):
        if self.fail_after == 0:
            raise RuntimeError("boom")
        for item in self.frames:
            self.emitted += 1
            yield item
            if self.fail_after is not None and self.emitted >= self.fail_after:
                raise RuntimeError("boom")


@pytest.mark.asyncio
async def test_failover_stream_relays_primary():
    primary = _StreamProvider(
        [Decision(kind="delta", content="a"), Decision(kind="final", content="ab", model="stream")]
    )
    fallback = _EchoProvider("B")
    provider = FailoverProvider(primary, fallback, _breaker())
    frames = [item async for item in provider.decide_stream("s", [], [])]
    assert [f.kind for f in frames] == ["delta", "final"]
    assert fallback.called is False


@pytest.mark.asyncio
async def test_failover_stream_falls_back_before_first_token():
    primary = _StreamProvider([], fail_after=0)  # 首帧前即失败
    fallback = _EchoProvider("B")
    provider = FailoverProvider(primary, fallback, _breaker())
    frames = [item async for item in provider.decide_stream("s", [], [])]
    assert frames[-1].kind == "final"
    assert frames[-1].content == "B"


@pytest.mark.asyncio
async def test_failover_stream_no_fallback_after_first_token():
    primary = _StreamProvider([Decision(kind="delta", content="a")], fail_after=1)
    fallback = _EchoProvider("B")
    provider = FailoverProvider(primary, fallback, _breaker())
    frames = [item async for item in provider.decide_stream("s", [], [])]
    assert frames[0].kind == "delta"
    assert frames[-1].kind == "final"
    assert frames[-1].model == "unavailable"  # 收尾帧，不回退降级模型
    assert fallback.called is False
