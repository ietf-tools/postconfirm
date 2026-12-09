"""
Choosing the sender identity from a DKIM-verified header From.

DKIM is verified by rspamd, which runs as a milter before postconfirm and
adds an Authentication-Results header (RFC 8601). rspamd removes any
Authentication-Results headers already in the message, so the one carrying
our authserv-id is its own. If there is more than one, a forged header has
survived and none of them is trusted.
"""

import re
from email.utils import getaddresses
from typing import Optional


def header_from_address(headers: list[tuple[str, str]]) -> Optional[str]:
    """
    Returns the address in the From header, lowercased, if there is exactly
    one From header holding exactly one mailbox. Otherwise returns None.
    """
    values = [value for (name, value) in headers if name.lower() == "from"]

    if len(values) != 1:
        return None

    addresses = [address for (_, address) in getaddresses(values) if address]

    if len(addresses) != 1 or "@" not in addresses[0]:
        return None

    (local_part, _, domain) = addresses[0].strip().lower().rpartition("@")

    if not local_part or not domain.rstrip("."):
        return None

    return f"{local_part}@{domain.rstrip('.')}"


def _tokens(value: str) -> list[str]:
    """
    Splits a header value into escaped pairs, quoted strings and single
    characters, so that "(", ")" and ";" inside quotes or after a
    backslash are not mistaken for structure.
    """
    return re.findall(r'\\.|"(?:\\.|[^"\\])*"?|.', value, re.DOTALL)


def _split_resinfo(value: str) -> list[str]:
    """
    Splits an Authentication-Results value on ";", dropping comments (which
    may nest) and leaving quoted strings intact.
    """
    parts = [""]
    depth = 0

    for token in _tokens(value):
        if token == "(":
            depth += 1
        elif token == ")":
            depth = max(depth - 1, 0)
        elif depth > 0:
            continue
        elif token == ";":
            parts.append("")
        else:
            parts[-1] += token

    return parts


HOSTNAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}")


def _words(entry: str) -> list[str]:
    """
    Splits a result on whitespace, keeping a quoted string (which may hold
    spaces, eg a selector rspamd has quoted) inside the word it is part of.
    """
    return re.findall(r'(?:\\.|"(?:\\.|[^"\\])*"?|[^\s"\\])+', entry)


def _unquote(value: str) -> str:
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return re.sub(r"\\(.)", r"\1", value[1:-1])

    return value


def _passing_dkim_domains(resinfo: list[str]) -> list[str]:
    """
    Returns the header.d domain of every dkim=pass result.

    A signer chooses its own selector, and rspamd quotes one that holds
    spaces, so values are only ever read as whole, unquoted words. Only the
    first header.d of a result counts, and it must be a hostname.
    """
    domains = []

    for entry in resinfo:
        words = _words(entry)

        if not words or words[0].lower() != "dkim=pass":
            continue

        values = [value for (key, _, value) in (word.partition("=") for word in words[1:]) if key.lower() == "header.d"]

        if values:
            domain = _unquote(values[0]).lower().rstrip(".")
            if HOSTNAME.fullmatch(domain):
                domains.append(domain)

    return domains


def _is_aligned(signing_domain: str, from_domain: str, alignment: str) -> bool:
    if signing_domain == from_domain:
        return True

    if alignment == "relaxed":
        return "." in signing_domain and from_domain.endswith("." + signing_domain)

    return False


def dkim_identity(headers: list[tuple[str, str]], authserv_id: str, alignment: str = "strict") -> Optional[str]:
    """
    Returns the header From address if rspamd reports a DKIM pass for it
    whose signing domain is aligned with the From domain, and None
    otherwise, in which case the envelope sender is used.

    With "strict" alignment the signing domain must equal the From domain.
    With "relaxed" it may also be a parent of it.
    """
    if not authserv_id:
        return None

    from_address = header_from_address(headers)

    if not from_address:
        return None

    ours = []

    for (name, value) in headers:
        if name.lower() != "authentication-results":
            continue

        resinfo = _split_resinfo(value)
        tokens = resinfo[0].split()

        if tokens and tokens[0].lower() == authserv_id.lower():
            ours.append(resinfo[1:])

    if len(ours) != 1:
        return None

    from_domain = from_address.rpartition("@")[2]

    for signing_domain in _passing_dkim_domains(ours[0]):
        if _is_aligned(signing_domain, from_domain, alignment):
            return from_address

    return None
