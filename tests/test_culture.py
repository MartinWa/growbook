"""Regional settings (culture): resolution, the cookie form and the calendar week start."""

import re
from datetime import date

import pytest
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import translation

from core.culture import (
    CULTURE_COOKIE,
    CULTURES,
    culture_context,
    currency_for,
    resolve_culture,
    week_start_for,
)
from planner.queries import month_context, weekday_names

pytestmark = pytest.mark.django_db(transaction=True)

WEEKDAYS_SV_FROM_SUNDAY = ["sön", "mån", "tis", "ons", "tors", "fre", "lör"]


def make_request(*, cookie=None, language="sv"):
    request = RequestFactory().get("/")
    if cookie is not None:
        request.COOKIES[CULTURE_COOKIE] = cookie
    request.LANGUAGE_CODE = language
    return request


def heading_names(response):
    return re.findall(r'<th scope="col">([^<]+)</th>', response.text)


def month_url(year=2026, month=5):
    return reverse("planner:month", args=[year, month])


def test_explicit_cookie_wins_over_the_language():
    assert resolve_culture(make_request(cookie="en-US", language="sv")) == "en-US"
    assert resolve_culture(make_request(cookie="sv", language="en")) == "sv"


def test_language_is_used_when_no_cookie_exists():
    assert resolve_culture(make_request(language="en")) == "en-GB"
    assert resolve_culture(make_request(language="sv")) == "sv"


def test_unknown_language_and_cookie_fall_back_to_the_swedish_default():
    assert resolve_culture(make_request(language="de")) == "sv"
    assert resolve_culture(make_request(cookie="unknown", language="de")) == "sv"
    assert resolve_culture(make_request(cookie="unknown", language="en")) == "en-GB"


@pytest.mark.parametrize(
    "code,expected",
    [("sv", 0), ("en-GB", 0), ("en-US", 6), ("unknown", 0), (None, 0)],
)
def test_week_start_for(code, expected):
    assert week_start_for(code) == expected


@pytest.mark.parametrize(
    "code,expected",
    [("sv", "SEK"), ("en-GB", "GBP"), ("en-US", "USD"), ("unknown", "SEK"), (None, "SEK")],
)
def test_currency_for(code, expected):
    assert currency_for(code) == expected


def test_culture_context_describes_the_active_culture_and_all_choices():
    context = culture_context(make_request(cookie="en-US", language="sv"))
    assert context["culture_code"] == "en-US"
    assert context["culture_label"] == "English (US)"
    assert context["culture_week_start"] == 6
    assert context["currency_label"] == "USD"
    assert context["culture_choices"] == [
        {"code": code, "label": CULTURES[code][0], "currency": CULTURES[code][3]}
        for code in CULTURES
    ]
    assert [choice["code"] for choice in context["culture_choices"]] == ["sv", "en-GB", "en-US"]


def test_culture_context_defaults_to_swedish():
    context = culture_context(make_request(language="sv"))
    assert context["culture_code"] == "sv"
    assert context["culture_label"] == "Svenska (Sverige)"
    assert context["culture_week_start"] == 0
    assert context["currency_label"] == "SEK"


def test_culture_form_is_public_and_remembers_a_browser_cookie(client):
    url = reverse("set_culture")
    login_url = reverse("login")
    response = client.post(url, {"culture": "en-US", "next": login_url})
    assert response.status_code == 302 and response.url == login_url
    cookie = response.cookies[CULTURE_COOKIE]
    assert cookie.value == "en-US" and cookie["path"] == "/" and cookie["samesite"] == "Lax"
    assert not cookie["httponly"]
    page = client.get(response.url)
    assert page.context["culture_code"] == "en-US"
    assert page.context["culture_week_start"] == 6


def test_invalid_culture_is_rejected_and_an_invalid_cookie_is_ignored(client):
    url = reverse("set_culture")
    assert client.get(url).status_code == 405
    response = client.post(url, {"culture": "unknown"})
    assert response.status_code == 400 and CULTURE_COOKIE not in response.cookies
    client.cookies[CULTURE_COOKIE] = "unknown"
    page = client.get(reverse("login"))
    assert page.context["culture_code"] == "sv"
    assert page.context["culture_week_start"] == 0


@pytest.mark.parametrize(
    "code",
    [
        None,
        "EN-US",
        "en-US; Path=/; SameSite=None",
        "en-US\r\nSet-Cookie: injected=synthetic",
        "en-US\x00",
    ],
)
def test_culture_form_rejects_cookie_injection_without_changing_the_preference(client, code):
    url = reverse("set_culture")
    client.cookies[CULTURE_COOKIE] = "sv"
    data = {"next": reverse("login")}
    if code is not None:
        data["culture"] = code
    response = client.post(url, data)
    assert response.status_code == 400
    assert CULTURE_COOKIE not in response.cookies
    assert client.cookies[CULTURE_COOKIE].value == "sv"


@pytest.mark.parametrize(
    "destination",
    [
        "https://outside.example/",
        "//outside.example/",
        "javascript:alert(1)",
        "http://testserver/accounts/login/",
        "",
        "unknown-route",
        "#main",
    ],
)
def test_culture_form_rejects_non_local_or_malformed_return_paths(client, destination):
    response = client.post(reverse("set_culture"), {"culture": "en-US", "next": destination})
    assert response.status_code == 302 and response["Location"] == "/"
    assert response.cookies[CULTURE_COOKIE].value == "en-US"


@pytest.mark.parametrize(
    "destination",
    [
        "/",
        "/accounts/login/?next=/garden/areas/",
        "/?q=%C3%85sa&year=2026",
    ],
)
def test_culture_form_preserves_local_return_paths_and_filters(client, destination):
    response = client.post(reverse("set_culture"), {"culture": "en-US", "next": destination})
    assert response.status_code == 302 and response["Location"] == destination
    assert response.cookies[CULTURE_COOKIE].value == "en-US"


def test_culture_selection_requires_csrf_and_uses_secure_cookies_over_https():
    client = Client(enforce_csrf_checks=True)
    url = reverse("set_culture")
    login_url = reverse("login")
    client.get(login_url, secure=True)
    assert client.post(url, {"culture": "en-US"}, secure=True).status_code == 403
    response = client.post(
        url,
        {
            "culture": "en-US",
            "next": login_url,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        },
        secure=True,
        HTTP_ORIGIN="https://testserver",
    )
    assert response.status_code == 302 and response.cookies[CULTURE_COOKIE]["secure"]


def test_month_context_weeks_start_on_sunday_for_en_us():
    context = month_context(2026, 5, today=date(2026, 5, 9), week_start=6)
    assert all(week[0].day.weekday() == 6 for week in context["weeks"])
    with translation.override("en"):
        assert weekday_names(6) == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    with translation.override("sv"):
        assert weekday_names(6) == WEEKDAYS_SV_FROM_SUNDAY


def test_en_us_cookie_makes_calendar_weeks_start_on_sunday(client, user):
    client.force_login(user)
    client.cookies[CULTURE_COOKIE] = "en-US"
    response = client.get(month_url())
    assert response.status_code == 200
    assert heading_names(response) == WEEKDAYS_SV_FROM_SUNDAY
    assert response.context["culture_code"] == "en-US"
    assert all(week[0].day.weekday() == 6 for week in response.context["weeks"])


def test_language_sets_the_culture_when_no_cookie_exists(client, user):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(month_url())
    assert response.status_code == 200
    assert response.context["culture_code"] == "en-GB"
    assert heading_names(response)[0] == "Mon"
    assert all(week[0].day.weekday() == 0 for week in response.context["weeks"])
