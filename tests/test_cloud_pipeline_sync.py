"""Pipeline edits made in the cloud (Reconnect MCP connector) survive push and come back on pull."""

from datetime import datetime, timedelta

import pytest
from sqlmodel import Session, create_engine

from src.database.engine import init_db
from src.database.models import Connection

T0 = datetime(2026, 12, 1, 12, 0, 0)
T1 = T0 + timedelta(days=3)


@pytest.fixture
def engines(tmp_path, monkeypatch):
    local = create_engine(f"sqlite:///{tmp_path / 'local.db'}")
    cloud = create_engine(f"sqlite:///{tmp_path / 'cloud.db'}")
    init_db(local)
    init_db(cloud)
    monkeypatch.setattr("src.sync.push.get_local_engine", lambda: local)
    monkeypatch.setattr("src.sync.push.get_cloud_engine", lambda: cloud)
    monkeypatch.setattr("src.sync.pull.get_local_engine", lambda: local)
    monkeypatch.setattr("src.sync.pull.get_cloud_engine", lambda: cloud)
    return local, cloud


def _add(engine, **fields):
    base = dict(id="c1", name="Ada Lovelace", reconnect_score=70.0, updated_at=datetime.utcnow())
    with Session(engine) as s:
        s.add(Connection(**{**base, **fields}))
        s.commit()


def _get(engine) -> Connection:
    with Session(engine) as s:
        return s.get(Connection, "c1")


def test_newer_cloud_pipeline_edit_survives_push_and_pulls_back(engines):
    from src.sync.pull import pull_from_cloud
    from src.sync.push import push_to_cloud

    local, cloud = engines
    _add(local, pipeline_stage="target", acquisition_role="buyer", pipeline_updated_at=T0)
    _add(cloud, pipeline_stage="meeting", acquisition_role="buyer", pipeline_notes="Call Tue",
         pipeline_updated_at=T1, last_contacted_at=T1)

    push_to_cloud()
    c = _get(cloud)
    assert (c.pipeline_stage, c.pipeline_notes, c.pipeline_updated_at) == ("meeting", "Call Tue", T1)
    assert c.last_contacted_at == T1

    stats = pull_from_cloud()
    l = _get(local)
    assert (l.pipeline_stage, l.pipeline_notes, l.pipeline_updated_at) == ("meeting", "Call Tue", T1)
    assert l.last_contacted_at == T1
    assert stats["pipeline_updated"] == 1


def test_newer_local_pipeline_edit_still_pushes(engines):
    from src.sync.push import push_to_cloud

    local, cloud = engines
    _add(local, pipeline_stage="proposal", pipeline_updated_at=T1)
    _add(cloud, pipeline_stage="meeting", pipeline_updated_at=T0)

    push_to_cloud()
    assert _get(cloud).pipeline_stage == "proposal"
