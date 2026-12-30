"""Regression tests for "no trade happens with a paper key".

Covers the three causes found in 0.1.0-alpha.2:

1. Synthetic demo symbols were sent to the broker -> now refused locally, no HTTP.
2. The broker's cause (HTTP status + numeric vendor code) was dropped -> now kept.
3. A failed broker call marked the snapshot as processed -> now retryable.

Plus the read-only preflight. All HTTP goes through a fake transport.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.backtest.demo import make_demo_snapshots
from app.backtest.loader import load_snapshots
from app.cli import main
from app.execution_engine import AlpacaOrderError, AlpacaPaperBrokerAdapter, BrokerInstrumentError
from app.paper_session import PaperSession
from app.schemas import MarketSnapshot
from app.strategies import create_strategy
from app.vendor_transport import HttpResponse

PAPER_KEY = "PKTESTKEYFORUNITTESTSONLY"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "my_snapshots.json"


class ScriptedPaper:
    """Fake paper API: orders return ``order_status``; GET by client id returns 404 unless stored."""

    def __init__(self, order_status: int = 200, order_body: str = "", account: dict | None = None):
        self.order_status = order_status
        self.order_body = order_body
        self.account = account
        self.posts: list[dict] = []
        self.calls = 0
        self.stored: dict[str, str] = {}

    def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
        self.calls += 1
        if url.endswith("/v2/account"):
            return HttpResponse(200, json.dumps(self.account or {}))
        if method == "GET" and "by_client_order_id" in url:
            found = self.stored.get((params or {}).get("client_order_id", ""))
            return HttpResponse(200, found) if found else HttpResponse(404, "")
        if method == "POST":
            payload = json.loads(body or "{}")
            self.posts.append(payload)
            if self.order_status == 200:
                order = {
                    "id": "order-1", "client_order_id": payload["client_order_id"],
                    "status": "new", "qty": "1", "limit_price": payload.get("limit_price"),
                    "submitted_at": "2026-01-15T12:00:00Z", "order_class": "simple",
                }
                self.stored[payload["client_order_id"]] = json.dumps(order)
                return HttpResponse(200, json.dumps(order))
            return HttpResponse(self.order_status, self.order_body)
        raise AssertionError(f"unexpected {method} {url}")


def _adapter(fake: ScriptedPaper) -> AlpacaPaperBrokerAdapter:
    return AlpacaPaperBrokerAdapter(PAPER_KEY, "secret", transport=fake, sleep=lambda _: None, max_retries=1)


def _occ(quote) -> str:
    """Build the OCC symbol from the quote's own fields (what a real feed delivers)."""
    root = quote.underlying_symbol
    strike = int(quote.strike * 1000)
    return f"{root}{quote.expiration:%y%m%d}{quote.right.value[0]}{strike:08d}"


def _occ_snapshots() -> list[MarketSnapshot]:
    """Example snapshots re-keyed to OCC symbols; the first one opens a position."""
    out = []
    for snap in load_snapshots(EXAMPLE):
        quotes = [q.model_copy(update={"option_symbol": _occ(q)}) for q in snap.quotes]
        out.append(snap.model_copy(update={"quotes": quotes}))
    return out


# ---------------------------------------------------------- 1) demo symbols


def test_demo_synthetic_symbols_are_refused_before_any_http_call():
    fake = ScriptedPaper()
    session = PaperSession(create_strategy("playbook3535"), broker=_adapter(fake))
    event = session.step(make_demo_snapshots()[0])

    assert event.execution_status == "ERROR"
    assert "BROKER_ERROR:INVALID_OPTION_SYMBOL" in event.detail
    assert fake.calls == 0, "a synthetic symbol must never reach the paper API"


def test_validator_accepts_occ_and_rejects_synthetic_directly():
    from app.execution_engine.alpaca_paper import _validate_instrument

    intent = _occ_intent()
    _validate_instrument(intent)  # no exception
    intent.legs[0].option_symbol = "ABC_20260821_P100"
    with pytest.raises(BrokerInstrumentError, match="not an OCC option symbol"):
        _validate_instrument(intent)


def _occ_intent():
    snap = _occ_snapshots()[0]
    session = PaperSession(create_strategy("playbook3535"))
    session.step(snap)
    assert session.open_position is not None, "demo quotes with OCC symbols must open a position"
    return session.open_position.intent.model_copy(deep=True)


# ------------------------------------------------------ 2) cause is visible


def test_broker_403_options_disabled_is_visible_in_event_detail():
    body = json.dumps({"code": 40310000, "message": "account not authorized to trade options"})
    fake = ScriptedPaper(order_status=403, order_body=body)
    session = PaperSession(create_strategy("playbook3535"), broker=_adapter(fake))
    event = session.step(_occ_snapshots()[0])

    assert event.execution_status == "ERROR"
    assert "BROKER_ERROR:ALPACA_HTTP_403_40310000" in event.detail
    # The vendor's free-text message is never copied out.
    assert "account not authorized" not in event.detail


def test_broker_422_error_code_is_kept_without_vendor_message():
    body = json.dumps({"code": 42210000, "message": "invalid symbol SECRETISH"})
    fake = ScriptedPaper(order_status=422, order_body=body)
    adapter = _adapter(fake)
    with pytest.raises(AlpacaOrderError) as excinfo:
        adapter.submit_order(_occ_intent(), "intent-key-422")
    err = excinfo.value
    assert err.error_code == "ALPACA_HTTP_422_42210000"
    assert err.status_code == 422 and err.vendor_code == 42210000
    assert "SECRETISH" not in str(err)


def test_non_json_error_body_still_gives_status_only():
    fake = ScriptedPaper(order_status=500, order_body="<html>oops</html>")
    adapter = AlpacaPaperBrokerAdapter(PAPER_KEY, "secret", transport=fake, sleep=lambda _: None, max_retries=1)
    with pytest.raises(AlpacaOrderError) as excinfo:
        adapter.submit_order(_occ_intent(), "intent-key-500")
    assert excinfo.value.error_code == "ALPACA_HTTP_500"


# -------------------------------------------------- 3) retryable, no duplicate


def test_failed_snapshot_is_retried_on_resume_with_same_client_order_id():
    snapshot = _occ_snapshots()[0]
    fake = ScriptedPaper(order_status=422, order_body=json.dumps({"code": 42210000}))
    session = PaperSession(create_strategy("playbook3535"), broker=_adapter(fake))
    first = session.step(snapshot)
    assert first.execution_status == "ERROR"
    assert session.snapshots_processed == 0, "a failed broker call must not mark the snapshot processed"

    # Broker recovers (e.g. options enabled): the same snapshot is attempted again.
    fake.order_status = 200
    second = session.step(snapshot)
    assert second.execution_status == "SUBMITTED"
    assert session.snapshots_processed == 1
    client_ids = {post["client_order_id"] for post in fake.posts}
    assert len(client_ids) == 1, "retries must reuse the stable client order id"


def test_saved_error_state_resumes_into_retry_not_skip(tmp_path):
    snapshot = _occ_snapshots()[0]
    fake = ScriptedPaper(order_status=403, order_body=json.dumps({"code": 40310000}))
    session = PaperSession(create_strategy("playbook3535"), broker=_adapter(fake))
    session.step(snapshot)
    state = tmp_path / "state.json"
    session.save_state(state)

    fake.order_status = 200
    resumed = PaperSession(create_strategy("playbook3535"), broker=_adapter(fake))
    resumed.load_state_file(state)
    event = resumed.step(snapshot)
    assert event.action != "skip", "a failed snapshot must not be skipped by the resume guard"
    assert event.execution_status == "SUBMITTED"


def test_state_from_other_broker_is_refused(tmp_path):
    sandbox = PaperSession(create_strategy("playbook3535"))
    sandbox.run(make_demo_snapshots()[:1])
    alpaca = PaperSession(create_strategy("playbook3535"), broker=_adapter(ScriptedPaper()))
    with pytest.raises(ValueError, match="recorded with broker"):
        alpaca.restore_state(sandbox.state_dict())


# -------------------------------------------------------------- preflight


def test_preflight_passes_with_options_level_and_reports_levels():
    fake = ScriptedPaper(account={"status": "ACTIVE", "options_trading_level": 3, "options_approved_level": 3})
    summary = _adapter(fake).check_account()
    assert summary["options_trading_level"] == 3
    assert summary["trading_blocked"] is False


def test_preflight_refuses_options_disabled_and_blocked_accounts():
    with pytest.raises(AlpacaOrderError) as disabled:
        _adapter(ScriptedPaper(account={"options_trading_level": 0})).check_account()
    assert disabled.value.error_code == "ALPACA_OPTIONS_DISABLED"

    with pytest.raises(AlpacaOrderError) as blocked:
        _adapter(ScriptedPaper(account={"trading_blocked": True})).check_account()
    assert blocked.value.error_code == "ALPACA_ACCOUNT_BLOCKED"


def test_preflight_unknown_levels_do_not_block():
    summary = _adapter(ScriptedPaper(account={"status": "ACTIVE"})).check_account()
    assert summary["options_trading_level"] is None


# ----------------------------------------------------------------- CLI


def test_cli_refuses_demo_data_for_alpaca_before_any_network(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("OPTINSHANDEL_ALPACA_PAPER_API_KEY", PAPER_KEY)
    monkeypatch.setenv("OPTINSHANDEL_ALPACA_PAPER_API_SECRET", "secret")
    exit_code = main([
        "paper", "--broker", "alpaca",
        "--state", str(tmp_path / "s.json"), "--audit", str(tmp_path / "a.db"),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "OCC option symbols" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""
