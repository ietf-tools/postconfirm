import logging
import random
import re
import string
from email.header import decode_header, make_header
from email.utils import formatdate, make_msgid
from typing import Optional, Union

import chevron
from anyio import CancelScope
from kilter.protocol import Accept, Discard, Reject, TemporaryFailure
from kilter.service import Runner, Session

from src import services
from src.challenge import get_challenge
from src.milter.dkim import dkim_identity, header_from_address
from src.sender import Sender, get_sender

logger = logging.getLogger(__name__)

LINE_SEP = "\n"


IDENTIFIER_CHARS = string.ascii_letters + string.digits + '-'


automated_header_matchers = {}


def recipient_requires_challenge(recipients: list) -> Union[False, list]:
    challenges = [get_challenge(recipient) for recipient in recipients]
    challengeable = filter(lambda challenge: challenge.get_action() == "challenge", challenges)
    to_challenge = list([challenge.get_email() for challenge in challengeable])

    logger.debug(f"challenges {challenges}")

    if len(to_challenge):
        return to_challenge
    else:
        return False


def message_is_automated(headers: list[dict]) -> bool:
    """
    Determines if a message must not be automatically responded to.

    RFC 3834 section 2 covers Auto-Submitted with any value other than "no".
    Header names and these values are case-insensitive.
    """
    if "precedence" not in automated_header_matchers:
        automated_header_matchers["precedence"] = re.compile(
            services["app_config"].get("bulk_regex", r"(junk|list|bulk|auto_reply)"),
            re.IGNORECASE,
        )

    if "auto-submitted" not in automated_header_matchers:
        automated_header_matchers["auto-submitted"] = re.compile(
            services["app_config"].get("auto_submitted_regex", r"^(?!no\s*(?:[;(]|$))"),
            re.IGNORECASE,
        )

    for header, entry in headers:
        matcher = automated_header_matchers.get(header.lower())

        if matcher and matcher.search(entry.strip()):
            logger.debug("Automated: header %(header)s matched %(entry)s", {"header": header, "entry": entry})
            return True

    return False


def message_is_spam(headers: list[dict]) -> bool:
    """
    Determines if the spam filter has marked the message.

    The filter runs before postconfirm and adds X-Spam-Level, one "*" per
    point of score. The message counts as spam when that is at least
    `spam_hold_level` stars; 0 or unset turns the check off. With several
    X-Spam-Level headers the highest counts, so a sender cannot hide a mark
    by adding their own lower one.
    """
    threshold = int(services["app_config"].get("spam_hold_level") or 0)

    if threshold <= 0:
        return False

    levels = [entry.strip().count("*") for header, entry in headers if header.lower() == "x-spam-level"]

    return max(levels, default=0) >= threshold


def subject_is_challenge_response(subject: str) -> bool:
    if not subject:
        logger.debug("no subject")
        return False

    logger.debug("subject is %(subject)s", {"subject": subject})
    token = get_challenge_token_from_subject(subject)

    return True if token else False


def get_challenge_subject(sender_email: str, recipients: list[str], reference: str) -> str:
    token = services["validator"].get_token(sender_email, recipients[0], reference)

    # This needs to add in the leading space.
    return f" Confirm: {token}"


def form_header(header) -> str:
    return f"{header[0]}:{header[1]}"


def reform_email_text(headers: list, body_chunks: list) -> str:
    return f"{LINE_SEP.join(form_header(header) for header in headers)}{LINE_SEP}{LINE_SEP}{''.join(body_chunks)}"


async def send_challenge(
    sender: Sender,
    subject: str,
    recipients: list[str],
    reference: str,
    original_message_id: Optional[str] = None,
) -> None:
    """
    Send the challenge email to the sender, with the reference
    and then update the sender to indicate this.
    """
    template_name = services["app_config"].get("mail_template", "/etc/postconfirm/confirm.email.mustache")
    admin_address = services["app_config"].get("admin_address")

    challenge_address = recipients[0]

    with open(template_name, "r") as template:
        message_text = chevron.render(template, {
            "subject": subject,
            "sender_address": sender.email,
            "recipient_address": ", ".join(recipients),
            "challenge_address": challenge_address,
            "admin_address": admin_address,
            "id": reference,
            "full_ref": get_challenge_subject(sender.email, recipients, reference),
        })

        headers = [
            ("From", f" {challenge_address}"),
            ("To", f" {sender.email}"),
            ("Subject", get_challenge_subject(sender.email, recipients, reference)),
            ("Date", f" {formatdate(usegmt=True)}"),
            ("Message-ID", f" {make_msgid(domain=get_remail_sender_domain(services['app_config']))}"),
        ]

        if original_message_id:
            headers.append(("In-Reply-To", f" {original_message_id}"))
            headers.append(("References", f" {original_message_id}"))

        headers.append(("Auto-Submitted", " auto-replied"))

        challenge_message = reform_email_text(headers, [message_text])

        # The sender is already marked as "confirm", so a cancelled send
        # would leave them with no challenge
        with CancelScope(shield=True):
            await services["remailer"].sendmail([sender.email], challenge_message)


def get_challenge_token_from_subject(subject: str) -> str:
    """
    Extracts the challenge token from the subject
    """
    match = re.match(r".*Confirm: (?P<token>(?P<recipient>.*?):(?P<messageref>.*?):(?P<hash>.*?))\s*$", subject)
    return match["token"] if match else None


def cleanup_mail(email) -> str:
    matches = re.match(r'^(.*<)?([^>]*)(>.*)?$', email.strip())

    if matches:
        return matches[2]
    else:
        return email


def get_remail_sender_domain(app_config) -> str:
    """
    Returns the domain of remail_sender, which is used for the Message-ID
    of challenges. Without a domain make_msgid would block on a hostname
    lookup, so a remail_sender without one (eg "<>") is a ValueError.
    """
    (_, at, domain) = cleanup_mail(app_config.get("remail_sender") or "").rpartition("@")

    if not (at and domain):
        raise ValueError("remail_sender must be an email address with a domain")

    return domain


async def extract_headers(session: Session) -> tuple[Optional[str], list]:
    """
    Extracts the headers from the message/session.

    The subject is explicitly returned as the first parameter, if found.
    All of the headers are then returned as a list.
    """

    mail_headers = []
    mail_subject = None

    async with session.headers as headers:
        async for header in headers:
            value = header.value.decode()

            if header.name.lower() == "subject":
                mail_subject = value.lstrip()
                if mail_subject:
                    try:
                        fixed_subject = str(make_header(decode_header(mail_subject)))
                    except (ValueError, UnicodeDecodeError):
                        fixed_subject = mail_subject

            mail_headers.append((header.name, value))

    try:
        return (fixed_subject, mail_headers)
    except NameError:
        return ('', mail_headers)


async def extract_body(session: Session) -> list:
    """
    Extracts the body from the message/session.

    This can appear in multiple chunks so this is returned as a list.
    """

    mail_body = []
    async with session.body as body:
        async for chunk in body:
            mail_body.append(chunk.tobytes().decode())

    return mail_body

async def extract_macros(session: Session) -> list:
    """
    Extracts the macros from the milter session.
    {
      'j': 'mx-slush.slush.ca',
      '{daemon_name}': 'ORIGINATING',
      '{daemon_addr}': '10.0.0.212',
      'v': 'Postfix 3.10.8',
      '_': '10-0-8-230.mailman.listserver.svc.cluster.local [10.0.8.230]',
      '{tls_version}': 'TLSv1.3',
      '{cipher}': 'TLS_AES_256_GCM_SHA384',
      '{cipher_bits}': '256',
      '{auth_type}': 'PLAIN',
      '{auth_authen}': 'mailman@slush.ca',
      '{mail_addr}': 'tootlist-bounces+dene=foster.kiwi.nz@lists.sys.slush.ca',
      '{mail_host}': '[mailman.listserver.svc.cluster.local]:8024',
      '{mail_mailer}': 'lmtp',
      '{rcpt_addr}': 'dene@foster.kiwi.nz',
      '{rcpt_host}': '205.233.128.5:25',
      '{rcpt_mailer}': 'smtp',
      'i': '6D6892E'}
    """
    return session.macros

def extract_reference(mail_headers: list[dict]) -> str:
    message_id = next((header[1] for header in mail_headers if header[0].lower() == "message-id"), None)

    if message_id:
        matches = re.match(r"<?(.*?)@", message_id)
        if matches:
            return matches[1].replace(":", "")

    logging.warning("Message is missing a Message ID. Generating a reference code")

    return ''.join(random.sample(IDENTIFIER_CHARS, 10))


def extract_message_id(mail_headers: list[dict]) -> Optional[str]:
    """
    Returns the message's Message-ID if it is safe to copy into another
    message, since it is supplied by the sender.
    """
    message_id = next((header[1] for header in mail_headers if header[0].lower() == "message-id"), "").strip()

    return message_id if re.fullmatch(r"<[^<>\s]+@[^<>\s]+>", message_id) else None


async def release_messages(sender: Sender) -> None:
    """
    Releases the stashed messages relating to the sender.

    Each message is sent with the envelope sender it arrived with, so that
    bounces go where its sender expects. Messages stashed before that was
    recorded are sent with the sender's address.
    """

    # The sender is already marked as "accept", so anything left in the
    # stash after a cancellation would never be released
    with CancelScope(shield=True):
        for (recipients, message, envelope_from) in sender.unstash_messages():
            logging.debug("Releasing message from %(sender)s to %(recipients)s", {
                "sender": sender.get_email(),
                "recipients": ', '.join(recipients)
            })
            await services["remailer"].sendmail(recipients, message, envelope_from or sender.get_email())


def get_identity(mail_headers: list) -> Optional[str]:
    """
    Returns the header From address if rspamd verified it with DKIM (see
    src.milter.dkim), or None to use the envelope sender. Always None unless
    dkim_authserv_id is configured.
    """
    app_config = services["app_config"]

    return dkim_identity(
        mail_headers,
        app_config.get("dkim_authserv_id") or "",
        (app_config.get("dkim_alignment") or "strict").lower(),
    )


def choose_sender(identity: Optional[str], mail_from: str) -> Sender:
    """
    Returns the sender whose record decides what happens to the message.

    That is the verified header From when there is one. Senders confirmed,
    or listed, under their envelope address before this was used would
    otherwise be challenged again, so when the header From has no decision
    of its own (it is unknown, expired, or waiting on a challenge) an
    accept, reject or discard recorded for the envelope is used instead.
    """
    envelope_sender = get_sender(mail_from)

    if not identity:
        return envelope_sender

    sender = get_sender(identity)

    if sender.get_email() == envelope_sender.get_email():
        return sender

    undecided = sender.get_action() in ("unknown", "expired", "confirm")

    if undecided and envelope_sender.get_action() in ("accept", "reject", "discard"):
        return envelope_sender

    return sender


def response_confirms_sender(sender: Sender, token: Optional[str]) -> bool:
    """
    Returns True if the token answers a challenge that was sent to the sender.

    The sender is normally "confirm", but may have been allowlisted since the
    challenge was sent (eg by a sync that writes to the senders table). They
    are then "accept" but keep the reference, and may still have stashed mail.
    """
    return sender.get_action() in ("confirm", "accept") and services["validator"].validate_token(
        sender.email, token, sender.get_refs()
    )


def choose_response_sender(identity: Optional[str], mail_from: str, token: Optional[str]) -> Sender:
    """
    Returns the sender a challenge response is for, out of the verified
    header From and the envelope sender. The challenge may have gone to
    either, eg if DKIM verification failed for the original message but not
    for the reply, and both may be waiting for one. The token is a hash of
    the address it was sent to, so the sender it validates for is chosen,
    including one accepted since the challenge was sent. If it validates for
    neither, the first one waiting is returned, so that the response is
    rejected as invalid.
    """
    candidates = [get_sender(address) for address in (identity, mail_from) if address]

    for candidate in candidates:
        if response_confirms_sender(candidate, token):
            return candidate

    waiting = [candidate for candidate in candidates if candidate.get_action() == "confirm"]

    return waiting[0] if waiting else candidates[0]


def is_never_allowed(identity: Optional[str], mail_from: str) -> bool:
    """
    Returns True if either the verified header From or the envelope sender
    is in the never_allow list.
    """
    return any(get_sender(address).is_never_allowed() for address in (identity, mail_from) if address)


async def process_message(session: Session) -> Union[Accept, Reject, Discard]:
    """
    The milter processor for postconfirm.

    Decisions are made on the basis of where the message is going to and
    then who the sender is, since not all messages will be covered by the
    challenge system. Once we know that at least one destination requires a
    challenge the sender is examined. In the simple cases the action will
    be either "accept", "reject", or "discard" and the appropriate
    response can be sent immediately.

    Automated messages (see message_is_automated) never cause a challenge
    to be sent. If the sender would otherwise be challenged the mail is
    stashed and the sender is left as they were, so that a later message
    from a person is challenged as normal and releases this one as well.
    An automated message can also never confirm a sender.

    If the sender is "unknown" then we start the challenge process, which
    includes stashing the mail and indicating that the original should be
    discarded. The sender will be marked as "confirm" and the challenge
    sent. If the sender is "confirm" then we do not need to resend the
    challenge and proceed with just stashing the mail and discarding the
    original.

    The other case is that this is a challenge response. If the sender is
    "confirm" and the response is correct then the stashed mails are
    resent. The challenge response is then discarded. If the challenge
    response fails then the mail is rejected. If the sender became "accept"
    after the challenge was sent then a correct response also resends the
    stashed mails, and any other is discarded. If the sender is in any other
    state then the response is simply discarded.

    Mail with a null return path can never be challenged, so it is rejected
    if a destination requires a challenge and accepted otherwise.

    The sender is the envelope sender, unless rspamd verified the header
    From with DKIM, in which case it is the header From (see get_identity,
    choose_sender and choose_response_sender). The null path and outbound
    checks always use the envelope.
    """

    mail_from = cleanup_mail(await session.envelope_from())
    remail_sender = services["app_config"].get("remail_sender")

    # Then we can gather the recipients. The order is determined by the
    # SMTP protocol.
    mail_recipients = [
        cleanup_mail(recipient) async for recipient in session.envelope_recipients()
    ]

    challenge_recipients = recipient_requires_challenge(mail_recipients)

    # In order to tell if this is a challenge response we need the
    # subject, which means collecting all the headers.

    (mail_subject, mail_headers) = await extract_headers(session)

    macros = await extract_macros(session)

    cleaned_subject = mail_subject.replace("\n", "").replace("\t", " ")

    is_challenge_response = subject_is_challenge_response(cleaned_subject)

    is_automated = message_is_automated(mail_headers)

    header_from = header_from_address(mail_headers)
    identity = get_identity(mail_headers)

    # Log lines keep the envelope in the same place, and add the identity
    log_from = f"{mail_from} identity:{identity}" if identity and identity != mail_from.lower() else mail_from

    # Now we can determine the course of action
    #
    if mail_from == remail_sender:
        logger.info(f"{macros['i']} outbound accept {mail_from} - message is outbound challege, accept")
        return Accept()

    elif not mail_from:
        # RFC 3834 section 2: a response must never be sent to a null path.
        # Accepting would let any sender skip the challenge by using <>.
        if challenge_recipients:
            logger.info(f"{macros['i']} inbound null_sender - message is flagged, return path is null, rejecting")
            return Reject()

        logger.info(f"{macros['i']} in-or-out allow null_sender - no challenge required")
        return Accept()

    elif challenge_recipients and not is_challenge_response:
        # Process the sender
        sender = choose_sender(identity, mail_from)
        action = sender.get_action()

        if action == "accept":
            logger.info(f"{macros['i']} inbound accept {log_from} - message is flagged, sender is marked for acceptance")
            return Accept()
        elif action == "reject":
            logger.info(f"{macros['i']} inbound reject {log_from} - message is flagged, sender is marked for rejecting")
            return Reject()
        elif action == "discard":
            logger.info(f"{macros['i']} inbound discard {log_from} - message is flagged, sender is marked for discarding")
            return Discard()
        elif action == "confirm":
            logger.info(f"{macros['i']} inbound challenge {log_from} - message is flagged, sender already has challenge inflight")

        if is_never_allowed(identity, mail_from):
            logger.info(
                f"{macros['i']} inbound never_allow {log_from} - message is flagged, sender is never allowed"
            )
            return Discard()

        # The remaining options are "unknown" or "confirm". In both cases
        # we need to stash the mail. That means completing the collection.

        mail_body = await extract_body(session)

        mail_as_text = reform_email_text(mail_headers, mail_body)

        if is_automated and action != "confirm":
            logger.info(f"{macros['i']} inbound hold {log_from} - message is automated, holding without challenge")
            sender.hold_message(mail_as_text, mail_recipients, envelope_from=mail_from, header_from=header_from)
            return Discard()

        if action != "confirm" and message_is_spam(mail_headers):
            logger.info(f"{macros['i']} inbound spam_hold {log_from} - message is marked as spam, holding")
            sender.hold_message(mail_as_text, mail_recipients, envelope_from=mail_from, header_from=header_from)
            return Discard()

        challenge_reference = extract_reference(mail_headers)

        sender.stash_message(
            mail_as_text, mail_recipients, challenge_reference, envelope_from=mail_from, header_from=header_from
        )

        actions_to_challenge = ["unknown", "expired"]

        if action in actions_to_challenge:
            logger.info(f"{macros['i']} inbound challenge {log_from} - sender requires challenge")
            await send_challenge(
                sender, cleaned_subject, challenge_recipients, challenge_reference, extract_message_id(mail_headers)
            )

        return Discard()

    elif is_challenge_response:
        # Process the response
        if is_automated:
            logger.info(f"{macros['i']} inbound automated_response {log_from} - automated mail cannot confirm a sender")
            return Discard()

        token = get_challenge_token_from_subject(cleaned_subject)
        sender = choose_response_sender(identity, mail_from, token)

        if response_confirms_sender(sender, token):

            if is_never_allowed(identity, mail_from):
                logger.info(f"{macros['i']} inbound never_allow {log_from} - sender is in never_allow list")
                return Discard()

            logger.info(f"{macros['i']} inbound confirm {log_from} - response is valid, confirming user")

            # Mark the sender as valid
            sender.clear_references()
            sender.set_action("accept")

            # Release the messages
            await release_messages(sender)

        elif sender.get_action() == "confirm":
            # Reject the message
            logger.info(f"{macros['i']} inbound invalid_response {log_from} - message is response, but invalid")
            return Reject()

        else:
            logger.info(f"{macros['i']} inbound response {log_from} - response is valid, but not confirming user")

        # Always discard the message at this stage
        return Discard()

    # Anything else is just accepted
    logger.info(f"{macros['i']} in-or-out allow from:{log_from} - no challenge required")
    return Accept()


async def handle_message(session: Session) -> Union[Accept, Reject, Discard, TemporaryFailure]:
    """
    Wraps process_message so that any failure is logged in the same form as
    the other per-message lines before the MTA is told to try again later.
    """
    try:
        return await process_message(session)
    except Exception as e:
        queue_id = session.macros.get("i", "-")
        mail_from = session.macros.get("{mail_addr}", "-")
        logger.exception(f"{queue_id} inbound error {mail_from} - {type(e).__name__}: {e}")
        return TemporaryFailure()


handle = Runner(handle_message)
