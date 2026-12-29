"""Calendar interaction: the panel, filters, navigation and both layouts."""

import re
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from browser_helpers import browser_page, login
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from diary.services import create_entry
from garden.services import (
    create_area,
    create_crop,
    create_planting,
    create_planting_event,
)

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: date(2026, 5, 9))


@pytest.fixture
def garden(user):
    crop = create_crop(actor=user, name="Synthetic tomato").record
    area = create_area(actor=user, name="Synthetic bed").record
    other = create_area(actor=user, name="Synthetic far bed").record
    planting = create_planting(
        actor=user, crop=crop, start_year=2026, area=area, label="Synthetic batch"
    ).record
    far = create_planting(actor=user, crop=crop, start_year=2026, area=other).record
    for kind in ("sowing", "transplant", "replanting", "harvest_start"):
        create_planting_event(
            actor=user, planting=planting, kind=kind, planned_date=date(2026, 5, 10)
        )
    create_planting_event(actor=user, planting=far, kind="sowing", planned_date=date(2026, 5, 20))
    entry = create_entry(
        author=user,
        date=date(2026, 5, 9),
        title="Synthetic panel observation",
        body="Synthetic panel note",
        uploads=(),
        submission_key=uuid4(),
        show_in_calendar=True,
    ).entry
    return SimpleNamespace(crop=crop, area=area, other=other, planting=planting, entry=entry)


def month_url():
    return reverse("planner:month", args=[2026, 5])


def test_an_item_opens_the_panel_and_escape_returns_focus(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        link = page.locator(f"#calendar-item-entry-{garden.entry.pk}")
        link.focus()
        page.keyboard.press("Enter")
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        expect(page.locator("#calendar-panel-title")).to_be_focused()
        expect(page.locator("#calendar-panel-title")).to_have_text("Synthetic panel observation")
        expect(panel.locator(".calendar-panel-note")).to_contain_text("Synthetic panel note")
        expect(panel.get_by_role("link", name="Open observation")).to_have_attribute(
            "href", garden.entry.get_absolute_url()
        )
        assert "item=entry-" in page.url
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        expect(page).not_to_have_url(re.compile(r"item="))
        expect(link).to_be_focused()


def test_more_opens_the_whole_day_and_returns_focus(browser_endpoint, live_server, user, garden):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        more = page.locator("#calendar-more-10")
        expect(more).to_have_text("+1 more")
        more.click()
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        expect(panel.locator(".calendar-panel-items .calendar-item-title")).to_have_count(4)
        expect(page.locator("#calendar-panel-title")).to_have_text("Everything on this day")
        assert "day=10" in page.url
        page.locator("[data-calendar-close]").click()
        expect(panel).to_be_hidden()
        expect(page).not_to_have_url(re.compile(r"day="))
        expect(more).to_be_focused()


def test_tab_order_reaches_the_items_and_the_panel(browser_endpoint, live_server, user, garden):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        first = page.locator(f"#calendar-item-entry-{garden.entry.pk}")
        first.focus()
        page.keyboard.press("Tab")
        assert (
            page.evaluate("document.activeElement.closest('[data-date]')?.dataset.date")
            == "2026-05-10"
        )
        page.keyboard.press("Enter")
        expect(page.locator("dialog[data-calendar-panel]")).to_be_visible()
        page.keyboard.press("Tab")
        expect(page.locator("[data-calendar-close]")).to_be_focused()


def test_filters_apply_and_survive_navigation_and_back(browser_endpoint, live_server, user, garden):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        page.locator("[data-filter-disclosure] > summary").click()
        page.get_by_role("checkbox", name="Planting events").check()
        expect(page).to_have_url(re.compile(r"type=event"))
        expect(page.locator(".calendar-grid .calendar-item")).to_have_count(4)
        expect(page.locator(f"#calendar-item-entry-{garden.entry.pk}")).to_have_count(0)
        page.get_by_role("combobox", name="Growing area").select_option(str(garden.other.pk))
        expect(page.locator(".calendar-grid .calendar-item")).to_have_count(1)
        expect(page).to_have_url(re.compile(rf"area={garden.other.pk}"))
        page.locator('[rel="next"]').click()
        expect(page).to_have_url(re.compile(r"/calendar/2026/6/"))
        assert "type=event" in page.url
        assert f"area={garden.other.pk}" in page.url
        page.go_back()
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/"))
        expect(page.locator(".calendar-grid .calendar-item")).to_have_count(1)
        page.locator("[data-filter-disclosure] > summary").click()
        expect(page.get_by_role("checkbox", name="Planting events")).to_be_checked()
        area = page.get_by_role("combobox", name="Growing area")
        expect(area).to_have_value(str(garden.other.pk))


def test_the_month_stacks_on_a_narrow_screen(browser_endpoint, live_server, user, garden):
    with browser_page(browser_endpoint, viewport={"width": 390, "height": 844}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        expect(page.locator(".calendar-grid thead")).to_be_hidden()
        expect(page.locator(".calendar-items .calendar-item-title").first).to_be_visible()
        expect(page.locator(".calendar-side")).to_be_visible()
        today = page.locator(".calendar-day.is-today")
        expect(today.locator(".calendar-day-number")).to_be_hidden()
        expect(today.locator(".calendar-day-date")).to_be_visible()
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        expect(page.locator(".calendar-grid thead")).to_be_visible()
        expect(page.locator(".calendar-month-label")).to_be_visible()


def test_the_wide_grid_gives_every_cell_the_same_height(browser_endpoint, live_server, user):
    from planner import services

    # One item, on a day of its own: a filled cell beside empty ones and today.
    services.create_task(actor=user, planned_date=date(2026, 5, 20), title="Synthetic height task")
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        cells = page.locator(".calendar-grid td")
        expect(cells.first).to_be_visible()
        boxes = [cells.nth(index).bounding_box() for index in range(cells.count())]
        assert all(box is not None for box in boxes)
        heights = {round(box["height"], 1) for box in boxes}
        # table-layout: fixed with height: 7rem on every cell: a day's ordinary content
        # fits the frame, so filled, today and empty cells all measure the same height.
        assert len(heights) == 1
        root = page.evaluate("parseFloat(getComputedStyle(document.documentElement).fontSize)")
        assert abs(heights.pop() - 7 * root) <= 1


def test_the_narrow_grid_stacks_full_width_rows_and_hides_empty_days(
    browser_endpoint, live_server, user
):
    from planner import services

    # One item, on a day of its own; today (May 9) stays empty on purpose.
    services.create_task(actor=user, planned_date=date(2026, 5, 20), title="Synthetic stack task")
    with browser_page(browser_endpoint, viewport={"width": 390, "height": 844}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        grid_box = page.locator(".calendar-grid").bounding_box()
        assert grid_box is not None

        filled = page.locator('.calendar-grid td[data-date="2026-05-20"]')
        expect(filled).to_be_visible()
        assert filled.evaluate("cell => getComputedStyle(cell).display") == "block"
        filled_box = filled.bounding_box()
        assert filled_box is not None
        # A stacked cell is a full-width row, not a table cell beside its neighbors.
        assert abs(filled_box["width"] - grid_box["width"]) <= 3

        # Today keeps its row even with nothing in it; any other empty day is hidden,
        # and so are the days outside the month.
        today = page.locator('.calendar-grid td[data-date="2026-05-09"]')
        expect(today).to_be_visible()
        assert today.evaluate("cell => getComputedStyle(cell).display") == "block"
        today_box = today.bounding_box()
        assert today_box is not None
        assert abs(today_box["width"] - grid_box["width"]) <= 3
        expect(page.locator('.calendar-grid td[data-date="2026-05-02"]')).to_be_hidden()
        expect(page.locator(".calendar-grid td.is-outside").first).to_be_hidden()


def test_the_to_do_panel_sits_beside_the_grid_and_ticks_a_task_on_a_phone(
    browser_endpoint, live_server, user
):
    from planner import services

    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 12), title="Synthetic phone task"
    ).task
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        grid = page.locator(".calendar-main").bounding_box()
        todo = page.locator("details.calendar-todo").bounding_box()
        assert grid is not None and todo is not None
        assert todo["x"] >= grid["x"] + grid["width"]
    with browser_page(browser_endpoint, viewport={"width": 390, "height": 844}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        details = page.locator("details.calendar-todo")
        expect(details).to_have_js_property("open", False)
        details.locator("summary").click()
        expect(page.locator(f"#calendar-todo-item-task-{task.pk}")).to_be_visible()
        tick = page.locator("button.calendar-todo-check")
        expect(tick).to_be_visible()
        tick.click()
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/\?item=task-\d+$"))
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        expect(panel).to_contain_text("Planned for May 12, 2026")
        # A tick is final: the task leaves the planned list at once.
        expect(page.locator(f"#calendar-todo-item-task-{task.pk}")).to_have_count(0)


def test_the_control_row_holds_the_pager_the_filter_trigger_and_new_task(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        nav_box = page.locator(".month-navigation").bounding_box()
        trigger_box = page.locator("[data-filter-disclosure] > summary").bounding_box()
        task_box = page.locator(".calendar-new-task").bounding_box()
        assert nav_box is not None and trigger_box is not None and task_box is not None
        # The pager and the two buttons stack under the month name, inside the title
        # column: the row may wrap, but it stays in its column, it never runs under the
        # picture, and the Filter trigger sits directly beside New task.
        picture_box = page.locator(".calendar-vignette").bounding_box()
        column = page.locator(".calendar-controls").bounding_box()
        assert picture_box is not None and column is not None
        for box in (nav_box, trigger_box, task_box):
            assert box["x"] >= column["x"] - 1
            assert box["x"] + box["width"] <= column["x"] + column["width"] + 1
        # The two buttons keep the right end whether or not the row gave them a line of
        # their own, so this does not depend on where the wrap happens to fall.
        assert abs(task_box["x"] + task_box["width"] - (column["x"] + column["width"])) < 2
        assert 0 <= task_box["x"] - (trigger_box["x"] + trigger_box["width"]) < 20
        # The column ends one grid gap before the picture, whatever the row height is.
        gap = picture_box["x"] - (column["x"] + column["width"])
        column_gap = page.locator(".calendar-heading").evaluate(
            "heading => parseFloat(getComputedStyle(heading).columnGap)"
        )
        assert abs(gap - column_gap) < 2


def test_the_pager_wraps_in_its_column_at_large_text(browser_endpoint, live_server, user):
    with browser_page(browser_endpoint, viewport={"width": 1440, "height": 1000}) as page:
        page.route(
            "**/static/css/test-text-size.css",
            lambda route: route.fulfill(
                status=200, content_type="text/css", body=":root { font-size: 212.5%; }"
            ),
        )
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:month", args=[2026, 10]))
        page.evaluate("""() => {
            const link = document.createElement('link');
            link.rel = 'stylesheet'; link.href = '/static/css/test-text-size.css';
            document.head.append(link);
        }""")
        expect(page.locator("html")).to_have_css("font-size", "34px")
        buttons = page.locator(".month-navigation .btn").all()
        assert len(buttons) == 3
        column = page.locator(".calendar-controls").bounding_box()
        picture = page.locator(".calendar-vignette").bounding_box()
        assert column is not None and picture is not None
        boxes = []
        for button in buttons:
            # October's long labels wrap the pager inside its column, never under the picture.
            box = button.bounding_box()
            assert box is not None
            assert box["x"] >= column["x"] - 1
            assert box["x"] + box["width"] <= column["x"] + column["width"] + 1
            assert box["x"] + box["width"] <= picture["x"] - 1
            boxes.append(box)
        # The last link starts below the first one's bottom edge: the pager reflows onto a
        # second line instead of shrinking three links into one row.
        assert boxes[-1]["y"] >= boxes[0]["y"] + boxes[0]["height"] - 1
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    with browser_page(browser_endpoint, viewport={"width": 800, "height": 1000}) as page:
        page.route(
            "**/static/css/test-text-size.css",
            lambda route: route.fulfill(
                status=200, content_type="text/css", body=":root { font-size: 212.5%; }"
            ),
        )
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:month", args=[2026, 10]))
        page.evaluate("""() => {
            const link = document.createElement('link');
            link.rel = 'stylesheet'; link.href = '/static/css/test-text-size.css';
            document.head.append(link);
        }""")
        expect(page.locator("html")).to_have_css("font-size", "34px")
        column = page.locator(".calendar-controls").bounding_box()
        picture = page.locator(".calendar-vignette").bounding_box()
        assert column is not None and picture is not None
        # The Filter trigger and New task need more width than this column leaves them at
        # this size, so they wrap between themselves: they cannot grow past the 1fr track,
        # and anything that overflows it paints over the picture.
        for selector in ("[data-filter-disclosure] > summary", ".calendar-new-task"):
            box = page.locator(selector).bounding_box()
            assert box is not None, selector
            assert box["x"] >= column["x"] - 1, selector
            assert box["x"] + box["width"] <= column["x"] + column["width"] + 1, selector
            assert box["x"] + box["width"] <= picture["x"] - 1, selector
        # The group still holds the column's right end, wrapping between its own two
        # children rather than drifting left or growing over the picture.
        task = page.locator(".calendar-new-task").bounding_box()
        assert task is not None
        assert abs(task["x"] + task["width"] - (column["x"] + column["width"])) < 2
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_opening_the_filters_keeps_the_trigger_in_place(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        trigger = page.locator("[data-filter-disclosure] > summary")
        columns = page.locator(".calendar-columns")
        page.locator('.month-navigation [rel="next"]').focus()
        page.keyboard.press("Tab")
        expect(trigger).to_be_focused()
        before = trigger.bounding_box()
        columns_before = columns.bounding_box()
        page.keyboard.press("Enter")
        after = trigger.bounding_box()
        columns_after = columns.bounding_box()
        assert before is not None and after is not None
        assert after["x"] == before["x"] and after["y"] == before["y"]
        expect(page.locator(".filter-panel")).to_be_visible()
        # The panel is in flow like the diary's filters: it pushes the grid down
        # instead of overlaying it.
        assert columns_before is not None and columns_after is not None
        assert columns_after["y"] > columns_before["y"]
        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name="New task")).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.get_by_role("checkbox", name="Planting events")).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.locator(".filter-panel")).to_be_hidden()
        expect(trigger).to_be_focused()


def test_escape_in_the_filters_leaves_the_account_menu_open(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        trigger = page.locator("[data-filter-disclosure] > summary")
        trigger.click()
        menu = page.locator("#account-menu")
        menu.locator("summary").click()
        expect(menu).to_have_attribute("open", "")
        page.get_by_role("checkbox", name="Planting events").focus()
        page.keyboard.press("Escape")
        expect(page.locator(".filter-panel")).to_be_hidden()
        expect(trigger).to_be_focused()
        # The site-wide Escape handler must not also close the account menu.
        expect(menu).to_have_attribute("open", "")


def test_removing_a_filter_chip_keeps_focus_in_the_results(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url() + "?type=event")
        page.get_by_role("link", name=re.compile("Remove filter: Item type")).click()
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/$"))
        expect(page.locator(".calendar-month-label[data-result-focus]")).to_be_focused()
        expect(page.locator('.month-navigation [rel="next"]')).to_have_attribute(
            "href", re.compile(r"/calendar/2026/6/$")
        )


def test_a_removed_chip_keeps_the_other_filters_in_the_month_pager(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url() + f"?type=event&area={garden.area.pk}")
        page.get_by_role("link", name=re.compile("Remove filter: Item type")).click()
        expect(page).to_have_url(re.compile(rf"\?area={garden.area.pk}$"))
        # The month pager sits outside the swapped results, so its filter query is
        # rewritten from the swapped root instead of being re-rendered.
        expect(page.locator('.month-navigation [rel="next"]')).to_have_attribute(
            "href", re.compile(rf"/calendar/2026/6/\?area={garden.area.pk}$")
        )
        # The removed chip hands focus to the surviving one, not to the month heading.
        expect(
            page.get_by_role("link", name=re.compile("Remove filter: Growing area"))
        ).to_be_focused()


def test_removing_the_last_chip_focuses_the_one_before_it(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url() + f"?type=event&area={garden.area.pk}")
        page.get_by_role("link", name=re.compile("Remove filter: Growing area")).click()
        # The removed chip was the last one, so focus moves back to its neighbour.
        expect(
            page.get_by_role("link", name=re.compile("Remove filter: Item type"))
        ).to_be_focused()


def test_a_dismissed_panel_does_not_return_after_a_language_change(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        page.locator(f"#calendar-item-entry-{garden.entry.pk}").click()
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        page.locator("#account-menu > summary").click()
        # Choosing a language submits the form and returns to the page it names.
        page.locator("#language").select_option("sv")
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/$"))
        assert "item=" not in page.url
        expect(page.locator("dialog[data-calendar-panel]")).to_have_count(0)


def test_day_cell_task_shortcut_preserves_items_and_survives_filtering(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        event = page.locator('.calendar-day[data-date="2026-05-10"] .calendar-item-title').first
        event.click()
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        assert "item=event-" in page.url
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()

        # Filtering replaces the results, so the new grid needs its own delegated handler.
        page.locator("[data-filter-disclosure] > summary").click()
        page.get_by_role("checkbox", name="Planting events").check()
        expect(page).to_have_url(re.compile(r"type=event"))
        page.locator('.calendar-day[data-date="2026-05-12"]').click()
        task_url = reverse("planner:task-new", args=[2026, 5]) + "?date=2026-05-12"
        expect(page).to_have_url(live_server.url + task_url)
        expect(page.locator("input[name=planned_date]")).to_have_value("2026-05-12")


def test_shift_clicking_a_day_cell_leaves_the_url_unchanged(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        url = page.url
        cell = page.locator('.calendar-day[data-date="2026-05-12"]')
        cell.click(modifiers=["Shift"])
        expect(page).to_have_url(url)
        # The cell is live: an unmodified click opens the task form as usual.
        cell.click()
        task_url = reverse("planner:task-new", args=[2026, 5]) + "?date=2026-05-12"
        expect(page).to_have_url(live_server.url + task_url)


def test_selecting_a_day_cells_text_does_not_open_the_task_form(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        url = page.url
        cell = page.locator('.calendar-day[data-date="2026-05-12"]')
        box = cell.bounding_box()
        assert box is not None
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        # The selection is set between press and release so the click the release fires
        # carries it, as a drag-release does; a press alone may or may not collapse one.
        page.mouse.move(x, y)
        page.mouse.down()
        page.evaluate(
            """() => {
                const number = document.querySelector(
                    '.calendar-day[data-date="2026-05-12"] .calendar-day-number'
                );
                const range = document.createRange();
                range.selectNodeContents(number);
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
            }"""
        )
        assert page.evaluate("window.getSelection().toString()")
        page.mouse.up()
        expect(page).to_have_url(url)
        # The cell is live: with the selection cleared, a plain click opens the task form.
        # A press on non-text cell area does not collapse a selection on its own.
        page.evaluate("window.getSelection().removeAllRanges()")
        assert page.evaluate("window.getSelection().toString()") == ""
        cell.click()
        task_url = reverse("planner:task-new", args=[2026, 5]) + "?date=2026-05-12"
        expect(page).to_have_url(live_server.url + task_url)


def test_the_planting_picker_filters_as_you_type_and_saves_several(
    browser_endpoint, live_server, user, garden
):
    from planner.models import PlannedTask

    second = create_planting(
        actor=user,
        crop=garden.crop,
        start_year=2026,
        area=garden.other,
        label="Synthetic far batch",
    ).record
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        page.locator("input[name=title]").fill("Synthetic picked task")
        trigger = page.locator("[data-planting-trigger]")
        panel = page.locator("[data-planting-panel]")
        # The list is collapsed behind its button until the panel is opened.
        expect(trigger).to_be_visible()
        expect(panel).to_be_hidden()
        trigger.click()
        expect(panel).to_be_visible()
        search = page.locator("[data-planting-search]")
        expect(search).to_be_visible()
        boxes = page.locator("input[name=plantings]")
        expect(boxes).to_have_count(3)
        # Whitespace-split terms match anywhere in the row's text.
        search.fill("far")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(2)
        search.fill("synthetic far batch")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(1)
        search.fill("no such planting")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(0)
        expect(page.locator("[data-planting-no-results]")).to_be_visible()
        search.fill("")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(3)
        page.locator(f'input[name=plantings][value="planting-{garden.planting.pk}"]').check()
        page.locator(f'input[name=plantings][value="planting-{second.pk}"]').check()
        expect(page.locator("[data-planting-chips] li")).to_have_count(2)
        page.get_by_role("button", name="Done", exact=True).click()
        expect(panel).to_be_hidden()
        # The chosen plantings stay visible as chips outside the collapsed panel.
        expect(page.locator("[data-planting-chips] li")).to_have_count(2)
        page.locator("select[name=event_kind]").select_option("planting_out")
        page.get_by_role("button", name="Save task").click()
        # A new task lands on the plain month, with no item opened.
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/$"))
    task = PlannedTask.objects.get(title="Synthetic picked task")
    assert set(task.links.values_list("planting_id", flat=True)) == {
        garden.planting.pk,
        second.pk,
    }
    assert set(task.links.values_list("event_kind", flat=True)) == {"planting_out"}


def test_the_planting_picker_button_opens_the_panel_and_done_closes_it(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        trigger = page.locator("[data-planting-trigger]")
        panel = page.locator("[data-planting-panel]")
        expect(trigger).to_be_visible()
        expect(trigger).to_have_attribute("aria-expanded", "false")
        expect(trigger).to_have_attribute("aria-controls", "id_plantings_choices")
        expect(panel).to_be_hidden()
        trigger.click()
        expect(panel).to_be_visible()
        expect(trigger).to_have_attribute("aria-expanded", "true")
        expect(page.locator("[data-planting-search]")).to_be_visible()
        expect(page.locator("[data-planting-done]")).to_be_visible()
        page.locator("[data-planting-done]").click()
        expect(panel).to_be_hidden()
        expect(trigger).to_have_attribute("aria-expanded", "false")
        expect(trigger).to_be_focused()
        # The button toggles the panel shut again too.
        trigger.click()
        expect(panel).to_be_visible()
        trigger.click()
        expect(panel).to_be_hidden()
        expect(trigger).to_be_focused()


def test_the_planting_picker_keyboard_open_escape_and_focus_return(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        page.locator("input[name=title]").fill("Synthetic keyboard task")
        trigger = page.locator("[data-planting-trigger]")
        panel = page.locator("[data-planting-panel]")
        trigger.focus()
        page.keyboard.press("Enter")
        expect(panel).to_be_visible()
        # Keyboard opening moves focus into the search field.
        expect(page.locator("[data-planting-search]")).to_be_focused()
        # Everything is operable without a mouse: typing filters, Enter jumps to the
        # first match instead of submitting the form, Space toggles the choice.
        page.keyboard.type("batch")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(1)
        page.keyboard.press("Enter")
        assert page.evaluate("document.activeElement.value") == f"planting-{garden.planting.pk}"
        page.keyboard.press("Space")
        expect(page.locator("input[name=plantings]:checked")).to_have_count(1)
        expect(page.locator("[data-planting-chips] li")).to_have_count(1)
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        expect(trigger).to_be_focused()
        expect(trigger).to_have_attribute("aria-expanded", "false")
        # The selection survives the collapse as a chip outside the panel.
        expect(page.locator("[data-planting-chips]")).to_be_visible()
        expect(page.locator("[data-planting-chips] li")).to_have_count(1)
        # Neither Enter submitted the form.
        expect(page).to_have_url(live_server.url + reverse("planner:task-new", args=[2026, 5]))


def test_the_planting_picker_choose_all_selects_only_the_visible_rows(
    browser_endpoint, live_server, user, garden
):
    create_planting(
        actor=user,
        crop=garden.crop,
        start_year=2026,
        area=garden.other,
        label="Synthetic far batch",
    )
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        page.locator("[data-planting-trigger]").click()
        search = page.locator("[data-planting-search]")
        expect(page.locator("input[name=plantings]")).to_have_count(3)
        choose_all = page.get_by_role("button", name="Choose all", exact=True)
        expect(choose_all).to_be_visible()
        # A filter that matches nothing makes the click a no-op.
        search.fill("no such planting")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(0)
        choose_all.focus()
        page.keyboard.press("Enter")
        expect(page.locator("input[name=plantings]:checked")).to_have_count(0)
        expect(page.locator("[data-planting-chips] li")).to_have_count(0)
        # Filtered to a subset, Choose all works by keyboard and checks only the shown
        # rows; the hidden row stays unchecked.
        search.fill("batch")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(2)
        choose_all.focus()
        page.keyboard.press("Enter")
        expect(page.locator("input[name=plantings]:checked")).to_have_count(2)
        expect(page.locator("input[name=plantings]:visible:checked")).to_have_count(2)
        # The row hidden by the filter stays unchecked (both visible rows are checked).
        hidden = page.locator("input[name=plantings]:not(:checked)")
        expect(hidden).to_have_count(1)
        expect(hidden).to_be_hidden()
        assert hidden.evaluate("box => box.checked") is False
        # Chips and the match count follow the same sync path as individual selections.
        expect(page.locator("[data-planting-chips] li")).to_have_count(2)
        expect(page.locator("[data-planting-count]")).to_have_text("2 matches")
        # With no filter every row is shown, and rows already checked stay checked.
        search.fill("")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(3)
        choose_all.focus()
        page.keyboard.press("Enter")
        expect(page.locator("input[name=plantings]:checked")).to_have_count(3)
        expect(page.locator("[data-planting-chips] li")).to_have_count(3)


def test_planting_chips_are_removable_while_the_panel_is_collapsed(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        trigger = page.locator("[data-planting-trigger]")
        panel = page.locator("[data-planting-panel]")
        box = page.locator(f'input[name=plantings][value="planting-{garden.planting.pk}"]')
        trigger.click()
        box.check()
        page.locator("[data-planting-done]").click()
        expect(panel).to_be_hidden()
        chips = page.locator("[data-planting-chips] li")
        expect(chips).to_have_count(1)
        # The chip's remove button works while the list is collapsed.
        page.locator("[data-planting-chips] button").click()
        expect(chips).to_have_count(0)
        expect(page.locator("[data-planting-chips]")).to_be_hidden()
        expect(trigger).to_be_focused()
        # The removal reached the checkbox itself, not only the chip.
        trigger.click()
        expect(box).not_to_be_checked()
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()


def test_the_planting_picker_with_one_choice_keeps_the_panel_and_the_chip_text(
    browser_endpoint, live_server, user
):
    from planner.models import PlannedTask

    crop = create_crop(actor=user, name="Synthetic solo crop").record
    planting = create_planting(
        actor=user, crop=crop, start_year=2026, label="Synthetic solo batch"
    ).record
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        page.locator("input[name=title]").fill("Synthetic solo task")
        trigger = page.locator("[data-planting-trigger]")
        panel = page.locator("[data-planting-panel]")
        search = page.locator("[data-planting-search]")
        box = page.locator(f'input[name=plantings][value="planting-{planting.pk}"]')
        # Exactly one choice: its row must never climb into the panel itself.
        expect(page.locator("input[name=plantings]")).to_have_count(1)
        label_text = box.evaluate(
            "input => input.closest('label').textContent.replace(/\\s+/g, ' ').trim()"
        )
        trigger.click()
        expect(panel).to_be_visible()
        search.fill("no such planting")
        # The list hides, but the panel, its search and Done stay usable.
        expect(panel).to_be_visible()
        expect(search).to_be_visible()
        expect(search).to_be_focused()
        expect(page.locator("[data-planting-done]")).to_be_visible()
        expect(page.locator("input[name=plantings]:visible")).to_have_count(0)
        expect(page.locator("[data-planting-no-results]")).to_be_visible()
        search.fill("")
        expect(page.locator("input[name=plantings]:visible")).to_have_count(1)
        box.check()
        # The chip carries the choice's own label text, not the panel's text.
        expect(page.locator("[data-planting-chips] li span")).to_have_text(label_text)
        page.locator("[data-planting-done]").click()
        expect(panel).to_be_hidden()
        # Reopening the panel shows the choice again.
        trigger.click()
        expect(page.locator("input[name=plantings]:visible")).to_have_count(1)
        page.locator("[data-planting-done]").click()
        page.locator("select[name=event_kind]").select_option("sowing")
        page.get_by_role("button", name="Save task").click()
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/$"))
    task = PlannedTask.objects.get(title="Synthetic solo task")
    assert set(task.links.values_list("planting_id", flat=True)) == {planting.pk}


def test_the_error_summary_link_clears_the_picker_filter_and_focuses_the_choice(
    browser_endpoint, live_server, user
):
    from planner.models import PlannedTask

    crop = create_crop(actor=user, name="Synthetic error crop").record
    first = create_planting(
        actor=user, crop=crop, start_year=2026, label="Synthetic first batch"
    ).record
    create_planting(actor=user, crop=crop, start_year=2026, label="Synthetic second batch")
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        page.locator("input[name=title]").fill("Synthetic error task")
        # A malformed address no rendered choice carries, submitted as a planting.
        page.evaluate(
            """() => {
              const box = document.createElement("input");
              box.type = "checkbox";
              box.name = "plantings";
              box.value = "bogus";
              box.checked = true;
              document.getElementById("task-form").append(box);
            }"""
        )
        page.get_by_role("button", name="Save task").click()
        expect(page.locator("#task-errors")).to_be_focused()
        link = page.locator("#task-errors .error-summary").get_by_role(
            "link", name="Plantings", exact=True
        )
        expect(link).to_be_visible()
        # Filter the panel to zero matches, then follow the error link into the picker.
        page.locator("[data-planting-trigger]").click()
        search = page.locator("[data-planting-search]")
        search.fill("no such planting")
        expect(page.locator('input[name=plantings][value^="planting-"]:visible')).to_have_count(0)
        link.click()
        # The panel opens with the filter cleared and the named choice focused.
        expect(page.locator("[data-planting-panel]")).to_be_visible()
        expect(search).to_have_value("")
        expect(page.locator('input[name=plantings][value^="planting-"]:visible')).to_have_count(2)
        expect(page.locator("[data-planting-no-results]")).to_be_hidden()
        assert page.evaluate("document.activeElement.value") == f"planting-{first.pk}"
    assert not PlannedTask.objects.exists()


def test_clicking_outside_the_planting_picker_dismisses_the_panel(
    browser_endpoint, live_server, user
):
    crop = create_crop(actor=user, name="Synthetic dismiss crop").record
    create_planting(actor=user, crop=crop, start_year=2026, label="Synthetic dismiss batch")
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
        trigger = page.locator("[data-planting-trigger]")
        panel = page.locator("[data-planting-panel]")
        trigger.click()
        expect(panel).to_be_visible()
        expect(trigger).to_have_attribute("aria-expanded", "true")
        # A press outside the panel light-dismisses it. The popover sits in the top
        # layer and intercepts clicks it covers, so pick a point beside it.
        box = panel.bounding_box()
        assert box is not None
        x = box["x"] - 10 if box["x"] > 10 else min(box["x"] + box["width"] + 10, 1270)
        page.mouse.click(x, box["y"] + box["height"] / 2)
        expect(panel).to_be_hidden()
        expect(trigger).to_have_attribute("aria-expanded", "false")
        # Focus follows the press out of the panel.
        assert page.evaluate(
            "!document.querySelector('[data-planting-panel]').contains(document.activeElement)"
        )
        # The choices are still there when the panel is reopened.
        trigger.click()
        expect(panel).to_be_visible()
        expect(page.locator("input[name=plantings]:visible")).to_have_count(1)


def test_the_planting_picker_keeps_the_plain_checkbox_list_without_javascript(
    browser_endpoint, live_server, user, garden
):
    from planner.models import PlannedTask

    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        plain_context = page.context.browser.new_context(
            java_script_enabled=False, viewport={"width": 1280, "height": 900}
        )
        try:
            plain_context.add_cookies(page.context.cookies())
            plain = plain_context.new_page()
            plain.goto(live_server.url + reverse("planner:task-new", args=[2026, 5]))
            # The collapse is JS-applied: without script the trigger and the search stay
            # hidden and the plain checkbox list is visible and usable.
            expect(plain.locator("[data-planting-trigger]")).to_be_hidden()
            expect(plain.locator("[data-planting-search]")).to_be_hidden()
            expect(plain.locator("[data-planting-choose-all]")).to_be_hidden()
            expect(plain.locator("[data-planting-panel]")).to_be_visible()
            box = plain.locator(f'input[name=plantings][value="planting-{garden.planting.pk}"]')
            expect(box).to_be_visible()
            plain.locator("input[name=title]").fill("Synthetic plain task")
            box.check()
            plain.locator("select[name=event_kind]").select_option("sowing")
            plain.get_by_role("button", name="Save task").click()
            expect(plain).to_have_url(re.compile(r"/calendar/2026/5/$"))
        finally:
            plain_context.close()
    task = PlannedTask.objects.get(title="Synthetic plain task")
    assert set(task.links.values_list("planting_id", flat=True)) == {garden.planting.pk}
    assert set(task.links.values_list("event_kind", flat=True)) == {"sowing"}


def test_a_task_can_be_added_and_ticked_off_from_the_month(browser_endpoint, live_server, user):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        page.get_by_role("link", name="New task").click()
        page.locator("input[name=planned_date]").fill("2026-05-14")
        page.locator("input[name=title]").fill("Synthetic browser task")
        page.get_by_role("button", name="Save task").click()
        # A new task lands on the plain month with no item opened; the panel is then
        # opened from the task's own day cell, as any other item's would be.
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/$"))
        link = page.locator('.calendar-day[data-date="2026-05-14"] a[href*="item=task-"]')
        link.click()
        expect(page).to_have_url(re.compile(r"/calendar/2026/5/\?item=task-\d+$"))
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        expect(page.locator("#calendar-panel-title")).to_have_text("Synthetic browser task")
        task_id = re.search(r"item=task-(\d+)", page.url).group(1)
        panel.get_by_role("button", name="Mark done").click()
        expect(panel).to_be_visible()
        expect(panel).to_contain_text("Planned for May 14, 2026")
        done_day = page.locator('.calendar-day[data-date="2026-05-09"]')
        # The state is no longer painted: the label's accessible name carries state and kind.
        done_label = re.compile(r"^Done Task Synthetic browser task$")
        expect(done_day.get_by_role("link", name=done_label)).to_have_count(1)
        expect(done_day.locator(f"#calendar-item-task-{task_id}")).to_have_count(1)


def test_a_task_panel_states_its_controls_and_keeps_focus_order(
    browser_endpoint, live_server, user
):
    from planner import services

    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 12), title="Synthetic focus task"
    ).task
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        link = page.locator(f"#calendar-item-task-{task.pk}")
        link.focus()
        page.keyboard.press("Enter")
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        expect(page.locator("#calendar-panel-title")).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.locator("[data-calendar-close]")).to_be_focused()
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        expect(link).to_be_focused()


def test_the_month_vignette_is_decorative_and_desktop_only(browser_endpoint, live_server, user):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        vignette = page.locator(".calendar-vignette")
        expect(vignette).to_be_visible()
        expect(vignette).to_have_attribute("alt", "")
        expect(vignette).to_have_attribute("aria-hidden", "true")
        # A standard-density screen takes the half-size srcset candidate.
        chosen = vignette.evaluate("image => image.currentSrc")
        assert chosen.endswith("/calendar/may-600.webp")
        # Chromium density-corrects this to 553 for the 600px file. The placeholder is a
        # 1x1 GIF, so this also says the real artwork, not the fallback, is what decoded.
        assert vignette.evaluate("image => image.naturalWidth") > 500
        expect(page.locator(".calendar-new-task")).to_be_visible()
        # The picture keeps its own 2:1 frame in the column beside the stacked controls: it
        # is shown whole, so the box it paints has the artwork's ratio and meets the
        # control row's bottom edge.
        vignette_box = vignette.bounding_box()
        controls_box = page.locator(".calendar-controls").bounding_box()
        assert vignette_box is not None and controls_box is not None
        ratio = vignette.evaluate("image => image.clientWidth / image.clientHeight")
        assert abs(ratio - 2) < 0.05
        image_bottom = vignette_box["y"] + vignette_box["height"]
        assert abs(image_bottom - (controls_box["y"] + controls_box["height"])) < 2
        # The picture paints 553px: 48% of the 1152px the page leaves inside its 1200px cap.
        # The template's `sizes` names the same width, so a change to either has to move both.
        width = vignette.evaluate("image => image.clientWidth")
        assert abs(width - 553) <= 3
    with browser_page(
        browser_endpoint, viewport={"width": 1280, "height": 900}, device_scale_factor=2
    ) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        # High-density screens take the full artwork.
        chosen = page.locator(".calendar-vignette").evaluate("image => image.currentSrc")
        assert chosen.endswith("/calendar/may.webp")
    with browser_page(browser_endpoint, viewport={"width": 1024, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        # Below the page cap the picture is 48% of the viewport, so the half-size file still
        # covers it.
        chosen = page.locator(".calendar-vignette").evaluate("image => image.currentSrc")
        assert chosen.endswith("/calendar/may-600.webp")
    with browser_page(browser_endpoint, viewport={"width": 800, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        vignette = page.locator(".calendar-vignette")
        expect(vignette).to_be_visible()
        # At 800px the sizes hint names about 360px, so the half-size file still covers it.
        chosen = vignette.evaluate("image => image.currentSrc")
        assert chosen.endswith("/calendar/may-600.webp")
        ratio = vignette.evaluate("image => image.clientWidth / image.clientHeight")
        assert abs(ratio - 2) < 0.05
        # The narrow two-column header must not push the page sideways.
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    with browser_page(browser_endpoint, viewport={"width": 690, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        expect(page.locator(".calendar-vignette")).to_be_hidden()
        fetched = page.evaluate("performance.getEntriesByType('resource').map(entry => entry.name)")
        assert not any("/static/images/calendar/" in name for name in fetched)
    with browser_page(browser_endpoint, viewport={"width": 390, "height": 844}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        expect(page.locator(".calendar-vignette")).to_be_hidden()
        fetched = page.evaluate("performance.getEntriesByType('resource').map(entry => entry.name)")
        assert not any("/static/images/calendar/" in name for name in fetched)


def test_the_picture_holds_its_frame_beside_the_controls(browser_endpoint, live_server, user):
    with browser_page(browser_endpoint, viewport={"width": 1000, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        vignette = page.locator(".calendar-vignette")
        expect(vignette).to_be_visible()
        pager_box = page.locator(".month-navigation").bounding_box()
        buttons_box = page.locator(".calendar-controls-end").bounding_box()
        picture_box = vignette.bounding_box()
        controls_box = page.locator(".calendar-controls").bounding_box()
        assert pager_box and buttons_box and picture_box and controls_box
        # The buttons sit beside the pager or on the line below it, never on top of it, and
        # they hold the column's right end either way. Where the wrap falls is left to the
        # text metrics; the row staying inside its column is the rule.
        assert buttons_box["y"] >= pager_box["y"] + pager_box["height"] - 1 or (
            buttons_box["x"] >= pager_box["x"] + pager_box["width"] - 1
        )
        right = controls_box["x"] + controls_box["width"]
        assert abs(buttons_box["x"] + buttons_box["width"] - right) < 2
        assert abs(vignette.evaluate("image => image.clientWidth / image.clientHeight") - 2) < 0.05
        image_bottom = picture_box["y"] + picture_box["height"]
        assert abs(image_bottom - (controls_box["y"] + controls_box["height"])) < 2
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def test_the_vignette_keeps_the_same_frame_in_every_month(browser_endpoint, live_server, user):
    heights = {}
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        for month in (5, 1):
            page.goto(live_server.url + reverse("planner:month", args=[2026, month]))
            vignette = page.locator(".calendar-vignette")
            expect(vignette).to_be_visible()
            # The real artwork for the month decoded, and the declared width and height
            # hold the 2:1 frame whatever the file behind them.
            assert vignette.evaluate("image => image.naturalWidth") > 0
            ratio = vignette.evaluate("image => image.clientWidth / image.clientHeight")
            assert abs(ratio - 2) < 0.05
            box = vignette.bounding_box()
            assert box is not None
            heights[month] = box["height"]
    # May and January paint the same frame: the attributes, not the artwork, size the box.
    assert abs(heights[5] - heights[1]) <= 1


def test_an_overview_row_opens_the_panel_and_focus_returns_to_the_row(
    browser_endpoint, live_server, user, garden
):
    with browser_page(browser_endpoint, viewport={"width": 1280, "height": 900}) as page:
        login(page, live_server, user, "en")
        page.goto(live_server.url + month_url())
        overview = page.locator("details.calendar-overview")
        expect(overview).to_have_js_property("open", False)
        overview.locator("summary").click()
        row = page.locator(f"#calendar-overview-item-entry-{garden.entry.pk}")
        expect(row).to_be_visible()
        row.click()
        panel = page.locator("dialog[data-calendar-panel]")
        expect(panel).to_be_visible()
        expect(page.locator("#calendar-panel-title")).to_be_focused()
        assert "from=overview" in page.url
        page.keyboard.press("Escape")
        expect(panel).to_be_hidden()
        expect(page).not_to_have_url(re.compile(r"from="))
        # The list the reader came from stays open, and focus returns to that row.
        expect(overview).to_have_js_property("open", True)
        expect(page.locator(f"#calendar-overview-item-entry-{garden.entry.pk}")).to_be_focused()
