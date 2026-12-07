from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from datetime import timezone as dt_timezone
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from nacl.public import PrivateKey
from playwright.sync_api import Locator, Page, expect, sync_playwright

from megalogin.accounts.models import Owner
from megalogin.accounts.views import format_schedule_instant
from megalogin.activity.calendar import calculate_next_scheduled_run
from megalogin.activity.models import Schedule
from megalogin.mega.models import MegaCredential, MegaLink

User = get_user_model()

REPO_ROOT = Path(__file__).resolve().parents[2]

OWNER_USERNAME = "owner-schedule-browser"
OWNER_PASSWORD = "Synthetic-Sched-Owner-Pass-2026!"
ALPHA_MEGA_EMAIL = "alpha-schedule-browser@example.invalid"
ALPHA_MEGA_PASSWORD = "Synthetic-Alpha-Sched-Secret-2026!"
UPDATED_ALPHA_MEGA_PASSWORD = "Synthetic-Alpha-Sched-Secret-2027!"
BETA_MEGA_EMAIL = "beta-schedule-browser@example.invalid"
BETA_MEGA_PASSWORD = "Synthetic-Beta-Sched-Secret-2026!"


def _run_worker_subprocess(
    private_key_b64: str,
    *,
    scenario: str,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in (
        "CREDENTIAL_PUBLIC_KEY",
        "CREDENTIAL_KEY_VERSION",
        "CREDENTIAL_PRIVATE_KEY",
        "MEGA_MODE",
        "MEGA_LIVE_ENABLED",
        "MEGA_SCHEDULING_ENABLED",
        "PROCESS_ROLE",
    ):
        env.pop(key, None)
    env["CREDENTIAL_PRIVATE_KEY"] = private_key_b64
    env["MEGA_MODE"] = "simulated"

    db_name = connection.settings_dict["NAME"]
    command_args = [f"--scenario={scenario}"]
    snippet = (
        "import os, sys; "
        "sys.path.insert(0, 'src'); "
        "os.environ['DJANGO_SETTINGS_MODULE'] = 'megalogin.config.worker'; "
        "import django; django.setup(); "
        "from django.conf import settings; "
        f"settings.DATABASES['default']['NAME'] = {db_name!r}; "
        "from django.core.management import call_command; "
        f"call_command('run_mega_verification', *{command_args!r})"
    )

    return subprocess.run(
        [sys.executable, "-c", snippet],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def _assert_no_secrets_in_browser(page: Page, secrets: tuple[str, ...]) -> None:
    dom_text = page.locator("body").inner_text()
    html = page.content()
    url = page.url
    local_storage = page.evaluate("() => JSON.stringify(window.localStorage)")
    session_storage = page.evaluate("() => JSON.stringify(window.sessionStorage)")
    for secret in secrets:
        assert secret not in dom_text
        assert secret not in html
        assert secret not in url
        assert secret not in local_storage
        assert secret not in session_storage


def _assert_clean_worker_output(
    result: subprocess.CompletedProcess[str],
    *,
    expected_processed: int,
    forbidden_tokens: tuple[str, ...],
) -> None:
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    combined_output = result.stdout + "\n" + result.stderr
    for token in forbidden_tokens:
        assert token not in combined_output
    payload = json.loads(result.stdout.strip())
    assert payload["processed"] == expected_processed


def _dd_for(card: Locator, label: str) -> Locator:
    return card.locator(
        f"xpath=.//dt[normalize-space()='{label}']/following-sibling::dd[1]"
    )


def _assert_preview_section(
    preview_section: Locator,
    *,
    preferred_day: int,
    time_zone: str,
) -> tuple[str, str]:
    slot = calculate_next_scheduled_run(
        preferred_day=preferred_day,
        time_zone=time_zone,
        now_utc=datetime.now(dt_timezone.utc),
    )
    local_text, utc_text = format_schedule_instant(slot.utc_datetime, slot.time_zone)
    expect(preview_section).to_be_visible()
    expect(preview_section).to_contain_text(slot.local_date.isoformat())
    expect(preview_section).to_contain_text("09:00")
    expect(preview_section).to_contain_text(time_zone)
    expect(preview_section).to_contain_text(local_text)
    expect(preview_section).to_contain_text(utc_text)
    expect(preview_section).to_contain_text("MEGA_MODE=simulated")
    expect(preview_section).to_contain_text("V-03")
    if slot.clamped_from_day is not None:
        expect(preview_section).to_contain_text("clamped to")
    return local_text, utc_text


@pytest.mark.django_db(transaction=True)
def test_owner_monthly_schedule_journey_in_chromium(live_server, settings):
    private_key = PrivateKey.generate()
    private_key_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(
        bytes(private_key.public_key)
    ).decode("ascii")
    settings.CREDENTIAL_KEY_VERSION = "browser-schedule-v1"
    assert not hasattr(settings, "CREDENTIAL_PRIVATE_KEY")
    assert "CREDENTIAL_PRIVATE_KEY" not in os.environ

    browser_secrets = (
        OWNER_PASSWORD,
        ALPHA_MEGA_PASSWORD,
        UPDATED_ALPHA_MEGA_PASSWORD,
        BETA_MEGA_PASSWORD,
        private_key_b64,
    )
    worker_forbidden_tokens = browser_secrets + (
        ALPHA_MEGA_EMAIL,
        BETA_MEGA_EMAIL,
        "sim-sess-",
    )

    user = cast(Any, User.objects).create_user(
        username=OWNER_USERNAME,
        password=OWNER_PASSWORD,
    )
    Owner.objects.create(id=Owner.SINGLETON_PK, user=user)

    origin = live_server.url
    blocked_requests: list[str] = []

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

        # 1. Sign in as owner at /login/ -> /dashboard/.
        page.goto(f"{origin}/login/")
        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(OWNER_PASSWORD)
        page.get_by_label("Password").press("Enter")
        page.wait_for_url(f"{origin}/dashboard/")

        # 2. Link two distinct synthetic MEGA accounts (Link A and Link B).
        for email, password in (
            (ALPHA_MEGA_EMAIL, ALPHA_MEGA_PASSWORD),
            (BETA_MEGA_EMAIL, BETA_MEGA_PASSWORD),
        ):
            page.get_by_role("link", name="Link MEGA account").click()
            page.wait_for_url(f"{origin}/mega/links/add/")
            page.get_by_label("MEGA account email").fill(email)
            page.get_by_label("MEGA password").fill(password)
            page.get_by_label(
                "I confirm this is my own eligible personal MEGA account."
            ).check()
            page.get_by_role("button", name="Link account").click()
            page.wait_for_url(f"{origin}/dashboard/?mega=linked")

        # 3. Verify Link A via isolated worker subprocess while Link B stays pending.
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        alpha_card.get_by_role("button", name="Verify account").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=verification_queued")

        result = _run_worker_subprocess(private_key_b64, scenario="confirmed")
        _assert_clean_worker_output(
            result,
            expected_processed=1,
            forbidden_tokens=worker_forbidden_tokens,
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(_dd_for(alpha_card, "Verification")).to_contain_text("Verified")
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 4. Configure Link A schedule (day 31, America/New_York): preview -> confirm & enable.
        alpha_card.get_by_role("link", name="Configure schedule").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/schedule/$")
        )
        expect(page.get_by_text("MEGA_MODE=simulated", exact=False)).to_be_visible()
        expect(page.get_by_text("V-03", exact=False)).to_be_visible()

        page.get_by_label("Preferred day of month (1-31)").fill("31")
        page.get_by_label("Time zone (IANA)").select_option("America/New_York")
        page.get_by_role("button", name="Preview schedule").click()

        preview_section = page.locator("#schedule-preview")
        ny_local_text, ny_utc_text = _assert_preview_section(
            preview_section,
            preferred_day=31,
            time_zone="America/New_York",
        )
        page.get_by_label("Enable simulated monthly schedule now").check()
        page.get_by_role("button", name="Confirm and save schedule").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=schedule_enabled")

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(_dd_for(alpha_card, "Automation")).to_contain_text("Scheduled")
        expect(_dd_for(alpha_card, "Automation")).to_contain_text("MEGA_MODE=simulated")
        expect(_dd_for(alpha_card, "Automation")).to_contain_text("V-03")
        alpha_sched_dd = _dd_for(alpha_card, "Monthly schedule")
        expect(alpha_sched_dd).to_contain_text("Scheduled (simulated)")
        expect(alpha_sched_dd).to_contain_text("Preferred day 31")
        expect(alpha_sched_dd).to_contain_text("America/New_York")
        expect(alpha_sched_dd).to_contain_text(ny_local_text)
        expect(alpha_sched_dd).to_contain_text(ny_utc_text)
        expect(_dd_for(alpha_card, "Last successful scheduled run")).to_contain_text(
            "None yet"
        )
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(_dd_for(beta_card, "Automation")).to_contain_text("Disabled")
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 5. Edit Link A schedule -> day 15, Asia/Tokyo: preview updated date & zone -> confirm.
        alpha_card.get_by_role("link", name="Edit schedule").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/schedule/$")
        )
        expect(
            page.get_by_label("Enable simulated monthly schedule now")
        ).to_be_checked()
        page.get_by_label("Preferred day of month (1-31)").fill("15")
        page.get_by_label("Time zone (IANA)").select_option("Asia/Tokyo")
        page.get_by_role("button", name="Preview schedule").click()

        preview_section = page.locator("#schedule-preview")
        tokyo_local_text, tokyo_utc_text = _assert_preview_section(
            preview_section,
            preferred_day=15,
            time_zone="Asia/Tokyo",
        )
        page.get_by_role("button", name="Confirm and save schedule").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=schedule_enabled")

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        alpha_sched_dd = _dd_for(alpha_card, "Monthly schedule")
        expect(alpha_sched_dd).to_contain_text("Preferred day 15")
        expect(alpha_sched_dd).to_contain_text("Asia/Tokyo")
        expect(alpha_sched_dd).to_contain_text(tokyo_local_text)
        expect(alpha_sched_dd).to_contain_text(tokyo_utc_text)
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 6. Disable Link A schedule -> paused & next run unavailable, preferences preserved.
        alpha_card.get_by_role("button", name="Disable schedule").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=schedule_disabled")

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        expect(_dd_for(alpha_card, "Automation")).to_contain_text("Disabled")
        alpha_sched_dd = _dd_for(alpha_card, "Monthly schedule")
        expect(alpha_sched_dd).to_contain_text("Paused — next run unavailable")
        expect(alpha_sched_dd).to_contain_text("Preferred day 15")
        expect(alpha_sched_dd).to_contain_text("Asia/Tokyo")
        expect(alpha_sched_dd).to_contain_text("unavailable while paused")
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 7. Re-enable Link A schedule -> preview page -> confirm -> returns to Scheduled.
        alpha_card.get_by_role("link", name="Enable schedule").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/schedule/enable/$")
        )
        enable_preview = page.locator("#schedule-enable-preview")
        tokyo_local_text, tokyo_utc_text = _assert_preview_section(
            enable_preview,
            preferred_day=15,
            time_zone="Asia/Tokyo",
        )
        page.get_by_role("button", name="Confirm and enable schedule").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=schedule_enabled")

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        expect(_dd_for(alpha_card, "Automation")).to_contain_text("Scheduled")
        expect(_dd_for(alpha_card, "Monthly schedule")).to_contain_text(
            tokyo_local_text
        )
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 8. Update Link A credentials -> verification reset, schedule paused, preferences kept.
        alpha_card.get_by_role("link", name="Update credentials").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/credentials/$")
        )
        page.get_by_label("Current MegaLogin password").fill(OWNER_PASSWORD)
        page.get_by_label("New MEGA password").fill(UPDATED_ALPHA_MEGA_PASSWORD)
        page.get_by_role("button", name="Update credentials").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=credentials_updated")

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(_dd_for(alpha_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(_dd_for(alpha_card, "Automation")).to_contain_text("Disabled")
        alpha_sched_dd = _dd_for(alpha_card, "Monthly schedule")
        expect(alpha_sched_dd).to_contain_text("Paused — next run unavailable")
        expect(alpha_sched_dd).to_contain_text("Preferred day 15")
        expect(alpha_sched_dd).to_contain_text("Asia/Tokyo")
        expect(alpha_sched_dd).to_contain_text("unavailable while paused")
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(_dd_for(beta_card, "Monthly schedule")).to_contain_text("Not configured")
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 9. Remove Link A -> Link A and its Schedule deleted; Link B remains intact.
        alpha_card.get_by_role("link", name="Remove link").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/remove/$")
        )
        page.get_by_label("Current MegaLogin password").fill(OWNER_PASSWORD)
        page.get_by_role("button", name="Remove link").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=removed")

        expect(page.get_by_text(ALPHA_MEGA_EMAIL)).to_have_count(0)
        expect(page.locator("article.card", has_text=BETA_MEGA_EMAIL)).to_be_visible()

        # 10. Final browser storage, secret hygiene, and zero external requests checks.
        _assert_no_secrets_in_browser(page, browser_secrets)
        assert page.evaluate("() => window.localStorage.length") == 0
        assert page.evaluate("() => window.sessionStorage.length") == 0
        assert blocked_requests == []
        browser.close()

    assert Schedule.objects.count() == 0
    assert MegaLink.objects.count() == 1
    assert MegaCredential.objects.count() == 1
    remaining_credential = MegaCredential.objects.select_related("link").get()
    assert remaining_credential.link.display_identifier == BETA_MEGA_EMAIL
