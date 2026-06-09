from app.services.onboarding import WhatsAppOnboardingService
from app.schemas.interaction import ReplyButton
from app.workers.tasks import _interactive_fallback_text


def test_main_menu_has_shell_options() -> None:
    service = WhatsAppOnboardingService()

    menu = service._main_menu()

    assert "Welcome to Yaar" in menu.body
    assert [button.id for button in menu.buttons] == ["main_help", "main_feedback", "main_language"]


def test_help_menu_has_about_feedback_and_back() -> None:
    service = WhatsAppOnboardingService()

    menu = service._help_menu()

    assert "Yaar help" in menu.body
    assert [button.title for button in menu.buttons] == ["About Yaar", "Feedback", "Back"]


def test_language_menu_supports_three_languages() -> None:
    service = WhatsAppOnboardingService()

    menu = service._language_menu()

    assert [button.id for button in menu.buttons] == ["lang_en", "lang_hi", "lang_gu"]


def test_about_text_changes_by_language() -> None:
    service = WhatsAppOnboardingService()

    assert "WhatsApp-first" in service._about_text("en")
    assert "setup mode" in service._about_text("en")
    assert "setup mode" in service._about_text("hi")
    assert "setup mode" in service._about_text("gu")


def test_interactive_fallback_uses_words_not_numbers() -> None:
    fallback = _interactive_fallback_text(
        "Welcome",
        [
            ReplyButton(id="main_help", title="Help"),
            ReplyButton(id="main_feedback", title="Feedback"),
            ReplyButton(id="main_language", title="Language"),
        ],
        [],
    )

    assert "Type help for Help" in fallback
    assert "Reply 1" not in fallback
