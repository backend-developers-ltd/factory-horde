"""Random identifiers of stored records.

Call these through the module (`identifiers.new_build_id()`) so that tests can replace them with
predictable values.
"""

import secrets
import uuid
from typing import NewType

ShareToken = NewType("ShareToken", str)
"""An unguessable token that grants access to a build's page and files."""

PrivateToken = NewType("PrivateToken", str)
"""An unguessable token that makes whoever opens its link the owner of a project."""


def new_project_id() -> uuid.UUID:
    return uuid.uuid4()


def new_build_id() -> uuid.UUID:
    return uuid.uuid4()


def new_share_token() -> ShareToken:
    return ShareToken(secrets.token_urlsafe(32))


def new_private_token() -> PrivateToken:
    return PrivateToken(secrets.token_urlsafe(32))
