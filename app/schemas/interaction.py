from dataclasses import dataclass


@dataclass(frozen=True)
class ReplyButton:
    # WhatsApp button ID is what comes back in the webhook when tapped.
    id: str
    title: str


@dataclass(frozen=True)
class OutboundInteraction:
    # Small abstraction so workflows can return text or buttons without knowing the API client.
    body: str
    buttons: list[ReplyButton] | None = None

    @property
    def is_interactive(self) -> bool:
        return bool(self.buttons)
