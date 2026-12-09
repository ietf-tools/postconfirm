defined_sender = "specific@example.com"


class MockHandler:
    def __init__(self):
        self.actions = {defined_sender: ("accept", None)}

        self.stash = {
            defined_sender: [
                ("a message", ["a@b.c", "d@e.f"], None, None),
                ("a message", ["a@b.c", "d@e.f"], None, None),
            ]
        }

    def get_action_for_sender(self, sender: str):
        if sender in self.actions:
            return self.actions[sender]
        else:
            return None

    def get_patterns(self):
        return iter(
            [
                (r".*@example\.com", "confirm", "foo"),
                (r".*@nowhere\.example\.com", "reject", None),
            ]
        )

    def is_never_allowed(self, sender: str) -> bool:
        return False

    def set_action_for_sender(self, sender: str, action: str, ref: str):
        self.actions[sender] = (action, ref)

    def stash_message_for_sender(
        self, sender: str, msg: str, recipients: list[str], envelope_from: str = None, header_from: str = None
    ):
        data = (msg, recipients, envelope_from, header_from)

        if sender in self.stash:
            self.stash[sender].append(data)
        else:
            self.stash[sender] = [data]

    def unstash_messages_for_sender(self, sender: str):
        if sender in self.stash:
            emails = self.stash[sender]
            del self.stash[sender]
        else:
            emails = []

        # Same shape as HandlerDb: (recipients, message, envelope_from)
        for msg, recipients, envelope_from, _ in emails:
            yield (recipients, msg, envelope_from)
