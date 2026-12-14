from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory, StepTickTimeFactory

# DRF throttles keep a reference to `time.time` taken at import; importing the API here, before any test
# freezes time, keeps freezegun's replacement out of it.
import facilitator.urls  # noqa: F401
from facilitator.chain import providers as chain_providers
from facilitator.chain.testing.mock_contact import MockChainContact
from facilitator.core import identifiers
from facilitator.core.identifiers import PrivateToken, ShareToken
from facilitator.core.testing import SessionApiClient
from facilitator.factory import providers
from facilitator.factory.testing.mock_contact import MockFactoryContact

NOW = "2026-12-03T10:00:00Z"


@dataclass(frozen=True)
class Identifiers:
    project: UUID
    second_project: UUID
    build: UUID
    second_build: UUID
    third_build: UUID
    share_token: ShareToken
    second_share_token: ShareToken
    third_share_token: ShareToken
    private_token: PrivateToken
    second_private_token: PrivateToken


IDS = Identifiers(
    project=UUID("00000000-0000-4000-8000-00000000000a"),
    second_project=UUID("00000000-0000-4000-8000-00000000000b"),
    build=UUID("00000000-0000-4000-8000-0000000000b1"),
    second_build=UUID("00000000-0000-4000-8000-0000000000b2"),
    third_build=UUID("00000000-0000-4000-8000-0000000000b3"),
    share_token=ShareToken("share-token-1"),
    second_share_token=ShareToken("share-token-2"),
    third_share_token=ShareToken("share-token-3"),
    private_token=PrivateToken("private-token-1"),
    second_private_token=PrivateToken("private-token-2"),
)


@pytest.fixture
def ids() -> Identifiers:
    return IDS


@pytest.fixture(autouse=True)
def predictable_identifiers(monkeypatch: pytest.MonkeyPatch) -> None:
    project_ids = iter([IDS.project, IDS.second_project])
    build_ids = iter([IDS.build, IDS.second_build, IDS.third_build])
    share_tokens = iter([IDS.share_token, IDS.second_share_token, IDS.third_share_token])
    private_tokens = iter([IDS.private_token, IDS.second_private_token])
    monkeypatch.setattr(identifiers, "new_project_id", lambda: next(project_ids))
    monkeypatch.setattr(identifiers, "new_build_id", lambda: next(build_ids))
    monkeypatch.setattr(identifiers, "new_share_token", lambda: next(share_tokens))
    monkeypatch.setattr(identifiers, "new_private_token", lambda: next(private_tokens))


@pytest.fixture
def factory() -> MockFactoryContact:
    """The factory as the test configures it, in place of the real runner."""
    return MockFactoryContact()


@pytest.fixture(autouse=True)
def patched_factory_contact(monkeypatch: pytest.MonkeyPatch, factory: MockFactoryContact) -> None:
    monkeypatch.setattr(providers, "factory_contact", lambda: factory)


@pytest.fixture
def chain() -> MockChainContact:
    """The chain as the test configures it, in place of Pylon."""
    return MockChainContact()


@pytest.fixture(autouse=True)
def patched_chain_contact(monkeypatch: pytest.MonkeyPatch, chain: MockChainContact) -> None:
    monkeypatch.setattr(chain_providers, "chain_contact", lambda: chain)


@pytest.fixture
def following_chain(settings: Any) -> None:
    """The facilitator follows Refinery's subnet 11, ranking its factories by the incentive of mechanism 0."""
    settings.CHAIN = "refinery"
    settings.CHAIN_NETUID = 11
    settings.CHAIN_MECHANISM_ID = 0


@pytest.fixture(autouse=True)
def archive_root(settings: Any, tmp_path: Path) -> Path:
    settings.BUILD_ARCHIVE_ROOT = tmp_path / "build-archives"
    return settings.BUILD_ARCHIVE_ROOT


@pytest.fixture
def clock() -> Iterator[FrozenDateTimeFactory | StepTickTimeFactory]:
    with freeze_time(NOW) as frozen:
        yield frozen


@pytest.fixture
def api(db: None, clock: FrozenDateTimeFactory) -> SessionApiClient:
    client = SessionApiClient()
    client.fetch_csrf_token()
    return client


@pytest.fixture
def other_api(db: None, clock: FrozenDateTimeFactory) -> SessionApiClient:
    """A second visitor with a session of their own."""
    client = SessionApiClient()
    client.fetch_csrf_token()
    return client
