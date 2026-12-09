"""Phase 11 Plan 01: Signal write correctness and cadence end-to-end tests.

Tests validating the cadence_due_at write → query → return cycle (CAD-02)
on the Python pipeline side.
"""

from datetime import datetime, timedelta


# ---------------------------------------------------------------------------
# TestAssignSignalWrites: Cadence computation validation
# ---------------------------------------------------------------------------


class TestAssignSignalWrites:
    """Validate cadence_due_at values as the JS client would compute them.

    These tests simulate what happens AFTER assignSignalFromCard() writes
    cadence_due_at to the database and the pipeline queries it.
    """

    def test_cadence_due_at_written(self):
        """Given a WARM_LEAD signal (cadence=7), _get_cadence_expired_candidates()
        returns the contact after 8 days."""
        from sqlmodel import create_engine, SQLModel, Session
        from src.database.models import Connection
        import src.pipeline.queue_generator as qg

        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        # WARM_LEAD cadence = 7 days; simulate contact assigned 8 days ago
        # i.e., cadence_due_at is in the past (expired)
        with Session(engine) as session:
            c = Connection(
                name="WarmLeadContact",
                cadence_due_at=datetime.utcnow() - timedelta(days=1),  # expired (was due 1 day ago after 7-day cadence)
                reconnect_score=80.0,
                email="warm@example.com",
            )
            session.add(c)
            session.commit()

            results = qg._get_cadence_expired_candidates(session, limit=10)

        assert len(results) == 1
        assert results[0].name == "WarmLeadContact"

    def test_archive_cadence_is_null(self):
        """Given an ARCHIVE signal, cadence_due_at is None in the database —
        _get_cadence_expired_candidates() does NOT return the contact."""
        from sqlmodel import create_engine, SQLModel, Session
        from src.database.models import Connection
        import src.pipeline.queue_generator as qg

        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            # ARCHIVE: cadence_due_at is None AND user_priority='never'
            archived = Connection(
                name="ArchivedContact",
                cadence_due_at=None,
                user_priority="never",
                reconnect_score=70.0,
                email="archive@example.com",
            )
            session.add(archived)
            session.commit()

            results = qg._get_cadence_expired_candidates(session, limit=10)

        assert len(results) == 0, (
            "ARCHIVE contact (cadence_due_at=None, user_priority='never') "
            "must NOT be returned by _get_cadence_expired_candidates()"
        )


# ---------------------------------------------------------------------------
# TestCadenceEndToEnd: _get_cadence_expired_candidates() query behaviour
# ---------------------------------------------------------------------------


class TestCadenceEndToEnd:
    """End-to-end tests for the cadence re-queuing query."""

    def test_cadence_query_finds_written_contact(self):
        """Given a connection with cadence_due_at in the past and reconnect_score
        set, _get_cadence_expired_candidates() returns it."""
        from sqlmodel import create_engine, SQLModel, Session
        from src.database.models import Connection
        import src.pipeline.queue_generator as qg

        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            c = Connection(
                name="ExpiredCadence",
                cadence_due_at=datetime.utcnow() - timedelta(days=2),
                reconnect_score=75.0,
                email="expired@example.com",
            )
            session.add(c)
            session.commit()

            results = qg._get_cadence_expired_candidates(session, limit=10)

        assert len(results) == 1
        assert results[0].name == "ExpiredCadence"

    def test_cadence_query_excludes_future_due(self):
        """Given a connection with cadence_due_at 7 days in the future,
        _get_cadence_expired_candidates() does NOT return it."""
        from sqlmodel import create_engine, SQLModel, Session
        from src.database.models import Connection
        import src.pipeline.queue_generator as qg

        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            c = Connection(
                name="FutureCadence",
                cadence_due_at=datetime.utcnow() + timedelta(days=7),
                reconnect_score=80.0,
                email="future@example.com",
            )
            session.add(c)
            session.commit()

            results = qg._get_cadence_expired_candidates(session, limit=10)

        assert len(results) == 0, (
            "Contact with future cadence_due_at must NOT be returned"
        )

    def test_cadence_query_excludes_archive(self):
        """Given a connection with cadence_due_at in the past but
        user_priority='never', _get_cadence_expired_candidates() does NOT return it."""
        from sqlmodel import create_engine, SQLModel, Session
        from src.database.models import Connection
        import src.pipeline.queue_generator as qg

        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            archived = Connection(
                name="ArchivedWithExpiredCadence",
                cadence_due_at=datetime.utcnow() - timedelta(days=1),
                user_priority="never",
                reconnect_score=65.0,
                email="archived_expired@example.com",
            )
            session.add(archived)
            session.commit()

            results = qg._get_cadence_expired_candidates(session, limit=10)

        assert len(results) == 0, (
            "ARCHIVE contact (user_priority='never') must be excluded even if cadence_due_at is past"
        )
