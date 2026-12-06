import base64
import logging
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, override_settings
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.mega.crypto import decrypt_credential_envelope
from megalogin.mega.models import MegaCredential, MegaLink
from megalogin.mega.services import create_mega_link

User = get_user_model()

OWNER_USERNAME = "owner-mega-views"
OWNER_PASSWORD = "Canary-Owner-MegaLogin-Pass-2026!"
OTHER_PASSWORD = "Other-User-Passphrase-4321!"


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
        username="unrelated-mega-user",
        password=OTHER_PASSWORD,
    )


@pytest.fixture
def other_superuser(db):
    return User.objects.create_superuser(
        username="unrelated-mega-admin",
        email="admin@example.invalid",
        password=OTHER_PASSWORD,
    )


@pytest.fixture
def existing_link(owner, keypair_b64) -> MegaLink:
    public_b64, _ = keypair_b64
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-view-1",
    ):
        return create_mega_link(
            owner,
            account_identifier="Existing.Private@Example.TEST",
            password="Existing-Secret-Pass-1111!",
            eligibility_confirmed=True,
        )


def _login_owner(client: Client) -> None:
    resp = client.post(
        "/login/",
        {"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/"


@pytest.mark.django_db
@pytest.mark.parametrize("use_existing", [True, False])
@pytest.mark.parametrize(
    ("route_template", "method"),
    [
        ("/mega/links/add/", "get"),
        ("/mega/links/add/", "post"),
        ("/mega/links/{link_id}/credentials/", "get"),
        ("/mega/links/{link_id}/credentials/", "post"),
        ("/mega/links/{link_id}/remove/", "get"),
        ("/mega/links/{link_id}/remove/", "post"),
        ("/mega/links/{link_id}/automation/", "post"),
    ],
)
def test_anonymous_access_to_mega_routes_redirects_to_login(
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


@pytest.mark.django_db
@pytest.mark.parametrize("user_fixture", ["other_user", "other_superuser"])
@pytest.mark.parametrize("use_existing", [True, False])
@pytest.mark.parametrize(
    ("route_template", "method"),
    [
        ("/mega/links/add/", "get"),
        ("/mega/links/add/", "post"),
        ("/mega/links/{link_id}/credentials/", "get"),
        ("/mega/links/{link_id}/credentials/", "post"),
        ("/mega/links/{link_id}/remove/", "get"),
        ("/mega/links/{link_id}/remove/", "post"),
        ("/mega/links/{link_id}/automation/", "post"),
    ],
)
def test_authenticated_non_owner_gets_403_on_mega_routes(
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


@pytest.mark.django_db
def test_csrf_enforced_on_all_mega_post_routes(owner_user, existing_link):
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(owner_user)

    add_resp = csrf_client.post(
        "/mega/links/add/",
        {
            "account_identifier": "csrf@example.test",
            "mega_password": "SyntheticCsrfPassword!1",
            "eligibility_confirmed": "on",
        },
    )
    assert add_resp.status_code == 403

    cred_resp = csrf_client.post(
        f"/mega/links/{existing_link.pk}/credentials/",
        {
            "current_owner_password": OWNER_PASSWORD,
            "new_mega_password": "SyntheticCsrfPassword!2",
        },
    )
    assert cred_resp.status_code == 403

    remove_resp = csrf_client.post(
        f"/mega/links/{existing_link.pk}/remove/",
        {"current_owner_password": OWNER_PASSWORD},
    )
    assert remove_resp.status_code == 403

    auto_resp = csrf_client.post(
        f"/mega/links/{existing_link.pk}/automation/",
        {"action": "disable"},
    )
    assert auto_resp.status_code == 403


@pytest.mark.django_db
def test_owner_multi_account_dashboard_add_update_remove_flow(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

    # Empty dashboard state + query string safety
    empty_dashboard = client.get("/dashboard/?mega=untrusted-xss-value")
    assert empty_dashboard.status_code == 200
    assert "no-store" in empty_dashboard["Cache-Control"]
    empty_html = empty_dashboard.content.decode()
    assert "No MEGA accounts linked yet." in empty_html
    assert "Link MEGA account" in empty_html
    assert 'href="/mega/links/add/"' in empty_html
    assert "untrusted-xss-value" not in empty_html
    # Existing F-01 dashboard assertions still hold
    assert OWNER_USERNAME in empty_html
    assert "Signed in" in empty_html
    assert (
        "Live automation is disabled. For now, sign in to MEGA manually." in empty_html
    )
    assert 'href="/password/change/"' in empty_html
    assert 'action="/logout/"' in empty_html

    # GET add form
    add_get = client.get("/mega/links/add/")
    assert add_get.status_code == 200
    assert "no-store" in add_get["Cache-Control"]

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-flow-1",
    ):
        # Add Link A (no current MegaLogin password required)
        add_a = client.post(
            "/mega/links/add/",
            {
                "account_identifier": "Alpha.Owner@Example.TEST",
                "mega_password": "Alpha-Mega-Password-1111!",
                "eligibility_confirmed": "on",
            },
        )
        assert add_a.status_code == 302
        assert add_a["Location"] == "/dashboard/?mega=linked"
        assert "no-store" in add_a["Cache-Control"]

        # Add Link B
        add_b = client.post(
            "/mega/links/add/",
            {
                "account_identifier": "beta.owner@example.test",
                "mega_password": "Beta-Mega-Password-2222!",
                "eligibility_confirmed": "on",
            },
        )
        assert add_b.status_code == 302
        assert add_b["Location"] == "/dashboard/?mega=linked"

    link_a = MegaLink.objects.get(normalized_identifier="alpha.owner@example.test")
    link_b = MegaLink.objects.get(normalized_identifier="beta.owner@example.test")

    # Dashboard lists both links without querying ciphertext
    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dashboard = client.get("/dashboard/?mega=linked")
    assert dashboard.status_code == 200
    assert "no-store" in dashboard["Cache-Control"]
    dash_html = dashboard.content.decode()
    assert 'role="status"' in dash_html
    assert "Alpha.Owner@Example.TEST" in dash_html
    assert "beta.owner@example.test" in dash_html
    assert "Eligible personal account (owner-confirmed)" in dash_html
    assert "Pending verification" in dash_html
    assert "Disabled" in dash_html
    assert "Credential version 1" in dash_html
    assert "sign in to MEGA manually" in dash_html
    assert f'href="/mega/links/{link_a.pk}/credentials/"' in dash_html
    assert f'href="/mega/links/{link_a.pk}/remove/"' in dash_html
    assert f'href="/mega/links/{link_b.pk}/credentials/"' in dash_html
    assert f'href="/mega/links/{link_b.pk}/remove/"' in dash_html
    assert "Alpha-Mega-Password-1111!" not in dash_html
    assert "Beta-Mega-Password-2222!" not in dash_html

    # GET update credentials form has empty password inputs
    cred_get = client.get(f"/mega/links/{link_a.pk}/credentials/")
    assert cred_get.status_code == 200
    assert "no-store" in cred_get["Cache-Control"]
    cred_get_html = cred_get.content.decode()
    assert "Alpha.Owner@Example.TEST" in cred_get_html
    assert "Alpha-Mega-Password-1111!" not in cred_get_html

    # Update Link A with wrong current MegaLogin password -> 200, no DB changes, no echoed secrets
    wrong_reauth = client.post(
        f"/mega/links/{link_a.pk}/credentials/",
        {
            "current_owner_password": "Wrong-Owner-Pass-0000!",
            "new_mega_password": "Alpha-Mega-Password-Updated-3333!",
        },
    )
    assert wrong_reauth.status_code == 200
    assert "no-store" in wrong_reauth["Cache-Control"]
    wrong_html = wrong_reauth.content.decode()
    assert 'role="alert"' in wrong_html
    assert "Current MegaLogin password is incorrect." in wrong_html
    assert "Wrong-Owner-Pass-0000!" not in wrong_html
    assert "Alpha-Mega-Password-Updated-3333!" not in wrong_html
    link_a.refresh_from_db()
    assert link_a.current_credential_version == 1

    # Update Link A with valid current MegaLogin password -> 302, version 2, Link B untouched
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-flow-2",
    ):
        valid_update = client.post(
            f"/mega/links/{link_a.pk}/credentials/",
            {
                "current_owner_password": OWNER_PASSWORD,
                "new_mega_password": "Alpha-Mega-Password-Updated-3333!",
            },
        )
    assert valid_update.status_code == 302
    assert valid_update["Location"] == "/dashboard/?mega=credentials_updated"
    assert "no-store" in valid_update["Cache-Control"]

    link_a.refresh_from_db()
    link_b.refresh_from_db()
    assert link_a.current_credential_version == 2
    assert link_b.current_credential_version == 1

    cred_a = MegaCredential.objects.get(link=link_a)
    decrypted_a = decrypt_credential_envelope(
        bytes(cred_a.ciphertext),
        private_key_b64=private_b64,
        expected_owner_id=owner.pk,
        expected_link_id=str(link_a.pk),
        expected_credential_version=2,
        expected_key_version="kv-flow-2",
    )
    assert decrypted_a["secret"] == "Alpha-Mega-Password-Updated-3333!"

    # GET remove confirmation page states scope clearly
    remove_get = client.get(f"/mega/links/{link_a.pk}/remove/")
    assert remove_get.status_code == 200
    assert "no-store" in remove_get["Cache-Control"]
    remove_get_html = remove_get.content.decode()
    assert "Alpha.Owner@Example.TEST" in remove_get_html
    assert "deletes MegaLogin's stored credentials" in remove_get_html
    assert "leaves your actual MEGA account and its files untouched" in remove_get_html

    # Remove Link A with wrong current MegaLogin password -> 200, Link A intact
    wrong_remove = client.post(
        f"/mega/links/{link_a.pk}/remove/",
        {"current_owner_password": "Wrong-Remove-Owner-Pass!"},
    )
    assert wrong_remove.status_code == 200
    assert "no-store" in wrong_remove["Cache-Control"]
    wrong_remove_html = wrong_remove.content.decode()
    assert 'role="alert"' in wrong_remove_html
    assert "Current MegaLogin password is incorrect." in wrong_remove_html
    assert "Wrong-Remove-Owner-Pass!" not in wrong_remove_html
    assert MegaLink.objects.filter(pk=link_a.pk).exists()

    # Remove Link A with valid current MegaLogin password -> 302, Link A deleted, Link B intact
    cred_b_before = bytes(MegaCredential.objects.get(link=link_b).ciphertext)
    valid_remove = client.post(
        f"/mega/links/{link_a.pk}/remove/",
        {"current_owner_password": OWNER_PASSWORD},
    )
    assert valid_remove.status_code == 302
    assert valid_remove["Location"] == "/dashboard/?mega=removed"
    assert "no-store" in valid_remove["Cache-Control"]
    assert not MegaLink.objects.filter(pk=link_a.pk).exists()
    assert not MegaCredential.objects.filter(link_id=link_a.pk).exists()
    assert MegaLink.objects.filter(pk=link_b.pk).exists()
    assert bytes(MegaCredential.objects.get(link=link_b).ciphertext) == cred_b_before


@pytest.mark.django_db
def test_duplicate_automation_config_error_and_not_found_handling(
    client, owner_user, existing_link, keypair_b64
):
    public_b64, _ = keypair_b64
    _login_owner(client)

    # Duplicate email on add -> 409 Conflict with alert and no echoed password
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-err-1",
    ):
        dup_resp = client.post(
            "/mega/links/add/",
            {
                "account_identifier": f"  {existing_link.normalized_identifier}  ",
                "mega_password": "Duplicate-Secret-Pass-9999!",
                "eligibility_confirmed": "on",
            },
        )
    assert dup_resp.status_code == 409
    assert "no-store" in dup_resp["Cache-Control"]
    dup_html = dup_resp.content.decode()
    assert 'role="alert"' in dup_html
    assert "This MEGA account is already linked." in dup_html
    assert "Duplicate-Secret-Pass-9999!" not in dup_html

    # Automation GET rejected with 405
    auto_get = client.get(f"/mega/links/{existing_link.pk}/automation/")
    assert auto_get.status_code == 405
    assert "no-store" in auto_get["Cache-Control"]

    # Automation enable -> 409 Conflict, automation stays disabled
    auto_enable = client.post(
        f"/mega/links/{existing_link.pk}/automation/",
        {"action": "enable"},
    )
    assert auto_enable.status_code == 409
    assert "no-store" in auto_enable["Cache-Control"]
    auto_enable_html = auto_enable.content.decode()
    assert 'role="alert"' in auto_enable_html
    assert "Automation is unavailable" in auto_enable_html
    existing_link.refresh_from_db()
    assert existing_link.automation_state == MegaLink.AUTOMATION_DISABLED

    # Automation disable -> 302
    auto_disable = client.post(
        f"/mega/links/{existing_link.pk}/automation/",
        {"action": "disable"},
    )
    assert auto_disable.status_code == 302
    assert auto_disable["Location"] == "/dashboard/?mega=automation_disabled"
    assert "no-store" in auto_disable["Cache-Control"]

    # Invalid encryption config on add -> 503, zero DB writes, no echoed password
    count_before = MegaLink.objects.count()
    with override_settings(
        CREDENTIAL_PUBLIC_KEY="invalid-key",
        CREDENTIAL_KEY_VERSION="kv-err-1",
    ):
        add_503 = client.post(
            "/mega/links/add/",
            {
                "account_identifier": "broken.config@example.test",
                "mega_password": "Config-Error-Add-Secret-5555!",
                "eligibility_confirmed": "on",
            },
        )
    assert add_503.status_code == 503
    assert "no-store" in add_503["Cache-Control"]
    add_503_html = add_503.content.decode()
    assert 'role="alert"' in add_503_html
    assert (
        "Credential encryption is not configured properly. No changes were saved."
        in add_503_html
    )
    assert "Config-Error-Add-Secret-5555!" not in add_503_html
    assert MegaLink.objects.count() == count_before

    # Invalid encryption config on update -> 503, zero DB changes, no echoed password
    orig_ciphertext = bytes(MegaCredential.objects.get(link=existing_link).ciphertext)
    with override_settings(
        CREDENTIAL_PUBLIC_KEY="",
        CREDENTIAL_KEY_VERSION="kv-err-2",
    ):
        update_503 = client.post(
            f"/mega/links/{existing_link.pk}/credentials/",
            {
                "current_owner_password": OWNER_PASSWORD,
                "new_mega_password": "Config-Error-Update-Secret-6666!",
            },
        )
    assert update_503.status_code == 503
    assert "no-store" in update_503["Cache-Control"]
    update_503_html = update_503.content.decode()
    assert 'role="alert"' in update_503_html
    assert (
        "Credential encryption is not configured properly. No changes were saved."
        in update_503_html
    )
    assert "Config-Error-Update-Secret-6666!" not in update_503_html
    assert OWNER_PASSWORD not in update_503_html
    existing_link.refresh_from_db()
    assert existing_link.current_credential_version == 1
    assert (
        bytes(MegaCredential.objects.get(link=existing_link).ciphertext)
        == orig_ciphertext
    )

    # Unknown link_id for owner -> 404 Not Found
    missing_id = uuid.uuid4()
    assert client.get(f"/mega/links/{missing_id}/credentials/").status_code == 404
    assert client.post(f"/mega/links/{missing_id}/credentials/").status_code == 404
    assert client.get(f"/mega/links/{missing_id}/remove/").status_code == 404
    assert client.post(f"/mega/links/{missing_id}/remove/").status_code == 404
    assert (
        client.post(
            f"/mega/links/{missing_id}/automation/",
            {"action": "disable"},
        ).status_code
        == 404
    )


@pytest.mark.django_db
def test_secret_canary_never_leaks_in_html_headers_urls_or_logs(
    client, owner_user, keypair_b64, caplog
):
    public_b64, _ = keypair_b64
    _login_owner(client)

    canary_email = "Canary.Mega.Leak.Check@Example.TEST"
    canary_initial = "Canary-Mega-Secret-Initial-9876!"
    canary_updated = "Canary-Mega-Secret-Updated-5432!"
    canary_wrong_owner = "Canary-Wrong-Owner-Pass-1357!"

    responses = []
    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        # Invalid submit (missing eligibility checkbox)
        responses.append(
            client.post(
                "/mega/links/add/",
                {
                    "account_identifier": canary_email,
                    "mega_password": canary_initial,
                },
            )
        )

        # Config-error 503 on add
        with override_settings(
            CREDENTIAL_PUBLIC_KEY="bad-key",
            CREDENTIAL_KEY_VERSION="kv-canary",
        ):
            responses.append(
                client.post(
                    "/mega/links/add/",
                    {
                        "account_identifier": canary_email,
                        "mega_password": canary_initial,
                        "eligibility_confirmed": "on",
                    },
                )
            )

        # Valid add
        with override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="kv-canary",
        ):
            responses.append(
                client.post(
                    "/mega/links/add/",
                    {
                        "account_identifier": canary_email,
                        "mega_password": canary_initial,
                        "eligibility_confirmed": "on",
                    },
                )
            )
            link = MegaLink.objects.get(normalized_identifier=canary_email.casefold())

            # Duplicate 409
            responses.append(
                client.post(
                    "/mega/links/add/",
                    {
                        "account_identifier": canary_email,
                        "mega_password": canary_initial,
                        "eligibility_confirmed": "on",
                    },
                )
            )

            # Dashboard render
            responses.append(client.get("/dashboard/?mega=linked"))

            # Wrong reauth on update
            responses.append(
                client.post(
                    f"/mega/links/{link.pk}/credentials/",
                    {
                        "current_owner_password": canary_wrong_owner,
                        "new_mega_password": canary_updated,
                    },
                )
            )

            # Valid update
            responses.append(
                client.post(
                    f"/mega/links/{link.pk}/credentials/",
                    {
                        "current_owner_password": OWNER_PASSWORD,
                        "new_mega_password": canary_updated,
                    },
                )
            )

            # Wrong reauth on remove
            responses.append(
                client.post(
                    f"/mega/links/{link.pk}/remove/",
                    {"current_owner_password": canary_wrong_owner},
                )
            )

            # Valid remove
            responses.append(
                client.post(
                    f"/mega/links/{link.pk}/remove/",
                    {"current_owner_password": OWNER_PASSWORD},
                )
            )

    secret_canaries = (
        canary_initial,
        canary_updated,
        OWNER_PASSWORD,
        canary_wrong_owner,
    )
    for resp in responses:
        body = resp.content.decode()
        location = resp.headers.get("Location", "")
        all_headers = "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
        for secret in secret_canaries:
            assert secret not in body
            assert secret not in all_headers
        assert canary_email not in location
        assert canary_email.casefold() not in location

    mega_log_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "megalogin.mega.security"
    ]
    assert mega_log_messages
    for msg in mega_log_messages:
        for secret in secret_canaries:
            assert secret not in msg
        assert canary_email not in msg
        assert canary_email.casefold() not in msg
