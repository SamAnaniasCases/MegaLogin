from __future__ import annotations

import base64
import re
from urllib.parse import urlsplit

import pytest
from django.contrib.auth import get_user_model
from nacl.public import PrivateKey
from playwright.sync_api import Page, expect, sync_playwright

from megalogin.accounts.models import Owner
from megalogin.mega.models import MegaCredential

User = get_user_model()

OWNER_USERNAME = "owner-mega-browser-journey"
OWNER_PASSWORD = "Synthetic-Mega-Owner-Pass-2026!"
FIRST_MEGA_EMAIL = "first-browser-link@example.invalid"
FIRST_MEGA_PASSWORD = "Synthetic-First-Mega-Secret-2026!"
UPDATED_FIRST_MEGA_PASSWORD = "Synthetic-First-Mega-Secret-2027!"
SECOND_MEGA_EMAIL = "second-browser-link@example.invalid"
SECOND_MEGA_PASSWORD = "Synthetic-Second-Mega-Secret-2026!"


def _assert_no_secrets_in_browser(page: Page, secrets: tuple[str, ...]) -> None:
    html = page.content()
    url = page.url
    local_storage = page.evaluate("() => JSON.stringify(window.localStorage)")
    session_storage = page.evaluate("() => JSON.stringify(window.sessionStorage)")
    for secret in secrets:
        assert secret not in html
        assert secret not in url
        assert secret not in local_storage
        assert secret not in session_storage


@pytest.mark.django_db(transaction=True)
def test_owner_multi_mega_link_lifecycle_in_chromium(live_server, settings):
    private_key = PrivateKey.generate()
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(
        bytes(private_key.public_key)
    ).decode("ascii")
    settings.CREDENTIAL_KEY_VERSION = "browser-v1"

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

        # 1-2. Sign in at /login/ and verify initial empty linked-account state.
        page.goto(f"{origin}/login/")
        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(OWNER_PASSWORD)
        page.get_by_label("Password").press("Enter")
        page.wait_for_url(f"{origin}/dashboard/")
        expect(
            page.get_by_text("Live automation is disabled", exact=False)
        ).to_be_visible()
        expect(page.get_by_text("No MEGA accounts linked yet.")).to_be_visible()

        # 3. Link first MEGA account via keyboard submit.
        page.get_by_role("link", name="Link MEGA account").click()
        page.wait_for_url(f"{origin}/mega/links/add/")
        page.get_by_label("MEGA account email").fill(FIRST_MEGA_EMAIL)
        page.get_by_label("MEGA password").fill(FIRST_MEGA_PASSWORD)
        page.get_by_label(
            "I confirm this is my own eligible personal MEGA account."
        ).check()
        page.get_by_role("button", name="Link account").press("Enter")
        page.wait_for_url(f"{origin}/dashboard/?mega=linked")

        # 4. Verify first link card and zero secret leakage.
        first_card = page.locator("article.card", has_text=FIRST_MEGA_EMAIL)
        expect(first_card).to_be_visible()
        expect(first_card.get_by_text("Pending verification")).to_be_visible()
        expect(first_card.get_by_text("Disabled", exact=False)).to_be_visible()
        expect(
            first_card.get_by_text("Credential version 1", exact=False)
        ).to_be_visible()
        expect(
            first_card.get_by_text(
                "Automation is unavailable until account verification (F-03)",
                exact=False,
            )
        ).to_be_visible()
        _assert_no_secrets_in_browser(page, (FIRST_MEGA_PASSWORD, OWNER_PASSWORD))

        # 5. Link second distinct MEGA account and verify both cards appear.
        page.get_by_role("link", name="Link MEGA account").click()
        page.wait_for_url(f"{origin}/mega/links/add/")
        page.get_by_label("MEGA account email").fill(SECOND_MEGA_EMAIL)
        page.get_by_label("MEGA password").fill(SECOND_MEGA_PASSWORD)
        page.get_by_label(
            "I confirm this is my own eligible personal MEGA account."
        ).check()
        page.get_by_role("button", name="Link account").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=linked")

        first_card = page.locator("article.card", has_text=FIRST_MEGA_EMAIL)
        second_card = page.locator("article.card", has_text=SECOND_MEGA_EMAIL)
        for card in (first_card, second_card):
            expect(card).to_be_visible()
            expect(
                card.get_by_text("Credential version 1", exact=False)
            ).to_be_visible()
            expect(card.get_by_text("Pending verification")).to_be_visible()
            expect(card.get_by_text("Disabled", exact=False)).to_be_visible()

        # 6. Update credentials for the first link; verify both password inputs start empty.
        first_card.get_by_role("link", name="Update credentials").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/credentials/$")
        )
        owner_pw_input = page.get_by_label("Current MegaLogin password")
        new_mega_pw_input = page.get_by_label("New MEGA password")
        expect(owner_pw_input).to_have_value("")
        expect(new_mega_pw_input).to_have_value("")

        owner_pw_input.fill(OWNER_PASSWORD)
        new_mega_pw_input.fill(UPDATED_FIRST_MEGA_PASSWORD)
        page.get_by_role("button", name="Update credentials").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=credentials_updated")

        # 7. Verify credential versions (2 vs 1), unchanged verification/automation, and zero secret leakage.
        first_card = page.locator("article.card", has_text=FIRST_MEGA_EMAIL)
        second_card = page.locator("article.card", has_text=SECOND_MEGA_EMAIL)
        expect(
            first_card.get_by_text("Credential version 2", exact=False)
        ).to_be_visible()
        expect(first_card.get_by_text("Pending verification")).to_be_visible()
        expect(first_card.get_by_text("Disabled", exact=False)).to_be_visible()
        expect(
            second_card.get_by_text("Credential version 1", exact=False)
        ).to_be_visible()
        expect(second_card.get_by_text("Pending verification")).to_be_visible()
        expect(second_card.get_by_text("Disabled", exact=False)).to_be_visible()
        _assert_no_secrets_in_browser(
            page,
            (
                FIRST_MEGA_PASSWORD,
                SECOND_MEGA_PASSWORD,
                UPDATED_FIRST_MEGA_PASSWORD,
                OWNER_PASSWORD,
            ),
        )

        # 8. Remove the first link after verifying confirmation copy.
        first_card.get_by_role("link", name="Remove link").click()
        page.wait_for_url(
            re.compile(rf"^{re.escape(origin)}/mega/links/[0-9a-f-]+/remove/$")
        )
        expect(
            page.get_by_text(
                "leaves your actual MEGA account and its files untouched",
                exact=False,
            )
        ).to_be_visible()
        page.get_by_label("Current MegaLogin password").fill(OWNER_PASSWORD)
        page.get_by_role("button", name="Remove link").click()
        page.wait_for_url(f"{origin}/dashboard/?mega=removed")

        # 9a. Verify first link is gone and second remains on /dashboard/.
        expect(page.get_by_text(FIRST_MEGA_EMAIL)).to_have_count(0)
        expect(page.locator("article.card", has_text=SECOND_MEGA_EMAIL)).to_be_visible()

        # 10. Zero credentials or session data in browser storage and zero external requests.
        assert page.evaluate("() => window.localStorage.length") == 0
        assert page.evaluate("() => window.sessionStorage.length") == 0
        assert not blocked_requests
        browser.close()

    # 9b. Verify PostgreSQL holds only the second link's credential.
    assert MegaCredential.objects.count() == 1
    remaining_credential = MegaCredential.objects.select_related("link").get()
    assert remaining_credential.link.display_identifier == SECOND_MEGA_EMAIL
    assert remaining_credential.credential_version == 1
