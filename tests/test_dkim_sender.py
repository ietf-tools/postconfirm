"""
When rspamd reports a DKIM pass aligned with the header From, that address
is the sender identity rather than the envelope. Otherwise the envelope is
used, as before. Every stashed message records both addresses, and is
released with the envelope it arrived with.
"""
import logging

import pytest
from kilter.protocol import Accept, Discard, Reject

from src import services
from src.milter.processor import get_challenge_subject, process_message
from tests.helpers import FakeSession

ENVELOPE = "<bounces+abc@list.example>"
ENVELOPE_KEY = "bounces+abc@list.example"
IDENTITY = "person@author.example"
FROM = ("From", " Person <Person@author.example>")
PROTECTED = "<list@ietf.org>"


def ar(result="pass", domain="author.example"):
    return ("Authentication-Results", f" mx.ietf.org; dkim={result} header.d={domain} header.s=s1")


def session(headers, mail_from=ENVELOPE):
    return FakeSession(mail_from, [PROTECTED], headers)


@pytest.fixture
def dkim(milter):
    services["app_config"]["dkim_authserv_id"] = "mx.ietf.org"
    return milter


@pytest.mark.asyncio
async def test_unknown_identity_is_challenged_at_from(dkim):
    response = await process_message(session([FROM, ar()]))

    assert isinstance(response, Discard)
    assert [recipients for (recipients, _, _) in dkim.remailer.sent] == [[IDENTITY]]
    [(_, recipients, envelope_from, header_from)] = dkim.handler.stash[IDENTITY]
    assert recipients == ["list@ietf.org"]
    assert envelope_from == ENVELOPE_KEY
    assert header_from == IDENTITY
    assert ENVELOPE_KEY not in dkim.handler.stash


@pytest.mark.asyncio
async def test_unverified_records_both_and_uses_envelope(dkim):
    await process_message(session([FROM, ar("fail")]))

    assert [recipients for (recipients, _, _) in dkim.remailer.sent] == [[ENVELOPE_KEY]]
    [(_, _, envelope_from, header_from)] = dkim.handler.stash[ENVELOPE_KEY]
    assert envelope_from == ENVELOPE_KEY
    assert header_from == IDENTITY


@pytest.mark.asyncio
async def test_missing_rspamd_header_uses_envelope(dkim):
    await process_message(session([FROM]))

    assert [recipients for (recipients, _, _) in dkim.remailer.sent] == [[ENVELOPE_KEY]]
    [(_, _, envelope_from, header_from)] = dkim.handler.stash[ENVELOPE_KEY]
    assert (envelope_from, header_from) == (ENVELOPE_KEY, IDENTITY)


@pytest.mark.asyncio
async def test_feature_off_ignores_header(milter):
    await process_message(session([FROM, ar()]))

    assert [recipients for (recipients, _, _) in milter.remailer.sent] == [[ENVELOPE_KEY]]
    [(_, _, envelope_from, header_from)] = milter.handler.stash[ENVELOPE_KEY]
    assert (envelope_from, header_from) == (ENVELOPE_KEY, IDENTITY)


@pytest.mark.asyncio
async def test_accepted_identity_is_accepted(dkim):
    dkim.handler.actions[IDENTITY] = ("accept", None)

    response = await process_message(session([FROM, ar()]))

    assert isinstance(response, Accept)
    assert dkim.remailer.sent == []


@pytest.mark.asyncio
async def test_envelope_accept_falls_back(dkim):
    dkim.handler.actions[ENVELOPE_KEY] = ("accept", None)

    response = await process_message(session([FROM, ar()]))

    assert isinstance(response, Accept)
    assert dkim.remailer.sent == []
    assert IDENTITY not in dkim.handler.stash


@pytest.mark.asyncio
async def test_expired_identity_falls_back_to_envelope_accept(dkim):
    dkim.handler.actions[IDENTITY] = ("expired", None)
    dkim.handler.actions[ENVELOPE_KEY] = ("accept", None)

    response = await process_message(session([FROM, ar()]))

    assert isinstance(response, Accept)


@pytest.mark.asyncio
async def test_identity_waiting_on_challenge_falls_back_to_envelope_accept(dkim):
    """eg a list's bounce address is allowed, and the poster has an unanswered challenge"""
    dkim.handler.actions[IDENTITY] = ("confirm", ["ref1"])
    dkim.handler.actions[ENVELOPE_KEY] = ("accept", None)

    response = await process_message(session([FROM, ar()]))

    assert isinstance(response, Accept)
    assert IDENTITY not in dkim.handler.stash


@pytest.mark.asyncio
async def test_reply_confirms_the_address_its_token_was_sent_to(dkim):
    home = "person@home.example"
    dkim.handler.actions[IDENTITY] = ("confirm", ["ref1"])
    dkim.handler.actions[home] = ("confirm", ["ref2"])
    subject = get_challenge_subject(home, ["list@ietf.org"], "ref2")

    response = await process_message(session([FROM, ar(), ("Subject", subject)], mail_from=f"<{home}>"))

    assert isinstance(response, Discard)
    assert dkim.handler.actions[home][0] == "accept"
    assert dkim.handler.actions[IDENTITY][0] == "confirm"


@pytest.mark.asyncio
async def test_reply_with_bad_token_is_still_rejected(dkim):
    dkim.handler.actions[IDENTITY] = ("confirm", ["ref1"])
    subject = get_challenge_subject(IDENTITY, ["list@ietf.org"], "wrong")

    response = await process_message(session([FROM, ar(), ("Subject", subject)]))

    assert isinstance(response, Reject)


@pytest.mark.asyncio
async def test_envelope_confirm_does_not_override_identity(dkim):
    dkim.handler.actions[ENVELOPE_KEY] = ("confirm", ["old"])

    await process_message(session([FROM, ar()]))

    assert [recipients for (recipients, _, _) in dkim.remailer.sent] == [[IDENTITY]]


@pytest.mark.asyncio
async def test_identity_record_beats_envelope(dkim):
    dkim.handler.actions[IDENTITY] = ("reject", None)
    dkim.handler.actions[ENVELOPE_KEY] = ("accept", None)

    response = await process_message(session([FROM, ar()]))

    assert isinstance(response, Reject)


@pytest.mark.asyncio
async def test_never_allow_on_envelope_applies(dkim):
    dkim.handler.is_never_allowed = lambda sender: sender == ENVELOPE_KEY

    response = await process_message(session([FROM, ar()]))

    assert isinstance(response, Discard)
    assert dkim.remailer.sent == []
    assert IDENTITY not in dkim.handler.stash


@pytest.mark.asyncio
async def test_never_allow_on_envelope_blocks_confirmation(dkim):
    dkim.handler.actions[IDENTITY] = ("confirm", ["ref1"])
    dkim.handler.is_never_allowed = lambda sender: sender == ENVELOPE_KEY
    subject = get_challenge_subject(IDENTITY, ["list@ietf.org"], "ref1")

    response = await process_message(session([FROM, ar(), ("Subject", subject)]))

    assert isinstance(response, Discard)
    assert dkim.handler.actions[IDENTITY][0] == "confirm"


@pytest.mark.asyncio
async def test_null_path_unaffected(dkim):
    response = await process_message(session([FROM, ar()], mail_from="<>"))

    assert isinstance(response, Reject)
    assert IDENTITY not in dkim.handler.actions
    assert dkim.handler.stash.keys() == {"specific@example.com"}


@pytest.mark.asyncio
async def test_release_keeps_list_envelope(dkim):
    await process_message(session([FROM, ar(), ("Message-ID", "<ref1@author.example>")]))
    subject = get_challenge_subject(IDENTITY, ["list@ietf.org"], "ref1")

    await process_message(session([FROM, ar(), ("Subject", subject)], mail_from="<person@author.example>"))

    assert dkim.handler.actions[IDENTITY][0] == "accept"
    (recipients, _, envelope) = dkim.remailer.sent[-1]
    assert recipients == ["list@ietf.org"]
    assert envelope == ENVELOPE_KEY


@pytest.mark.asyncio
async def test_response_matches_confirm_on_envelope(dkim):
    home = "<person@home.example>"
    await process_message(session([FROM, ar("temperror"), ("Message-ID", "<ref1@home.example>")], mail_from=home))
    assert [recipients for (recipients, _, _) in dkim.remailer.sent] == [["person@home.example"]]
    subject = get_challenge_subject("person@home.example", ["list@ietf.org"], "ref1")

    await process_message(session([FROM, ar(), ("Subject", subject)], mail_from=home))

    assert dkim.handler.actions["person@home.example"][0] == "accept"
    assert IDENTITY not in dkim.handler.actions
    (_, _, envelope) = dkim.remailer.sent[-1]
    assert envelope == "person@home.example"


@pytest.mark.asyncio
async def test_log_line_keeps_envelope(dkim, caplog):
    with caplog.at_level(logging.INFO, logger="src.milter.processor"):
        await process_message(session([FROM, ar()]))

    assert f"inbound challenge {ENVELOPE_KEY} identity:{IDENTITY} - " in caplog.text


@pytest.mark.asyncio
async def test_log_line_without_identity_is_unchanged(dkim, caplog):
    with caplog.at_level(logging.INFO, logger="src.milter.processor"):
        await process_message(session([FROM, ar("fail")]))

    assert f"inbound challenge {ENVELOPE_KEY} - " in caplog.text
    assert "identity:" not in caplog.text
