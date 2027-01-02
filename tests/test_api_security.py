"""Security hardening of the API (token gate, DoS guard, headers, pagination)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.audit_monitor import MemoryAuditLog
from app.config import Settings
from app.strategies import create_strategy


def _settings(tmp_path, **kwargs) -> Settings:
    return Settings(
        _env_file=None,
        audit_path=str(tmp_path / "api.jsonl"),
        paper_state_path=str(tmp_path / "paper_state.json"),
        **kwargs,
    )


def _client(tmp_path, *, audit: MemoryAuditLog | None = None, **kwargs) -> TestClient:
    return TestClient(
        create_app(_settings(tmp_path, **kwargs), audit_log=audit or MemoryAuditLog())
    )


# ------------------------------------------------------------------ token gate


def test_without_token_everything_stays_open(tmp_path):
    """Default (no OPTINSHANDEL_API_TOKEN): behaviour identical to before."""
    client = _client(tmp_path)
    assert client.get("/").status_code == 200
    assert client.get("/api/v1/kill-switch").status_code == 200
    assert client.get("/api/v1/paper/session").status_code == 200
    assert client.get("/api/v1/audit/events").status_code == 200


def test_token_gate_blocks_reads_and_writes_but_keeps_health_open(tmp_path):
    client = _client(tmp_path, api_token="topsecret")
    for path in (
        "/api/v1/kill-switch",
        "/api/v1/paper/session",
        "/api/v1/audit/events",
        "/api/v1/radar",
        "/journal",
        "/journal.csv",
    ):
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers={"X-API-Token": "wrong"}).status_code == 401, path
        assert client.get(path, headers={"X-API-Token": "topsecret"}).status_code == 200, path
    # Monitoring and the dashboard shell stay reachable so the shell can prompt.
    for path in ("/health", "/health/ready", "/metrics", "/"):
        assert client.get(path).status_code == 200, path


def test_token_gate_blocks_state_changing_posts(tmp_path):
    client = _client(tmp_path, api_token="topsecret")
    payload = {"reason": "audit", "actor": "test"}
    assert client.post("/api/v1/kill-switch/activate", json=payload).status_code == 401
    activated = client.post(
        "/api/v1/kill-switch/activate",
        json=payload,
        headers={"X-API-Token": "topsecret"},
    )
    assert activated.status_code == 200
    assert activated.json()["active"] is True
    # Without a token the switch cannot be lifted again.
    assert client.post("/api/v1/kill-switch/reset", json=payload).status_code == 401
    reset = client.post(
        "/api/v1/kill-switch/reset",
        json={**payload, "confirmation": "MANUAL_RESET"},
        headers={"X-API-Token": "topsecret"},
    )
    assert reset.status_code == 200


# --------------------------------------------------------------- DoS guard


def test_rate_limit_answers_429_beyond_the_budget(tmp_path):
    client = _client(tmp_path, api_rate_limit_per_minute=2)
    assert client.get("/api/v1/kill-switch").status_code == 200
    assert client.get("/api/v1/kill-switch").status_code == 200
    limited = client.get("/api/v1/kill-switch")
    assert limited.status_code == 429
    assert limited.json()["detail"] == "RATE_LIMITED"
    # Unrelated paths stay unaffected: the budget covers /api/* only.
    assert client.get("/health").status_code == 200


def test_request_body_cap_answers_413(tmp_path):
    client = _client(tmp_path, api_max_body_bytes=1024)
    big = {"reason": "x" * 2048, "actor": "test"}
    assert client.post("/api/v1/kill-switch/activate", json=big).status_code == 413


# ------------------------------------------------------------ hardening extras


def test_security_headers_on_every_response(tmp_path):
    client = _client(tmp_path)
    headers = client.get("/health").headers
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'self'" in headers["Content-Security-Policy"]


def test_audit_events_pagination_caps_the_dump(tmp_path):
    audit = MemoryAuditLog()
    for index in range(5):
        audit.append("test.event", {"index": index})
    client = _client(tmp_path, audit=audit)
    full = client.get("/api/v1/audit/events")
    assert full.status_code == 200
    assert len(full.json()) == 5  # default limit 200 keeps every event
    tail = client.get("/api/v1/audit/events", params={"limit": 2})
    assert len(tail.json()) == 2
    # The newest events win; the order stays chronological.
    assert [event["payload"]["index"] for event in tail.json()] == [3, 4]
    # The query parameter is hard-capped and cannot be abused.
    assert client.get("/api/v1/audit/events", params={"limit": 0}).status_code == 200
    assert client.get("/api/v1/audit/events", params={"limit": 10**9}).status_code == 200
    assert len(client.get("/api/v1/audit/events", params={"limit": 10**9}).json()) == 5


def test_audit_verify_is_cached_per_event_count(tmp_path):
    audit = MemoryAuditLog()
    client = _client(tmp_path, audit=audit)
    assert client.get("/health").json()["audit_verified"] is True
    audit.append("test.event", {"index": 1})
    assert client.get("/health").json()["audit_verified"] is True


def test_sqlite_audit_list_events_limit_returns_newest_first_chronological(tmp_path):
    from app.audit_monitor import SQLiteAuditLog

    audit = SQLiteAuditLog(str(tmp_path / "audit.sqlite3"))
    for index in range(6):
        audit.append("test.event", {"index": index})
    limited = audit.list_events(limit=3)
    assert [event.payload["index"] for event in limited] == [3, 4, 5]
    assert audit.count() == 6
    assert [event.payload["index"] for event in audit.list_events()][-1] == 5
    audit.close()


# ------------------------------------------------------------- private files


def test_write_private_text_sets_owner_only_permissions(tmp_path):
    import os

    from app.utils import write_private_text

    path = tmp_path / "sub" / "state.json"
    write_private_text(path, '{"a": 1}')
    mode = os.stat(path).st_mode & 0o777
    assert mode == 0o600
    # Rewriting tightens a previously wide-open file as well.
    os.chmod(path, 0o644)
    write_private_text(path, '{"a": 2}')
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert path.read_text(encoding="utf-8") == '{"a": 2}'


def test_paper_state_and_kill_switch_files_are_owner_only(tmp_path):
    import os

    from app.kill_switch_file import write_kill_switch

    state = tmp_path / "paper_state.json"
    from app.paper_session import PaperSession

    PaperSession(create_strategy("playbook3535")).save_state(state)
    assert os.stat(state).st_mode & 0o777 == 0o600

    kill = tmp_path / "kill_switch.json"
    write_kill_switch(kill, {"active": True, "reason": "x", "actor": "t", "activated_at": None})
    assert os.stat(kill).st_mode & 0o777 == 0o600


# ------------------------------------------------------- IntentRegistry lock


def test_intent_registry_is_bounded_and_thread_safe(intent):
    """Concurrent remember/get must never corrupt the bounded store."""
    import threading

    from app.execution_engine.engine import IntentRegistry

    registry = IntentRegistry(max_entries=64)
    intents = [
        intent.model_copy(
            update={"intent_id": f"intent-{index}", "idempotency_key": f"key-{index}"}
        )
        for index in range(200)
    ]

    def remember_all():
        for item in intents:
            registry.remember(item.intent_id, item)

    threads = [threading.Thread(target=remember_all) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(registry) == 64
    assert registry.get("intent-199") is intents[-1]
    assert "intent-0" not in registry  # evicted by the bounded store
