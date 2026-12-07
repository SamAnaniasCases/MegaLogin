from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from nacl.public import PrivateKey
from playwright.sync_api import Locator, Page, expect, sync_playwright

from megalogin.accounts.models import Owner
from megalogin.mega.models import MegaLink

User = get_user_model()

REPO_ROOT = Path(__file__).resolve().parents[2]

OWNER_USERNAME = "owner-mega-verif-browser"
OWNER_PASSWORD = "Synthetic-Verif-Owner-Pass-2026!"
ALPHA_MEGA_EMAIL = "alpha-verif-browser@example.invalid"
ALPHA_MEGA_PASSWORD = "Synthetic-Alpha-Mega-Secret-2026!"
UPDATED_ALPHA_MEGA_PASSWORD = "Synthetic-Alpha-Mega-Secret-2027!"
BETA_MEGA_EMAIL = "beta-verif-browser@example.invalid"
BETA_MEGA_PASSWORD = "Synthetic-Beta-Mega-Secret-2026!"


def _run_worker_subprocess(
    private_key_b64: str,
    *,
    scenario: str,
    link_id: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in (
        "CREDENTIAL_PUBLIC_KEY",
        "CREDENTIAL_KEY_VERSION",
        "CREDENTIAL_PRIVATE_KEY",
        "MEGA_MODE",
        "MEGA_LIVE_ENABLED",
        "PROCESS_ROLE",
    ):
        env.pop(key, None)
    env["CREDENTIAL_PRIVATE_KEY"] = private_key_b64
    env["MEGA_MODE"] = "simulated"

    db_name = connection.settings_dict["NAME"]
    command_args = [f"--scenario={scenario}"]
    if link_id is not None:
        command_args.append(f"--link-id={link_id}")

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
) -> dict[str, object]:
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    combined_output = result.stdout + "\n" + result.stderr
    for token in forbidden_tokens:
        assert token not in combined_output
    payload = json.loads(result.stdout.strip())
    assert payload["processed"] == expected_processed
    return payload


def _dd_for(card: Locator, label: str) -> Locator:
    return card.locator(
        f"xpath=.//dt[normalize-space()='{label}']/following-sibling::dd[1]"
    )


@pytest.mark.django_db(transaction=True)
def test_owner_mega_verification_journey_in_chromium(live_server, settings):
    private_key = PrivateKey.generate()
    private_key_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(
        bytes(private_key.public_key)
    ).decode("ascii")
    settings.CREDENTIAL_KEY_VERSION = "browser-verif-v1"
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

    user = User.objects.create_user(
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

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(alpha_card).to_be_visible()
        expect(beta_card).to_be_visible()
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 3. Queue verification for Link A; verify Link A queued/disabled and Link B untouched.
        alpha_card.get_by_role("button", name="Verify account").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=verification_queued")

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(alpha_card.get_by_text("Verification queued")).to_be_visible()
        alpha_in_progress_btn = alpha_card.get_by_role(
            "button", name="Verification in progress"
        )
        expect(alpha_in_progress_btn).to_be_visible()
        expect(alpha_in_progress_btn).to_be_disabled()
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(beta_card.get_by_role("button", name="Verify account")).to_be_enabled()
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 4. Run isolated worker with invalid_credentials; reload /dashboard/.
        result = _run_worker_subprocess(private_key_b64, scenario="invalid_credentials")
        _assert_clean_worker_output(
            result,
            expected_processed=1,
            forbidden_tokens=worker_forbidden_tokens,
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(_dd_for(alpha_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(alpha_card.get_by_text("Sign-in: Rejected", exact=False)).to_be_visible()
        expect(
            alpha_card.get_by_text("Sign-out: Not attempted", exact=False)
        ).to_be_visible()
        expect(alpha_card.get_by_role("alert")).to_contain_text(
            "MEGA rejected these credentials. Update credentials for this account and try verifying again."
        )
        expect(alpha_card.get_by_role("button", name="Verify account")).to_be_enabled()
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(beta_card.get_by_text("Latest verification")).to_have_count(0)
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 5. Update Link A credentials -> queue verification -> run signout_unconfirmed.
        alpha_card.get_by_role("link", name="Update credentials").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/credentials/$")
        )
        page.get_by_label("Current MegaLogin password").fill(OWNER_PASSWORD)
        page.get_by_label("New MEGA password").fill(UPDATED_ALPHA_MEGA_PASSWORD)
        page.get_by_role("button", name="Update credentials").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=credentials_updated")

        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        expect(
            alpha_card.get_by_text("Credential version 2", exact=False)
        ).to_be_visible()
        alpha_card.get_by_role("button", name="Verify account").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=verification_queued")

        result = _run_worker_subprocess(private_key_b64, scenario="signout_unconfirmed")
        _assert_clean_worker_output(
            result,
            expected_processed=1,
            forbidden_tokens=worker_forbidden_tokens,
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        alpha_verif_dd = _dd_for(alpha_card, "Verification")
        expect(alpha_verif_dd).to_contain_text("Pending verification")
        expect(alpha_verif_dd).not_to_contain_text("Verified")
        expect(
            alpha_card.get_by_text("Sign-in: Confirmed", exact=False)
        ).to_be_visible()
        expect(
            alpha_card.get_by_text("Sign-out: Unconfirmed", exact=False)
        ).to_be_visible()
        expect(alpha_card.get_by_role("alert")).to_contain_text(
            "A MEGA session may still be open"
        )
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 6. Queue Link A again -> run confirmed -> assert Verified & automation disabled, Link B pending.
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
        alpha_verif_dd = _dd_for(alpha_card, "Verification")
        alpha_auto_dd = _dd_for(alpha_card, "Automation")
        expect(alpha_verif_dd).to_contain_text("Verified")
        expect(alpha_verif_dd).to_contain_text("credential version 2")
        expect(
            alpha_card.get_by_text("Sign-in: Confirmed", exact=False)
        ).to_be_visible()
        expect(
            alpha_card.get_by_text("Sign-out: Confirmed", exact=False)
        ).to_be_visible()
        expect(alpha_auto_dd).to_contain_text("Disabled")
        expect(alpha_auto_dd).to_contain_text(
            "Verification alone does not establish unattended feasibility or inactivity credit."
        )
        expect(
            alpha_card.get_by_role("button", name="Reverify account")
        ).to_be_enabled()
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Pending verification"
        )
        expect(beta_card.get_by_role("button", name="Verify account")).to_be_enabled()
        _assert_no_secrets_in_browser(page, browser_secrets)

        # 7. Queue Link B -> run mfa_required -> assert Authentication required & manual link, Link A stays Verified.
        beta_card.get_by_role("button", name="Verify account").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=verification_queued")

        result = _run_worker_subprocess(private_key_b64, scenario="mfa_required")
        _assert_clean_worker_output(
            result,
            expected_processed=1,
            forbidden_tokens=worker_forbidden_tokens,
        )

        page.goto(f"{origin}/dashboard/")
        alpha_card = page.locator("article.card", has_text=ALPHA_MEGA_EMAIL)
        beta_card = page.locator("article.card", has_text=BETA_MEGA_EMAIL)
        expect(_dd_for(beta_card, "Verification")).to_contain_text(
            "Authentication required"
        )
        expect(
            beta_card.get_by_text("Sign-in: Authentication required", exact=False)
        ).to_be_visible()
        expect(
            beta_card.get_by_text("Sign-out: Not attempted", exact=False)
        ).to_be_visible()
        manual_link = beta_card.locator('a[href="https://mega.nz/login"]')
        expect(manual_link).to_be_visible()
        expect(manual_link).to_have_attribute("rel", "noopener noreferrer")
        expect(beta_card.get_by_role("alert")).to_contain_text(
            "MegaLogin does not store MFA codes or authenticator seeds."
        )
        expect(_dd_for(alpha_card, "Verification")).to_contain_text("Verified")
        expect(
            alpha_card.get_by_role("button", name="Reverify account")
        ).to_be_enabled()

        # 8. Final browser storage, secret hygiene, and zero external requests checks.
        _assert_no_secrets_in_browser(page, browser_secrets)
        assert page.evaluate("() => window.localStorage.length") == 0
        assert page.evaluate("() => window.sessionStorage.length") == 0
        assert blocked_requests == []
        browser.close()

    alpha_link = MegaLink.objects.get(display_identifier=ALPHA_MEGA_EMAIL)
    beta_link = MegaLink.objects.get(display_identifier=BETA_MEGA_EMAIL)
    assert alpha_link.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert alpha_link.verified_credential_version == 2
    assert alpha_link.automation_state == MegaLink.AUTOMATION_DISABLED
    assert beta_link.verification_state == MegaLink.VERIFICATION_AUTH_REQUIRED
    assert beta_link.automation_state == MegaLink.AUTOMATION_DISABLED
