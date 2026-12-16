import base64
import secrets

import pytest
from django.contrib.auth import get_user_model
from nacl.public import PrivateKey
from playwright.sync_api import expect, sync_playwright

from megalogin.accounts.models import Owner
from megalogin.activity.models import BackupRequest, Execution
from megalogin.activity.worker_service import process_manual_mega_tests
from megalogin.mega.services import create_mega_link
from megalogin.mega.worker_service import process_queued_verifications

from .test_activity_manual_test_journey import _db_query


@pytest.mark.django_db(transaction=True)
def test_manual_stage_verification_test_and_backup(live_server, settings, monkeypatch):
    key = PrivateKey.generate()
    private = base64.b64encode(bytes(key)).decode()
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(bytes(key.public_key)).decode()
    settings.BACKUP_PUBLIC_KEY = base64.b64encode(
        bytes(PrivateKey.generate().public_key)
    ).decode()
    settings.HOSTED_MANUAL_STAGE = True
    settings.HOSTED_WAKES = True
    # Drive the simulated worker explicitly after each committed form submission.
    monkeypatch.setattr("megalogin.runtime.wake.send_wake", lambda kind, token: None)
    password = secrets.token_urlsafe()
    user = get_user_model().objects.create_user(
        username="manual-owner", password=password
    )
    owner = Owner.objects.create(user=user)
    create_mega_link(
        owner,
        account_identifier="manual@example.invalid",
        password=secrets.token_urlsafe(),
        eligibility_confirmed=True,
    )
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page()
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
        page.get_by_label("Password").fill(password)
        page.get_by_label("Password").press("Enter")
        notice = page.get_by_role("heading", name="Monthly automation is paused")
        expect(notice).to_be_visible()
        expect(
            page.get_by_text("until verification is confirmed", exact=False)
        ).to_have_count(0)
        expect(page.get_by_text("Configure schedule")).to_have_count(0)
        page.get_by_role("button", name="Verify account").press("Enter")
        expect(page.get_by_text("Verification queued.", exact=False)).to_be_visible()
        _db_query(lambda: process_queued_verifications(private_key_b64=private))
        page.reload()
        page.get_by_role("button", name="Test now").press("Enter")
        expect(page.get_by_text("Manual test queued.", exact=False)).to_be_visible()
        _db_query(lambda: process_manual_mega_tests(private_key_b64=private))
        page.reload()
        expect(page.get_by_text("Manual test successful", exact=True)).to_be_visible()
        for path in ("/dashboard/", "/backups/"):
            page.goto(live_server.url + path)
            expect(notice).to_be_visible()
            for width in (360, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert page.evaluate("localStorage.length+sessionStorage.length") == 0
        page.get_by_role("button", name="Back up now").press("Enter")
        expect(page.get_by_text("Pending", exact=True).first).to_be_visible()
        browser.close()
    assert Execution.objects.get().kind == "manual_test"
    assert BackupRequest.objects.get(category="manual").status == "pending"
    assert not BackupRequest.objects.exclude(status="pending").exists()
