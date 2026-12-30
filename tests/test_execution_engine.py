

def test_intent_registry_evicts_oldest_entries(intent):
    """Fix: long-running sessions kept every intent forever (unbounded memory)."""
    from app.execution_engine.engine import IntentRegistry

    registry = IntentRegistry(max_entries=3)
    for n in range(5):
        registry.remember(f"i-{n}", intent.model_copy(update={"intent_id": f"i-{n}"}))
    assert len(registry) == 3
    assert registry.get("i-0") is None, "oldest intents must be evicted"
    assert registry.get("i-2") is not None
    # Re-remembering a key refreshes its recency instead of duplicating it.
    registry.remember("i-3", intent.model_copy(update={"intent_id": "i-3"}))
    assert len(registry) == 3
    registry.remember("i-4", intent.model_copy(update={"intent_id": "i-4"}))
    assert registry.get("i-3") is not None and registry.get("i-4") is not None
    # The next overflow evicts the oldest surviving entry (i-2).
    registry.remember("i-5", intent.model_copy(update={"intent_id": "i-5"}))
    assert registry.get("i-2") is None
    assert registry.get("i-5") is not None


def test_engine_and_alpaca_adapter_use_bounded_intent_registry():
    from app.execution_engine import ExecutionEngine
    from app.execution_engine.alpaca_paper import AlpacaPaperBrokerAdapter
    from app.execution_engine.engine import IntentRegistry

    engine = ExecutionEngine()
    assert isinstance(engine._intents, IntentRegistry)
    broker = AlpacaPaperBrokerAdapter("PKTESTPAPERKEY123", "secret")
    assert isinstance(broker._intents, IntentRegistry)
