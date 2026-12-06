import base64
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import override_settings
from django.utils import timezone
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.mega.crypto import (
    CredentialEncryptionConfigError,
    CredentialEnvelopeBindingError,
    decrypt_credential_envelope,
)
from megalogin.mega.models import MegaCredential, MegaLink
from megalogin.mega.services import (
    AutomationUnavailableError,
    DuplicateMegaLinkError,
    EligibilityConfirmationRequiredError,
    MegaLinkNotFoundError,
    create_mega_link,
    get_owner_mega_link,
    list_owner_mega_links,
    normalize_mega_identifier,
    remove_mega_link,
    set_mega_automation_enabled,
    update_mega_link_credentials,
)


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _create_owner() -> Owner:
    user_model = get_user_model()
    user = user_model.objects.create_user(
        username="owner",
        email="owner@example.test",
        password="SyntheticOwnerPassword!2026",
    )
    return Owner.objects.create(user=user)


def test_normalize_mega_identifier():
    display, normalized = normalize_mega_identifier("  Owner.One+Tag@Example.TEST  ")
    assert display == "Owner.One+Tag@Example.TEST"
    assert normalized == "owner.one+tag@example.test"

    with pytest.raises(ValueError):
        normalize_mega_identifier("")
    with pytest.raises(ValueError):
        normalize_mega_identifier("   ")
    with pytest.raises(ValueError):
        normalize_mega_identifier("not-an-email")


@pytest.mark.django_db
def test_create_multiple_links_and_read_without_ciphertext():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        link_a = create_mega_link(
            owner,
            account_identifier="  Alpha.User@Example.TEST ",
            password="SyntheticAlphaPassword!1",
            eligibility_confirmed=True,
        )
        link_b = create_mega_link(
            owner,
            account_identifier="beta.user@example.test",
            password="SyntheticBetaPassword!2",
            eligibility_confirmed=True,
        )

    assert link_a.owner_id == owner.pk
    assert link_a.display_identifier == "Alpha.User@Example.TEST"
    assert link_a.normalized_identifier == "alpha.user@example.test"
    assert link_a.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_a.automation_state == MegaLink.AUTOMATION_DISABLED
    assert link_a.current_credential_version == 1
    assert link_a.verified_at is None
    assert link_a.verified_credential_version is None
    assert link_a.eligibility_confirmed_at is not None
    assert link_a.credentials_updated_at is not None

    cred_a = MegaCredential.objects.get(link=link_a)
    assert cred_a.credential_kind == MegaCredential.KIND_PASSWORD
    assert cred_a.credential_version == 1
    assert cred_a.key_version == "kv-1"
    decrypted_a = decrypt_credential_envelope(
        bytes(cred_a.ciphertext),
        private_key_b64=private_b64,
        expected_owner_id=owner.pk,
        expected_link_id=str(link_a.pk),
        expected_credential_version=1,
        expected_key_version="kv-1",
    )
    assert decrypted_a == {
        "owner_id": owner.pk,
        "link_id": str(link_a.pk),
        "credential_version": 1,
        "key_version": "kv-1",
        "credential_kind": MegaCredential.KIND_PASSWORD,
        "account_identifier": "alpha.user@example.test",
        "secret": "SyntheticAlphaPassword!1",
    }

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        listed = list_owner_mega_links(owner)
        fetched = get_owner_mega_link(owner, link_id=link_b.pk)

    assert [link.pk for link in listed] == [link_a.pk, link_b.pk]
    assert fetched.pk == link_b.pk

    with pytest.raises(MegaLinkNotFoundError):
        get_owner_mega_link(owner, link_id=uuid.uuid4())


def _assert_no_ciphertext_query(execute, sql, params, many, context):
    assert "ciphertext" not in sql.lower()
    return execute(sql, params, many, context)


@pytest.mark.django_db
def test_create_mega_link_requires_eligibility_and_password():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        with pytest.raises(EligibilityConfirmationRequiredError):
            create_mega_link(
                owner,
                account_identifier="ineligible@example.test",
                password="SyntheticPassword!1",
                eligibility_confirmed=False,
            )

        with pytest.raises(ValueError):
            create_mega_link(
                owner,
                account_identifier="nopass@example.test",
                password="",
                eligibility_confirmed=True,
            )

    assert MegaLink.objects.count() == 0
    assert MegaCredential.objects.count() == 0


@pytest.mark.django_db
def test_duplicate_mega_link_rejected_case_and_whitespace_insensitively():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        create_mega_link(
            owner,
            account_identifier="Dup.Account@Example.TEST",
            password="SyntheticPassword!1",
            eligibility_confirmed=True,
        )

        with pytest.raises(DuplicateMegaLinkError):
            create_mega_link(
                owner,
                account_identifier="  dup.account@example.test  ",
                password="SyntheticPassword!2",
                eligibility_confirmed=True,
            )

    assert MegaLink.objects.count() == 1
    assert MegaCredential.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_creation_same_email_and_distinct_emails():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()

    def _create_in_thread(email: str, password: str) -> MegaLink:
        close_old_connections()
        try:
            return create_mega_link(
                owner,
                account_identifier=email,
                password=password,
                eligibility_confirmed=True,
            )
        finally:
            close_old_connections()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        with ThreadPoolExecutor(max_workers=2) as executor:
            same_futures = [
                executor.submit(
                    _create_in_thread,
                    "Race.Account@Example.TEST",
                    "SyntheticRacePass!1",
                ),
                executor.submit(
                    _create_in_thread,
                    "race.account@example.test",
                    "SyntheticRacePass!2",
                ),
            ]
            successes = []
            duplicates = []
            for future in same_futures:
                try:
                    successes.append(future.result())
                except DuplicateMegaLinkError as exc:
                    duplicates.append(exc)

        assert len(successes) == 1
        assert len(duplicates) == 1
        assert (
            MegaLink.objects.filter(
                normalized_identifier="race.account@example.test"
            ).count()
            == 1
        )

        with ThreadPoolExecutor(max_workers=2) as executor:
            distinct_futures = [
                executor.submit(
                    _create_in_thread,
                    "parallel-one@example.test",
                    "SyntheticParallelPass!1",
                ),
                executor.submit(
                    _create_in_thread,
                    "parallel-two@example.test",
                    "SyntheticParallelPass!2",
                ),
            ]
            created = [future.result() for future in distinct_futures]

        assert len(created) == 2
        assert {link.normalized_identifier for link in created} == {
            "parallel-one@example.test",
            "parallel-two@example.test",
        }
        assert MegaLink.objects.count() == 3
        assert MegaCredential.objects.count() == 3


@pytest.mark.django_db
def test_database_check_constraints():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        link = create_mega_link(
            owner,
            account_identifier="constraint@example.test",
            password="SyntheticConstraintPass!1",
            eligibility_confirmed=True,
        )

    # Cannot schedule while unverified
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaLink.objects.filter(pk=link.pk).update(
                automation_state=MegaLink.AUTOMATION_SCHEDULED
            )

    # Cannot schedule when verified but verified_credential_version is NULL
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaLink.objects.filter(pk=link.pk).update(
                verification_state=MegaLink.VERIFICATION_VERIFIED,
                verified_at=timezone.now(),
                verified_credential_version=None,
                automation_state=MegaLink.AUTOMATION_SCHEDULED,
            )

    # Cannot schedule when verified_credential_version != current_credential_version
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaLink.objects.filter(pk=link.pk).update(
                verification_state=MegaLink.VERIFICATION_VERIFIED,
                verified_at=timezone.now(),
                current_credential_version=2,
                verified_credential_version=1,
                automation_state=MegaLink.AUTOMATION_SCHEDULED,
            )

    # Allowed when verified and verified_credential_version == current_credential_version
    MegaLink.objects.filter(pk=link.pk).update(
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=timezone.now(),
        current_credential_version=2,
        verified_credential_version=2,
        automation_state=MegaLink.AUTOMATION_SCHEDULED,
    )

    # Positive credential version constraints
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaLink.objects.filter(pk=link.pk).update(current_credential_version=0)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaCredential.objects.filter(link=link).update(credential_version=0)


@pytest.mark.django_db
def test_set_mega_automation_enabled_blocks_enable_and_allows_disable():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        link = create_mega_link(
            owner,
            account_identifier="automation@example.test",
            password="SyntheticAutomationPass!1",
            eligibility_confirmed=True,
        )

    MegaLink.objects.filter(pk=link.pk).update(
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=timezone.now(),
        verified_credential_version=1,
    )

    with pytest.raises(AutomationUnavailableError):
        set_mega_automation_enabled(owner, link_id=link.pk, enabled=True)

    link.refresh_from_db()
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED

    disabled = set_mega_automation_enabled(owner, link_id=link.pk, enabled=False)
    assert disabled.automation_state == MegaLink.AUTOMATION_DISABLED

    with pytest.raises(MegaLinkNotFoundError):
        set_mega_automation_enabled(owner, link_id=uuid.uuid4(), enabled=False)


@pytest.mark.django_db
def test_update_mega_link_credentials_resets_verification_and_isolates_other_links():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        link_a = create_mega_link(
            owner,
            account_identifier="Link.A@Example.TEST",
            password="SyntheticOldPasswordA!1",
            eligibility_confirmed=True,
        )
        link_b = create_mega_link(
            owner,
            account_identifier="link.b@example.test",
            password="SyntheticPasswordB!1",
            eligibility_confirmed=True,
        )

    cred_b_before = bytes(MegaCredential.objects.get(link=link_b).ciphertext)

    MegaLink.objects.filter(pk=link_a.pk).update(
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=timezone.now(),
        verified_credential_version=1,
        automation_state=MegaLink.AUTOMATION_SCHEDULED,
    )

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-2",
    ):
        updated_a = update_mega_link_credentials(
            owner,
            link_id=link_a.pk,
            new_password="SyntheticNewPasswordA!2",
        )

    assert updated_a.display_identifier == "Link.A@Example.TEST"
    assert updated_a.current_credential_version == 2
    assert updated_a.verification_state == MegaLink.VERIFICATION_PENDING
    assert updated_a.verified_at is None
    assert updated_a.verified_credential_version is None
    assert updated_a.automation_state == MegaLink.AUTOMATION_DISABLED

    cred_a_after = MegaCredential.objects.get(link=link_a)
    assert cred_a_after.credential_version == 2
    assert cred_a_after.key_version == "kv-2"
    decrypted_a = decrypt_credential_envelope(
        bytes(cred_a_after.ciphertext),
        private_key_b64=private_b64,
        expected_owner_id=owner.pk,
        expected_link_id=str(link_a.pk),
        expected_credential_version=2,
        expected_key_version="kv-2",
    )
    assert decrypted_a["secret"] == "SyntheticNewPasswordA!2"

    link_b.refresh_from_db()
    assert link_b.current_credential_version == 1
    assert bytes(MegaCredential.objects.get(link=link_b).ciphertext) == cred_b_before


@pytest.mark.django_db
def test_remove_mega_link_hard_deletes_and_allows_relinking():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        link_a = create_mega_link(
            owner,
            account_identifier="remove.a@example.test",
            password="SyntheticRemovePassA!1",
            eligibility_confirmed=True,
        )
        link_b = create_mega_link(
            owner,
            account_identifier="keep.b@example.test",
            password="SyntheticKeepPassB!1",
            eligibility_confirmed=True,
        )

        cred_b_before = bytes(MegaCredential.objects.get(link=link_b).ciphertext)

        remove_mega_link(owner, link_id=link_a.pk)

        assert not MegaLink.objects.filter(pk=link_a.pk).exists()
        assert not MegaCredential.objects.filter(link_id=link_a.pk).exists()
        assert MegaLink.objects.filter(pk=link_b.pk).exists()
        assert (
            bytes(MegaCredential.objects.get(link=link_b).ciphertext) == cred_b_before
        )

        relinked_a = create_mega_link(
            owner,
            account_identifier="remove.a@example.test",
            password="SyntheticRelinkPassA!2",
            eligibility_confirmed=True,
        )
        assert relinked_a.pk != link_a.pk
        assert relinked_a.current_credential_version == 1

        with pytest.raises(MegaLinkNotFoundError):
            remove_mega_link(owner, link_id=link_a.pk)


@pytest.mark.django_db
def test_swapping_ciphertext_across_links_fails_binding():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        link_a = create_mega_link(
            owner,
            account_identifier="swap.a@example.test",
            password="SyntheticSwapPassA!1",
            eligibility_confirmed=True,
        )
        link_b = create_mega_link(
            owner,
            account_identifier="swap.b@example.test",
            password="SyntheticSwapPassB!1",
            eligibility_confirmed=True,
        )

    cred_a = MegaCredential.objects.get(link=link_a)
    MegaCredential.objects.filter(link=link_b).update(
        ciphertext=bytes(cred_a.ciphertext)
    )
    cred_b = MegaCredential.objects.get(link=link_b)

    with pytest.raises(CredentialEnvelopeBindingError):
        decrypt_credential_envelope(
            bytes(cred_b.ciphertext),
            private_key_b64=private_b64,
            expected_owner_id=owner.pk,
            expected_link_id=str(link_b.pk),
            expected_credential_version=cred_b.credential_version,
            expected_key_version=cred_b.key_version,
        )


@pytest.mark.django_db
def test_invalid_encryption_config_rolls_back_create_and_update():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    with override_settings(
        CREDENTIAL_PUBLIC_KEY="not-a-valid-key",
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        with pytest.raises(CredentialEncryptionConfigError):
            create_mega_link(
                owner,
                account_identifier="rollback.create@example.test",
                password="SyntheticRollbackCreate!1",
                eligibility_confirmed=True,
            )

    assert MegaLink.objects.count() == 0
    assert MegaCredential.objects.count() == 0

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-1",
    ):
        link = create_mega_link(
            owner,
            account_identifier="rollback.update@example.test",
            password="SyntheticOriginalSecret!1",
            eligibility_confirmed=True,
        )

    original_ciphertext = bytes(MegaCredential.objects.get(link=link).ciphertext)

    with override_settings(
        CREDENTIAL_PUBLIC_KEY="",
        CREDENTIAL_KEY_VERSION="kv-2",
    ):
        with pytest.raises(CredentialEncryptionConfigError):
            update_mega_link_credentials(
                owner,
                link_id=link.pk,
                new_password="SyntheticFailedUpdateSecret!2",
            )

    link.refresh_from_db()
    assert link.current_credential_version == 1
    cred = MegaCredential.objects.get(link=link)
    assert cred.credential_version == 1
    assert bytes(cred.ciphertext) == original_ciphertext
    decrypted = decrypt_credential_envelope(
        bytes(cred.ciphertext),
        private_key_b64=private_b64,
        expected_owner_id=owner.pk,
        expected_link_id=str(link.pk),
        expected_credential_version=1,
        expected_key_version="kv-1",
    )
    assert decrypted["secret"] == "SyntheticOriginalSecret!1"


@pytest.mark.django_db
def test_security_logger_emits_allowlisted_events_without_sensitive_data(caplog):
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()

    raw_email = "Sensitive.Logger.Test@Example.TEST"
    normalized_email = raw_email.casefold()
    password_1 = "SuperSensitivePasswordOne!99"
    password_2 = "SuperSensitivePasswordTwo!88"

    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        with override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="kv-log",
        ):
            link = create_mega_link(
                owner,
                account_identifier=raw_email,
                password=password_1,
                eligibility_confirmed=True,
            )
            ciphertext_1 = bytes(MegaCredential.objects.get(link=link).ciphertext)

            with pytest.raises(AutomationUnavailableError):
                set_mega_automation_enabled(owner, link_id=link.pk, enabled=True)

            update_mega_link_credentials(
                owner,
                link_id=link.pk,
                new_password=password_2,
            )
            ciphertext_2 = bytes(MegaCredential.objects.get(link=link).ciphertext)

        with override_settings(
            CREDENTIAL_PUBLIC_KEY="invalid-key",
            CREDENTIAL_KEY_VERSION="kv-log",
        ):
            with pytest.raises(CredentialEncryptionConfigError):
                update_mega_link_credentials(
                    owner,
                    link_id=link.pk,
                    new_password="AnotherSensitivePassword!77",
                )

        remove_mega_link(owner, link_id=link.pk)

    mega_records = [
        record for record in caplog.records if record.name == "megalogin.mega.security"
    ]
    messages = [(record.levelname, record.getMessage()) for record in mega_records]

    assert any(
        level == "INFO" and "mega_link_created" in msg for level, msg in messages
    )
    assert any(
        level == "WARNING" and "mega_automation_blocked" in msg
        for level, msg in messages
    )
    assert any(
        level == "INFO" and "mega_credentials_updated" in msg for level, msg in messages
    )
    assert any(
        level == "ERROR" and "mega_credential_config_invalid" in msg
        for level, msg in messages
    )
    assert any(
        level == "INFO" and "mega_link_removed" in msg for level, msg in messages
    )

    forbidden_substrings = [
        raw_email,
        normalized_email,
        password_1,
        password_2,
        "AnotherSensitivePassword!77",
        base64.b64encode(ciphertext_1).decode("ascii"),
        base64.b64encode(ciphertext_2).decode("ascii"),
        ciphertext_1.hex(),
        ciphertext_2.hex(),
    ]
    for _, msg in messages:
        for forbidden in forbidden_substrings:
            assert forbidden not in msg
