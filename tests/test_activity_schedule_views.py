import base64
import logging
import uuid
from datetime import datetime
from datetime import timezone as dt_timezone
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, override_settings
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.activity.calendar import calculate_next_scheduled_run
from megalogin.activity.models import Schedule
from megalogin.mega.models import MegaLink
from megalogin.mega.provider import SimulatedMegaAdapter, SimulatedScenario
from megalogin.mega.services import (
    MegaLinkNotFoundError,
    create_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import process_queued_verifications

User = get_user_model()

OWNER_USERNAME = "owner-sched-views"
OWNER_PASSWORD = "Canary-Owner-Sched-Pass-2026!"
OTHER_PASSWORD = "Other-Sched-User-Pass-4321!"


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _assert_no_ciphertext_query(execute, sql, params, many, context):
    assert "ciphertext" not in sql.lower()
    return execute(sql, params, many, context)


@pytest.fixture
def keypair_b64() -> tuple[str, str]:
    return _generate_keypair_b64()


@pytest.fixture
def owner_user(db):
    user = User.objects.create_user(
        username=OWNER_USERNAME,
        password=OWNER_PASSWORD,
    )
    Owner.objects.create(id=Owner.SINGLETON_PK, user=user)
    return user


@pytest.fixture
def owner(owner_user) -> Owner:
    current = Owner.get_current()
    assert current is not None
    return current


@pytest.fixture
def other_user(db):
    return User.objects.create_user(
        username="unrelated-sched-user",
        password=OTHER_PASSWORD,
    )


@pytest.fixture
def other_superuser(db):
    return User.objects.create_superuser(
        username="unrelated-sched-admin",
        email="sched-admin@example.invalid",
        password=OTHER_PASSWORD,
    )


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "Sched.Owner@Example.TEST",
    password: str = "Canary-Sched-Mega-Secret-1111!",
    key_version: str = "kv-sched-view-1",
) -> MegaLink:
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION=key_version,
    ):
        return create_mega_link(
            owner,
            account_identifier=email,
            password=password,
            eligibility_confirmed=True,
        )


def _verify_link(
    owner: Owner,
    link: MegaLink,
    *,
    private_b64: str,
    scenario: SimulatedScenario = SimulatedScenario.CONFIRMED,
) -> MegaLink:
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=scenario),
        link_id=link.pk,
    )
    link.refresh_from_db()
    return link


@pytest.fixture
def existing_link(owner, keypair_b64) -> MegaLink:
    public_b64, _ = keypair_b64
    return _create_link(owner, public_b64)


def _login_owner(client: Client) -> None:
    resp = client.post(
        "/login/",
        {"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/"


def _card_for(html: str, email: str) -> str:
    cards = html.split('<article class="card">')[1:]
    matches = [card for card in cards if email in card]
    assert len(matches) == 1
    return matches[0]


@pytest.mark.django_db
@pytest.mark.parametrize("use_existing", [True, False])
@pytest.mark.parametrize(
    ("route_template", "method"),
    [
        ("/mega/links/{link_id}/schedule/", "get"),
        ("/mega/links/{link_id}/schedule/", "post"),
        ("/mega/links/{link_id}/schedule/enable/", "get"),
        ("/mega/links/{link_id}/schedule/enable/", "post"),
        ("/mega/links/{link_id}/schedule/disable/", "get"),
        ("/mega/links/{link_id}/schedule/disable/", "post"),
    ],
)
def test_anonymous_access_to_schedule_routes_redirects_to_login(
    client, existing_link, use_existing, route_template, method
):
    target_id = existing_link.pk if use_existing else uuid.uuid4()
    path = route_template.format(link_id=target_id)

    response = getattr(client, method)(path)
    assert response.status_code == 302
    assert response["Location"] == "/login/"
    assert "no-store" in response["Cache-Control"]
    body = response.content.decode()
    assert existing_link.display_identifier not in body
    assert OWNER_USERNAME not in body
    assert "MEGA" not in body
    assert Schedule.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("user_fixture", ["other_user", "other_superuser"])
@pytest.mark.parametrize("use_existing", [True, False])
@pytest.mark.parametrize(
    ("route_template", "method"),
    [
        ("/mega/links/{link_id}/schedule/", "get"),
        ("/mega/links/{link_id}/schedule/", "post"),
        ("/mega/links/{link_id}/schedule/enable/", "get"),
        ("/mega/links/{link_id}/schedule/enable/", "post"),
        ("/mega/links/{link_id}/schedule/disable/", "get"),
        ("/mega/links/{link_id}/schedule/disable/", "post"),
    ],
)
def test_authenticated_non_owner_gets_403_on_schedule_routes(
    client,
    existing_link,
    request,
    user_fixture,
    use_existing,
    route_template,
    method,
):
    non_owner = request.getfixturevalue(user_fixture)
    client.force_login(non_owner)
    target_id = existing_link.pk if use_existing else uuid.uuid4()
    path = route_template.format(link_id=target_id)

    response = getattr(client, method)(path)
    assert response.status_code == 403
    assert "no-store" in response["Cache-Control"]
    body = response.content.decode()
    assert body == "Access denied."
    assert existing_link.display_identifier not in body
    assert OWNER_USERNAME not in body
    assert Schedule.objects.count() == 0


@pytest.mark.django_db
def test_schedule_routes_enforce_csrf_method_and_not_found(
    client, owner_user, existing_link
):
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(owner_user)

    for path, payload in [
        (
            f"/mega/links/{existing_link.pk}/schedule/",
            {"preferred_day": "15", "time_zone": "UTC", "intent": "confirm"},
        ),
        (
            f"/mega/links/{existing_link.pk}/schedule/enable/",
            {"expected_revision": "0"},
        ),
        (
            f"/mega/links/{existing_link.pk}/schedule/disable/",
            {},
        ),
    ]:
        csrf_resp = csrf_client.post(path, payload)
        assert csrf_resp.status_code == 403
    assert Schedule.objects.count() == 0

    _login_owner(client)

    get_disable = client.get(f"/mega/links/{existing_link.pk}/schedule/disable/")
    assert get_disable.status_code == 405
    assert "no-store" in get_disable["Cache-Control"]

    missing_id = uuid.uuid4()
    assert client.get(f"/mega/links/{missing_id}/schedule/").status_code == 404
    assert (
        client.post(
            f"/mega/links/{missing_id}/schedule/",
            {"preferred_day": "15", "time_zone": "UTC", "intent": "preview"},
        ).status_code
        == 404
    )
    assert client.get(f"/mega/links/{missing_id}/schedule/enable/").status_code == 404
    assert client.post(f"/mega/links/{missing_id}/schedule/enable/").status_code == 404
    assert client.post(f"/mega/links/{missing_id}/schedule/disable/").status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("preferred_day", "time_zone"),
    [
        ("0", "UTC"),
        ("32", "UTC"),
        ("-5", "UTC"),
        ("abc", "UTC"),
        ("", "UTC"),
        ("15", ""),
        ("15", "Invalid/Zone"),
        ("15", "UTC+8"),
        ("15", " America/New_York "),
    ],
)
def test_schedule_edit_rejects_invalid_day_and_timezone_without_db_writes(
    client, owner_user, existing_link, preferred_day, time_zone
):
    _login_owner(client)

    for intent in ("preview", "confirm"):
        resp = client.post(
            f"/mega/links/{existing_link.pk}/schedule/",
            {
                "preferred_day": preferred_day,
                "time_zone": time_zone,
                "expected_revision": "0",
                "intent": intent,
            },
        )
        assert resp.status_code == 200
        assert "no-store" in resp["Cache-Control"]
        html = resp.content.decode()
        assert 'role="alert"' in html
        assert Schedule.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "scenario",
    [SimulatedScenario.INVALID_CREDENTIALS, SimulatedScenario.MFA_REQUIRED],
)
def test_unverified_and_mfa_links_can_save_paused_but_block_enablement_with_409(
    client, owner_user, owner, keypair_b64, scenario
):
    public_b64, private_b64 = keypair_b64
    link = _create_link(
        owner,
        public_b64,
        email=f"blocked-{scenario.value}@example.test",
    )
    _verify_link(owner, link, private_b64=private_b64, scenario=scenario)
    _login_owner(client)

    # Preview with enable_now=on warns why enablement is blocked without hiding the block
    preview_resp = client.post(
        f"/mega/links/{link.pk}/schedule/",
        {
            "preferred_day": "15",
            "time_zone": "America/New_York",
            "enable_now": "on",
            "expected_revision": "0",
            "intent": "preview",
        },
    )
    assert preview_resp.status_code == 200
    assert "no-store" in preview_resp["Cache-Control"]
    preview_html = preview_resp.content.decode()
    assert 'role="alert"' in preview_html
    assert Schedule.objects.count() == 0

    # Confirm with enable_now=on returns 409 Conflict and leaves DB clean
    confirm_blocked = client.post(
        f"/mega/links/{link.pk}/schedule/",
        {
            "preferred_day": "15",
            "time_zone": "America/New_York",
            "enable_now": "on",
            "expected_revision": "0",
            "intent": "confirm",
        },
    )
    assert confirm_blocked.status_code == 409
    assert "no-store" in confirm_blocked["Cache-Control"]
    assert 'role="alert"' in confirm_blocked.content.decode()
    assert Schedule.objects.count() == 0

    # GET /schedule/enable/ before saving any schedule redirects to /schedule/
    unconfigured_enable_get = client.get(f"/mega/links/{link.pk}/schedule/enable/")
    assert unconfigured_enable_get.status_code == 302
    assert unconfigured_enable_get["Location"] == f"/mega/links/{link.pk}/schedule/"

    # POST /schedule/enable/ before saving any schedule returns 409 Conflict
    unconfigured_enable_post = client.post(
        f"/mega/links/{link.pk}/schedule/enable/",
        {"expected_revision": "0"},
    )
    assert unconfigured_enable_post.status_code == 409
    assert 'role="alert"' in unconfigured_enable_post.content.decode()

    # Saving paused preferences (enable_now omitted) succeeds
    save_paused = client.post(
        f"/mega/links/{link.pk}/schedule/",
        {
            "preferred_day": "15",
            "time_zone": "America/New_York",
            "expected_revision": "0",
            "intent": "confirm",
        },
    )
    assert save_paused.status_code == 302
    assert save_paused["Location"] == "/dashboard/?mega=schedule_saved"
    assert "no-store" in save_paused["Cache-Control"]

    sched = Schedule.objects.get(link=link)
    assert sched.preferred_day == 15
    assert sched.time_zone == "America/New_York"
    assert sched.is_enabled is False
    assert sched.next_due_at is None
    link.refresh_from_db()
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED

    # GET /schedule/enable/ shows blocked explanation without enabling
    enable_get = client.get(f"/mega/links/{link.pk}/schedule/enable/")
    assert enable_get.status_code == 200
    assert "no-store" in enable_get["Cache-Control"]
    enable_get_html = enable_get.content.decode()
    assert 'role="alert"' in enable_get_html
    assert "Confirm and enable schedule" not in enable_get_html

    # POST /schedule/enable/ returns 409 Conflict
    enable_post = client.post(
        f"/mega/links/{link.pk}/schedule/enable/",
        {"expected_revision": str(sched.schedule_revision)},
    )
    assert enable_post.status_code == 409
    assert "no-store" in enable_post["Cache-Control"]
    assert 'role="alert"' in enable_post.content.decode()

    # POST /automation/ (action=enable) returns 409 Conflict
    auto_post = client.post(
        f"/mega/links/{link.pk}/automation/",
        {"action": "enable"},
    )
    assert auto_post.status_code == 409
    assert "no-store" in auto_post["Cache-Control"]
    assert 'role="alert"' in auto_post.content.decode()

    sched.refresh_from_db()
    link.refresh_from_db()
    assert sched.is_enabled is False
    assert sched.next_due_at is None
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED


@pytest.mark.django_db
def test_preview_displays_clamping_dst_and_rollover_explanations(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    link = _create_link(owner, public_b64, email="preview-math@example.test")
    _verify_link(owner, link, private_b64=private_b64)
    _login_owner(client)

    # 1. Clamping day 31 in April 2026 -> 2026-04-30 09:00 EDT (13:00 UTC)
    with patch(
        "megalogin.activity.services._resolve_now_utc",
        return_value=datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc),
    ):
        clamp_resp = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "31",
                "time_zone": "America/New_York",
                "expected_revision": "0",
                "intent": "preview",
            },
        )
    assert clamp_resp.status_code == 200
    clamp_html = clamp_resp.content.decode()
    assert "2026-04-30 09:00" in clamp_html
    assert "2026-04-30 13:00 UTC" in clamp_html
    assert "America/New_York" in clamp_html
    assert "2026-04" in clamp_html
    assert "clamped" in clamp_html.lower()
    assert "MEGA_MODE=simulated" in clamp_html
    assert "V-03" in clamp_html
    assert Schedule.objects.count() == 0

    # 2. Month-rollover explanation when preferred day already passed this month
    with patch(
        "megalogin.activity.services._resolve_now_utc",
        return_value=datetime(2026, 4, 20, 10, 0, tzinfo=dt_timezone.utc),
    ):
        passed_resp = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "10",
                "time_zone": "UTC",
                "expected_revision": "0",
                "intent": "preview",
            },
        )
    assert passed_resp.status_code == 200
    passed_html = passed_resp.content.decode()
    assert "2026-04-21 09:00" in passed_html
    assert "2026-04-21 09:00 UTC" in passed_html
    assert "already passed" in passed_html.lower()

    # 3. No remaining day this month rolls over to next month
    with patch(
        "megalogin.activity.services._resolve_now_utc",
        return_value=datetime(2026, 4, 30, 10, 0, tzinfo=dt_timezone.utc),
    ):
        next_month_resp = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "10",
                "time_zone": "UTC",
                "expected_revision": "0",
                "intent": "preview",
            },
        )
    assert next_month_resp.status_code == 200
    next_month_html = next_month_resp.content.decode()
    assert "2026-05-10 09:00" in next_month_html
    assert "2026-05" in next_month_html
    assert "next month" in next_month_html.lower()

    # 4. DST skipped-time explanation renders when slot has dst_adjustment != "none"
    dst_slot = calculate_next_scheduled_run(
        preferred_day=8,
        time_zone="America/New_York",
        now_utc=datetime(2026, 3, 1, 12, 0, tzinfo=dt_timezone.utc),
        local_time=datetime(2026, 3, 8, 2, 30).time(),
    )
    assert dst_slot.dst_adjustment == "skipped_next_valid"
    with patch(
        "megalogin.activity.services.calculate_next_scheduled_run",
        return_value=dst_slot,
    ):
        dst_resp = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "8",
                "time_zone": "America/New_York",
                "expected_revision": "0",
                "intent": "preview",
            },
        )
    assert dst_resp.status_code == 200
    dst_html = dst_resp.content.decode()
    assert "2026-03-08 03:00" in dst_html
    assert "daylight saving time" in dst_html.lower()

    # 5. Current-month attempted rollover explanation when last_attempted_local_period matches
    Schedule.objects.create(
        link=link,
        preferred_day=15,
        time_zone="UTC",
        is_enabled=False,
        last_attempted_local_period="2026-04",
    )
    with patch(
        "megalogin.activity.services._resolve_now_utc",
        return_value=datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc),
    ):
        attempted_resp = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "25",
                "time_zone": "UTC",
                "expected_revision": "1",
                "intent": "preview",
            },
        )
    assert attempted_resp.status_code == 200
    attempted_html = attempted_resp.content.decode()
    assert "2026-05-25 09:00" in attempted_html
    assert "already" in attempted_html.lower()


@pytest.mark.django_db
def test_verified_multi_link_preview_confirm_edit_disable_reenable_and_fail_closed(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    link_a = _create_link(owner, public_b64, email="sched-alpha@example.test")
    link_b = _create_link(owner, public_b64, email="sched-beta@example.test")
    _create_link(owner, public_b64, email="sched-pending@example.test")
    _verify_link(owner, link_a, private_b64=private_b64)
    _verify_link(owner, link_b, private_b64=private_b64)
    _login_owner(client)

    fixed_now = datetime(2026, 4, 5, 10, 0, tzinfo=dt_timezone.utc)

    with (
        patch("megalogin.activity.services._resolve_now_utc", return_value=fixed_now),
        connection.execute_wrapper(_assert_no_ciphertext_query),
    ):
        # 1. GET /schedule/ renders defaults and simulated/V-03 notice
        get_a = client.get(f"/mega/links/{link_a.pk}/schedule/")
        assert get_a.status_code == 200
        assert "no-store" in get_a["Cache-Control"]
        get_a_html = get_a.content.decode()
        assert "sched-alpha@example.test" in get_a_html
        assert "MEGA_MODE=simulated" in get_a_html
        assert "V-03" in get_a_html
        assert 'href="https://mega.nz/login"' in get_a_html
        assert "Preview schedule" in get_a_html

        # 2. Preview day 31 in America/New_York -> 2026-04-30 09:00 / 13:00 UTC
        prev_a = client.post(
            f"/mega/links/{link_a.pk}/schedule/",
            {
                "preferred_day": "31",
                "time_zone": "America/New_York",
                "expected_revision": "0",
                "intent": "preview",
            },
        )
        assert prev_a.status_code == 200
        prev_a_html = prev_a.content.decode()
        assert "2026-04-30 09:00" in prev_a_html
        assert "2026-04-30 13:00 UTC" in prev_a_html
        assert "America/New_York" in prev_a_html
        assert "Confirm and save schedule" in prev_a_html
        assert Schedule.objects.count() == 0

        # 3. Fail closed if MEGA_SCHEDULING_ENABLED=True or MEGA_LIVE_ENABLED=True
        with override_settings(MEGA_SCHEDULING_ENABLED=True):
            blocked_flag = client.post(
                f"/mega/links/{link_a.pk}/schedule/",
                {
                    "preferred_day": "31",
                    "time_zone": "America/New_York",
                    "enable_now": "on",
                    "expected_revision": "0",
                    "intent": "confirm",
                },
            )
            assert blocked_flag.status_code == 409
            assert 'role="alert"' in blocked_flag.content.decode()

        # 4. Confirm and enable Link A
        conf_a = client.post(
            f"/mega/links/{link_a.pk}/schedule/",
            {
                "preferred_day": "31",
                "time_zone": "America/New_York",
                "enable_now": "on",
                "expected_revision": "0",
                "intent": "confirm",
            },
        )
        assert conf_a.status_code == 302
        assert conf_a["Location"] == "/dashboard/?mega=schedule_enabled"
        assert "no-store" in conf_a["Cache-Control"]

        dash_1 = client.get("/dashboard/?mega=schedule_enabled")
        assert dash_1.status_code == 200
        dash_1_html = dash_1.content.decode()
        assert "Simulated monthly schedule enabled" in dash_1_html
        card_a = _card_for(dash_1_html, "sched-alpha@example.test")
        card_b = _card_for(dash_1_html, "sched-beta@example.test")
        card_pending = _card_for(dash_1_html, "sched-pending@example.test")

        assert "Scheduled" in card_a
        assert "Scheduled (simulated)" in card_a
        assert "Preferred day 31" in card_a
        assert "America/New_York" in card_a
        assert "2026-04-30 09:00" in card_a
        assert "2026-04-30 13:00 UTC" in card_a
        assert "Last successful scheduled run" in card_a
        assert "None yet" in card_a
        assert f'href="/mega/links/{link_a.pk}/schedule/"' in card_a
        assert "Edit schedule" in card_a
        assert f'action="/mega/links/{link_a.pk}/schedule/disable/"' in card_a
        assert "Disable schedule" in card_a

        assert "Disabled" in card_b
        assert "Not configured" in card_b
        assert "Configure schedule" in card_b
        assert "None yet" in card_b

        # Strict-mode / F-02 / F-03 preservation on unverified card
        assert card_pending.count("Pending verification") == 1
        assert card_pending.lower().count("disabled") == 1
        assert "Not configured" in card_pending
        assert "None yet" in card_pending
        assert "Enable schedule" not in card_pending
        assert "Disable schedule" not in card_pending

        # 5. Stale expected_revision=0 -> 409 Conflict
        stale_conf = client.post(
            f"/mega/links/{link_a.pk}/schedule/",
            {
                "preferred_day": "15",
                "time_zone": "Asia/Tokyo",
                "enable_now": "on",
                "expected_revision": "0",
                "intent": "confirm",
            },
        )
        assert stale_conf.status_code == 409
        assert "no-store" in stale_conf["Cache-Control"]
        assert 'role="alert"' in stale_conf.content.decode()

        # 6. Edit preview & confirm day 15 in Asia/Tokyo (expected_revision=1)
        edit_prev = client.post(
            f"/mega/links/{link_a.pk}/schedule/",
            {
                "preferred_day": "15",
                "time_zone": "Asia/Tokyo",
                "enable_now": "on",
                "expected_revision": "1",
                "intent": "preview",
            },
        )
        assert edit_prev.status_code == 200
        edit_prev_html = edit_prev.content.decode()
        assert "2026-04-15 09:00" in edit_prev_html
        assert "2026-04-15 00:00 UTC" in edit_prev_html
        assert "Asia/Tokyo" in edit_prev_html

        edit_conf = client.post(
            f"/mega/links/{link_a.pk}/schedule/",
            {
                "preferred_day": "15",
                "time_zone": "Asia/Tokyo",
                "enable_now": "on",
                "expected_revision": "1",
                "intent": "confirm",
            },
        )
        assert edit_conf.status_code == 302
        assert edit_conf["Location"] == "/dashboard/?mega=schedule_enabled"

        sched_a = Schedule.objects.get(link=link_a)
        assert sched_a.schedule_revision == 2
        assert sched_a.preferred_day == 15
        assert sched_a.time_zone == "Asia/Tokyo"

        # 7. Disable Link A schedule -> retains day 15 & Asia/Tokyo, clears next_due_at
        dis_resp = client.post(f"/mega/links/{link_a.pk}/schedule/disable/")
        assert dis_resp.status_code == 302
        assert dis_resp["Location"] == "/dashboard/?mega=schedule_disabled"
        assert "no-store" in dis_resp["Cache-Control"]

        sched_a.refresh_from_db()
        assert sched_a.is_enabled is False
        assert sched_a.next_due_at is None
        assert sched_a.effective_local_period == ""
        assert sched_a.preferred_day == 15
        assert sched_a.time_zone == "Asia/Tokyo"
        assert sched_a.schedule_revision == 3

        dash_dis = client.get("/dashboard/?mega=schedule_disabled")
        assert dash_dis.status_code == 200
        card_a_dis = _card_for(dash_dis.content.decode(), "sched-alpha@example.test")
        assert "Disabled" in card_a_dis
        assert "Paused" in card_a_dis
        assert "Preferred day 15" in card_a_dis
        assert "Asia/Tokyo" in card_a_dis
        assert f'href="/mega/links/{link_a.pk}/schedule/enable/"' in card_a_dis
        assert "Enable schedule" in card_a_dis

        # 8. Re-enable preview (GET) and confirm (POST)
        en_get = client.get(f"/mega/links/{link_a.pk}/schedule/enable/")
        assert en_get.status_code == 200
        assert "no-store" in en_get["Cache-Control"]
        en_get_html = en_get.content.decode()
        assert "2026-04-15 09:00" in en_get_html
        assert "2026-04-15 00:00 UTC" in en_get_html
        assert "Asia/Tokyo" in en_get_html
        assert "MEGA_MODE=simulated" in en_get_html
        assert "V-03" in en_get_html
        assert "Confirm and enable schedule" in en_get_html

        en_post = client.post(
            f"/mega/links/{link_a.pk}/schedule/enable/",
            {"expected_revision": "3"},
        )
        assert en_post.status_code == 302
        assert en_post["Location"] == "/dashboard/?mega=schedule_enabled"
        assert "no-store" in en_post["Cache-Control"]

        sched_a.refresh_from_db()
        assert sched_a.is_enabled is True
        assert sched_a.schedule_revision == 4

        # 9. Existing /automation/ route also succeeds and redirects to ?mega=schedule_enabled
        # once Link B has a saved Schedule
        save_b = client.post(
            f"/mega/links/{link_b.pk}/schedule/",
            {
                "preferred_day": "20",
                "time_zone": "Europe/Berlin",
                "expected_revision": "0",
                "intent": "confirm",
            },
        )
        assert save_b.status_code == 302
        auto_b = client.post(
            f"/mega/links/{link_b.pk}/automation/",
            {"action": "enable"},
        )
        assert auto_b.status_code == 302
        assert auto_b["Location"] == "/dashboard/?mega=schedule_enabled"


@pytest.mark.django_db
def test_post_credential_rotation_dashboard_preserves_link_b_and_unverified_strict_counts(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    link_a = _create_link(owner, public_b64, email="rot-alpha@example.test")
    link_b = _create_link(owner, public_b64, email="rot-beta@example.test")
    _verify_link(owner, link_a, private_b64=private_b64)
    _verify_link(owner, link_b, private_b64=private_b64)
    _login_owner(client)

    client.post(
        f"/mega/links/{link_a.pk}/schedule/",
        {
            "preferred_day": "15",
            "time_zone": "Asia/Tokyo",
            "enable_now": "on",
            "expected_revision": "0",
            "intent": "confirm",
        },
    )
    client.post(
        f"/mega/links/{link_b.pk}/schedule/",
        {
            "preferred_day": "20",
            "time_zone": "Europe/Berlin",
            "enable_now": "on",
            "expected_revision": "0",
            "intent": "confirm",
        },
    )

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-sched-rot-2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_a.pk,
            new_password="Rotated-Sched-Pass-2027!",
        )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/?mega=credentials_updated")
    assert dash.status_code == 200
    html = dash.content.decode()

    card_a = _card_for(html, "rot-alpha@example.test")
    card_b = _card_for(html, "rot-beta@example.test")

    assert card_a.count("Pending verification") == 1
    assert card_a.lower().count("disabled") == 1
    assert "Paused" in card_a
    assert "Preferred day 15" in card_a
    assert "Asia/Tokyo" in card_a
    assert "Enable schedule" not in card_a
    assert "Disable schedule" not in card_a

    assert "Verified" in card_b
    assert "Scheduled" in card_b
    assert "Scheduled (simulated)" in card_b
    assert "Preferred day 20" in card_b
    assert "Europe/Berlin" in card_b


@pytest.mark.django_db
def test_secret_canary_never_leaks_across_schedule_web_db_or_logs(
    client, owner_user, owner, keypair_b64, caplog
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

    email_verified = "Canary.Sched.Verified@Example.TEST"
    secret_verified = "Canary-Sched-Secret-Verified-1111!"
    email_pending = "Canary.Sched.Pending@Example.TEST"
    secret_pending = "Canary-Sched-Secret-Pending-2222!"
    rotated_secret = "Canary-Sched-Secret-Rotated-3333!"

    link_v = _create_link(
        owner, public_b64, email=email_verified, password=secret_verified
    )
    link_p = _create_link(
        owner, public_b64, email=email_pending, password=secret_pending
    )
    _verify_link(owner, link_v, private_b64=private_b64)

    responses = []
    with caplog.at_level(logging.INFO):
        responses.append(client.get(f"/mega/links/{link_v.pk}/schedule/"))
        responses.append(
            client.post(
                f"/mega/links/{link_v.pk}/schedule/",
                {
                    "preferred_day": "99",
                    "time_zone": "Invalid/Zone",
                    "expected_revision": "0",
                    "intent": "preview",
                },
            )
        )
        responses.append(
            client.post(
                f"/mega/links/{link_p.pk}/schedule/",
                {
                    "preferred_day": "10",
                    "time_zone": "UTC",
                    "enable_now": "on",
                    "expected_revision": "0",
                    "intent": "confirm",
                },
            )
        )
        responses.append(
            client.post(
                f"/mega/links/{link_v.pk}/schedule/",
                {
                    "preferred_day": "10",
                    "time_zone": "America/New_York",
                    "expected_revision": "0",
                    "intent": "preview",
                },
            )
        )
        responses.append(
            client.post(
                f"/mega/links/{link_v.pk}/schedule/",
                {
                    "preferred_day": "10",
                    "time_zone": "America/New_York",
                    "enable_now": "on",
                    "expected_revision": "0",
                    "intent": "confirm",
                },
            )
        )
        responses.append(client.get("/dashboard/?mega=schedule_enabled"))
        responses.append(client.post(f"/mega/links/{link_v.pk}/schedule/disable/"))
        responses.append(client.get("/dashboard/?mega=schedule_disabled"))
        responses.append(client.get(f"/mega/links/{link_v.pk}/schedule/enable/"))
        responses.append(
            client.post(
                f"/mega/links/{link_v.pk}/schedule/enable/",
                {"expected_revision": "2"},
            )
        )
        with override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="kv-sched-2",
        ):
            update_mega_link_credentials(
                owner,
                link_id=link_v.pk,
                new_password=rotated_secret,
            )
        responses.append(client.get("/dashboard/?mega=credentials_updated"))

    expected_statuses = [200, 200, 409, 200, 302, 200, 302, 200, 200, 302, 200]
    assert [resp.status_code for resp in responses] == expected_statuses
    assert Schedule.objects.count() == 1

    secret_canaries = (
        OWNER_PASSWORD,
        private_b64,
        public_b64,
        secret_verified,
        secret_pending,
        rotated_secret,
    )
    emails = (email_verified, email_pending)

    for resp in responses:
        body = resp.content.decode()
        location = resp.headers.get("Location", "")
        all_headers = "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
        for secret in secret_canaries:
            assert secret not in body
            assert secret not in all_headers
            assert secret not in location
        for email in emails:
            assert email not in location
            assert email.casefold() not in location

    for sched in Schedule.objects.all():
        row_dump = " ".join(
            str(val)
            for val in (
                sched.id,
                sched.link_id,
                sched.preferred_day,
                sched.time_zone,
                sched.is_enabled,
                sched.effective_local_period,
                sched.next_due_at,
                sched.schedule_revision,
                sched.last_attempted_local_period,
                sched.last_successful_scheduled_run_at,
            )
        )
        for secret in secret_canaries:
            assert secret not in row_dump
        for email in emails:
            assert email not in row_dump
            assert email.casefold() not in row_dump

    security_logs = [
        record.getMessage()
        for record in caplog.records
        if record.name in ("megalogin.activity.security", "megalogin.mega.security")
    ]
    assert security_logs
    assert any("event=schedule_enabled" in msg for msg in security_logs)
    for msg in security_logs:
        for secret in secret_canaries:
            assert secret not in msg
        for email in emails:
            assert email not in msg
            assert email.casefold() not in msg


@pytest.mark.django_db
def test_editing_enabled_schedule_uncheck_pauses_and_in_progress_edit_works(
    client, owner_user, owner, keypair_b64, caplog
):
    public_b64, private_b64 = keypair_b64
    link_sched = _create_link(owner, public_b64, email="edit-sched@example.test")
    link_prog = _create_link(owner, public_b64, email="edit-prog@example.test")
    _verify_link(owner, link_sched, private_b64=private_b64)
    _verify_link(owner, link_prog, private_b64=private_b64)
    _login_owner(client)

    fixed_now = datetime(2026, 4, 5, 10, 0, tzinfo=dt_timezone.utc)
    with patch("megalogin.activity.services._resolve_now_utc", return_value=fixed_now):
        assert (
            client.post(
                f"/mega/links/{link_sched.pk}/schedule/",
                {
                    "preferred_day": "10",
                    "time_zone": "UTC",
                    "enable_now": "on",
                    "expected_revision": "0",
                    "intent": "confirm",
                },
            ).status_code
            == 302
        )
        assert (
            client.post(
                f"/mega/links/{link_prog.pk}/schedule/",
                {
                    "preferred_day": "12",
                    "time_zone": "UTC",
                    "enable_now": "on",
                    "expected_revision": "0",
                    "intent": "confirm",
                },
            ).status_code
            == 302
        )

        MegaLink.objects.filter(pk=link_prog.pk).update(
            automation_state=MegaLink.AUTOMATION_IN_PROGRESS
        )

        # 1. Previewing an enabled scheduled link with enable_now unchecked shows role="status" pause notice
        pause_preview = client.post(
            f"/mega/links/{link_sched.pk}/schedule/",
            {
                "preferred_day": "18",
                "time_zone": "Asia/Tokyo",
                "expected_revision": "1",
                "intent": "preview",
            },
        )
        assert pause_preview.status_code == 200
        pause_preview_html = pause_preview.content.decode()
        assert 'role="status"' in pause_preview_html
        assert "pause" in pause_preview_html.lower()
        assert "clearing the next planned run" in pause_preview_html.lower()
        sched_a = Schedule.objects.get(link=link_sched)
        assert sched_a.is_enabled is True
        assert sched_a.schedule_revision == 1

        caplog.clear()
        with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
            # 2. Confirming with enable_now unchecked on scheduled link pauses and redirects ?mega=schedule_disabled
            pause_confirm = client.post(
                f"/mega/links/{link_sched.pk}/schedule/",
                {
                    "preferred_day": "18",
                    "time_zone": "Asia/Tokyo",
                    "expected_revision": "1",
                    "intent": "confirm",
                },
            )
            assert pause_confirm.status_code == 302
            assert pause_confirm["Location"] == "/dashboard/?mega=schedule_disabled"

            sched_a.refresh_from_db()
            link_sched.refresh_from_db()
            assert sched_a.preferred_day == 18
            assert sched_a.time_zone == "Asia/Tokyo"
            assert sched_a.is_enabled is False
            assert sched_a.next_due_at is None
            assert sched_a.effective_local_period == ""
            assert sched_a.schedule_revision == 2
            assert link_sched.automation_state == MegaLink.AUTOMATION_DISABLED

            # 3. Previewing & confirming edit with enable_now checked on already-enabled in_progress link succeeds
            prog_preview = client.post(
                f"/mega/links/{link_prog.pk}/schedule/",
                {
                    "preferred_day": "22",
                    "time_zone": "Europe/Berlin",
                    "enable_now": "on",
                    "expected_revision": "1",
                    "intent": "preview",
                },
            )
            assert prog_preview.status_code == 200
            prog_preview_html = prog_preview.content.decode()
            assert 'role="alert"' not in prog_preview_html
            assert "2026-05-22 09:00" in prog_preview_html

            prog_confirm = client.post(
                f"/mega/links/{link_prog.pk}/schedule/",
                {
                    "preferred_day": "22",
                    "time_zone": "Europe/Berlin",
                    "enable_now": "on",
                    "expected_revision": "1",
                    "intent": "confirm",
                },
            )
            assert prog_confirm.status_code == 302
            assert prog_confirm["Location"] == "/dashboard/?mega=schedule_enabled"

            sched_b = Schedule.objects.get(link=link_prog)
            link_prog.refresh_from_db()
            assert sched_b.preferred_day == 22
            assert sched_b.time_zone == "Europe/Berlin"
            assert sched_b.is_enabled is True
            assert sched_b.effective_local_period == "2026-05"
            assert sched_b.next_due_at == datetime(
                2026, 5, 22, 7, 0, tzinfo=dt_timezone.utc
            )
            assert sched_b.schedule_revision == 2
            assert link_prog.automation_state == MegaLink.AUTOMATION_IN_PROGRESS

            # 4. Confirming with enable_now unchecked on already-enabled in_progress link pauses & resets state
            prog_pause_confirm = client.post(
                f"/mega/links/{link_prog.pk}/schedule/",
                {
                    "preferred_day": "24",
                    "time_zone": "UTC",
                    "expected_revision": "2",
                    "intent": "confirm",
                },
            )
            assert prog_pause_confirm.status_code == 302
            assert (
                prog_pause_confirm["Location"] == "/dashboard/?mega=schedule_disabled"
            )

            sched_b.refresh_from_db()
            link_prog.refresh_from_db()
            assert sched_b.preferred_day == 24
            assert sched_b.time_zone == "UTC"
            assert sched_b.is_enabled is False
            assert sched_b.next_due_at is None
            assert sched_b.effective_local_period == ""
            assert sched_b.schedule_revision == 3
            assert link_prog.automation_state == MegaLink.AUTOMATION_DISABLED

        # 5. Re-enabling a paused schedule while AUTOMATION_IN_PROGRESS stays blocked (409)
        MegaLink.objects.filter(pk=link_prog.pk).update(
            automation_state=MegaLink.AUTOMATION_IN_PROGRESS
        )
        blocked_reenable = client.post(
            f"/mega/links/{link_prog.pk}/schedule/",
            {
                "preferred_day": "24",
                "time_zone": "UTC",
                "enable_now": "on",
                "expected_revision": "3",
                "intent": "confirm",
            },
        )
        assert blocked_reenable.status_code == 409
        assert 'role="alert"' in blocked_reenable.content.decode()
        sched_b.refresh_from_db()
        assert sched_b.is_enabled is False

    events = [
        r.getMessage()
        for r in caplog.records
        if r.name == "megalogin.activity.security"
    ]
    assert not any("event=schedule_enabled" in msg for msg in events)
    assert (
        sum(
            1
            for msg in events
            if "event=schedule_saved" in msg and "reason=saved_disabled" in msg
        )
        == 2
    )
    assert (
        sum(
            1
            for msg in events
            if "event=schedule_disabled" in msg and "reason=owner_disabled" in msg
        )
        == 2
    )


@pytest.mark.django_db
def test_repeated_dst_preview_and_last_successful_run_rendering(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    link = _create_link(owner, public_b64, email="dst-lastrun@example.test")
    _verify_link(owner, link, private_b64=private_b64)
    _login_owner(client)

    repeated_slot = calculate_next_scheduled_run(
        preferred_day=1,
        time_zone="America/New_York",
        now_utc=datetime(2026, 11, 1, 4, 0, tzinfo=dt_timezone.utc),
        local_time=datetime(2026, 11, 1, 1, 30).time(),
    )
    assert repeated_slot.dst_adjustment == "repeated_first_occurrence"
    with patch(
        "megalogin.activity.services.calculate_next_scheduled_run",
        return_value=repeated_slot,
    ):
        resp = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "1",
                "time_zone": "America/New_York",
                "expected_revision": "0",
                "intent": "preview",
            },
        )
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "2026-11-01 01:30" in html
    assert "2026-11-01 05:30 UTC" in html
    assert "repeats" in html.lower()
    assert "first occurrence" in html.lower()

    # Non-None last_successful_scheduled_run_at renders formatted local + UTC on /dashboard/ and /schedule/
    Schedule.objects.create(
        link=link,
        preferred_day=15,
        time_zone="America/New_York",
        is_enabled=False,
        last_successful_scheduled_run_at=datetime(
            2026, 3, 15, 13, 0, tzinfo=dt_timezone.utc
        ),
    )
    expected_last_run = "2026-03-15 09:00 (UTC-04:00) · 2026-03-15 13:00 UTC"

    dash = client.get("/dashboard/")
    assert dash.status_code == 200
    card = _card_for(dash.content.decode(), "dst-lastrun@example.test")
    assert expected_last_run in card
    assert "None yet" not in card

    sched_page = client.get(f"/mega/links/{link.pk}/schedule/")
    assert sched_page.status_code == 200
    sched_html = sched_page.content.decode()
    assert expected_last_run in sched_html
    assert "None yet" not in sched_html


@pytest.mark.django_db
def test_schedule_enable_revision_conflict_mode_block_and_concurrent_delete_404(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    link = _create_link(owner, public_b64, email="enable-edge@example.test")
    _verify_link(owner, link, private_b64=private_b64)
    _login_owner(client)

    # Save paused at rev=1, then update paused to rev=2
    assert (
        client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "10",
                "time_zone": "UTC",
                "expected_revision": "0",
                "intent": "confirm",
            },
        ).status_code
        == 302
    )
    assert (
        client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "15",
                "time_zone": "America/New_York",
                "expected_revision": "1",
                "intent": "confirm",
            },
        ).status_code
        == 302
    )
    sched = Schedule.objects.get(link=link)
    assert sched.schedule_revision == 2

    # 1. Stale revision on POST /schedule/enable/ returns 409 and rebinds revision=2
    conflict_resp = client.post(
        f"/mega/links/{link.pk}/schedule/enable/",
        {"expected_revision": "1"},
    )
    assert conflict_resp.status_code == 409
    assert "no-store" in conflict_resp["Cache-Control"]
    conflict_html = conflict_resp.content.decode()
    assert 'role="alert"' in conflict_html
    assert "changed elsewhere" in conflict_html.lower()
    assert 'name="expected_revision" value="2"' in conflict_html
    sched.refresh_from_db()
    assert sched.is_enabled is False

    # Rebound revision succeeds
    ok_enable = client.post(
        f"/mega/links/{link.pk}/schedule/enable/",
        {"expected_revision": "2"},
    )
    assert ok_enable.status_code == 302
    assert ok_enable["Location"] == "/dashboard/?mega=schedule_enabled"

    # Disable (rev=4), then test MEGA_SCHEDULING_ENABLED=True fails closed on /schedule/enable/
    assert client.post(f"/mega/links/{link.pk}/schedule/disable/").status_code == 302
    sched.refresh_from_db()
    assert sched.schedule_revision == 4

    with override_settings(MEGA_SCHEDULING_ENABLED=True):
        mode_get = client.get(f"/mega/links/{link.pk}/schedule/enable/")
        assert mode_get.status_code == 200
        assert 'role="alert"' in mode_get.content.decode()
        assert "Confirm and enable schedule" not in mode_get.content.decode()

        mode_post = client.post(
            f"/mega/links/{link.pk}/schedule/enable/",
            {"expected_revision": "4"},
        )
        assert mode_post.status_code == 409
        assert "no-store" in mode_post["Cache-Control"]
        assert 'role="alert"' in mode_post.content.decode()
    sched.refresh_from_db()
    assert sched.is_enabled is False

    # 2. Concurrent link deletion during post-initial schedule/preview calls returns 404
    with patch(
        "megalogin.activity.views.get_owner_link_schedule",
        side_effect=[sched, MegaLinkNotFoundError("gone")],
    ):
        resp_edit_404 = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "15",
                "time_zone": "America/New_York",
                "expected_revision": "0",
                "intent": "confirm",
            },
        )
    assert resp_edit_404.status_code == 404

    with patch(
        "megalogin.activity.views.preview_mega_link_schedule",
        side_effect=MegaLinkNotFoundError("gone"),
    ):
        resp_preview_404 = client.post(
            f"/mega/links/{link.pk}/schedule/",
            {
                "preferred_day": "15",
                "time_zone": "America/New_York",
                "expected_revision": "4",
                "intent": "preview",
            },
        )
        resp_enable_get_404 = client.get(f"/mega/links/{link.pk}/schedule/enable/")
    assert resp_preview_404.status_code == 404
    assert resp_enable_get_404.status_code == 404

    with patch(
        "megalogin.activity.views.get_owner_link_schedule",
        side_effect=[sched, MegaLinkNotFoundError("gone")],
    ):
        resp_enable_post_404 = client.post(
            f"/mega/links/{link.pk}/schedule/enable/",
            {"expected_revision": "0"},
        )
    assert resp_enable_post_404.status_code == 404
