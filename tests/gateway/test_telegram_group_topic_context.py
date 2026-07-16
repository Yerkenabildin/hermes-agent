import contextvars
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import MessageEvent
from gateway.run import GatewayRunner
from gateway.session import SessionContext, SessionEntry, SessionSource, build_session_context_prompt
from hermes_state import AsyncSessionDB, SessionDB


def _telegram_group_topic_source(thread_id: str = "205") -> SessionSource:
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="-100123",
        chat_name="Sana",
        chat_type="group",
        user_id="208214988",
        user_name="tester",
        thread_id=thread_id,
    )


def _telegram_dm_topic_source(thread_id: str | None = "17585") -> SessionSource:
    """A Telegram DM that lives inside a user-created DM topic/thread.

    chat_type is "dm" (not "group"), but the source still carries a thread_id,
    which is what makes /context applicable.
    """
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="208214988",
        chat_name="tester",
        chat_type="dm",
        user_id="208214988",
        thread_id=thread_id,
    )


def _make_runner(session_db: SessionDB):
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(
        platforms={Platform.TELEGRAM: PlatformConfig(enabled=True, token="***")}
    )
    runner._session_db = AsyncSessionDB(session_db)
    runner.session_store = MagicMock()
    runner.session_store.get_or_create_session.return_value = SessionEntry(
        session_key="agent:main:telegram:group:-100123:205",
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="group",
        origin=_telegram_group_topic_source(),
    )
    runner._is_user_authorized = lambda _source: True
    return runner


def test_session_context_prompt_includes_persistent_topic_context():
    context = SessionContext(
        source=_telegram_group_topic_source(),
        connected_platforms=[Platform.TELEGRAM],
        home_channels={},
        shared_multi_user_session=True,
        topic_context_prompt=(
            "Telegram group topic context (persistent, compact metadata; not chat history):\n"
            "Topic: Hermes docs patch\n"
            "Purpose: Keep topic context after /new."
        ),
    )

    prompt = build_session_context_prompt(context)

    assert "## Current Session Context" in prompt
    assert "Telegram group topic context" in prompt
    assert "Topic: Hermes docs patch" in prompt
    assert "Purpose: Keep topic context after /new." in prompt


@pytest.mark.asyncio
async def test_group_topic_command_set_and_show_persistent_context(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_group_topic_source()

    set_event = MessageEvent(
        text="/context set Hermes docs patch :: Keep topic context after /new.",
        source=source,
        message_id="m1",
    )
    set_result = await runner._handle_context_command(set_event)

    assert "Topic context saved" in set_result

    show_event = MessageEvent(text="/context", source=source, message_id="m2")
    show_result = await runner._handle_context_command(show_event)

    assert "Hermes docs patch" in show_result
    assert "Keep topic context after /new." in show_result

    ctx = db.get_gateway_topic_context(
        platform="telegram",
        chat_id="-100123",
        thread_id="205",
    )
    assert ctx["topic_name"] == "Hermes docs patch"
    assert ctx["purpose"] == "Keep topic context after /new."


@pytest.mark.asyncio
async def test_load_group_topic_context_prompt_is_thread_scoped(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-100123",
        thread_id="205",
        chat_name="Sana",
        topic_name="Hermes docs patch",
        purpose="Keep topic context after /new.",
        facts=["/new clears transcript only."],
    )
    runner = _make_runner(db)

    prompt_205 = await runner._load_gateway_topic_context_prompt(_telegram_group_topic_source("205"))
    prompt_206 = await runner._load_gateway_topic_context_prompt(_telegram_group_topic_source("206"))

    assert "Hermes docs patch" in prompt_205
    assert "/new clears transcript only." in prompt_205
    assert prompt_206 == ""


@pytest.mark.asyncio
async def test_topic_workdir_set_show_and_clear(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_group_topic_source()
    workdir = tmp_path / "project"
    workdir.mkdir()

    set_result = await runner._handle_context_command(
        MessageEvent(text=f"/context workdir {workdir}", source=source, message_id="m1")
    )
    assert str(workdir) in set_result
    assert "/new" in set_result

    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="-100123", thread_id="205"
    )
    assert ctx["workdir"] == str(workdir)

    show_result = await runner._handle_context_command(
        MessageEvent(text="/context workdir show", source=source, message_id="m2")
    )
    assert str(workdir) in show_result

    clear_result = await runner._handle_context_command(
        MessageEvent(text="/context workdir clear", source=source, message_id="m3")
    )
    assert "cleared" in clear_result.lower()
    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="-100123", thread_id="205"
    )
    assert ctx["workdir"] is None


@pytest.mark.asyncio
async def test_topic_workdir_validation_rejects_relative_and_missing(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_group_topic_source()

    rel = await runner._handle_context_command(
        MessageEvent(text="/context workdir relative/path", source=source, message_id="m1")
    )
    assert "absolute" in rel.lower()

    missing = await runner._handle_context_command(
        MessageEvent(
            text=f"/context workdir {tmp_path / 'does-not-exist'}",
            source=source,
            message_id="m2",
        )
    )
    assert "does not exist" in missing.lower()

    # Nothing was persisted by the rejected attempts.
    assert db.get_gateway_topic_context(
        platform="telegram", chat_id="-100123", thread_id="205"
    ) is None


@pytest.mark.asyncio
async def test_topic_workdir_expands_home(tmp_path, monkeypatch):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_group_topic_source()
    home = tmp_path / "home"
    (home / "proj").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))

    result = await runner._handle_context_command(
        MessageEvent(text="/context workdir ~/proj", source=source, message_id="m1")
    )
    assert str(home / "proj") in result
    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="-100123", thread_id="205"
    )
    assert ctx["workdir"] == str(home / "proj")


@pytest.mark.asyncio
async def test_topic_show_includes_workdir_line(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    workdir = tmp_path / "proj"
    workdir.mkdir()
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="-100123",
        thread_id="205",
        topic_name="Notes",
        purpose="Project workspace.",
    )
    db.set_gateway_topic_context_workdir(
        platform="telegram",
        chat_id="-100123",
        thread_id="205",
        workdir=str(workdir),
    )
    runner = _make_runner(db)

    show_result = await runner._handle_context_command(
        MessageEvent(text="/context", source=_telegram_group_topic_source(), message_id="m1")
    )
    assert f"Workdir: {workdir}" in show_result


def test_set_session_env_pins_topic_workdir_cwd(tmp_path):
    from agent.runtime_cwd import resolve_agent_cwd, resolve_context_cwd

    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    runner.adapters = {}
    workdir = tmp_path / "proj"
    workdir.mkdir()
    context = SessionContext(
        source=_telegram_group_topic_source(),
        connected_platforms=[Platform.TELEGRAM],
        home_channels={},
        topic_workdir=str(workdir),
        session_key="agent:main:telegram:group:-100123:205",
    )

    def _check():
        tokens = runner._set_session_env(context)
        try:
            assert resolve_agent_cwd() == workdir
            assert resolve_context_cwd() == workdir
        finally:
            runner._clear_session_env(tokens)
        # After clearing, the session override is gone.
        assert resolve_context_cwd() != workdir

    contextvars.copy_context().run(_check)


def test_topic_workdir_eager_loads_agents_md(tmp_path):
    from agent.prompt_builder import build_context_files_prompt
    from agent.runtime_cwd import resolve_context_cwd, set_session_cwd

    workdir = tmp_path / "proj"
    workdir.mkdir()
    (workdir / "AGENTS.md").write_text("Follow the project style guide.\n")
    (workdir / "CLAUDE.md").write_text("This should be shadowed by AGENTS.md.\n")

    def _check():
        set_session_cwd(str(workdir))
        cwd = resolve_context_cwd()
        prompt = build_context_files_prompt(cwd=str(cwd))
        assert "Follow the project style guide." in prompt
        assert "## AGENTS.md" in prompt
        assert "shadowed by AGENTS.md" not in prompt

    contextvars.copy_context().run(_check)


# ──────────────────────────────────────────────────────────────────────
# /context — the successor slash command. Works for ANY Telegram source
# that carries a thread_id, including DM topics (chat_type="dm").
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_context_set_persists_topic_name_and_purpose_in_dm_topic(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_dm_topic_source()

    result = await runner._handle_context_command(
        MessageEvent(
            text="/context set Балдырған :: Подготовка постов",
            source=source,
            message_id="m1",
        )
    )
    assert "Балдырған" in result

    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="208214988", thread_id="17585"
    )
    assert ctx is not None
    assert ctx["topic_name"] == "Балдырған"
    assert ctx["purpose"] == "Подготовка постов"


@pytest.mark.asyncio
async def test_bare_context_reads_record_back_in_dm_topic(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_dm_topic_source()

    await runner._handle_context_command(
        MessageEvent(
            text="/context set Балдырған :: Подготовка постов",
            source=source,
            message_id="m1",
        )
    )

    show_result = await runner._handle_context_command(
        MessageEvent(text="/context", source=source, message_id="m2")
    )
    assert "Балдырған" in show_result
    assert "Подготовка постов" in show_result


@pytest.mark.asyncio
async def test_context_workdir_set_and_clear_in_dm_topic(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_dm_topic_source()
    workdir = tmp_path / "project"
    workdir.mkdir()

    set_result = await runner._handle_context_command(
        MessageEvent(text=f"/context workdir {workdir}", source=source, message_id="m1")
    )
    assert str(workdir) in set_result

    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="208214988", thread_id="17585"
    )
    assert ctx["workdir"] == str(workdir)

    clear_result = await runner._handle_context_command(
        MessageEvent(text="/context workdir clear", source=source, message_id="m2")
    )
    assert "cleared" in clear_result.lower()

    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="208214988", thread_id="17585"
    )
    assert ctx["workdir"] is None


@pytest.mark.asyncio
async def test_context_workdir_rejects_relative_and_missing_in_dm_topic(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_dm_topic_source()

    rel = await runner._handle_context_command(
        MessageEvent(text="/context workdir relative/path", source=source, message_id="m1")
    )
    assert "absolute" in rel.lower()

    missing = await runner._handle_context_command(
        MessageEvent(
            text=f"/context workdir {tmp_path / 'does-not-exist'}",
            source=source,
            message_id="m2",
        )
    )
    assert "does not exist" in missing.lower()

    # Rejected attempts must not persist a row.
    assert db.get_gateway_topic_context(
        platform="telegram", chat_id="208214988", thread_id="17585"
    ) is None


@pytest.mark.asyncio
async def test_context_skills_persist_in_dm_topic(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_dm_topic_source()

    result = await runner._handle_context_command(
        MessageEvent(text="/context skills alpha, beta", source=source, message_id="m1")
    )
    assert "alpha" in result
    assert "beta" in result

    ctx = db.get_gateway_topic_context(
        platform="telegram", chat_id="208214988", thread_id="17585"
    )
    assert ctx["skills"] == ["alpha", "beta"]


@pytest.mark.asyncio
async def test_context_clear_deletes_row_entirely_in_dm_topic(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_dm_topic_source()

    await runner._handle_context_command(
        MessageEvent(
            text="/context set Балдырған :: Подготовка постов",
            source=source,
            message_id="m1",
        )
    )
    assert db.get_gateway_topic_context(
        platform="telegram", chat_id="208214988", thread_id="17585"
    ) is not None

    clear_result = await runner._handle_context_command(
        MessageEvent(text="/context clear", source=source, message_id="m2")
    )
    assert "clear" in clear_result.lower()

    # The whole row is gone, not just blanked fields.
    assert db.get_gateway_topic_context(
        platform="telegram", chat_id="208214988", thread_id="17585"
    ) is None


@pytest.mark.asyncio
async def test_context_without_thread_id_warns_and_writes_nothing(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    runner = _make_runner(db)
    source = _telegram_dm_topic_source(thread_id=None)

    result = await runner._handle_context_command(
        MessageEvent(
            text="/context set Балдырған :: Подготовка постов",
            source=source,
            message_id="m1",
        )
    )
    # Clear guidance that /context needs a topic/thread.
    assert "topic" in result.lower() or "thread" in result.lower()

    # No row was written for this chat.
    table_exists = db._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='gateway_topic_contexts'"
    ).fetchall()
    if table_exists:
        count = db._conn.execute(
            "SELECT COUNT(*) FROM gateway_topic_contexts"
        ).fetchone()[0]
        assert count == 0


@pytest.mark.asyncio
async def test_context_scope_survives_new_session(tmp_path):
    """Context is keyed by (platform, chat_id, thread_id), not by session_id.

    A fresh session in the same thread (what /new produces) must still see the
    saved fields and workdir — the whole point of persistent /context.
    """
    db = SessionDB(db_path=tmp_path / "state.db")
    workdir = tmp_path / "proj"
    workdir.mkdir()
    runner = _make_runner(db)
    source = _telegram_dm_topic_source()

    await runner._handle_context_command(
        MessageEvent(
            text="/context set Балдырған :: Подготовка постов",
            source=source,
            message_id="m1",
        )
    )
    await runner._handle_context_command(
        MessageEvent(text=f"/context workdir {workdir}", source=source, message_id="m2")
    )

    # Simulate /new: a brand-new session id is minted for the same thread.
    runner.session_store.get_or_create_session.return_value = SessionEntry(
        session_key="agent:main:telegram:dm:208214988:17585",
        session_id="sess-after-new",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
        origin=source,
    )

    fresh_source = _telegram_dm_topic_source()
    prompt = await runner._load_gateway_topic_context_prompt(fresh_source)
    assert "Балдырған" in prompt
    assert "Подготовка постов" in prompt

    ctx = await runner._load_gateway_topic_context(fresh_source)
    assert runner._validate_topic_workdir(ctx) == str(workdir)


@pytest.mark.asyncio
async def test_dm_topic_source_passes_load_gateway_topic_context_gate(tmp_path):
    """A DM topic (chat_type="dm" + thread_id) is now inside the load gate."""
    db = SessionDB(db_path=tmp_path / "state.db")
    db.upsert_gateway_topic_context(
        platform="telegram",
        chat_id="208214988",
        thread_id="17585",
        topic_name="Балдырған",
        purpose="Подготовка постов",
    )
    runner = _make_runner(db)

    ctx = await runner._load_gateway_topic_context(_telegram_dm_topic_source())
    assert ctx is not None
    assert ctx["topic_name"] == "Балдырған"

    # A non-threaded DM stays excluded — no thread to attach context to.
    assert await runner._load_gateway_topic_context(
        _telegram_dm_topic_source(thread_id=None)
    ) is None
