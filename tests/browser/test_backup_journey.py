import base64

import pytest
from django.contrib.auth import get_user_model
from nacl.public import PrivateKey
from playwright.sync_api import expect, sync_playwright

from megalogin.accounts.models import Owner
from megalogin.activity.models import BackupRequest, Execution


@pytest.mark.django_db(transaction=True)
def test_back_up_now_without_scheduled_activity(live_server, settings):
    settings.BACKUP_PUBLIC_KEY = base64.b64encode(
        bytes(PrivateKey.generate().public_key)
    ).decode()
    user = get_user_model().objects.create_user(
        username="backup-owner", password="SyntheticOwnerPassword!2026"
    )
    Owner.objects.create(user=user)
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width": 360, "height": 750})
        page.route(
            "**/*",
            lambda route: (
                route.continue_()
                if route.request.url.startswith(live_server.url + "/")
                else route.abort()
            ),
        )
        page.goto(live_server.url + "/login/")
        page.get_by_label("Username").fill(user.username)
        page.get_by_label("Password").fill("SyntheticOwnerPassword!2026")
        page.get_by_label("Password").press("Enter")
        page.get_by_role("link", name="Backups", exact=True).click()
        button = page.get_by_role("button", name="Back up now")
        button.focus()
        button.press("Enter")
        expect(page.get_by_text("Pending", exact=True)).to_be_visible()
        for width in (360, 1280):
            page.set_viewport_size({"width": width, "height": 800})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert page.evaluate("localStorage.length+sessionStorage.length") == 0
        browser.close()
    assert BackupRequest.objects.get().category == "manual"
    assert not Execution.objects.exists()
