"""
A sender can be allowlisted by something else (eg the hourly allowlist sync)
while their challenge is outstanding. Their record moves from "confirm" to
"accept" but keeps its reference, and their mail is still in the stash. A
reply with a valid token must release it.
"""
import pytest
from kilter.protocol import Discard

from src import services
from src.milter.processor import get_challenge_subject, process_message
from tests.helpers import FakeSession

SENDER = "<someone@example.org>"
SENDER_KEY = "someone@example.org"
IDENTITY = "person@author.example"
PROTECTED = "<list@ietf.org>"


async def _challenge_then_allowlist(milter, mail_from, key, headers=()):
    """Holds one message, then accepts the sender the way the sync does."""
    await process_message(FakeSession(mail_from, [PROTECTED], [("Message-ID", "<ref1@example.org>"), *headers]))
    (action, refs) = milter.handler.actions[key]
    assert (action, refs) == ("confirm", ["ref1"])
    milter.handler.actions[key] = ("accept", refs)
    milter.remailer.sent.clear()


def _reply(mail_from, key, reference="ref1", headers=()):
    subject = get_challenge_subject(key, ["list@ietf.org"], reference)
    return FakeSession(mail_from, [PROTECTED], [("Subject", subject), *headers])


@pytest.mark.asyncio
async def test_valid_reply_releases_held_mail(milter):
    await _challenge_then_allowlist(milter, SENDER, SENDER_KEY)

    response = await process_message(_reply(SENDER, SENDER_KEY))

    assert isinstance(response, Discard)
    assert [recipients for (recipients, _, _) in milter.remailer.sent] == [["list@ietf.org"]]
    assert SENDER_KEY not in milter.handler.stash
    assert milter.handler.actions[SENDER_KEY] == ("accept", None)


@pytest.mark.asyncio
async def test_second_reply_releases_nothing_more(milter):
    await _challenge_then_allowlist(milter, SENDER, SENDER_KEY)

    await process_message(_reply(SENDER, SENDER_KEY))
    response = await process_message(_reply(SENDER, SENDER_KEY))

    assert isinstance(response, Discard)
    assert len(milter.remailer.sent) == 1


@pytest.mark.asyncio
async def test_invalid_reply_releases_nothing(milter):
    await _challenge_then_allowlist(milter, SENDER, SENDER_KEY)

    response = await process_message(_reply(SENDER, SENDER_KEY, reference="wrong"))

    assert isinstance(response, Discard)
    assert milter.remailer.sent == []
    assert len(milter.handler.stash[SENDER_KEY]) == 1


@pytest.mark.asyncio
async def test_never_allowed_sender_releases_nothing(milter):
    await _challenge_then_allowlist(milter, SENDER, SENDER_KEY)
    milter.handler.is_never_allowed = lambda sender: sender == SENDER_KEY

    response = await process_message(_reply(SENDER, SENDER_KEY))

    assert isinstance(response, Discard)
    assert milter.remailer.sent == []
    assert len(milter.handler.stash[SENDER_KEY]) == 1


@pytest.mark.parametrize("envelope_action", ["unknown", "confirm"])
@pytest.mark.asyncio
async def test_reply_releases_for_the_address_its_token_was_sent_to(milter, envelope_action):
    services["app_config"]["dkim_authserv_id"] = "mx.ietf.org"
    verified = [
        ("From", f" <{IDENTITY}>"),
        ("Authentication-Results", " mx.ietf.org; dkim=pass header.d=author.example header.s=s1"),
    ]
    await _challenge_then_allowlist(milter, SENDER, IDENTITY, verified)
    milter.handler.actions[SENDER_KEY] = (envelope_action, ["ref2"])

    response = await process_message(_reply(SENDER, IDENTITY, headers=verified))

    assert isinstance(response, Discard)
    assert len(milter.remailer.sent) == 1
    assert milter.handler.actions[SENDER_KEY] == (envelope_action, ["ref2"])


@pytest.mark.asyncio
async def test_reply_releases_for_an_envelope_that_was_challenged(milter):
    """eg DKIM failed on the held message but passed on the reply"""
    await _challenge_then_allowlist(milter, SENDER, SENDER_KEY)
    services["app_config"]["dkim_authserv_id"] = "mx.ietf.org"
    verified = [
        ("From", f" <{IDENTITY}>"),
        ("Authentication-Results", " mx.ietf.org; dkim=pass header.d=author.example header.s=s1"),
    ]

    await process_message(_reply(SENDER, SENDER_KEY, headers=verified))

    assert len(milter.remailer.sent) == 1
    assert IDENTITY not in milter.handler.actions
