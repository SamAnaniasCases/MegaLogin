import secrets
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from playwright.sync_api import expect, sync_playwright

from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution
from megalogin.activity.services import request_manual_mega_test
from megalogin.mega.models import MegaVerificationAttempt
from megalogin.mega.services import create_mega_link, request_mega_link_verification


@pytest.mark.django_db(transaction=True)
def test_expired_requests_while_asleep(live_server):
    password = secrets.token_urlsafe()
    user = get_user_model().objects.create_user(
        username="expiry-owner", password=password
    )
    owner = Owner.objects.create(user=user)
    submitted = timezone.now() - timedelta(minutes=30)
    for name in ["manual", "verify"]:
        link = create_mega_link(
            owner,
            account_identifier=f"{name}@example.invalid",
            password=secrets.token_urlsafe(),
            eligibility_confirmed=True,
        )
        if name == "manual":
            link.verification_state = "verified"
            link.verified_at = submitted
            link.verified_credential_version = 1
            link.save()
            request_manual_mega_test(owner, link_id=link.pk)
            Execution.objects.update(created_at=submitted)
        else:
            request_mega_link_verification(owner, link_id=link.pk)
            MegaVerificationAttempt.objects.update(requested_at=submitted)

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
        page.wait_for_url(live_server.url + "/dashboard/")
        for path in ("/activity/", "/dashboard/"):
            page.goto(live_server.url + path)
            for width in (360, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                articles = page.locator(
                    "article", has_text="Request expired before it started"
                )
                expect(articles).to_have_count(2)
                for item in articles.all():
                    expect(item).to_contain_text("Sign-in: Not attempted")
                    expect(item).to_contain_text("Sign-out: Not attempted")
                    expect(item).to_contain_text(
                        (submitted + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M")
                    )
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert page.evaluate("localStorage.length+sessionStorage.length") == 0
        for label in ("Test now", "Verify account"):
            button = page.get_by_role("button", name=label, exact=True)
            expect(button).to_be_enabled()
            button.press("Enter")
        browser.close()
    for model in (Execution, MegaVerificationAttempt):
        assert (
            model.objects.filter(
                status="cancelled", failure_code="request_expired"
            ).count()
            == 1
        )
        assert model.objects.filter(status="queued").count() == 1
