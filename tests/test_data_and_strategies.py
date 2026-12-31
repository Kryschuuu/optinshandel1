from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from app.backtest.demo import make_demo_snapshots
from app.data_layer import (
    AdapterNotConfigured,
    MockMarketDataAdapter,
    PointInTimeCache,
    RegimeClassifier,
    create_market_data_adapter,
)
from app.risk_gate import RiskGate
from app.schemas import (
    EarningsEvent,
    RegimeState,
    StrategyContext,
)
from app.strategies import Amp122CampaignStrategy, Playbook3535Strategy


def test_point_in_time_cache_never_returns_future_nested_quotes():
    snapshot = make_demo_snapshots()[0]
    future_quote = snapshot.quotes[0].model_copy(
        update={"as_of": snapshot.as_of + timedelta(days=1)}
    )
    snapshot.quotes = [future_quote] + snapshot.quotes[1:]
    cache = PointInTimeCache()
    cache.put(snapshot)
    result = cache.get("ABC", snapshot.as_of)
    assert result is not None
    assert all(quote.as_of <= snapshot.as_of for quote in result.quotes)
    assert result.data_quality.value == "INCOMPLETE"


def test_mock_adapter_returns_none_for_missing_point_in_time_data():
    adapter = MockMarketDataAdapter()
    assert adapter.get_snapshot("ABC", make_demo_snapshots()[0].as_of) is None
    assert adapter.get_option_quotes("ABC", make_demo_snapshots()[0].as_of) == []


def test_unconfigured_vendor_fails_explicitly():
    adapter = create_market_data_adapter("massive")
    with pytest.raises(AdapterNotConfigured):
        adapter.get_snapshot("ABC", make_demo_snapshots()[0].as_of)


def test_regime_classifier_is_deterministic(market_time):
    classifier = RegimeClassifier()
    stress = classifier.classify(
        symbol="ABC", as_of=market_time, vix_level=Decimal("35"),
        iv_20d_hv_ratio=Decimal("1.2"), tail_risk_score=Decimal("0.8")
    )
    spike = classifier.classify(
        symbol="ABC", as_of=market_time, vix_level=Decimal("22"),
        iv_20d_hv_ratio=Decimal("1.2"), tail_risk_score=Decimal("0.2"), red_day=True
    )
    assert stress.regime == RegimeState.STRESS
    assert spike.regime == RegimeState.SPIKE


def test_playbook_builds_short_35_delta_put_with_gtc_target(research_context):
    decision = Playbook3535Strategy().build_decision(research_context)
    assert decision.intent is not None, decision.reason
    intent = decision.intent
    assert intent.legs[0].action.value == "SELL"
    assert intent.legs[0].right.value == "PUT"
    assert intent.time_in_force.value == "GTC"
    assert intent.profit_target_pct == Decimal("0.65")
    assert intent.max_loss == Decimal("9820")
    assert RiskGate().evaluate(intent, research_context).allowed


def test_playbook_requires_iv_at_least_twenty_day_hv(research_context):
    research_context.regime.iv_20d_hv_ratio = Decimal("0.80")
    decision = Playbook3535Strategy().build_decision(research_context)
    assert decision.intent is None
    assert decision.reason == "IV_BELOW_20D_HV"


def test_playbook_earnings_skip_is_symbol_specific(research_context, quote):
    event = EarningsEvent(
        symbol="ABC", earnings_date=quote.expiration - timedelta(days=3)
    )
    research_context.earnings_events = [event]
    assert Playbook3535Strategy().build_decision(research_context).reason == "EARNINGS_SKIP"
    research_context.earnings_events = [event.model_copy(update={"symbol": "XYZ"})]
    assert Playbook3535Strategy().build_decision(research_context).intent is not None


def test_red_day_scaling_never_doubles_and_can_skip(research_context):
    research_context.regime.red_day = True
    decision = Playbook3535Strategy().build_decision(research_context)
    assert decision.reason == "RED_DAY_UNIT_BELOW_ONE_CONTRACT"
    research_context.base_quantity = Decimal("2")
    decision = Playbook3535Strategy().build_decision(research_context)
    assert decision.intent is not None
    assert decision.intent.legs[0].quantity == 1
    assert decision.intent.metadata["unit_scale"] == "0.5"


def test_playbook_cash_cap_can_prevent_ticket(research_context):
    research_context.account.cash = Decimal("1000")
    research_context.account.working_capital = Decimal("1000")
    decision = Playbook3535Strategy().build_decision(research_context)
    assert decision.intent is None
    assert decision.reason == "CASH_CAP"


def _amp_context(research_context):
    snapshot = make_demo_snapshots()[0]
    return StrategyContext(
        account=research_context.account,
        regime=snapshot.regime,
        quotes=snapshot.quotes,
        as_of=snapshot.as_of,
        risk_budget=Decimal("20000"),
        base_quantity=Decimal("1"),
    )


def test_amp122_builds_one_five_leg_single_ticket(research_context):
    context = _amp_context(research_context)
    strategy = Amp122CampaignStrategy()
    first = strategy.build_decision(context)
    second = strategy.build_decision(context)
    assert first.intent is not None, first.reason
    assert len(first.intent.legs) == 5
    assert sum(leg.action.value == "BUY" for leg in first.intent.legs) == 1
    assert sum(leg.action.value == "SELL" for leg in first.intent.legs) == 4
    assert first.intent.metadata["single_ticket"] is True
    assert first.intent.idempotency_key == second.intent.idempotency_key
    assert RiskGate().evaluate(first.intent, context).allowed


def test_amp122_stage_limit_and_missing_quotes_are_explicit(research_context):
    context = _amp_context(research_context)
    context.campaign_step = 3
    assert Amp122CampaignStrategy().build_decision(context).reason == "CAMPAIGN_STAGE_LIMIT"
    context.campaign_step = 0
    context.quotes = []
    assert Amp122CampaignStrategy().build_decision(context).reason == "MISSING_LONG_35_DELTA_QUOTE"
