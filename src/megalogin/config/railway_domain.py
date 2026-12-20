"""Validate Railway's generated domain for the manual web service."""

import hashlib
import os

# Public configuration fingerprint, never a credential. Remove this exception
# once Railway reports the active hostname after the 20 December rename.
RENAME_PIN = "2a9c207644f7d1908c4dfaa91746b4aca466a00e8ce9e0ab3ebd97268cdabe48"


def matches_public_domain(host: str) -> bool:
    reported = os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
    if reported == host:
        return True
    # Only the metadata may be stale. Never add the old name to allowed hosts.
    fields = (
        os.getenv("RAILWAY_PROJECT_ID", ""),
        os.getenv("RAILWAY_ENVIRONMENT_ID", ""),
        os.getenv("RAILWAY_SERVICE_ID", ""),
        reported,
        host,
    )
    if any(not value or "|" in value for value in fields):
        return False
    return hashlib.sha256("|".join(fields).encode()).hexdigest() == RENAME_PIN
