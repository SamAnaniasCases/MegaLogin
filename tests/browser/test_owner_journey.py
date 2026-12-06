from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from django.contrib.auth import get_user_model
from playwright.sync_api import expect, sync_playwright

from megalogin.accounts.models import Owner

User = get_user_model()

OWNER_USERNAME = "owner-browser-journey"
INITIAL_PASSWORD = "Synthetic-Browser-Journey-Pass-2026!"
WRONG_PASSWORD = "Wrong-Browser-Journey-Pass-0000!"
NEW_PASSWORD = "Updated-Browser-Journey-Pass-2027!"


@pytest.mark.django_db(transaction=True)
def test_owner_sign_in_password_change_and_sign_out_in_chromium(live_server):
    user = User.objects.create_user(
        username=OWNER_USERNAME,
        password=INITIAL_PASSWORD,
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

        # 1. Opening /dashboard/ while signed out redirects to /login/.
        page.goto(f"{origin}/dashboard/")
        assert page.url.endswith("/login/")
        expect(page.get_by_role("heading", name="Sign in to MegaLogin")).to_be_visible()

        # 2. Wrong password shows generic alert and stays on /login/.
        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(WRONG_PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        assert page.url.endswith("/login/")
        expect(page.get_by_role("alert")).to_contain_text(
            "Invalid username or password."
        )

        # 3. Valid sign-in via keyboard/labeled fields lands on /dashboard/.
        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(INITIAL_PASSWORD)
        page.get_by_label("Password").press("Enter")
        page.wait_for_url(f"{origin}/dashboard/")
        expect(page.get_by_text("Signed in", exact=False)).to_be_visible()
        expect(page.get_by_text(OWNER_USERNAME, exact=True)).to_be_visible()
        expect(
            page.get_by_text("Live automation is disabled", exact=False)
        ).to_be_visible()

        # 4. Change password via labeled inputs -> redirected back to /dashboard/.
        page.get_by_role("link", name="Change password").click()
        page.wait_for_url(f"{origin}/password/change/")
        page.get_by_label("Old password").fill(INITIAL_PASSWORD)
        page.get_by_label("New password", exact=True).fill(NEW_PASSWORD)
        page.get_by_label("New password confirmation").fill(NEW_PASSWORD)
        page.get_by_role("button", name="Update password").click()
        page.wait_for_url(f"{origin}/dashboard/?password_changed=1")
        expect(page.get_by_text("Signed in", exact=False)).to_be_visible()
        expect(page.get_by_text("Your password has been updated.")).to_be_visible()

        # 5. Sign out -> redirected to /login/.
        page.get_by_role("button", name="Sign out").click()
        page.wait_for_url(f"{origin}/login/")
        expect(page.get_by_role("heading", name="Sign in to MegaLogin")).to_be_visible()

        # 6. Old password fails; new password succeeds.
        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(INITIAL_PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        assert page.url.endswith("/login/")
        expect(page.get_by_role("alert")).to_contain_text(
            "Invalid username or password."
        )

        page.get_by_label("Username").fill(OWNER_USERNAME)
        page.get_by_label("Password").fill(NEW_PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url(f"{origin}/dashboard/")
        expect(page.get_by_text("Signed in", exact=False)).to_be_visible()

        # 7. Zero credentials or session data in browser storage.
        assert page.evaluate("() => window.localStorage.length") == 0
        assert page.evaluate("() => window.sessionStorage.length") == 0
        assert not blocked_requests
        browser.close()
