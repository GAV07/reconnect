"""Phase 7 Plan 01: Signal Foundation tests.

Tests for ContactSignal, ContactNote models and new fields on Connection/OutreachQueueItem/UserProfile.
"""

from datetime import datetime


# ---------------------------------------------------------------------------
# Task 1: Model field and structure tests
# ---------------------------------------------------------------------------

class TestContactSignalModel:
    """ContactSignal model has correct tablename and required fields."""

    def test_contact_signal_tablename(self):
        from src.database.models import ContactSignal
        cs = ContactSignal(connection_id="test-uuid", signal="WARM_LEAD")
        assert cs.__tablename__ == "contact_signals"

    def test_contact_signal_uuid_pk(self):
        from src.database.models import ContactSignal
        cs1 = ContactSignal(connection_id="x", signal="NURTURE")
        cs2 = ContactSignal(connection_id="x", signal="NURTURE")
        assert cs1.id is not None
        assert cs2.id is not None
        assert cs1.id != cs2.id

    def test_contact_signal_required_fields(self):
        from src.database.models import ContactSignal
        cs = ContactSignal(connection_id="conn-1", signal="ARCHIVE")
        assert cs.connection_id == "conn-1"
        assert cs.signal == "ARCHIVE"

    def test_contact_signal_optional_context(self):
        from src.database.models import ContactSignal
        cs = ContactSignal(connection_id="x", signal="WARM_LEAD", signal_context="Hot intro from meetup")
        assert cs.signal_context == "Hot intro from meetup"

    def test_contact_signal_assigned_by_default(self):
        from src.database.models import ContactSignal
        cs = ContactSignal(connection_id="x", signal="SYNERGY")
        assert cs.assigned_by == "user"

    def test_contact_signal_assigned_at_defaults_to_now(self):
        from src.database.models import ContactSignal
        before = datetime.utcnow()
        cs = ContactSignal(connection_id="x", signal="RECONNECT")
        after = datetime.utcnow()
        assert before <= cs.assigned_at <= after


class TestContactNoteModel:
    """ContactNote model has correct tablename and required fields."""

    def test_contact_note_tablename(self):
        from src.database.models import ContactNote
        cn = ContactNote(connection_id="test-uuid", note_text="This is a note")
        assert cn.__tablename__ == "contact_notes"

    def test_contact_note_uuid_pk(self):
        from src.database.models import ContactNote
        cn1 = ContactNote(connection_id="x", note_text="note 1")
        cn2 = ContactNote(connection_id="x", note_text="note 2")
        assert cn1.id is not None
        assert cn2.id is not None
        assert cn1.id != cn2.id

    def test_contact_note_required_fields(self):
        from src.database.models import ContactNote
        cn = ContactNote(connection_id="conn-1", note_text="Meeting follow-up")
        assert cn.connection_id == "conn-1"
        assert cn.note_text == "Meeting follow-up"

    def test_contact_note_timestamps_default(self):
        from src.database.models import ContactNote
        before = datetime.utcnow()
        cn = ContactNote(connection_id="x", note_text="test")
        after = datetime.utcnow()
        assert before <= cn.created_at <= after
        assert before <= cn.updated_at <= after


class TestExistingModelNewFields:
    """New nullable fields added to Connection, OutreachQueueItem, UserProfile."""

    def test_connection_has_latest_signal(self):
        from src.database.models import Connection
        conn = Connection(name="Alice Smith")
        assert hasattr(conn, "latest_signal")
        assert conn.latest_signal is None

    def test_connection_has_cadence_due_at(self):
        from src.database.models import Connection
        conn = Connection(name="Alice Smith")
        assert hasattr(conn, "cadence_due_at")
        assert conn.cadence_due_at is None

    def test_outreach_queue_item_has_signal(self):
        from src.database.models import OutreachQueueItem
        item = OutreachQueueItem(connection_id="x", channel="email")
        assert hasattr(item, "signal")
        assert item.signal is None

    def test_outreach_queue_item_has_signal_context(self):
        from src.database.models import OutreachQueueItem
        item = OutreachQueueItem(connection_id="x", channel="email")
        assert hasattr(item, "signal_context")
        assert item.signal_context is None

    def test_outreach_queue_item_has_mini_key_factors(self):
        from src.database.models import OutreachQueueItem
        item = OutreachQueueItem(connection_id="x", channel="email")
        assert hasattr(item, "mini_key_factors")
        assert item.mini_key_factors is None

    def test_user_profile_has_current_projects(self):
        from src.database.models import UserProfile
        up = UserProfile(name="Gavin")
        assert hasattr(up, "current_projects")
        assert up.current_projects is None

    def test_user_profile_has_goals_structured(self):
        from src.database.models import UserProfile
        up = UserProfile(name="Gavin")
        assert hasattr(up, "goals_structured")
        assert up.goals_structured is None


class TestDatabaseInit:
    """Both new models are importable from src.database."""

    def test_contact_signal_in_database_init(self):
        from src.database import ContactSignal
        cs = ContactSignal(connection_id="x", signal="WARM_LEAD")
        assert cs.__tablename__ == "contact_signals"

    def test_contact_note_in_database_init(self):
        from src.database import ContactNote
        cn = ContactNote(connection_id="x", note_text="test")
        assert cn.__tablename__ == "contact_notes"

    def test_contact_signal_in_all(self):
        import src.database
        assert "ContactSignal" in src.database.__all__

    def test_contact_note_in_all(self):
        import src.database
        assert "ContactNote" in src.database.__all__

    def test_engagement_signal_not_confused(self):
        """EngagementSignal (existing) is separate from ContactSignal (new)."""
        from src.database.models import EngagementSignal, ContactSignal
        assert EngagementSignal.__tablename__ == "engagement_signals"
        assert ContactSignal.__tablename__ == "contact_signals"


# ---------------------------------------------------------------------------
# Plan 02: Sync field and model import tests
# ---------------------------------------------------------------------------

class TestSyncFieldUpdates:
    """CONNECTION_SYNC_FIELDS includes the new signal foundation fields (Plan 02)."""

    def test_connection_sync_fields_updated(self):
        from src.sync.push import CONNECTION_SYNC_FIELDS
        assert "latest_signal" in CONNECTION_SYNC_FIELDS, (
            "latest_signal must be in CONNECTION_SYNC_FIELDS for cloud sync"
        )
        assert "cadence_due_at" in CONNECTION_SYNC_FIELDS, (
            "cadence_due_at must be in CONNECTION_SYNC_FIELDS for cloud sync"
        )

    def test_contact_signal_sync_stats_key(self):
        """push.py stats dict must include contact_signals key."""
        import inspect
        import src.sync.push as push_mod
        source = inspect.getsource(push_mod)
        assert '"contact_signals": 0' in source or "'contact_signals': 0" in source, (
            "contact_signals must be initialized in push_to_cloud stats dict"
        )

    def test_contact_notes_sync_stats_key(self):
        """push.py stats dict must include contact_notes key."""
        import inspect
        import src.sync.push as push_mod
        source = inspect.getsource(push_mod)
        assert '"contact_notes": 0' in source or "'contact_notes': 0" in source, (
            "contact_notes must be initialized in push_to_cloud stats dict"
        )


class TestModelsImportable:
    """ContactSignal and ContactNote are importable with correct tablenames."""

    def test_models_importable(self):
        from src.database.models import ContactSignal, ContactNote
        assert ContactSignal.__tablename__ == "contact_signals"
        assert ContactNote.__tablename__ == "contact_notes"

    def test_contact_signal_importable_from_push(self):
        """push.py must import ContactSignal for sync sections."""
        import src.sync.push as push_mod
        assert hasattr(push_mod, "ContactSignal"), (
            "ContactSignal must be imported in push.py for sync"
        )

    def test_contact_note_importable_from_push(self):
        """push.py must import ContactNote for sync sections."""
        import src.sync.push as push_mod
        assert hasattr(push_mod, "ContactNote"), (
            "ContactNote must be imported in push.py for sync"
        )
