"""Enrichment order, back-off on failures, and no placeholder data without a key."""

import functools
from datetime import datetime, timedelta

import pytest
from sqlmodel import Session, create_engine

from src.database import engine as engine_mod
from src.database.engine import init_db
from src.database.models import Connection, EnrichmentAttempt
from src.pipeline.profile_text import build_profile_text

NOW = datetime(2026, 12, 9, 12, 0, 0)


@pytest.fixture
def db(tmp_path, monkeypatch):
    eng = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(eng)
    session_for_test = functools.partial(engine_mod.get_session, eng)
    monkeypatch.setattr("src.pipeline.enrichment_planner.get_session", session_for_test)
    monkeypatch.setattr("src.ingestion.rapidapi_linkedin.get_session", session_for_test)
    return eng


def add(eng, cid, **fields):
    base = dict(id=cid, name=cid, linkedin_url=f"https://www.linkedin.com/in/{cid}")
    with Session(eng) as s:
        s.add(Connection(**{**base, **fields}))
        s.commit()


def test_buckets_in_order_with_reasons(db):
    from src.pipeline.enrichment_planner import plan_enrichment

    add(db, "deal", pipeline_stage="meeting", acquisition_role="buyer", pre_score=40, pre_score_tier=2)
    add(db, "fresh_deal", pipeline_stage="target", enriched_at=NOW - timedelta(days=10))  # recent: skip
    add(db, "new", connected_on=NOW - timedelta(days=20), pre_score=50, pre_score_tier=2)
    add(db, "talked", message_count=12, last_message_date=NOW - timedelta(days=5), pre_score=45, pre_score_tier=2)
    add(db, "fit_high", pre_score=90, pre_score_tier=1)
    add(db, "fit_low", pre_score=55, pre_score_tier=2)
    add(db, "tier3", pre_score=20, pre_score_tier=3)
    add(db, "stale", enriched_at=NOW - timedelta(days=400), reconnect_score=80)
    add(db, "no_url", linkedin_url=None, message_count=3)
    add(db, "hidden", user_priority="never", message_count=3)

    plan = plan_enrichment(budget=10, now=NOW)  # 1 slot reserved for refresh
    order = [(p["id"], p["bucket"]) for p in plan]
    assert order == [
        ("deal", "priority"),
        ("new", "new_connection"),
        ("talked", "relationship"),
        ("fit_high", "goal_fit"),
        ("fit_low", "goal_fit"),
        ("stale", "refresh"),
    ]
    reasons = {p["id"]: p["reason"] for p in plan}
    assert "pipeline" in reasons["deal"]
    assert "12 messages" in reasons["talked"]
    assert "days old" in reasons["stale"]


def test_failed_contacts_back_off_until_their_url_changes(db):
    from src.pipeline.enrichment_planner import plan_enrichment

    add(db, "dead", pre_score=95, pre_score_tier=1)
    add(db, "renamed", pre_score=94, pre_score_tier=1)
    add(db, "ok", pre_score=60, pre_score_tier=1)
    with Session(db) as s:
        for cid in ("dead", "renamed"):
            s.add(EnrichmentAttempt(
                connection_id=cid, linkedin_url=f"https://www.linkedin.com/in/{cid}",
                attempts=1, last_status="not_found", retry_after=NOW + timedelta(days=30),
            ))
        s.get(Connection, "renamed").linkedin_url = "https://www.linkedin.com/in/renamed-2"
        s.commit()

    ids = [p["id"] for p in plan_enrichment(budget=5, now=NOW)]
    assert ids == ["renamed", "ok"]


def test_not_found_is_recorded_and_quota_stops(db, monkeypatch):
    from src.ingestion import rapidapi_linkedin as rl

    add(db, "gone")
    monkeypatch.setattr(rl.settings, "rapidapi_key", "test-key")

    class Resp:
        def __init__(self, code, text):
            self.status_code, self.text = code, text

    monkeypatch.setattr(rl.requests, "get", lambda *a, **k: Resp(404, '{"message":"not found"}'))
    assert rl.enrich_connection("gone") == "not_found"
    with Session(db) as s:
        attempt = s.get(EnrichmentAttempt, "gone")
        assert attempt.last_status == "not_found"
        assert attempt.retry_after > datetime.utcnow() + timedelta(days=80)
        assert s.get(Connection, "gone").enriched_at is None

    monkeypatch.setattr(rl.requests, "get", lambda *a, **k: Resp(429, "quota exceeded"))
    with pytest.raises(rl.EnrichmentError) as exc:
        rl.enrich_connection("gone")
    assert exc.value.kind == "quota"


def test_missing_key_never_writes_placeholder_data(db, monkeypatch):
    from src.ingestion import rapidapi_linkedin as rl

    add(db, "someone")
    monkeypatch.setattr(rl.settings, "rapidapi_key", "")
    with pytest.raises(rl.EnrichmentError) as exc:
        rl.enrich_connection("someone")
    assert exc.value.kind == "no_key"
    with Session(db) as s:
        c = s.get(Connection, "someone")
        assert c.raw_enrichment is None and c.enriched_at is None


def test_unenriched_contacts_are_searchable_with_a_role():
    assert build_profile_text(Connection(id="a", name="Ana Ruiz", current_role="Program Officer",
                                         current_company="Knight Foundation"))
    assert build_profile_text(Connection(id="b", name="Just A Name")) == ""


def test_llm_prescore_leaves_room_for_every_score(monkeypatch):
    """50 contacts need ~750 output tokens; a 500 cap truncated the JSON for years."""
    import json as _json
    from types import SimpleNamespace

    from src.database.models import UserProfile
    from src.llm import prescoring

    seen = {}

    class FakeCompletions:
        def create(self, **kwargs):
            seen.update(kwargs)
            scores = [{"index": i + 1, "score": 70} for i in range(50)]
            msg = SimpleNamespace(content=_json.dumps({"scores": scores}))
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    class FakeOpenAI:
        def __init__(self, **_):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(prescoring, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(prescoring.settings, "openai_api_key", "test")
    conns = [Connection(id=str(i), name=f"P{i}", current_role="Director") for i in range(50)]
    results = prescoring.batch_prescore_llm(conns, UserProfile(id=1, name="Me"), batch_size=50)
    assert len(results) == 50
    assert seen["max_tokens"] >= 50 * 15
