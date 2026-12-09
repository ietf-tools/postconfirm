import logging
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import anyio
import pytest
from kilter.protocol import Accept, TemporaryFailure
from kilter.service.session import Aborted

from src import services
from src.challenge.challenge import Challenge
from src.milter.processor import (
    cleanup_mail,
    extract_reference,
    form_header,
    get_challenge_subject,
    get_challenge_token_from_subject,
    handle_message,
    message_is_automated,
    recipient_requires_challenge,
    reform_email_text,
    release_messages,
    send_challenge,
    subject_is_challenge_response,
)
from src.sender import Sender
from src.validator.validator import Validator
from tests.helpers import RecordingRemailer
from tests.mocks.challenge_handler import MockChallengeHandler
from tests.mocks.sender_handler import MockHandler, defined_sender


class TestCleanupMail:
    def test_plain_address(self):
        assert cleanup_mail("user@example.com") == "user@example.com"

    def test_angle_bracket_address(self):
        assert cleanup_mail("<user@example.com>") == "user@example.com"

    def test_display_name_with_brackets(self):
        assert cleanup_mail("User Name <user@example.com>") == "user@example.com"

    def test_whitespace_stripped(self):
        assert cleanup_mail("  user@example.com  ") == "user@example.com"

    def test_empty_sender(self):
        assert cleanup_mail("<>") == ""


class TestMessageIsAutomated:
    @pytest.fixture(autouse=True)
    def _setup_config(self):
        from src.milter.processor import automated_header_matchers

        automated_header_matchers.clear()
        services["app_config"] = {}
        yield
        automated_header_matchers.clear()

    def test_precedence_bulk(self):
        assert message_is_automated([("Precedence", "bulk")]) is True

    def test_precedence_junk(self):
        assert message_is_automated([("Precedence", "junk")]) is True

    def test_precedence_list(self):
        assert message_is_automated([("Precedence", "list")]) is True

    def test_auto_submitted(self):
        assert message_is_automated([("Auto-Submitted", "auto-replied")]) is True

    def test_auto_submitted_generated(self):
        assert message_is_automated([("Auto-Submitted", "auto-generated")]) is True

    def test_normal_headers_not_automated(self):
        headers = [
            ("From", " user@example.com"),
            ("To", " list@example.com"),
            ("Subject", " Hello"),
        ]
        assert message_is_automated(headers) is False

    def test_empty_headers(self):
        assert message_is_automated([]) is False

    def test_precedence_normal_not_automated(self):
        assert message_is_automated([("Precedence", "normal")]) is False

    @pytest.mark.parametrize("name", ["auto-submitted", "AUTO-SUBMITTED", "Auto-Submitted"])
    def test_auto_submitted_name_any_case(self, name):
        assert message_is_automated([(name, " auto-replied")]) is True

    @pytest.mark.parametrize("name", ["precedence", "PRECEDENCE"])
    def test_precedence_name_any_case(self, name):
        assert message_is_automated([(name, " bulk")]) is True

    @pytest.mark.parametrize("value", [
        " auto-replied", " Auto-Replied", " AUTO-GENERATED", "\r\n auto-replied",
        " auto-replied; owner-email=a@b.c", " x-custom",
    ])
    def test_auto_submitted_any_value_but_no(self, value):
        assert message_is_automated([("Auto-Submitted", value)]) is True

    @pytest.mark.parametrize("value", [" no", " NO", " no ", " no; x=y", " no (human)", "\r\n no"])
    def test_auto_submitted_no_is_not_automated(self, value):
        assert message_is_automated([("Auto-Submitted", value)]) is False

    def test_precedence_value_any_case(self):
        assert message_is_automated([("Precedence", " BULK")]) is True

    def test_auto_submitted_regex_override(self):
        services["app_config"] = {"auto_submitted_regex": r"^auto-"}
        assert message_is_automated([("Auto-Submitted", " x-custom")]) is False
        assert message_is_automated([("Auto-Submitted", " AUTO-replied")]) is True


class TestSubjectIsChallengeResponse:
    def test_valid_challenge_subject(self):
        assert (
            subject_is_challenge_response(
                "Re: Confirm: rcpt@example.com:abc123:hashvalue"
            )
            is True
        )

    def test_bare_confirm_subject(self):
        assert (
            subject_is_challenge_response("Confirm: rcpt@example.com:ref:hash") is True
        )

    def test_normal_subject(self):
        assert subject_is_challenge_response("Hello world") is False

    def test_empty_subject(self):
        assert subject_is_challenge_response("") is False

    def test_none_subject(self):
        assert subject_is_challenge_response(None) is False

    def test_partial_confirm(self):
        assert subject_is_challenge_response("Confirm: incomplete") is False


class TestGetChallengeTokenFromSubject:
    def test_extracts_token(self):
        token = get_challenge_token_from_subject(
            "Re: Confirm: rcpt@example.com:ref123:hashval"
        )
        assert token == "rcpt@example.com:ref123:hashval"

    def test_bare_confirm(self):
        token = get_challenge_token_from_subject("Confirm: rcpt@example.com:ref:hash")
        assert token == "rcpt@example.com:ref:hash"

    def test_no_match(self):
        assert get_challenge_token_from_subject("Hello world") is None

    def test_incomplete_token(self):
        assert get_challenge_token_from_subject("Confirm: nocolons") is None


class TestExtractReference:
    def test_extracts_from_message_id(self):
        headers = [("Message-ID", "<abc123@example.com>")]
        ref = extract_reference(headers)
        assert ref == "abc123"

    def test_strips_colons_from_reference(self):
        headers = [("Message-ID", "<abc:123@example.com>")]
        ref = extract_reference(headers)
        assert ref == "abc123"

    def test_missing_message_id_generates_reference(self):
        headers = [("From", "user@example.com")]
        ref = extract_reference(headers)
        assert len(ref) == 10

    def test_case_insensitive_header_name(self):
        headers = [("message-id", "<test123@example.com>")]
        ref = extract_reference(headers)
        assert ref == "test123"


class TestFormHeader:
    def test_forms_header(self):
        assert form_header(("From", " user@example.com")) == "From: user@example.com"


class TestReformEmailText:
    def test_reassembles_message(self):
        headers = [("From", " a@b.c"), ("To", " d@e.f")]
        body = ["Hello ", "world"]
        result = reform_email_text(headers, body)
        assert result == "From: a@b.c\nTo: d@e.f\n\nHello world"


def _make_challenge(email, action):
    handler = MockChallengeHandler(actions={email: action})
    return Challenge(email, [handler])


class TestRecipientRequiresChallenge:
    @patch("src.milter.processor.get_challenge")
    def test_no_challenge_recipients(self, mock_get_challenge):
        mock_get_challenge.side_effect = lambda e: _make_challenge(e, "unknown")
        result = recipient_requires_challenge(["a@example.com", "b@example.com"])
        assert result is False

    @patch("src.milter.processor.get_challenge")
    def test_one_challenge_recipient(self, mock_get_challenge):
        mock_get_challenge.side_effect = lambda e: _make_challenge(e, "challenge")
        result = recipient_requires_challenge(["a@example.com"])
        assert result == ["a@example.com"]

    @patch("src.milter.processor.get_challenge")
    def test_mixed_recipients(self, mock_get_challenge):
        actions = {
            "a@example.com": "challenge",
            "b@example.com": "ignore",
            "c@example.com": "unknown",
        }
        mock_get_challenge.side_effect = lambda e: _make_challenge(e, actions[e])
        result = recipient_requires_challenge(list(actions.keys()))
        assert result == ["a@example.com"]

    @patch("src.milter.processor.get_challenge")
    def test_ignore_not_included(self, mock_get_challenge):
        mock_get_challenge.side_effect = lambda e: _make_challenge(e, "ignore")
        result = recipient_requires_challenge(["a@example.com"])
        assert result is False


def _make_test_validator(key: bytes = b"test-secret-key") -> Validator:
    with tempfile.NamedTemporaryFile(delete=False) as f:
        f.write(key)
        f.flush()
        config = MagicMock()
        config.get.return_value = f.name
        config.__getitem__ = lambda self, k: f.name if k == "key_file" else None
        return Validator(config)


class TestGetChallengeSubject:
    @pytest.fixture(autouse=True)
    def _setup_validator(self):
        services["validator"] = _make_test_validator()
        yield
        del services["validator"]

    def test_format(self):
        result = get_challenge_subject("sender@a.com", ["rcpt@b.com"], "ref1")
        assert result.startswith(" Confirm: ")
        parts = result.strip().removeprefix("Confirm: ").split(":")
        assert len(parts) == 3
        assert parts[0] == "rcpt@b.com"
        assert parts[1] == "ref1"

    def test_token_validates(self):
        validator = services["validator"]
        result = get_challenge_subject("sender@a.com", ["rcpt@b.com"], "ref1")
        token = result.strip().removeprefix("Confirm: ")
        assert validator.validate_token("sender@a.com", token, ["ref1"]) is True


class BlockingRemailer:
    """
    A remailer whose sends wait until `proceed` is set, so a test can cancel
    the caller while a send is in flight.
    """

    def __init__(self):
        self.started = anyio.Event()
        self.proceed = anyio.Event()
        self.sent = []

    async def sendmail(self, recipients, message, sender=None):
        self.started.set()
        await self.proceed.wait()
        self.sent.append(recipients)
        return True


async def _cancel_while_sending(remailer, func, *args):
    async with anyio.create_task_group() as tg:
        tg.start_soon(func, *args)
        await remailer.started.wait()
        tg.cancel_scope.cancel()
        remailer.proceed.set()


class TestCriticalSectionsSurviveCancellation:
    """
    A shutdown that cancels a milter session must not split these sequences:
    the sender's state has already been changed before the mail is sent.
    """

    @pytest.fixture(autouse=True)
    def setup_services(self, tmp_path):
        template = tmp_path / "confirm.email.mustache"
        template.write_text("Please confirm {{ sender_address }}")
        self.remailer = BlockingRemailer()
        services["app_config"] = {
            "mail_template": str(template),
            "admin_address": "admin@example.com",
            "remail_sender": "verify@example.net",
        }
        services["validator"] = _make_test_validator()
        services["remailer"] = self.remailer
        yield
        for key in ("app_config", "validator", "remailer"):
            del services[key]

    @pytest.mark.asyncio
    async def test_challenge_is_still_sent(self):
        sender = Sender("someone@example.org", MockHandler())

        await _cancel_while_sending(
            self.remailer, send_challenge, sender, "Hello", ["list@ietf.org"], "ref1"
        )

        assert self.remailer.sent == [["someone@example.org"]]

    @pytest.mark.asyncio
    async def test_stashed_messages_are_all_released(self):
        sender = Sender(defined_sender, MockHandler())

        await _cancel_while_sending(self.remailer, release_messages, sender)

        assert self.remailer.sent == [["a@b.c", "d@e.f"], ["a@b.c", "d@e.f"]]


class TestReleaseMessages:
    @pytest.fixture(autouse=True)
    def setup_services(self):
        self.remailer = RecordingRemailer()
        services["remailer"] = self.remailer
        yield
        del services["remailer"]

    @pytest.mark.asyncio
    async def test_release_uses_stored_envelope(self):
        sender = Sender("p@example.com", MockHandler())
        sender.stash_message("m", ["list@ietf.org"], envelope_from="Bounces+X@list.example")

        await release_messages(sender)

        assert self.remailer.sent == [(["list@ietf.org"], "m", "Bounces+X@list.example")]

    @pytest.mark.asyncio
    async def test_release_without_stored_envelope_uses_key(self):
        sender = Sender(defined_sender, MockHandler())

        await release_messages(sender)

        assert [envelope for (_, _, envelope) in self.remailer.sent] == [defined_sender, defined_sender]


class TestHandleMessageErrors:
    """
    kilter turns an exception from the filter into a temporary failure, so
    without our own logging a crash is invisible.
    """

    @pytest.fixture
    def session(self):
        return SimpleNamespace(macros={"i": "4ABC123", "{mail_addr}": "someone@example.org"})

    @pytest.mark.asyncio
    async def test_exception_is_logged_with_queue_id_and_sender(self, session, caplog):
        with patch("src.milter.processor.process_message", side_effect=RuntimeError("db down")):
            await handle_message(session)

        [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert record.getMessage() == "4ABC123 inbound error someone@example.org - RuntimeError: db down"
        assert record.exc_info is not None

    @pytest.mark.asyncio
    async def test_exception_returns_temporary_failure(self, session):
        with patch("src.milter.processor.process_message", side_effect=RuntimeError("db down")):
            response = await handle_message(session)

        assert isinstance(response, TemporaryFailure)

    @pytest.mark.asyncio
    async def test_exception_before_macros_still_logged(self, caplog):
        with patch("src.milter.processor.process_message", side_effect=RuntimeError("db down")):
            await handle_message(SimpleNamespace(macros={}))

        [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert record.getMessage() == "- inbound error - - RuntimeError: db down"

    @pytest.mark.asyncio
    async def test_response_passed_through(self, session):
        with patch("src.milter.processor.process_message", return_value=Accept()):
            response = await handle_message(session)

        assert isinstance(response, Accept)

    @pytest.mark.asyncio
    async def test_abort_is_not_treated_as_error(self, session, caplog):
        with patch("src.milter.processor.process_message", side_effect=Aborted()):
            with pytest.raises(Aborted):
                await handle_message(session)

        assert not [r for r in caplog.records if r.levelno == logging.ERROR]
