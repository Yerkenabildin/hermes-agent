import json

from hermes_state import SessionDB
from gateway.session_context import (
    _VAR_MAP,
    _UNSET,
    set_session_vars,
    clear_session_vars,
    get_session_env,
)


def test_gateway_topic_context_upsert_and_fetch_is_thread_scoped(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")

    ctx = db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="default",
        chat_name="Sana",
        topic_name="Hermes docs patch",
        purpose="Keep topic context after /new.",
        facts=["/new clears transcript only."],
        open_loops=["Implement prompt injection."],
        skills=["hermes-agent", "obsidian"],
    )

    assert ctx["topic_name"] == "Hermes docs patch"
    assert ctx["purpose"] == "Keep topic context after /new."
    assert ctx["facts"] == ["/new clears transcript only."]
    assert ctx["open_loops"] == ["Implement prompt injection."]
    assert ctx["skills"] == ["hermes-agent", "obsidian"]

    fetched = db.get_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="default",
    )
    assert fetched == ctx

    assert db.get_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="206",
        profile="default",
    ) is None


def test_gateway_topic_context_partial_update_preserves_existing_lists(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        topic_name="Old",
        purpose="Old purpose",
        facts=["stable fact"],
        open_loops=["old loop"],
        skills=["hermes-agent"],
    )

    updated = db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        topic_name="New",
        purpose="New purpose",
    )

    assert updated["topic_name"] == "New"
    assert updated["purpose"] == "New purpose"
    assert updated["facts"] == ["stable fact"]
    assert updated["open_loops"] == ["old loop"]
    assert updated["skills"] == ["hermes-agent"]


def test_gateway_topic_context_workdir_set_and_clear(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")

    # Setter creates the row when absent.
    ctx = db.set_gateway_topic_context_workdir(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="default",
        workdir="/srv/project",
    )
    assert ctx["workdir"] == "/srv/project"

    # Clearing writes NULL (COALESCE upsert could not express this).
    cleared = db.set_gateway_topic_context_workdir(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="default",
        workdir=None,
    )
    assert cleared["workdir"] is None


def test_gateway_topic_context_workdir_preserved_across_upsert(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.set_gateway_topic_context_workdir(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        workdir="/srv/project",
    )

    updated = db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        topic_name="Notes",
        purpose="Project workspace.",
    )

    assert updated["topic_name"] == "Notes"
    assert updated["workdir"] == "/srv/project"


def test_gateway_topic_context_migration_adds_workdir_column(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")

    # Hand-create the table with the OLD schema (no workdir column).
    with db._lock:
        db._conn.execute(
            """
            CREATE TABLE gateway_topic_contexts (
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                profile TEXT NOT NULL DEFAULT 'default',
                chat_name TEXT,
                topic_name TEXT,
                purpose TEXT,
                facts_json TEXT NOT NULL DEFAULT '[]',
                open_loops_json TEXT NOT NULL DEFAULT '[]',
                skills_json TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (platform, chat_id, thread_id, profile)
            )
            """
        )
        db._conn.execute(
            """
            INSERT INTO gateway_topic_contexts (
                platform, chat_id, thread_id, profile, topic_name,
                created_at, updated_at
            ) VALUES ('telegram', '-1001', '205', 'default', 'Old', 1, 1)
            """
        )
        db._conn.commit()

    db.apply_gateway_topic_context_migration()

    with db._lock:
        cols = {row[1] for row in db._conn.execute(
            "PRAGMA table_info(gateway_topic_contexts)"
        ).fetchall()}
    assert "workdir" in cols

    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="-1001", thread_id="205"
    )
    assert "workdir" in ctx
    assert ctx["workdir"] is None

    # Idempotent: a second call must not raise or duplicate the column.
    db.apply_gateway_topic_context_migration()


def test_gateway_topic_context_handles_corrupt_json_as_empty_lists(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.apply_gateway_topic_context_migration()

    with db._lock:
        db._conn.execute(
            """
            INSERT INTO gateway_topic_contexts (
                platform, chat_id, thread_id, profile, facts_json,
                open_loops_json, skills_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1)
            """,
            ("telegram", "-1001", "205", "default", "not-json", json.dumps(["loop"]), "{}"),
        )
        db._conn.commit()

    ctx = db.get_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
    )

    assert ctx["facts"] == []
    assert ctx["open_loops"] == ["loop"]
    assert ctx["skills"] == []


def test_delete_gateway_topic_context_removes_existing_row(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        topic_name="Notes",
    )

    assert db.delete_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
    ) is True

    assert db.get_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
    ) is None


def test_delete_gateway_topic_context_missing_row_returns_false(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.apply_gateway_topic_context_migration()

    assert db.delete_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="does-not-exist",
    ) is False


def test_delete_gateway_topic_context_is_profile_scoped(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="default",
        topic_name="Default profile",
    )
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="work",
        topic_name="Work profile",
    )

    assert db.delete_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="default",
    ) is True

    # Only the matching (platform, chat_id, thread_id, profile) tuple is removed.
    assert db.get_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="default",
    ) is None
    surviving = db.get_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        profile="work",
    )
    assert surviving is not None
    assert surviving["topic_name"] == "Work profile"


def test_upsert_clear_semantics_empty_list_clears_none_preserves(tmp_path):
    """Pin the COALESCE upsert semantics for list fields.

    skills=[] writes an empty list (clears), while skills=None preserves the
    existing value. This asymmetry comes from _encode_gateway_topic_context_list:
    [] encodes to the JSON string "[]" (a non-NULL value COALESCE keeps), None
    encodes to None (NULL, so COALESCE falls back to the stored column).
    """
    db = SessionDB(db_path=tmp_path / "state.db")
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        facts=["keep me"],
        open_loops=["loop"],
        skills=["hermes-agent"],
    )

    # skills=None preserves; open_loops=[] clears to empty; facts omitted preserves.
    updated = db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        skills=None,
        open_loops=[],
    )
    assert updated["skills"] == ["hermes-agent"]  # None preserved
    assert updated["open_loops"] == []            # [] cleared
    assert updated["facts"] == ["keep me"]        # omitted (None) preserved


def test_upsert_clear_semantics_purpose_empty_string_preserves(tmp_path):
    """purpose="" and purpose=None both preserve the stored value.

    _clean_gateway_topic_context_field("") strips to a falsy string and returns
    None, so an empty string is indistinguishable from None at the SQL layer —
    COALESCE keeps the existing purpose. There is no way to clear purpose to
    NULL through upsert (mirrors the workdir setter's rationale).
    """
    db = SessionDB(db_path=tmp_path / "state.db")
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        purpose="Original purpose",
    )

    via_empty = db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        purpose="",
    )
    assert via_empty["purpose"] == "Original purpose"

    via_none = db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-1001",
        thread_id="205",
        purpose=None,
    )
    assert via_none["purpose"] == "Original purpose"


def test_session_profile_contextvar_binds_and_clears():
    """HERMES_SESSION_PROFILE is wired through the session contextvar plumbing."""
    assert "HERMES_SESSION_PROFILE" in _VAR_MAP

    tokens = set_session_vars(platform="telegram", profile="work")
    try:
        assert get_session_env("HERMES_SESSION_PROFILE") == "work"
    finally:
        clear_session_vars(tokens)
    assert get_session_env("HERMES_SESSION_PROFILE") == ""
    # Reset to the "never set" sentinel so this shared-thread contextvar does
    # not leak an explicit "" into other tests.
    _VAR_MAP["HERMES_SESSION_PROFILE"].set(_UNSET)
