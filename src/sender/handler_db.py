import json
import logging
from typing import Iterable, Optional, Tuple

from config import Config

from .typing import Action

from src import services
from src.db import get_db_pool

logger = logging.getLogger(__name__)


class HandlerDb:
    def __init__(self, app_config: Config = None) -> None:
        self.app_config = app_config if app_config else services["app_config"]

    def get_action_for_sender(self, sender: str) -> Optional[Tuple[Action, str]]:
        """
        Return any action for the given sender
        """

        action = None
        refs = None

        # We use the data from the senders table as a start.
        # We fill in the gaps from the static table.
        # Any references are always merged.

        with get_db_pool(self.app_config["db"], "db").connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        action, ref
                        FROM senders
                        WHERE sender=%(sender)s AND type='E'
                    """,
                    {"sender": sender.lower()}
                )
                result = cursor.fetchone()

                cursor.execute(
                    """
                    SELECT
                        action, ref
                        FROM senders_static
                        WHERE sender=%(sender)s AND type='E'
                    """,
                    {"sender": sender.lower()}
                )
                static_result = cursor.fetchone()

                if result:
                    action = result[0]
                    if result[1]:
                        refs = self._extract_refs(result[1])

                if static_result:
                    if not action:
                        action = static_result[0]

                    if static_result[1]:
                        static_refs = self._extract_refs(static_result[1])

                        if refs is None:
                            refs = static_refs
                        elif static_refs:
                            refs = list(set(refs).union(static_refs))

        if not action:
            action = "unknown"

        return (action, refs)

    def _extract_refs(self, ref_entry) -> Optional[list[str]]:
        refs = None

        try:
            parsed = json.loads(ref_entry)
            if isinstance(parsed, list):
                refs = [str(r) for r in parsed]
            else:
                refs = [ref_entry]
        except (json.JSONDecodeError, TypeError):
            if ref_entry:
                refs = [ref_entry]

        return refs

    def get_patterns(self) -> Iterable[Tuple[str, str, str]]:
        """
        Returns any pattern-type actions
        """
        with get_db_pool(self.app_config["db"], "db").connection() as connection:
            with connection.cursor() as cursor:
                # Patterns can be much simpler than Emails because a pattern
                # should never actually have references. This means there is no
                # need to merge them.
                cursor.execute(
                    """
                    SELECT
                        sender, action, ref
                        FROM senders
                        WHERE type='P'
                    UNION
                    SELECT
                        sender, action, ref
                        FROM senders_static
                        WHERE type='P'
                    """
                )

                for row in cursor:
                    yield row

    def is_never_allowed(self, sender: str) -> bool:
        with get_db_pool(self.app_config["db"], "db").connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM never_allow WHERE email = %(sender)s",
                    {"sender": sender.lower()}
                )
                return cursor.fetchone() is not None

    def set_action_for_sender(self, sender: str, action: Action, ref: str) -> bool:
        """
        Sets the action for the sender
        """
        with get_db_pool(self.app_config["db"], "db").connection() as connection:
            with connection.cursor() as cursor:
                parsed_ref = json.dumps(ref) if ref else None

                try:
                    cursor.execute(
                        """
                        INSERT INTO senders
                            (sender, action, ref, type, source)
                            VALUES
                                (%(sender)s, %(action)s, %(ref)s, 'E', 'postconfirm')
                            ON CONFLICT (sender)
                                DO UPDATE SET action=%(action)s, ref=%(ref)s, updated=now()
                        """,
                        {"sender": sender.lower(), "action": action, "ref": parsed_ref}
                    )
                    connection.commit()
                    return True

                except Exception as e:
                    print(f"ERROR setting sender: {e}", flush=True)
                    return False

    def stash_message_for_sender(
        self,
        sender: str,
        msg: str,
        recipients: list[str],
        envelope_from: Optional[str] = None,
        header_from: Optional[str] = None,
    ) -> bool:
        """
        Stores the message for the sender, with its envelope sender and
        header From address as received
        """
        with get_db_pool(self.app_config["db"], "db").connection() as connection:
            with connection.cursor() as cursor:
                try:
                    cursor.execute(
                        """
                        INSERT INTO stash
                            (sender, recipients, message, envelope_from, header_from)
                            VALUES
                                (%(sender)s, %(recipients)s, %(message)s, %(envelope_from)s, %(header_from)s)
                        """,
                        {
                            "sender": sender.lower(),
                            "recipients": json.dumps(recipients),
                            "message": msg,
                            "envelope_from": envelope_from,
                            "header_from": header_from,
                        }
                    )
                    connection.commit()
                    return True

                except Exception as e:
                    print(f"ERROR stashing mail: {e}")
                    return False

    def unstash_messages_for_sender(
        self, sender: str
    ) -> Iterable[Tuple[list[str], str, Optional[str]]]:
        """
        Yields (recipients, message, envelope_from) for each message of the
        sender. envelope_from is None for messages stashed before it was
        recorded.
        """
        with get_db_pool(self.app_config["db"], "db").connection() as connection:
            with connection.cursor() as cursor:
                try:
                    cursor.execute(
                        """
                        SELECT
                            id, recipients, message, envelope_from
                            FROM stash
                            WHERE sender=%(sender)s
                        """,
                        {"sender": sender.lower()}
                    )

                    for (row_id, recipients, message, envelope_from) in cursor:
                        yield (json.loads(recipients), message, envelope_from)

                        # Use a different cursor to avoid clobbering the in-progress loop
                        connection.cursor().execute(
                            """
                            DELETE FROM stash
                                WHERE id=%(row_id)s
                            """,
                            {"row_id": row_id}
                        )
                        connection.commit()

                    cursor.execute(
                        """
                        SELECT
                            id, recipients, message, envelope_from
                            FROM stash_static
                            WHERE sender=%(sender)s
                        """,
                        {"sender": sender.lower()}
                    )

                    for (row_id, recipients, message, envelope_from) in cursor:
                        yield (json.loads(recipients), message, envelope_from)

                        # Use a different cursor to avoid clobbering the in-progress loop
                        connection.cursor().execute(
                            """
                            DELETE FROM stash_static
                                WHERE id=%(row_id)s
                            """,
                            {"row_id": row_id}
                        )
                        connection.commit()

                except Exception as e:
                    print(f"ERROR unstashing mails: {e}", flush=True)
                    return
