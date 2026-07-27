"""Private turns must never share a session with the public conversation.

Session keys decide which history an agent turn loads and writes. If a private
turn resolves to the same key as a public one, the isolation is over: the next
public reply in the topic carries the private history in its context.

The subtle case is a *collision*, not a missing rule. Appending the user id to a
group/thread key is exactly what ``thread_sessions_per_user`` already does, so
"thread key plus user id" would silently become the same key an operator can
switch on for ordinary messages. The private lane needs a segment of its own.
"""

import tempfile
import uuid
from pathlib import Path

import pytest

from gateway.config import Platform
from gateway.session import (
    SessionSource,
    build_session_key,
    is_shared_multi_user_session,
)


def _source(user_id="32500253", thread_id="42", visibility="chat"):
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="-1001234567890",
        chat_type="group",
        user_id=user_id,
        thread_id=thread_id,
        response_visibility=visibility,
    )


# ---------------------------------------------------------------------------
# Key construction
# ---------------------------------------------------------------------------

def test_private_turn_gets_its_own_key_in_a_topic():
    public = build_session_key(_source())
    private = build_session_key(_source(visibility="sender"))

    assert public == "agent:main:telegram:group:-1001234567890:42"
    assert private == "agent:main:telegram:group:-1001234567890:42:private:32500253"


def test_private_turn_gets_its_own_key_without_a_topic():
    public = build_session_key(_source(thread_id=None))
    private = build_session_key(_source(thread_id=None, visibility="sender"))

    assert private != public
    assert private.endswith(":private:32500253")


def test_two_users_in_one_topic_get_separate_private_lanes():
    alice = build_session_key(_source(user_id="1", visibility="sender"))
    bob = build_session_key(_source(user_id="2", visibility="sender"))

    assert alice != bob


def test_private_key_cannot_collide_with_per_user_thread_sessions():
    """The collision this whole marker exists to prevent.

    With thread_sessions_per_user on, a public message from Alice in topic 42
    keys to ...:42:32500253. A private key that were merely "thread key plus
    user id" would be byte-identical, silently merging the two lanes.
    """
    public_per_user = build_session_key(_source(), thread_sessions_per_user=True)
    private = build_session_key(_source(visibility="sender"), thread_sessions_per_user=True)

    assert public_per_user == "agent:main:telegram:group:-1001234567890:42:32500253"
    assert private != public_per_user


def test_private_key_is_stable_across_isolation_settings():
    """Operator toggles must not move a user's private lane out from under them."""
    keys = {
        build_session_key(
            _source(visibility="sender"),
            group_sessions_per_user=group,
            thread_sessions_per_user=thread,
        )
        for group in (True, False)
        for thread in (True, False)
    }

    assert len(keys) == 1


def test_public_messages_still_share_the_topic_session():
    """Unchanged behaviour for everyone not using the private lane."""
    alice = build_session_key(_source(user_id="1"))
    bob = build_session_key(_source(user_id="2"))

    assert alice == bob


def test_private_session_is_not_a_shared_multi_user_session():
    assert is_shared_multi_user_session(_source()) is True
    assert is_shared_multi_user_session(_source(visibility="sender")) is False


def test_sender_visibility_without_a_participant_still_leaves_the_shared_key():
    """Defensive: inbound normalization guarantees a sender, but if that ever
    regressed the turn must not land in the shared topic session."""
    key = build_session_key(_source(user_id=None, visibility="sender"))

    assert key != build_session_key(_source(user_id=None))


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------

def test_response_visibility_round_trips():
    source = _source(visibility="sender")

    restored = SessionSource.from_dict(source.to_dict())

    assert restored.response_visibility == "sender"
    assert build_session_key(restored) == build_session_key(source)


def test_ordinary_sources_keep_their_wire_shape():
    """No new key on the wire for the 99% case."""
    assert "response_visibility" not in _source().to_dict()


# ---------------------------------------------------------------------------
# Durable recovery must not cross the boundary
# ---------------------------------------------------------------------------

def test_peer_recovery_cannot_return_a_private_session_for_a_public_turn():
    """The peer-tuple fallback matches on (source, user, chat, type, thread).

    A private lane and a public per-user lane share every one of those, so
    without a visibility guard a public turn whose key mapping went missing
    could recover the private session and load its history.
    """
    from hermes_state import SessionDB
    from gateway.session import SessionStore

    with tempfile.TemporaryDirectory() as tmp:
        db = SessionDB(Path(tmp) / "state.db")
        private_source = _source(visibility="sender")
        private_key = build_session_key(private_source)

        session_id = "sess-" + uuid.uuid4().hex
        db.create_session(session_id, source="telegram")
        db.append_message(session_id, "user", "my bank password is hunter2")
        db.record_gateway_session_peer(
            session_id,
            source="telegram",
            user_id=private_source.user_id,
            session_key=private_key,
            chat_id=private_source.chat_id,
            chat_type=private_source.chat_type,
            thread_id=private_source.thread_id,
        )

        public_source = _source()
        public_key = build_session_key(public_source)
        store = SessionStore.__new__(SessionStore)
        store._db = db

        recovered = store._recover_session_from_db(
            session_key=public_key,
            source=public_source,
            now=__import__("datetime").datetime.now(),
        )

        assert recovered is None


def test_peer_recovery_still_finds_a_matching_private_session():
    """The guard must not break resuming the private lane itself."""
    from hermes_state import SessionDB
    from gateway.session import SessionStore

    with tempfile.TemporaryDirectory() as tmp:
        db = SessionDB(Path(tmp) / "state.db")
        source = _source(visibility="sender")
        key = build_session_key(source)

        session_id = "sess-" + uuid.uuid4().hex
        db.create_session(session_id, source="telegram")
        db.append_message(session_id, "user", "hello")
        db.record_gateway_session_peer(
            session_id,
            source="telegram",
            user_id=source.user_id,
            session_key=key,
            chat_id=source.chat_id,
            chat_type=source.chat_type,
            thread_id=source.thread_id,
        )

        store = SessionStore.__new__(SessionStore)
        store._db = db

        recovered = store._recover_session_from_db(
            session_key=key,
            source=source,
            now=__import__("datetime").datetime.now(),
        )

        assert recovered is not None
        assert recovered.session_id == session_id


def test_private_history_is_not_visible_to_another_user_in_the_same_topic():
    """End-to-end on a real database, not a mocked key function."""
    from hermes_state import SessionDB

    with tempfile.TemporaryDirectory() as tmp:
        db = SessionDB(Path(tmp) / "state.db")

        alice_key = build_session_key(_source(user_id="1", visibility="sender"))
        bob_key = build_session_key(_source(user_id="2", visibility="sender"))
        shared_key = build_session_key(_source(user_id="1"))

        alice_id = "sess-" + uuid.uuid4().hex
        db.create_session(alice_id, source="telegram")
        db.append_message(alice_id, "assistant", "your balance is 42")
        db.record_gateway_session_peer(
            alice_id, source="telegram", user_id="1", session_key=alice_key,
            chat_id="-1001234567890", chat_type="group", thread_id="42",
        )

        for other_key in (bob_key, shared_key):
            found = db.find_latest_gateway_session_for_peer(
                source="telegram",
                user_id="2",
                session_key=other_key,
                chat_id="-1001234567890",
                chat_type="group",
                thread_id="42",
            )
            assert found is None or found["id"] != alice_id
