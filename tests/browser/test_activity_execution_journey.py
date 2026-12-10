from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from typing import Any, TypeVar, cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, connections
from nacl.public import PrivateKey
from playwright.sync_api import Locator, Page, expect, sync_playwright

from megalogin.accounts.models import Owner
from megalogin.accounts.views import format_schedule_instant
from megalogin.activity.models import Execution, Schedule
from megalogin.mega.models import MegaLink

User = get_user_model()
T = TypeVar("T")

REPO_ROOT = Path(__file__).resolve().parents[2]

OWNER_USERNAME = "owner-exec-browser"
OWNER_PASSWORD = "Synthetic-Exec-Owner-Pass-2026!"
ALPHA_MEGA_EMAIL = "alpha-exec-browser@example.invalid"
ALPHA_MEGA_PASSWORD = "Synthetic-Alpha-Exec-Secret-2026!"
BETA_MEGA_EMAIL = "beta-exec-browser@example.invalid"
BETA_MEGA_PASSWORD = "Synthetic-Beta-Exec-Secret-2026!"
GAMMA_MEGA_EMAIL = "gamma-exec-browser@example.invalid"
GAMMA_MEGA_PASSWORD = "Synthetic-Gamma-Exec-Secret-2026!"


def _db_query(fn: Callable[[], T]) -> T:
    """Run a synchronous Django ORM read off Playwright's event-loop thread."""

    def _runner() -> T:
        try:
            return fn()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(_runner).result()


def _get_link_schedule_snapshot(
    display_identifier: str,
) -> tuple[uuid.UUID, datetime, str]:
    def _query() -> tuple[uuid.UUID, datetime, str]:
        link = MegaLink.objects.get(display_identifier=display_identifier)
        schedule = Schedule.objects.get(link=link)
        assert schedule.next_due_at is not None
        return link.pk, schedule.next_due_at, schedule.effective_local_period

    return _db_query(_query)


def _get_link_id(display_identifier: str) -> uuid.UUID:
    return _db_query(
        lambda: MegaLink.objects.get(display_identifier=display_identifier).pk
    )


def _count_executions(link_id: uuid.UUID) -> int:
    return _db_query(lambda: Execution.objects.filter(link_id=link_id).count())


def _run_worker_subprocess(
    private_key_b64: str,
    *,
    command_name: str,
    command_args: list[str],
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
    snippet = (
        "import os, sys; "
        "sys.path.insert(0, 'src'); "
        "os.environ['DJANGO_SETTINGS_MODULE'] = 'megalogin.config.worker'; "
        "import django; django.setup(); "
        "from django.conf import settings; "
        f"settings.DATABASES['default']['NAME'] = {db_name!r}; "
        "from django.core.management import call_command; "
        f"call_command({command_name!r}, *{command_args!r})"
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
    expected_missed: int | None = None,
) -> dict[str, Any]:
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    combined_output = result.stdout + "\n" + result.stderr
    for token in forbidden_tokens:
        assert token not in combined_output
    payload = cast(dict[str, Any], json.loads(result.stdout.strip()))
    assert payload["processed"] == expected_processed
    if expected_missed is not None:
        assert payload["missed"] == expected_missed
    return payload


def _dd_for(card: Locator, label: str) -> Locator:
    return card.locator(
        f"xpath=.//dt[normalize-space()='{label}']/following-sibling::dd[1]"
    )


def _link_mega_account(
    page: Page,
    origin: str,
    *,
    email: str,
    password: str,
) -> None:
    page.get_by_role("link", name="Link MEGA account").click()
    page.wait_for_url(f"{origin}/mega/links/add/")
    page.get_by_label("MEGA account email").fill(email)
    page.get_by_label("MEGA password").fill(password)
    page.get_by_label(
        "I confirm this is my own eligible personal MEGA account."
    ).check()
    page.get_by_role("button", name="Link account").click()
    page.wait_for_url(f"{origin}/dashboard/?mega=linked")


def _configure_and_enable_schedule(
    page: Page,
    origin: str,
    card: Locator,
    *,
    preferred_day: int,
    time_zone: str,
) -> None:
    card.get_by_role("link", name="Configure schedule").click()
    page.wait_for_url(
        re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/schedule/$")
    )
    page.get_by_label("Preferred day of month (1-31)").fill(str(preferred_day))
    page.get_by_label("Time zone (IANA)").select_option(time_zone)
    page.get_by_role("button", name="Preview schedule").click()
    expect(page.locator("#schedule-preview")).to_be_visible()
    page.get_by_label("Enable simulated monthly schedule now").check()
    page.get_by_role("button", name="Confirm and save schedule").click()
    page.wait_for_url(f"{origin}/dashboard/?mega=schedule_enabled")


@pytest.mark.django_db(transaction=True)
def test_owner_scheduled_execution_journey_in_chromium(live_server, settings):
    private_key = PrivateKey.generate()
    private_key_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(
        bytes(private_key.public_key)
    ).decode("ascii")
    settings.CREDENTIAL_KEY_VERSION = "kv-f04-b1"
    assert not hasattr(settings, "CREDENTIAL_PRIVATE_KEY")
    assert "CREDENTIAL_PRIVATE_KEY" not in os.environ

    browser_secrets = (
        OWNER_PASSWORD,
        ALPHA_MEGA_PASSWORD,
        BETA_MEGA_PASSWORD,
        GAMMA_MEGA_PASSWORD,
        private_key_b64,
        "sim-sess-",
    )
    worker_forbidden_tokens = browser_secrets + (
        ALPHA_MEGA_EMAIL,
        BETA_MEGA_EMAIL,
        GAMMA_MEGA_EMAIL,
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

        # 1. Sign in at /login/ and link synthetic Link A, Link B, and Link C.
        page.goto(f"{origin}/login/")
        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(OWNER_PASSWORD)
        page.get_by_label("Password").press("Enter")
        page.wait_for_url(f"{origin}/dashboard/")

        for email, password in (
            (ALPHA_MEGA_EMAIL, ALPHA_MEGA_PASSWORD),
            (BETA_MEGA_EMAIL, BETA_MEGA_PASSWORD),
            (GAMMA_MEGA_EMAIL, GAMMA_MEGA_PASSWORD),
        ):
            _link_mega_account(page, origin, email=email, password=password)

        # 2. Verify Link A and Link B via isolated worker subprocess; keep Link C unverified.
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        alpha_card.get_by_role("button", name="Verify account").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=verification_queued")

        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        beta_card.get_by_role("button", name="Verify account").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=verification_queued")

        verify_result = _run_worker_subprocess(
            private_key_b64,
            command_name="run_mega_verification",
            command_args=["--scenario=confirmed"],
        )
        _assert_clean_worker_output(
            verify_result,
            expected_processed=2,
            forbidden_tokens=worker_forbidden_tokens,
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        gamma_card = page.locator("article.card", has_text=GAMMA_MEGA_EMAIL)
        expect(_dd_for(alpha_card, "Verification")).to_contain_text("Verified")
        expect(_dd_for(beta_card, "Verification")).to_contain_text("Verified")
        expect(_dd_for(gamma_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(_dd_for(gamma_card, "Automation")).to_contain_text("Disabled")
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 3. Configure and enable monthly schedules on Link A and Link B.
        _configure_and_enable_schedule(
            page,
            origin,
            alpha_card,
            preferred_day=15,
            time_zone="America/New_York",
        )
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        _configure_and_enable_schedule(
            page,
            origin,
            beta_card,
            preferred_day=10,
            time_zone="Asia/Tokyo",
        )
        _assert_no_secrets_in_browser(page, browser_secrets)

        link_a_id, link_a_first_due, link_a_first_period = _get_link_schedule_snapshot(
            ALPHA_MEGA_EMAIL
        )
        link_b_id, link_b_first_due, link_b_first_period = _get_link_schedule_snapshot(
            BETA_MEGA_EMAIL
        )
        link_c_id = _get_link_id(GAMMA_MEGA_EMAIL)

        # 4. Run Link A at exact due UTC instant (confirmed), then check duplicate idempotency.
        alpha_run_1 = _run_worker_subprocess(
            private_key_b64,
            command_name="run_scheduled_mega_runs",
            command_args=[
                f"--link-id={link_a_id}",
                f"--now={link_a_first_due.isoformat()}",
                "--scenario=confirmed",
            ],
        )
        _assert_clean_worker_output(
            alpha_run_1,
            expected_processed=1,
            expected_missed=0,
            forbidden_tokens=worker_forbidden_tokens,
        )

        _, link_a_second_due, link_a_second_period = _get_link_schedule_snapshot(
            ALPHA_MEGA_EMAIL
        )
        assert link_a_second_due > link_a_first_due
        assert link_a_second_period != link_a_first_period
        last_local_a, last_utc_a = format_schedule_instant(
            link_a_first_due, "America/New_York"
        )
        next_local_a, next_utc_a = format_schedule_instant(
            link_a_second_due, "America/New_York"
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        gamma_card = page.locator("article.card", has_text=GAMMA_MEGA_EMAIL)

        expect(_dd_for(alpha_card, "Automation")).to_contain_text("Scheduled")
        alpha_last_dd = _dd_for(alpha_card, "Last successful scheduled run")
        expect(alpha_last_dd).not_to_contain_text("None yet")
        expect(alpha_last_dd).to_contain_text(last_local_a)
        expect(alpha_last_dd).to_contain_text(last_utc_a)
        alpha_sched_dd = _dd_for(alpha_card, "Monthly schedule")
        expect(alpha_sched_dd).to_contain_text("Scheduled (simulated)")
        expect(alpha_sched_dd).to_contain_text("Next planned run")
        expect(alpha_sched_dd).to_contain_text(next_local_a)
        expect(alpha_sched_dd).to_contain_text(next_utc_a)
        expect(alpha_sched_dd).to_contain_text(link_a_second_period)
        alpha_exec_dd = _dd_for(alpha_card, "Latest scheduled run")
        expect(alpha_exec_dd).to_contain_text("Scheduled run successful")
        expect(alpha_exec_dd).to_contain_text("Successful")
        expect(alpha_exec_dd).to_contain_text("Sign-in: Confirmed")
        expect(alpha_exec_dd).to_contain_text("Sign-out: Confirmed")
        expect(alpha_exec_dd).to_contain_text("MEGA_MODE=simulated")
        expect(alpha_exec_dd).to_contain_text(f"Period {link_a_first_period}")

        expect(_dd_for(beta_card, "Automation")).to_contain_text("Scheduled")
        expect(_dd_for(beta_card, "Last successful scheduled run")).to_contain_text(
            "None yet"
        )
        expect(beta_card.locator("dt", has_text="Latest scheduled run")).to_have_count(
            0
        )
        expect(_dd_for(gamma_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(_dd_for(gamma_card, "Automation")).to_contain_text("Disabled")
        expect(gamma_card.locator("dt", has_text="Latest scheduled run")).to_have_count(
            0
        )
        _assert_no_secrets_in_browser(page, browser_secrets)

        alpha_dup = _run_worker_subprocess(
            private_key_b64,
            command_name="run_scheduled_mega_runs",
            command_args=[
                f"--link-id={link_a_id}",
                f"--now={link_a_first_due.isoformat()}",
                "--scenario=confirmed",
            ],
        )
        _assert_clean_worker_output(
            alpha_dup,
            expected_processed=0,
            expected_missed=0,
            forbidden_tokens=worker_forbidden_tokens,
        )
        assert _count_executions(link_a_id) == 1

        # 5. Reconcile elapsed local calendar day as Missed on Link B.
        tokyo_tz = ZoneInfo("Asia/Tokyo")
        link_b_due_local = link_b_first_due.astimezone(tokyo_tz)
        link_b_missed_now_utc = datetime.combine(
            link_b_due_local.date() + timedelta(days=1),
            time(1, 0),
            tzinfo=tokyo_tz,
        ).astimezone(dt_timezone.utc)

        beta_missed = _run_worker_subprocess(
            private_key_b64,
            command_name="run_scheduled_mega_runs",
            command_args=[
                f"--link-id={link_b_id}",
                f"--now={link_b_missed_now_utc.isoformat()}",
            ],
        )
        _assert_clean_worker_output(
            beta_missed,
            expected_processed=0,
            expected_missed=1,
            forbidden_tokens=worker_forbidden_tokens,
        )

        _, link_b_second_due, link_b_second_period = _get_link_schedule_snapshot(
            BETA_MEGA_EMAIL
        )
        assert link_b_second_due > link_b_first_due
        assert link_b_second_period != link_b_first_period
        next_local_b, next_utc_b = format_schedule_instant(
            link_b_second_due, "Asia/Tokyo"
        )

        page.goto(f"{origin}/dashboard/")
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(_dd_for(beta_card, "Automation")).to_contain_text("Scheduled")
        expect(_dd_for(beta_card, "Last successful scheduled run")).to_contain_text(
            "None yet"
        )
        beta_sched_dd = _dd_for(beta_card, "Monthly schedule")
        expect(beta_sched_dd).to_contain_text("Next planned run")
        expect(beta_sched_dd).to_contain_text(next_local_b)
        expect(beta_sched_dd).to_contain_text(next_utc_b)
        expect(beta_sched_dd).to_contain_text(link_b_second_period)
        beta_exec_dd = _dd_for(beta_card, "Latest scheduled run")
        expect(beta_exec_dd).to_contain_text("Missed")
        expect(beta_exec_dd).to_contain_text("Sign-in: Not attempted")
        expect(beta_exec_dd).to_contain_text("Sign-out: Not attempted")
        expect(beta_exec_dd).to_contain_text("MEGA_MODE=simulated")
        expect(beta_exec_dd).to_contain_text(f"Period {link_b_first_period}")
        expect(
            beta_exec_dd.locator(
                'a[href="https://mega.nz/login"][rel="noopener noreferrer"]'
            )
        ).to_be_visible()
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 6. Run Link B at updated next_due_at with --scenario=signout_unconfirmed.
        beta_unconfirmed = _run_worker_subprocess(
            private_key_b64,
            command_name="run_scheduled_mega_runs",
            command_args=[
                f"--link-id={link_b_id}",
                f"--now={link_b_second_due.isoformat()}",
                "--scenario=signout_unconfirmed",
            ],
        )
        _assert_clean_worker_output(
            beta_unconfirmed,
            expected_processed=1,
            expected_missed=0,
            forbidden_tokens=worker_forbidden_tokens,
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(_dd_for(beta_card, "Verification")).to_contain_text("Verified")
        beta_auto_dd = _dd_for(beta_card, "Automation")
        expect(beta_auto_dd).to_contain_text("Paused")
        expect(beta_auto_dd).to_contain_text("MEGA_MODE=simulated")
        expect(beta_auto_dd).to_contain_text("Phase 5")
        expect(beta_auto_dd).to_contain_text("session closure could not be confirmed")
        expect(_dd_for(beta_card, "Monthly schedule")).to_contain_text(
            "Paused — next run unavailable"
        )
        expect(_dd_for(beta_card, "Last successful scheduled run")).to_contain_text(
            "None yet"
        )
        beta_exec_dd = _dd_for(beta_card, "Latest scheduled run")
        expect(beta_exec_dd).to_contain_text("Session closure not confirmed")
        expect(beta_exec_dd).to_contain_text("Unconfirmed")
        expect(beta_exec_dd).to_contain_text("Sign-in: Confirmed")
        expect(beta_exec_dd).to_contain_text("Sign-out: Unconfirmed")
        expect(beta_exec_dd).to_contain_text(f"Period {link_b_second_period}")
        expect(
            beta_exec_dd.get_by_role("alert").filter(
                has_text="A MEGA session may still be open"
            )
        ).to_be_visible()
        expect(
            beta_exec_dd.locator(
                'a[href="https://mega.nz/login"][rel="noopener noreferrer"]'
            )
        ).to_be_visible()
        expect(beta_card.get_by_role("link", name="Enable schedule")).to_be_visible()

        expect(_dd_for(alpha_card, "Automation")).to_contain_text("Scheduled")
        assert _count_executions(link_a_id) == 1
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 7. Run Link A at updated next_due_at with --scenario=mfa_required (global tick).
        alpha_mfa = _run_worker_subprocess(
            private_key_b64,
            command_name="run_scheduled_mega_runs",
            command_args=[
                f"--now={link_a_second_due.isoformat()}",
                "--scenario=mfa_required",
            ],
        )
        _assert_clean_worker_output(
            alpha_mfa,
            expected_processed=1,
            expected_missed=0,
            forbidden_tokens=worker_forbidden_tokens,
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        gamma_card = page.locator("article.card", has_text=GAMMA_MEGA_EMAIL)

        expect(_dd_for(alpha_card, "Verification")).to_contain_text(
            "Authentication required"
        )
        alpha_auto_dd = _dd_for(alpha_card, "Automation")
        expect(alpha_auto_dd).to_contain_text("Paused")
        expect(alpha_auto_dd).to_contain_text("MEGA_MODE=simulated")
        expect(alpha_auto_dd).to_contain_text("Phase 5")
        expect(_dd_for(alpha_card, "Monthly schedule")).to_contain_text(
            "Paused — next run unavailable"
        )
        alpha_last_dd = _dd_for(alpha_card, "Last successful scheduled run")
        expect(alpha_last_dd).to_contain_text(last_local_a)
        expect(alpha_last_dd).to_contain_text(last_utc_a)
        alpha_exec_dd = _dd_for(alpha_card, "Latest scheduled run")
        expect(alpha_exec_dd).to_contain_text("MFA or challenge required")
        expect(alpha_exec_dd).to_contain_text("Failed")
        expect(alpha_exec_dd).to_contain_text("Sign-in: Authentication required")
        expect(alpha_exec_dd).to_contain_text("Sign-out: Not attempted")
        expect(alpha_exec_dd).to_contain_text("MEGA_MODE=simulated")
        expect(alpha_exec_dd).to_contain_text(f"Period {link_a_second_period}")
        expect(
            alpha_exec_dd.locator(
                'a[href="https://mega.nz/login"][rel="noopener noreferrer"]'
            )
        ).to_be_visible()
        expect(alpha_card.get_by_role("link", name="Enable schedule")).to_have_count(0)

        expect(_dd_for(beta_card, "Verification")).to_contain_text("Verified")
        expect(_dd_for(beta_card, "Automation")).to_contain_text("Paused")
        beta_exec_after = _dd_for(beta_card, "Latest scheduled run")
        expect(beta_exec_after).to_contain_text("Session closure not confirmed")
        expect(beta_exec_after).to_contain_text("Unconfirmed")

        expect(_dd_for(gamma_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(_dd_for(gamma_card, "Automation")).to_contain_text("Disabled")
        expect(_dd_for(gamma_card, "Monthly schedule")).to_contain_text(
            "Not configured"
        )
        expect(_dd_for(gamma_card, "Last successful scheduled run")).to_contain_text(
            "None yet"
        )
        expect(gamma_card.locator("dt", has_text="Latest scheduled run")).to_have_count(
            0
        )

        # 8. Final browser storage, secret hygiene, and zero external requests checks.
        _assert_no_secrets_in_browser(page, browser_secrets)
        assert page.evaluate("() => window.localStorage.length") == 0
        assert page.evaluate("() => window.sessionStorage.length") == 0
        assert blocked_requests == []
        browser.close()

    assert MegaLink.objects.count() == 3
    assert Schedule.objects.count() == 2
    assert _count_executions(link_a_id) == 2
    assert _count_executions(link_b_id) == 2
    assert _count_executions(link_c_id) == 0
