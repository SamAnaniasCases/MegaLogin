"""Owner activity and capture recovery with local-only Chromium and worker processes."""

import base64
import json
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest
from django.contrib.auth import get_user_model
from nacl.public import PrivateKey
from playwright.sync_api import Locator, Page, expect, sync_playwright
from test_activity_manual_test_journey import (
    ALPHA_MEGA_EMAIL,
    ALPHA_MEGA_PASSWORD,
    BETA_MEGA_EMAIL,
    BETA_MEGA_PASSWORD,
    GAMMA_MEGA_EMAIL,
    GAMMA_MEGA_PASSWORD,
    OWNER_PASSWORD,
    OWNER_USERNAME,
    _assert_no_secrets_in_browser,
    _configure_and_enable_schedule,
    _db_query,
    _dd_for,
    _get_link_schedule_snapshot,
    _link_mega_account,
    _run_worker_subprocess,
)

from megalogin.accounts.models import Owner
from megalogin.activity.history import PAGE_SIZE
from megalogin.activity.models import Execution, Notice
from megalogin.mega.models import MegaVerificationAttempt

A, B, C = ALPHA_MEGA_EMAIL, BETA_MEGA_EMAIL, GAMMA_MEGA_EMAIL
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def owner_browser(live_server, settings, monkeypatch):
    key = PrivateKey.generate()
    private = base64.b64encode(bytes(key)).decode()
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(bytes(key.public_key)).decode()
    settings.CREDENTIAL_KEY_VERSION = "kv-f07"
    assert not hasattr(settings, "CREDENTIAL_PRIVATE_KEY")
    assert "CREDENTIAL_PRIVATE_KEY" not in os.environ
    monkeypatch.setenv("NOTICE_MODE", "simulated")
    accounts = {A: ALPHA_MEGA_PASSWORD, B: BETA_MEGA_PASSWORD, C: GAMMA_MEGA_PASSWORD}
    secrets = (private, OWNER_PASSWORD, *accounts.values(), "sim-sess-")

    def worker(command, *args, **expected):
        result = _run_worker_subprocess(
            private, command_name=command, command_args=list(args)
        )
        output = result.stdout + result.stderr
        if any(value in output for value in (*secrets, *accounts)):
            pytest.fail("Worker exposed a private value")
        assert result.returncode == 0
        assert all(
            line.startswith("event=mega_scheduled_run_")
            for line in result.stderr.splitlines()
        )
        summary = json.loads(result.stdout)
        for field, count in expected.items():
            assert summary[field] == count

    user = get_user_model().objects.create_user(
        username=OWNER_USERNAME, password=OWNER_PASSWORD
    )
    Owner.objects.create(id=Owner.SINGLETON_PK, user=user)
    origin = live_server.url
    blocked_requests = []
    console = []

    def restrict_to_server(route):
        if urlsplit(route.request.url)[:2] == urlsplit(origin)[:2]:
            route.continue_()
        else:
            blocked_requests.append(route.request.resource_type)
            route.abort()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(service_workers="block")
        context.route("**/*", restrict_to_server)
        page = context.new_page()
        page.on("console", lambda msg: console.append(msg.type))
        page.on("pageerror", lambda exc: console.append("pageerror"))
        page.goto(f"{origin}/activity/")
        expect(page).to_have_url(f"{origin}/login/")
        expect(page.locator("#activity-events")).to_have_count(0)
        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(OWNER_PASSWORD)
        page.get_by_label("Password").press("Enter")
        expect(page).to_have_url(f"{origin}/dashboard/")

        cards = {
            email: page.locator("article.card", has_text=email) for email in accounts
        }
        for email, password in accounts.items():
            _link_mega_account(page, origin, email=email, password=password)
            expect(_dd_for(cards[email], "Activity")).to_have_text("No attempt yet.")
            expect(_dd_for(cards[email], "Last confirmed sign-in")).to_have_text(
                "No confirmed sign-in recorded."
            )
        for card in (cards[A], cards[B]):
            card.get_by_role("button", name="Verify account").click()
            expect(page).to_have_url(f"{origin}/dashboard/?mega=verification_queued")
        worker("run_mega_verification", "--scenario=confirmed", processed=2)
        page.reload()
        # Keep the first due time beyond the real-clock manual command, even near 09:00 UTC.
        preferred_day = 5 if datetime.now(UTC).day == 1 else 1
        for card in (cards[A], cards[B]):
            expect(_dd_for(card, "Verification")).to_contain_text("Verified")
            expect(_dd_for(card, "Activity")).to_have_text(
                "No manual test or scheduled run yet."
            )
            _configure_and_enable_schedule(
                page, origin, card, preferred_day=preferred_day, time_zone="UTC"
            )
            expect(_dd_for(card, "Automation")).to_contain_text("Scheduled")

        def check_privacy():
            _assert_no_secrets_in_browser(page, secrets)
            assert page.evaluate("localStorage.length + sessionStorage.length") == 0
            assert not hasattr(settings, "CREDENTIAL_PRIVATE_KEY")
            assert "CREDENTIAL_PRIVATE_KEY" not in os.environ

        check_privacy()
        yield page, cards, worker, check_privacy
        check_privacy()
        browser.close()
        assert blocked_requests == []
        assert console == []


def _check_layout(page: Page, badge: Locator):
    for width in (375, 1152):
        page.set_viewport_size({"width": width, "height": 850})
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        expect(badge).to_be_visible()
    # Check the actual foreground and background of the rendered warning badge.
    contrast = badge.evaluate("""element => {
        const style = getComputedStyle(element)
        function luminance(color) {
            const channels = color.match(/[0-9.]+/g).map(x => x / 255)
            const [r,g,b] = channels.map(x =>
                x <= .04045 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4)
            return .2126*r + .7152*g + .0722*b
        }
        const fg = luminance(style.color), bg = luminance(style.backgroundColor)
        return (Math.max(fg,bg) + .05) / (Math.min(fg,bg) + .05)
    }""")
    assert contrast >= 4.5


def _check_dates(card, signin, success):
    for label, instant in (
        ("Last confirmed sign-in", signin),
        ("Last successful scheduled run", success),
    ):
        stamp = _dd_for(card, label).locator("time")
        expect(stamp).to_have_attribute("datetime", instant.isoformat())
        expect(stamp).to_contain_text(instant.strftime("%Y-%m-%d"))


def test_partial_and_missed_scheduled_runs(owner_browser):
    page, cards, worker, check_privacy = owner_browser
    a, b, c = cards[A], cards[B], cards[C]
    a.get_by_role("button", name="Test now").click()
    expect(page.locator("main > [role=status]")).to_contain_text(
        "Manual test requested"
    )
    worker("run_manual_mega_tests", "--scenario=confirmed", processed=1)
    page.reload()
    expect(_dd_for(a, "Latest manual test").locator(".badge")).to_have_text(
        "Successful"
    )
    expect(_dd_for(a, "Last successful scheduled run")).to_have_text("None yet")

    scheduled = "run_scheduled_mega_runs"
    a_id, first_a, _ = _get_link_schedule_snapshot(A)
    b_id, first_b, _ = _get_link_schedule_snapshot(B)
    for link_id, due in ((a_id, first_a), (b_id, first_b)):
        worker(
            scheduled,
            f"--link-id={link_id}",
            f"--now={due.isoformat()}",
            "--scenario=confirmed",
            processed=1,
            missed=0,
        )
    page.reload()
    _check_dates(a, first_a, first_a)
    _check_dates(b, first_b, first_b)

    _, second_a, _ = _get_link_schedule_snapshot(A)
    assert second_a > first_a
    worker(
        scheduled,
        f"--link-id={a_id}",
        f"--now={second_a.isoformat()}",
        "--scenario=signout_unconfirmed",
        processed=1,
    )
    _, second_b, _ = _get_link_schedule_snapshot(B)
    missed_at = second_b + timedelta(days=1)
    for count in (1, 0):
        worker(
            scheduled,
            f"--link-id={b_id}",
            f"--now={missed_at.isoformat()}",
            processed=0,
            missed=count,
        )
    page.reload()
    _check_dates(a, second_a, first_a)
    _check_dates(b, first_b, first_b)
    latest = _dd_for(a, "Latest scheduled run")
    expect(latest.locator(".badge")).to_have_text("Partial")
    expect(latest).to_contain_text("Sign-in: Confirmed · Sign-out: Unconfirmed")
    expect(latest).to_contain_text("Notice: Captured in simulation")
    expect(_dd_for(a, "Automation")).to_contain_text(
        "Paused because immediate session closure could not be confirmed"
    )
    expect(_dd_for(a, "Monthly schedule")).to_contain_text(
        "Paused — next run unavailable"
    )
    _check_layout(page, latest.locator(".badge"))
    missed = _dd_for(b, "Latest scheduled run")
    expect(missed.get_by_text("Missed", exact=True)).to_be_visible()
    expect(missed).to_contain_text("Sign-in: Not attempted · Sign-out: Not attempted")
    expect(missed).to_contain_text("Notice: Captured in simulation")
    expect(_dd_for(c, "Verification")).to_have_text("Pending verification")
    expect(_dd_for(c, "Automation")).to_contain_text("Disabled")
    expect(_dd_for(c, "Activity")).to_have_text("No attempt yet.")
    assert (
        _db_query(lambda: Notice.objects.filter(execution__link_id=b_id).count()) == 1
    )
    check_privacy()

    a.get_by_role("link", name="View activity").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Activity history")
    events = page.locator("#activity-events article")
    expect(events.locator("h3")).to_have_text(
        [
            "Scheduled run Partial",
            "Scheduled run Successful",
            "Manual test Successful",
            "Verification Successful",
        ]
    )
    expect(events.first.locator(".badge")).to_have_text("Partial")
    expect(events.first).to_contain_text("Sign-in: Confirmed · Sign-out: Unconfirmed")
    expect(events.first.get_by_role("status")).to_contain_text(
        "session may still be open"
    )
    expect(page.locator("main")).to_contain_text(
        "Local notice capture does not confirm receipt"
    )
    _check_dates(page.locator("#current-status"), second_a, first_a)
    _check_layout(page, events.first.locator(".badge"))
    page.get_by_role("link", name="Current status").click()
    expect(page.locator("#current-status")).to_be_focused()


def _seed_verifications(link_id):
    now = datetime.now(UTC)
    MegaVerificationAttempt.objects.bulk_create(
        [
            MegaVerificationAttempt(
                link_id=link_id,
                credential_version=1,
                status="completed",
                signin_outcome="confirmed",
                signout_outcome="confirmed",
                overall_outcome="successful",
                finished_at=now - timedelta(hours=i + 1),
            )
            for i in range(PAGE_SIZE)
        ]
    )


def test_notice_recovery_history_filters_and_unlink(owner_browser, live_server):
    page, cards, worker, check_privacy = owner_browser
    b = cards[B]
    link_id, due, _ = _get_link_schedule_snapshot(B)
    now = due + timedelta(days=1)
    # Stop before the CLI's automatic capture pass to exercise independent delivery.
    enqueue = f"""
import json
from datetime import datetime
from uuid import UUID
from django.conf import settings
from megalogin.activity.worker_service import process_scheduled_mega_runs
print(json.dumps(process_scheduled_mega_runs(
    private_key_b64=settings.CREDENTIAL_PRIVATE_KEY,
    link_id=UUID("{link_id}"), now_utc=datetime.fromisoformat("{now.isoformat()}"),
)))
"""
    worker("shell", "--verbosity=0", "-c", enqueue, processed=0, missed=1)
    page.reload()
    banner = _dd_for(b, "Scheduled issues").get_by_role("alert")
    expect(banner).to_contain_text("Pending capture")
    for scenario, when, field, label in (
        ("rejected", now, "failed", "Capture failed"),
        ("uncertain", now + timedelta(minutes=5), "unconfirmed", "Capture unconfirmed"),
    ):
        worker(
            "deliver_owner_notices",
            f"--now={when.isoformat()}",
            f"--scenario={scenario}",
            processed=1,
            captured=0,
            **{field: 1},
        )
        page.reload()
        expect(banner).to_contain_text(label)
        expect(banner).to_contain_text("1 unresolved notice")
        expect(banner).not_to_contain_text("Captured in simulation")
        check_privacy()
    assert _db_query(lambda: Execution.objects.count()) == 1
    b.get_by_role("link", name="Review scheduled issues").click()
    events = page.locator("#activity-events article")
    expect(events).to_have_count(1)
    expect(events).to_contain_text("Notice: Capture unconfirmed")
    expect(page.get_by_label("Scheduled issues only")).to_be_checked()
    expect(page.locator("#current-status").get_by_role("alert")).to_contain_text(
        "Capture unconfirmed"
    )
    page.get_by_role("link", name="Dashboard").click()
    _db_query(lambda: _seed_verifications(link_id))
    page.get_by_role("link", name="All activity").click()
    account = page.get_by_role("combobox", name="Account")
    kind = page.get_by_label("Activity type")
    apply = page.get_by_role("button", name="Apply filters")
    clear = page.get_by_role("link", name="Clear filters")
    account.focus()
    for control in (kind, page.get_by_label("Scheduled issues only"), apply, clear):
        page.keyboard.press("Tab")
        expect(control).to_be_focused()
    account.select_option(label=B)
    kind.select_option(label="Verification")
    apply.click()
    expect(events).to_have_count(PAGE_SIZE)
    expect(events.locator("h3")).to_have_text(["Verification Successful"] * PAGE_SIZE)
    expect(events).to_contain_text([B] * PAGE_SIZE)
    first_page = events.locator("time").all_inner_texts()
    page.get_by_role("link", name="Next page").click()
    expect(account).to_have_value(str(link_id))
    expect(kind).to_have_value("verification")
    expect(events).to_have_count(1)
    expect(events).to_contain_text(B)
    expect(events.locator("h3")).to_have_text("Verification Successful")
    assert events.locator("time").inner_text() not in first_page
    old_url = page.url
    check_privacy()
    clear.click()
    expect(account).to_have_value("")
    expect(kind).to_have_value("")
    page.get_by_role("link", name="Dashboard").click()
    b.get_by_role("link", name="Remove link").click()
    page.get_by_label("Current MegaLogin password").fill(OWNER_PASSWORD)
    page.get_by_role("button", name="Remove link").click()
    expect(b).to_have_count(0)
    # Request the obsolete local URL without generating a browser 404 console error.
    assert old_url.startswith(f"{live_server.url}/activity/?")
    response = page.request.get(old_url, max_redirects=0)
    assert response.status == 404
    assert B not in response.text()
    page.get_by_role("link", name="All activity").click()
    expect(page.locator("main")).not_to_contain_text(B)
    page.get_by_role("button", name="Sign out").click()
    page.goto(f"{live_server.url}/activity/")
    expect(page).to_have_url(f"{live_server.url}/login/")
    expect(page.locator("#activity-events")).to_have_count(0)
