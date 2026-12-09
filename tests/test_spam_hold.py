"""
Mail that the spam filter has already marked (X-Spam-Level at or above
spam_hold_level) is held without a challenge, like automated mail, so that
no challenge is sent to a spammer.
"""
import pytest
from kilter.protocol import Accept, Discard

from src import services
from src.milter.processor import get_challenge_subject, message_is_spam, process_message
from tests.helpers import FakeSession

SENDER = "<someone@example.org>"
SENDER_KEY = "someone@example.org"
PROTECTED = "<list@ietf.org>"
UNPROTECTED = "<other@example.org>"


def _level(stars):
    return [("X-Spam-Level", " " + "*" * stars)]


@pytest.fixture
def spam_hold(milter):
    services["app_config"]["spam_hold_level"] = "6"
    return milter


@pytest.mark.parametrize(
    "headers, setting, expected",
    [
        (_level(6), "6", True),
        (_level(13), "6", True),
        (_level(5), "6", False),
        ([], "6", False),
        (_level(13), "0", False),
        (_level(13), None, False),
        ([("x-spam-level", " ******* ")], "6", True),
        ([("X-Spam-Level", " ")], "6", False),
        (_level(2) + _level(9), "6", True),
    ],
)
def test_message_is_spam(milter, headers, setting, expected):
    if setting is not None:
        services["app_config"]["spam_hold_level"] = setting

    assert message_is_spam(headers) is expected


@pytest.mark.asyncio
async def test_unknown_spam_is_held_without_challenge(spam_hold):
    response = await process_message(FakeSession(SENDER, [PROTECTED, UNPROTECTED], _level(9)))

    assert isinstance(response, Discard)
    assert spam_hold.remailer.sent == []
    assert SENDER_KEY not in spam_hold.handler.actions
    [(_, recipients, _, _)] = spam_hold.handler.stash[SENDER_KEY]
    assert recipients == ["list@ietf.org", "other@example.org"]


@pytest.mark.asyncio
async def test_below_level_is_still_challenged(spam_hold):
    await process_message(FakeSession(SENDER, [PROTECTED], _level(5)))

    assert len(spam_hold.remailer.sent) == 1
    assert spam_hold.handler.actions[SENDER_KEY][0] == "confirm"


@pytest.mark.asyncio
async def test_disabled_by_default(milter):
    await process_message(FakeSession(SENDER, [PROTECTED], _level(13)))

    assert len(milter.remailer.sent) == 1


@pytest.mark.asyncio
async def test_expired_spam_stays_expired(spam_hold):
    spam_hold.handler.actions[SENDER_KEY] = ("expired", None)

    await process_message(FakeSession(SENDER, [PROTECTED], _level(9)))

    assert spam_hold.remailer.sent == []
    assert spam_hold.handler.actions[SENDER_KEY] == ("expired", None)


@pytest.mark.asyncio
async def test_accepted_sender_spam_is_accepted(spam_hold):
    spam_hold.handler.actions[SENDER_KEY] = ("accept", None)

    response = await process_message(FakeSession(SENDER, [PROTECTED], _level(9)))

    assert isinstance(response, Accept)


@pytest.mark.asyncio
async def test_unprotected_spam_is_accepted(spam_hold):
    response = await process_message(FakeSession(SENDER, [UNPROTECTED], _level(9)))

    assert isinstance(response, Accept)
    assert SENDER_KEY not in spam_hold.handler.stash


@pytest.mark.asyncio
async def test_spam_reply_with_valid_token_still_confirms(spam_hold):
    """A person whose reply happens to be marked can still confirm."""
    spam_hold.handler.actions[SENDER_KEY] = ("confirm", ["ref1"])
    subject = get_challenge_subject(SENDER_KEY, ["list@ietf.org"], "ref1")

    await process_message(FakeSession(SENDER, [PROTECTED], [("Subject", subject), *_level(9)]))

    assert spam_hold.handler.actions[SENDER_KEY][0] == "accept"


@pytest.mark.asyncio
async def test_held_spam_is_released_after_clean_message_confirms(spam_hold):
    await process_message(FakeSession(SENDER, [PROTECTED], _level(9)))
    await process_message(FakeSession(SENDER, [PROTECTED], [("Message-ID", "<ref1@example.org>")]))
    assert len(spam_hold.remailer.sent) == 1

    subject = get_challenge_subject(SENDER_KEY, ["list@ietf.org"], "ref1")
    await process_message(FakeSession(SENDER, [PROTECTED], [("Subject", subject)]))

    assert spam_hold.handler.actions[SENDER_KEY][0] == "accept"
    assert len(spam_hold.remailer.sent) == 3  # one challenge, two releases
