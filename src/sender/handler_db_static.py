import json
import logging
from typing import Iterable, Optional, Tuple

from config import Config
from psycopg import Cursor

from .typing import Action

from src import services
from src.db import get_db_pool


logger = logging.getLogger(__name__)


class HandlerDbStatic:
    def __init__(self, app_config: Config = None, cursor: Cursor = None) -> None:
        self.app_config = app_config if app_config else services["app_config"]
        self.cursor = cursor

    def _get_cursor(self):
        if self.cursor:
            yield self.cursor
        else:
            with get_db_pool(self.app_config["db"], "db").connection() as connection:
                with connection.cursor() as cursor:
                    yield cursor

    def get_action_for_sender(self, sender: str) -> Optional[Tuple[Action, str]]:
        """
        Return any action for the given sender
        """
        for cursor in self._get_cursor():
            cursor.execute(
                """
                SELECT
                    action, ref
                    FROM senders_static
                    WHERE sender=%(sender)s AND type='E'
                """,
                {"sender": sender.lower()}
            )
            result = cursor.fetchone()

            if result:
                raw_ref = result[1]
                refs = None
                if raw_ref:
                    try:
                        parsed = json.loads(raw_ref)
                        if isinstance(parsed, list):
                            refs = [str(r) for r in parsed]
                        else:
                            refs = [raw_ref]
                    except (json.JSONDecodeError, TypeError):
                        refs = [raw_ref]

                return (
                    result[0],
                    refs
                )

        return ('unknown', None)

    def get_patterns(self) -> Iterable[Tuple[str, str, str]]:
        """
        Returns any pattern-type actions
        """
        for cursor in self._get_cursor():
            cursor.execute(
                """
                SELECT
                    sender, action, ref
                    FROM senders_static
                    WHERE type='P'
                """
            )

            for row in cursor:
                yield row

    def set_action_for_sender(self, sender: str, action: Action, ref: str) -> bool:
        """
        Sets the action for the sender
        """
        for cursor in self._get_cursor():
            encoded_ref = json.dumps(ref) if ref else None

            try:
                cursor.execute(
                    """
                    INSERT INTO senders_static
                        (sender, action, ref, type, source)
                        VALUES
                            (%(sender)s, %(action)s, %(ref)s, 'E', 'static')
                        ON CONFLICT (sender)
                            DO UPDATE SET action=%(action)s
                    """,
                    {"sender": sender, "action": action, "ref": encoded_ref}
                )
                cursor.connection.commit()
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
        for cursor in self._get_cursor():
            try:
                cursor.execute(
                    """
                    INSERT INTO stash_static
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
                cursor.connection.commit()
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
        for cursor in self._get_cursor():
            try:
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
                    cursor.connection.cursor().execute(
                        """
                        DELETE FROM stash_static
                            WHERE id=%(row_id)s
                        """,
                        {"row_id": row_id}
                    )
                    cursor.connection.commit()

            except Exception as e:
                print(f"ERROR unstashing mails: {e}", flush=True)
                return
