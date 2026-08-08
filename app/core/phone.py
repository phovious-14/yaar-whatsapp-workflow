class PhoneNormalizationError(ValueError):
    pass


def normalize_phone(value: str, default_country_code: str = "91") -> str:
    """Return the canonical WhatsApp identity: international digits, no leading plus."""
    digits = "".join(character for character in str(value or "") if character.isdigit())
    country_code = "".join(character for character in default_country_code if character.isdigit())
    if len(digits) == 11 and digits.startswith("0") and country_code:
        digits = f"{country_code}{digits[1:]}"
    elif len(digits) == 10 and country_code:
        digits = f"{country_code}{digits}"
    if len(digits) < 8 or len(digits) > 15:
        raise PhoneNormalizationError("Enter a valid WhatsApp number")
    return digits


def phone_lookup_values(value: str, default_country_code: str = "91") -> tuple[str, str]:
    canonical = normalize_phone(value, default_country_code)
    return canonical, f"+{canonical}"
