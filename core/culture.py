"""Regional conventions (week start, currency) independent of interface language.

Cultures are browser-local cookies, resolved per request: explicit choice, then the
active language, then the Swedish default. The mapping lives here next to
``appearance.py`` rather than deriving from ``locale`` because Django does not
supply a first day of the week. Currency is a display label only; amounts are
never converted between currencies.
"""

CULTURE_COOKIE = "growbook_culture"
CULTURE_COOKIE_AGE = 365 * 24 * 60 * 60

# code: (label, week_start, language, currency)
# week_start is a date.weekday() index (Monday is 0, Sunday is 6).
# currency is a display label; amounts are never converted.
CULTURES = {
    "sv": ("Svenska (Sverige)", 0, "sv", "SEK"),
    "en-GB": ("English (UK)", 0, "en", "GBP"),
    "en-US": ("English (US)", 6, "en", "USD"),
}

DEFAULT_CULTURE = "sv"

# When no explicit culture cookie exists, derive from the active language.
# Map by base language so regional variants (e.g. "en-us") still resolve if
# LANGUAGES ever gains them; today LANGUAGES only offers "sv" and "en".
_LANGUAGE_TO_CULTURE = {"sv": "sv", "en": "en-GB"}


def resolve_culture(request):
    """Return the active culture code for this request.

    Resolution order: explicit cookie, then the active language, then Swedish.
    """
    chosen = request.COOKIES.get(CULTURE_COOKIE)
    if chosen in CULTURES:
        return chosen
    language = getattr(request, "LANGUAGE_CODE", "sv")
    base_language = language.split("-")[0] if language else "sv"
    return _LANGUAGE_TO_CULTURE.get(base_language, DEFAULT_CULTURE)


def week_start_for(culture_code):
    """Return the first day of the week as a ``date.weekday()`` index."""
    entry = CULTURES.get(culture_code, CULTURES[DEFAULT_CULTURE])
    return entry[1]


def currency_for(culture_code):
    """Return the display currency label for a culture."""
    entry = CULTURES.get(culture_code, CULTURES[DEFAULT_CULTURE])
    return entry[3]


def culture_context(request):
    """Template context: active culture, week start, currency, and all choices."""
    code = resolve_culture(request)
    label, week_start, _, currency = CULTURES[code]
    return {
        "culture_code": code,
        "culture_label": label,
        "culture_week_start": week_start,
        "currency_label": currency,
        "culture_choices": [
            {"code": c, "label": CULTURES[c][0], "currency": CULTURES[c][3]} for c in CULTURES
        ],
    }
