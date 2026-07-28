from dataclasses import dataclass


@dataclass(frozen=True)
class ReplyButton:
    # WhatsApp button ID is what comes back in the webhook when tapped.
    id: str
    title: str


@dataclass(frozen=True)
class ListRow:
    # WhatsApp list rows are best for radio-style menus with more than three options.
    id: str
    title: str
    description: str | None = None


@dataclass(frozen=True)
class OutboundInteraction:
    # Small abstraction so workflows can return text or buttons without knowing the API client.
    body: str
    buttons: list[ReplyButton] | None = None
    rows: list[ListRow] | None = None
    list_button_text: str = "Choose"
    cta_url: str | None = None
    cta_label: str = "Open link"

    @property
    def is_interactive(self) -> bool:
        return bool(self.buttons or self.rows or self.cta_url)
