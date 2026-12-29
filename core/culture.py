"""Regional conventions (week start, date presentation) independent of interface language.

Cultures are browser-local cookies, resolved per request: explicit choice, then the
active language, then the Swedish default. The mapping lives here next to
``appearance.py`` rather than deriving from ``locale`` because Django does not
supply a first day of the week.
"""

CULTURE_COOKIE = "growbook_culture"
CULTURE_COOKIE_AGE = 365 * 24 * 60 * 60

# code: (label, week_start, language)
# week_start is a date.weekday() index (Monday is 0, Sunday is 6).
CULTURES = {
    "sv": ("Svenska (Sverige)", 0, "sv"),
    "en-GB": ("English (UK)", 0, "en"),
    "en-US": ("English (US)", 6, "en"),
}

DEFAULT_CULTURE = "sv"

# When no explicit culture cookie exists, derive from the active language.
# Map by base language so regional variants (e.g. "en-us") still resolve.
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


def culture_context(request):
    """Template context: active culture code, label, week start, and all choices."""
    code = resolve_culture(request)
    label, week_start, _ = CULTURES[code]
    return {
        "culture_code": code,
        "culture_label": label,
        "culture_week_start": week_start,
        "culture_choices": [{"code": c, "label": CULTURES[c][0]} for c in CULTURES],
    }
