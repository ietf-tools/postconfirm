"""
Database tests for the sender handlers.

These need a real Postgres and are skipped unless POSTCONFIRM_TEST_DB_NAME is
set (with optional POSTCONFIRM_TEST_DB_HOST, _PORT, _USER and _PASS). The schema
files drop and recreate the tables, so the database name must contain "test".
"""
import os
from pathlib import Path

import psycopg
import pytest

from src.db import check_schema, close_db_pools
from src.sender import Sender
from src.sender.handler_db import HandlerDb
from src.sender.handler_db_static import HandlerDbStatic
from tests.test_validator import _make_validator

DB_NAME = os.environ.get("POSTCONFIRM_TEST_DB_NAME")
SCHEMA_FILES = ["0001.sql", "0002.sql", "0004.sql"]

pytestmark = pytest.mark.skipif(
    not DB_NAME, reason="POSTCONFIRM_TEST_DB_NAME is not set"
)


@pytest.fixture
def db_config():
    if "test" not in DB_NAME:
        pytest.fail(f"Refusing to recreate the schema in {DB_NAME!r}: name must contain 'test'")

    config = {
        "name": DB_NAME,
        "host": os.environ.get("POSTCONFIRM_TEST_DB_HOST", "localhost"),
        "port": int(os.environ.get("POSTCONFIRM_TEST_DB_PORT", 5432)),
        "user": os.environ.get("POSTCONFIRM_TEST_DB_USER", "postconfirm"),
        "password": os.environ.get("POSTCONFIRM_TEST_DB_PASS"),
    }

    sql_dir = Path(__file__).parent.parent / "sql"
    with psycopg.connect(
        dbname=config["name"],
        host=config["host"],
        port=config["port"],
        user=config["user"],
        password=config["password"],
        autocommit=True,
    ) as connection:
        # 0002.sql has no DROP of its own
        connection.execute("DROP TABLE IF EXISTS never_allow")
        for schema_file in SCHEMA_FILES:
            connection.execute((sql_dir / schema_file).read_text())

    yield config

    close_db_pools()


@pytest.fixture
def handler(db_config):
    return HandlerDb(app_config={"db": db_config})


class TestSenderCase:
    def test_action_written_in_mixed_case_is_found(self, handler):
        handler.set_action_for_sender("John.Doe@Example.org", "confirm", ["ref1"])

        assert handler.get_action_for_sender("john.doe@example.org") == ("confirm", ["ref1"])

    def test_stash_written_in_mixed_case_is_released(self, handler):
        handler.stash_message_for_sender("John.Doe@Example.org", "a message", ["list@ietf.org"])

        released = list(handler.unstash_messages_for_sender("john.doe@example.org"))

        assert released == [(["list@ietf.org"], "a message", None)]

    def test_static_stash_written_in_mixed_case_is_released(self, db_config, handler):
        static_handler = HandlerDbStatic(app_config={"db": db_config})
        static_handler.stash_message_for_sender("John.Doe@Example.org", "a message", ["list@ietf.org"])

        released = list(handler.unstash_messages_for_sender("john.doe@example.org"))

        assert released == [(["list@ietf.org"], "a message", None)]


class TestStashAddresses:
    @pytest.mark.parametrize("table, handler_class", [("stash", HandlerDb), ("stash_static", HandlerDbStatic)])
    def test_stash_records_both_addresses(self, db_config, handler, table, handler_class):
        stasher = handler_class(app_config={"db": db_config})
        stasher.stash_message_for_sender(
            "p@example.com", "a message", ["list@ietf.org"],
            envelope_from="Bounces+X@list.example", header_from="p@example.com",
        )

        with psycopg.connect(
            dbname=db_config["name"], host=db_config["host"], port=db_config["port"],
            user=db_config["user"], password=db_config["password"],
        ) as connection:
            row = connection.execute(f"SELECT sender, envelope_from, header_from FROM {table}").fetchone()

        assert row == ("p@example.com", "Bounces+X@list.example", "p@example.com")
        assert list(handler.unstash_messages_for_sender("p@example.com")) == [
            (["list@ietf.org"], "a message", "Bounces+X@list.example")
        ]

    def test_long_header_from_is_stored(self, handler):
        long_from = "a" * 64 + "@" + ".".join(["b" * 63] * 4)

        assert handler.stash_message_for_sender("p@example.com", "m", ["list@ietf.org"], "p@example.com", long_from)
        assert len(list(handler.unstash_messages_for_sender("p@example.com"))) == 1


class TestCheckSchema:
    def test_migrated_schema_passes(self, db_config):
        check_schema(db_config)

    def test_missing_migration_stops_startup(self, db_config):
        with psycopg.connect(
            dbname=db_config["name"], host=db_config["host"], port=db_config["port"],
            user=db_config["user"], password=db_config["password"], autocommit=True,
        ) as connection:
            connection.execute("ALTER TABLE stash_static DROP COLUMN header_from")

        with pytest.raises(RuntimeError, match="0004.sql"):
            check_schema(db_config)


class TestAllowlistedWhileWaiting:
    def test_sync_upsert_keeps_the_reference(self, db_config, handler):
        """
        The upsert is the one in mail-support-scripts' global-allowlist-sync.
        A reply can only release the stash if the reference survives it.
        """
        validator = _make_validator()
        sender = Sender("someone@example.org", handler)
        sender.stash_message("a message", ["list@ietf.org"], "ref1")
        token = validator.get_token(sender.get_email(), "list@ietf.org", "ref1")

        with psycopg.connect(
            dbname=db_config["name"], host=db_config["host"], port=db_config["port"],
            user=db_config["user"], password=db_config["password"], autocommit=True,
        ) as connection:
            connection.execute(
                """
                INSERT INTO senders (sender, action, source, type)
                VALUES (%s, 'accept', 'global-allowlist', 'E')
                ON CONFLICT (sender) DO UPDATE SET action = 'accept', source = 'global-allowlist'
                """,
                ("someone@example.org",),
            )

        reply = Sender("someone@example.org", handler)
        assert reply.get_action() == "accept"
        assert validator.validate_token(reply.get_email(), token, reply.get_refs()) is True
        assert len(list(reply.unstash_messages())) == 1


class TestRechallenge:
    def test_new_references_replace_old_ones(self, handler):
        handler.set_action_for_sender("someone@example.org", "expired", None)
        handler.set_action_for_sender("someone@example.org", "confirm", ["new-ref"])

        assert handler.get_action_for_sender("someone@example.org") == ("confirm", ["new-ref"])

    def test_expired_sender_can_confirm_after_a_new_challenge(self, handler):
        # purge_stash.py leaves expired senders with ref=NULL
        handler.set_action_for_sender("someone@example.org", "expired", None)
        validator = _make_validator()

        sender = Sender("someone@example.org", handler)
        assert sender.get_action() == "expired"
        sender.stash_message("a message", ["list@ietf.org"], "new-ref")
        token = validator.get_token(sender.get_email(), "list@ietf.org", "new-ref")

        reply = Sender("someone@example.org", handler)
        assert reply.get_action() == "confirm"
        assert validator.validate_token(reply.get_email(), token, reply.get_refs()) is True
