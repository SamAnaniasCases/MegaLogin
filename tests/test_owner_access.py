import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import Client

from megalogin.accounts.models import Owner

User = get_user_model()

OWNER_USERNAME = "owner-access"
OWNER_PASSWORD = "Synthetic-Owner-Login-Pass-2026!"
NEW_OWNER_PASSWORD = "Updated-Owner-Passphrase-9999!"
OTHER_PASSWORD = "Other-User-Passphrase-4321!"


@pytest.fixture
def owner_user(db):
    user = User.objects.create_user(
        username=OWNER_USERNAME,
        password=OWNER_PASSWORD,
    )
    Owner.objects.create(id=Owner.SINGLETON_PK, user=user)
    return user


@pytest.fixture
def other_user(db):
    return User.objects.create_user(
        username="unrelated-user",
        password=OTHER_PASSWORD,
    )


@pytest.fixture
def other_superuser(db):
    return User.objects.create_superuser(
        username="unrelated-admin",
        email="admin@example.invalid",
        password=OTHER_PASSWORD,
    )


def _login_owner(client: Client, password: str = OWNER_PASSWORD):
    return client.post(
        "/login/",
        {"username": OWNER_USERNAME, "password": password},
    )


@pytest.mark.django_db
def test_valid_owner_login_and_dashboard_render(client, owner_user):
    login_page = client.get("/login/")
    assert login_page.status_code == 200
    assert "no-store" in login_page["Cache-Control"]

    response = _login_owner(client)
    assert response.status_code == 302
    assert response["Location"] == "/dashboard/"
    assert "no-store" in response["Cache-Control"]

    dashboard = client.get("/dashboard/")
    assert dashboard.status_code == 200
    assert "no-store" in dashboard["Cache-Control"]
    html = dashboard.content.decode()
    assert OWNER_USERNAME in html
    assert "Signed in" in html
    assert 'href="/password/change/"' in html
    assert 'action="/logout/"' in html
    assert "Live automation is disabled. For now, sign in to MEGA manually." in html

    # Already authenticated owner visiting /login/ is redirected to /dashboard/.
    revisit = client.get("/login/")
    assert revisit.status_code == 302
    assert revisit["Location"] == "/dashboard/"
    assert "no-store" in revisit["Cache-Control"]


@pytest.mark.django_db
def test_login_ignores_untrusted_next_parameter(client, owner_user):
    response = client.post(
        "/login/?next=https://example.com/phish",
        {
            "username": OWNER_USERNAME,
            "password": OWNER_PASSWORD,
            "next": "https://example.com/phish",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == "/dashboard/"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("username", "password"),
    [
        (OWNER_USERNAME, "Wrong-Password-12345!"),
        ("does-not-exist", "Some-Password-12345!"),
        ("unrelated-user", OTHER_PASSWORD),
        ("unrelated-admin", OTHER_PASSWORD),
    ],
)
def test_invalid_or_non_owner_login_returns_generic_error_without_session(
    client, owner_user, other_user, other_superuser, username, password
):
    response = client.post(
        "/login/",
        {"username": username, "password": password},
    )
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    html = response.content.decode()
    assert "Invalid username or password." in html
    assert password not in html
    assert Session.objects.count() == 0
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/dashboard/", "/password/change/"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_anonymous_access_redirects_to_login_without_private_content(
    client, owner_user, path, method
):
    response = getattr(client, method)(path)
    assert response.status_code == 302
    assert response["Location"] == "/login/"
    assert "no-store" in response["Cache-Control"]
    body = response.content.decode()
    assert OWNER_USERNAME not in body
    assert "Signed in" not in body
    assert "Change password" not in body


@pytest.mark.django_db
@pytest.mark.parametrize("user_fixture", ["other_user", "other_superuser"])
@pytest.mark.parametrize("path", ["/dashboard/", "/password/change/"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_authenticated_non_owner_gets_403_without_private_content(
    client, owner_user, request, user_fixture, path, method
):
    non_owner = request.getfixturevalue(user_fixture)
    client.force_login(non_owner)

    response = getattr(client, method)(path)
    assert response.status_code == 403
    assert "no-store" in response["Cache-Control"]
    body = response.content.decode()
    assert OWNER_USERNAME not in body
    assert "Signed in" not in body
    assert "Change password" not in body


@pytest.mark.django_db
def test_logout_revokes_session_and_rejects_get(client, owner_user):
    _login_owner(client)
    assert client.get("/dashboard/").status_code == 200

    get_logout = client.get("/logout/")
    assert get_logout.status_code == 405
    assert "no-store" in get_logout["Cache-Control"]

    post_logout = client.post("/logout/")
    assert post_logout.status_code == 302
    assert post_logout["Location"] == "/login/"
    assert "no-store" in post_logout["Cache-Control"]

    after_logout = client.get("/dashboard/")
    assert after_logout.status_code == 302
    assert after_logout["Location"] == "/login/"


@pytest.mark.django_db
def test_csrf_enforced_on_login_password_change_and_logout(owner_user):
    csrf_client = Client(enforce_csrf_checks=True)

    login_no_csrf = csrf_client.post(
        "/login/",
        {"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
    )
    assert login_no_csrf.status_code == 403

    csrf_client.force_login(owner_user)

    pwd_no_csrf = csrf_client.post(
        "/password/change/",
        {
            "old_password": OWNER_PASSWORD,
            "new_password1": NEW_OWNER_PASSWORD,
            "new_password2": NEW_OWNER_PASSWORD,
        },
    )
    assert pwd_no_csrf.status_code == 403

    logout_no_csrf = csrf_client.post("/logout/")
    assert logout_no_csrf.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("old_password", "new_password1", "new_password2"),
    [
        ("Wrong-Current-Password-1!", NEW_OWNER_PASSWORD, NEW_OWNER_PASSWORD),
        (OWNER_PASSWORD, "12345678", "12345678"),
        (OWNER_PASSWORD, NEW_OWNER_PASSWORD, "Mismatch-Passphrase-8888!"),
    ],
)
def test_invalid_password_change_preserves_password_and_never_echoes_secrets(
    client, owner_user, old_password, new_password1, new_password2
):
    _login_owner(client)
    original_hash = owner_user.password

    response = client.post(
        "/password/change/",
        {
            "old_password": old_password,
            "new_password1": new_password1,
            "new_password2": new_password2,
        },
    )
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    html = response.content.decode()
    assert 'role="alert"' in html
    for secret in (old_password, new_password1, new_password2):
        assert secret not in html

    owner_user.refresh_from_db()
    assert owner_user.password == original_hash
    assert owner_user.check_password(OWNER_PASSWORD)


@pytest.mark.django_db
def test_valid_password_change_updates_argon2_hash_and_invalidates_other_sessions(
    owner_user,
):
    client_one = Client()
    client_two = Client()

    assert _login_owner(client_one).status_code == 302
    assert _login_owner(client_two).status_code == 302
    assert client_one.get("/dashboard/").status_code == 200
    assert client_two.get("/dashboard/").status_code == 200
    assert Session.objects.count() == 2

    pwd_get = client_one.get("/password/change/")
    assert pwd_get.status_code == 200
    assert "no-store" in pwd_get["Cache-Control"]

    response = client_one.post(
        "/password/change/",
        {
            "old_password": OWNER_PASSWORD,
            "new_password1": NEW_OWNER_PASSWORD,
            "new_password2": NEW_OWNER_PASSWORD,
        },
    )
    assert response.status_code == 302
    assert response["Location"].startswith("/dashboard/")
    assert "no-store" in response["Cache-Control"]
    assert NEW_OWNER_PASSWORD not in response["Location"]
    assert OWNER_PASSWORD not in response["Location"]

    owner_user.refresh_from_db()
    assert owner_user.password.startswith("argon2$")
    assert owner_user.check_password(NEW_OWNER_PASSWORD)
    assert not owner_user.check_password(OWNER_PASSWORD)

    # Current session remains authenticated.
    assert client_one.get("/dashboard/").status_code == 200

    # Second concurrent owner session is invalidated in django_session.
    assert Session.objects.count() == 1
    second_check = client_two.get("/dashboard/")
    assert second_check.status_code == 302
    assert second_check["Location"] == "/login/"

    # Only the new password can sign in afterward.
    fresh_client = Client()
    old_attempt = _login_owner(fresh_client, password=OWNER_PASSWORD)
    assert old_attempt.status_code == 200
    assert "Invalid username or password." in old_attempt.content.decode()

    new_attempt = _login_owner(fresh_client, password=NEW_OWNER_PASSWORD)
    assert new_attempt.status_code == 302
    assert new_attempt["Location"] == "/dashboard/"
