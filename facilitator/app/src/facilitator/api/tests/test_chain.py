"""Following the chain: which factory the facilitator uses, what it tells the web client, and what it refuses."""

import base64
import json
import logging
import re
from datetime import timedelta
from pathlib import Path

import pytest
from prometheus_client import REGISTRY

from facilitator.builds.models import Build
from facilitator.chain import tasks
from facilitator.chain.contact import ChainReadError
from facilitator.chain.models import STATE_ID, ChainState
from facilitator.chain.testing.mock_contact import MockChainContact
from facilitator.chain.values import SubnetRead
from facilitator.factory.errors import FactoryTurnFailedError, FactoryUnreachableError
from facilitator.factory.testing.mock_contact import (
    InterviewTurnCall,
    MockFactoryContact,
    PrepareFactoryCall,
    StartBuildCall,
)
from facilitator.factory.values import Factory, FactoryReadiness, FactoryReadinessStatus
from facilitator.projects.models import InterviewStatus, Message, Project
from facilitator.projects.tasks import request_factory_reply

from .scenario import API_KEY, FIRST_QUESTION, SECOND_QUESTION, expected_build

CHAIN_PATH = "/api/v0/chain/"
CHAIN_STATE_ADMIN = f"/admin/chain/chainstate/{STATE_ID}/"
NO_FACTORY = "No factory is available right now. Try again later."
ENVELOPES = Path(__file__).resolve().parents[6] / "spec/fixtures/commitment-v2/envelopes.json"

# development chain keys stand in for miners' hotkeys
ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
CHARLIE = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"
DAVE = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
EVE = "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw"
FERDIE = "5CiPPseXPECbkjWCa6MnjNokrgYjMqmKndv2rSnekmSK2DjL"

ONESHOT = "ghcr.io/owner/fh-miner-oneshot@sha256:" + "9f8e" * 16
PIPELINE = "ghcr.io/owner/fh-miner-pipeline@sha256:" + "1a2b" * 16
OPENHANDS = "ghcr.io/owner/fh-miner-openhands@sha256:" + "44aa" * 16
NEWER_PIPELINE = "ghcr.io/owner/fh-miner-pipeline@sha256:" + "77cd" * 16

NO_INTERVIEW = FactoryReadiness(status=FactoryReadinessStatus.READY, interviews=False, error=None)
PREPARING = FactoryReadiness(status=FactoryReadinessStatus.PREPARING, interviews=None, error=None)
FAILED = FactoryReadiness(status=FactoryReadinessStatus.FAILED, interviews=None, error="pull access denied")


def envelope(image: str) -> str:
    """The FactoryHorde envelope a miner commits for `image`."""
    path, digest = image.split("@sha256:")
    return f"<F:{path}@{base64.urlsafe_b64encode(bytes.fromhex(digest)).rstrip(b'=').decode()}>"


def hexed(commitment: str) -> str:
    """A commitment as Pylon returns it."""
    return "0x" + commitment.encode().hex()


def subnet(block: int, miners: dict[str, tuple[float, str]], unregistered: dict[str, str] | None = None) -> SubnetRead:
    """A read of the subnet: registered miners with their incentive and commitment, and commitments of hotkeys
    that are not registered."""
    return SubnetRead(
        block=block,
        incentives={hotkey: incentive for hotkey, (incentive, _) in miners.items()},
        commitments={
            **{hotkey: hexed(commitment) for hotkey, (_, commitment) in miners.items() if commitment},
            **{hotkey: hexed(commitment) for hotkey, commitment in (unregistered or {}).items()},
        },
    )


THREE_FACTORIES = subnet(
    1_234_567,
    {
        BOB: (0.9, envelope(PIPELINE)),
        ALICE: (0.05, envelope(ONESHOT)),
        CHARLIE: (0.05, envelope(OPENHANDS)),
    },
)


def listed(hotkey: str, image: str, incentive: float, state: str | None) -> dict:
    return {"miner_hotkey": hotkey, "image": image, "incentive": incentive, "state": state}


def chain_view(api, block: int | None, read_at: str | None, factories: list[dict]) -> None:
    response = api.get(CHAIN_PATH)
    assert response.status_code == 200
    assert response.json() == {
        "chain": "refinery",
        "netuid": 11,
        "mechanism_id": 0,
        "block": block,
        "read_at": read_at,
        "factories": factories,
    }


def prepared_images(factory: MockFactoryContact) -> list[str]:
    return [call.image for call in factory.calls if isinstance(call, PrepareFactoryCall)]


def factory_changes() -> bool | None:
    """Whether the facilitator knows the factory in use to change projects; None while it does not know."""
    return ChainState.objects.get(pk=STATE_ID).factory_changes


def syncs(outcome: str) -> float:
    return REGISTRY.get_sample_value("facilitator_chain_syncs_total", {"outcome": outcome}) or 0.0


def override_with(hotkey: str) -> None:
    """Staff name the miner whose committed factory is used, as they do in the admin."""
    ChainState.objects.update_or_create(pk=STATE_ID, defaults={"override_miner_hotkey": hotkey})


def offered_overrides(admin_client) -> tuple[list[tuple[str, str]], str]:
    """The overrides the admin offers, as (hotkey, label) in order, and the hotkey selected."""
    page = admin_client.get(f"{CHAIN_STATE_ADMIN}change/").content.decode()
    field = re.search(r'<select name="override_miner_hotkey".*?</select>', page, re.DOTALL)
    assert field
    options = re.findall(r'<option value="([^"]*)"( selected)?>([^<]*)</option>', field.group())
    return [(value, label) for value, _, label in options], next(value for value, selected, _ in options if selected)


@pytest.fixture
def pipeline_in_use(following_chain, chain: MockChainContact, factory: MockFactoryContact, db, clock) -> None:
    """The last sync chose Bob's pipeline factory, the best on the chain."""
    chain.set_subnet(THREE_FACTORIES)
    tasks.sync_chain()
    factory.calls.clear()


def test_the_best_factory_is_used_and_the_chain_is_served(api, pipeline_in_use, factory):
    chain_view(
        api,
        1_234_567,
        "2026-12-03T10:00:00Z",
        [
            listed(BOB, PIPELINE, 0.9, "in_use"),
            listed(CHARLIE, OPENHANDS, 0.05, None),
            listed(ALICE, ONESHOT, 0.05, None),
        ],
    )


def test_before_the_first_read_the_chain_is_served_without_factories(api, following_chain):
    chain_view(api, None, None, [])


def test_without_a_chain_there_is_no_chain_to_serve(api, chain):
    response = api.get(CHAIN_PATH)

    assert (response.status_code, response.json()) == (404, {"detail": "This facilitator follows no chain."})


def test_only_valid_factoryhorde_envelopes_are_candidates(api, following_chain, chain, factory):
    """Each fixture commitment is a registered miner's, with the same incentive, so they are ordered by hotkey."""
    fixtures = json.loads(ENVELOPES.read_text())
    commitments = [case["commitment"] for case in fixtures["valid"] + fixtures["invalid"]]
    hotkeys = [f"5Miner{number:02d}" for number in range(len(commitments))]
    chain.set_subnet(subnet(100, {hotkey: (0.1, text) for hotkey, text in zip(hotkeys, commitments, strict=True)}))

    tasks.sync_chain()

    chain_view(
        api,
        100,
        "2026-12-03T10:00:00Z",
        [
            listed(hotkey, case["image"], 0.1, "in_use" if number == 0 else None)
            for number, (hotkey, case) in enumerate(zip(hotkeys, fixtures["valid"]))
        ],
    )


def test_unusable_commitments_are_left_out_and_candidates_ranked_by_incentive_then_hotkey(
    api, following_chain, chain, factory
):
    chain.set_subnet(
        subnet(
            200,
            {
                FERDIE: (0.2, envelope(OPENHANDS)),
                EVE: (0.5, envelope(ONESHOT)),
                DAVE: (0.2, envelope(PIPELINE)),
                ALICE: (0.0, envelope(NEWER_PIPELINE)),  # no incentive
                BOB: (0.3, ""),  # no commitment
                CHARLIE: (0.3, "<F:ghcr.io/owner/broken@q6ur>"),  # malformed
                "5Repeated": (0.3, envelope(ONESHOT) + envelope(PIPELINE)),
            },
            unregistered={"5Unregistered": envelope(PIPELINE)},
        )
    )

    tasks.sync_chain()

    chain_view(
        api,
        200,
        "2026-12-03T10:00:00Z",
        [
            listed(EVE, ONESHOT, 0.5, "in_use"),
            listed(FERDIE, OPENHANDS, 0.2, None),
            listed(DAVE, PIPELINE, 0.2, None),
        ],
    )


@pytest.mark.parametrize(
    ("readiness", "outcome"),
    [
        (None, "changed"),
        (NO_INTERVIEW, "changed"),
        (PREPARING, "changed"),
        (FAILED, "changed"),
        (FactoryUnreachableError("connection refused"), "runner_failed"),
    ],
    ids=["ready", "no-interview", "preparing", "failed", "runner-unreachable"],
)
def test_the_best_factory_is_used_whatever_the_runner_says(
    api, pipeline_in_use, chain, factory, caplog, readiness, outcome
):
    """Only the factory in use is asked to get ready, and the answer does not change the choice."""
    chain.set_subnet(subnet(1_234_577, {DAVE: (0.95, envelope(NEWER_PIPELINE)), BOB: (0.05, envelope(PIPELINE))}))
    if readiness is not None:
        factory.set_factory_readiness(NEWER_PIPELINE, readiness)
    outcome_before = syncs(outcome)

    with caplog.at_level(logging.INFO, logger="facilitator.chain.sync"):
        tasks.sync_chain()

    chain_view(
        api,
        1_234_577,
        "2026-12-03T10:00:00Z",
        [listed(DAVE, NEWER_PIPELINE, 0.95, "in_use"), listed(BOB, PIPELINE, 0.05, None)],
    )
    assert (prepared_images(factory), syncs(outcome)) == ([NEWER_PIPELINE], outcome_before + 1)
    changes = [record.msg for record in caplog.records if "Factory in use changed" in str(record.msg)]
    assert [(change["old_miner_hotkey"], change["new_miner_hotkey"], change["new_image"]) for change in changes] == [
        (BOB, DAVE, NEWER_PIPELINE)
    ]


def test_whether_the_factory_in_use_changes_projects_is_kept_as_the_runner_last_said_it(
    pipeline_in_use, chain, factory
):
    """Only a ready answer tells; until another factory is in use, nothing else forgets it."""
    without_changes = FactoryReadiness(FactoryReadinessStatus.READY, interviews=True, error=None, changes=False)
    known = [factory_changes()]
    for readiness in (FactoryUnreachableError("Could not connect"), PREPARING, FAILED):
        factory.set_factory_readiness(PIPELINE, readiness)
        tasks.sync_chain()
        known.append(factory_changes())
    chain.set_subnet(subnet(1_234_577, {DAVE: (0.95, envelope(NEWER_PIPELINE))}))
    factory.set_factory_readiness(NEWER_PIPELINE, PREPARING)
    tasks.sync_chain()
    known.append(factory_changes())
    factory.set_factory_readiness(NEWER_PIPELINE, without_changes)
    tasks.sync_chain()
    known.append(factory_changes())
    for subnet_read in (ChainReadError("Pylon did not answer"), subnet(1_234_600, {})):
        chain.set_subnet(subnet_read)
        tasks.sync_chain()
        known.append(factory_changes())
    factory.set_factory_readiness(NEWER_PIPELINE, FactoryReadiness(FactoryReadinessStatus.READY, True, None))
    chain.set_subnet(subnet(1_234_601, {DAVE: (0.95, envelope(NEWER_PIPELINE))}))
    tasks.sync_chain()
    known.append(factory_changes())

    assert known == [True, True, True, True, None, False, False, False, None]


def test_a_chain_that_cannot_be_read_keeps_the_last_read_and_the_factory_in_use(
    api, pipeline_in_use, chain, factory, clock
):
    clock.tick(timedelta(minutes=2))
    chain.set_subnet(ChainReadError("Pylon did not answer"))
    failed_before = syncs("read_failed")

    tasks.sync_chain()

    chain_view(
        api,
        1_234_567,
        "2026-12-03T10:00:00Z",
        [
            listed(BOB, PIPELINE, 0.9, "in_use"),
            listed(CHARLIE, OPENHANDS, 0.05, None),
            listed(ALICE, ONESHOT, 0.05, None),
        ],
    )
    assert (factory.calls, syncs("read_failed")) == ([], failed_before + 1)


def test_the_same_miner_committing_another_image_is_another_factory(api, pipeline_in_use, chain, factory):
    chain.set_subnet(subnet(1_234_600, {BOB: (0.9, envelope(NEWER_PIPELINE))}))
    factory.set_factory_readiness(NEWER_PIPELINE, NO_INTERVIEW)

    tasks.sync_chain()

    chain_view(api, 1_234_600, "2026-12-03T10:00:00Z", [listed(BOB, NEWER_PIPELINE, 0.9, "in_use")])


def test_a_chain_without_candidates_keeps_the_factory_in_use_and_lists_it(api, pipeline_in_use, chain, factory):
    chain.set_subnet(subnet(1_234_600, {}))

    tasks.sync_chain()

    chain_view(api, 1_234_600, "2026-12-03T10:00:00Z", [listed(BOB, PIPELINE, 0.0, "in_use")])
    assert factory.calls == []


def test_a_turn_names_the_factory_in_use_when_it_is_sent(pipeline_in_use, briefed, chain, factory):
    factory.queue_interview_replies(FIRST_QUESTION, FactoryTurnFailedError("exited with code 1"), SECOND_QUESTION)
    briefed.post("/api/v0/project/interview/")
    briefed.post("/api/v0/project/interview/messages/", {"text": "Check opening hours"})
    chain.set_subnet(subnet(1_234_577, {DAVE: (0.95, envelope(NEWER_PIPELINE))}))
    tasks.sync_chain()

    briefed.post("/api/v0/project/interview/retry/")

    turns = [call.turn for call in factory.calls if isinstance(call, InterviewTurnCall)]
    assert [turn.factory for turn in turns] == [
        Factory(image=PIPELINE, miner_hotkey=BOB),
        Factory(image=PIPELINE, miner_hotkey=BOB),
        Factory(image=NEWER_PIPELINE, miner_hotkey=DAVE),
    ]
    assert briefed.get("/api/v0/project/").json()["interview"]["status"] == "question"


def test_a_build_is_built_by_the_factory_in_use_when_paid_and_keeps_it(pipeline_in_use, proposed, chain, factory, ids):
    response = proposed.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY})
    chain.set_subnet(subnet(1_234_577, {DAVE: (0.95, envelope(NEWER_PIPELINE))}))
    tasks.sync_chain()

    pipeline = {"miner_hotkey": BOB, "image": PIPELINE}
    assert response.json()["build"] == expected_build(factory=pipeline)
    assert proposed.get("/api/v0/builds/share-token-1/").json() == expected_build(factory=pipeline)
    assert [call.factory for call in factory.calls if isinstance(call, StartBuildCall)] == [
        Factory(image=PIPELINE, miner_hotkey=BOB)
    ]


def test_the_override_names_the_factory_in_use_and_the_chain_keeps_its_ranking(api, pipeline_in_use, chain, factory):
    override_with(ALICE)

    tasks.sync_chain()

    chain_view(
        api,
        1_234_567,
        "2026-12-03T10:00:00Z",
        [
            listed(BOB, PIPELINE, 0.9, None),
            listed(CHARLIE, OPENHANDS, 0.05, None),
            listed(ALICE, ONESHOT, 0.05, "in_use"),
        ],
    )
    assert prepared_images(factory) == [ONESHOT]


@pytest.mark.parametrize(
    "read",
    [
        subnet(1_234_600, {BOB: (0.9, envelope(PIPELINE)), ALICE: (0.0, envelope(ONESHOT))}),
        subnet(1_234_600, {BOB: (0.9, envelope(PIPELINE))}, unregistered={ALICE: envelope(ONESHOT)}),
    ],
    ids=["no-incentive", "unregistered"],
)
def test_the_override_is_used_and_listed_last_without_incentive(api, following_chain, chain, factory, read):
    override_with(ALICE)
    chain.set_subnet(read)

    tasks.sync_chain()

    chain_view(
        api,
        1_234_600,
        "2026-12-03T10:00:00Z",
        [listed(BOB, PIPELINE, 0.9, None), listed(ALICE, ONESHOT, 0.0, "in_use")],
    )
    assert prepared_images(factory) == [ONESHOT]


@pytest.mark.parametrize("override", [DAVE, CHARLIE], ids=["no-commitment", "malformed"])
def test_an_override_without_a_factory_is_ignored(api, following_chain, chain, factory, caplog, override):
    override_with(override)
    chain.set_subnet(
        subnet(1_234_600, {BOB: (0.9, envelope(PIPELINE)), CHARLIE: (0.3, "<F:ghcr.io/owner/broken@q6ur>")})
    )

    with caplog.at_level(logging.WARNING, logger="facilitator.chain.sync"):
        tasks.sync_chain()

    chain_view(api, 1_234_600, "2026-12-03T10:00:00Z", [listed(BOB, PIPELINE, 0.9, "in_use")])
    assert prepared_images(factory) == [PIPELINE]
    warnings = [record.msg for record in caplog.records if record.levelno == logging.WARNING]
    assert [warning["miner_hotkey"] for warning in warnings] == [override]


def test_the_override_follows_its_miners_commitment(api, pipeline_in_use, chain, factory):
    override_with(ALICE)
    tasks.sync_chain()
    chain.set_subnet(subnet(1_234_600, {BOB: (0.9, envelope(PIPELINE)), ALICE: (0.05, envelope(NEWER_PIPELINE))}))

    tasks.sync_chain()

    chain_view(
        api,
        1_234_600,
        "2026-12-03T10:00:00Z",
        [listed(BOB, PIPELINE, 0.9, None), listed(ALICE, NEWER_PIPELINE, 0.05, "in_use")],
    )
    assert prepared_images(factory) == [ONESHOT, NEWER_PIPELINE]


def test_a_turn_names_the_overriding_factory(pipeline_in_use, briefed, factory):
    override_with(ALICE)
    tasks.sync_chain()
    factory.queue_interview_replies(FIRST_QUESTION)

    briefed.post("/api/v0/project/interview/")

    turns = [call.turn for call in factory.calls if isinstance(call, InterviewTurnCall)]
    assert [turn.factory for turn in turns] == [Factory(image=ONESHOT, miner_hotkey=ALICE)]


def test_staff_set_the_override_in_the_admin_and_the_chain_is_read_again_at_once(
    api, pipeline_in_use, factory, admin_client, django_capture_on_commit_callbacks
):
    """The form saves the override alone, whatever else it sends; the read it queues makes that miner's factory the
    factory in use."""
    last_read = ChainState.objects.values().get()

    with django_capture_on_commit_callbacks(execute=True) as queued:
        response = admin_client.post(
            f"{CHAIN_STATE_ADMIN}change/",
            {
                "override_miner_hotkey": ALICE,
                "block": 1,
                "read_at": "2026-01-01 00:00:00",
                "factories": "[]",
                "miner_hotkey": DAVE,
                "image": NEWER_PIPELINE,
            },
        )
        assert response.status_code == 302
        assert ChainState.objects.values().get() == {**last_read, "override_miner_hotkey": ALICE}

    assert len(queued) == 1
    chain_view(
        api,
        1_234_567,
        "2026-12-03T10:00:00Z",
        [
            listed(BOB, PIPELINE, 0.9, None),
            listed(CHARLIE, OPENHANDS, 0.05, None),
            listed(ALICE, ONESHOT, 0.05, "in_use"),
        ],
    )
    assert prepared_images(factory) == [ONESHOT]


def test_staff_choose_the_override_among_the_factories_of_the_last_read(pipeline_in_use, admin_client):
    assert offered_overrides(admin_client) == (
        [
            ("", "Highest incentive (no override)"),
            (BOB, "5FHn…4ty · fh-miner-pipeline@1a2b1a… · 90%"),
            (CHARLIE, "5FLS…59Y · fh-miner-openhands@44aa44… · 5%"),
            (ALICE, "5Grw…tQY · fh-miner-oneshot@9f8e9f… · 5%"),
        ],
        "",
    )


def test_an_override_the_last_read_does_not_list_is_kept_but_no_other_hotkey_is_taken(pipeline_in_use, admin_client):
    override_with(DAVE)

    offered, selected = offered_overrides(admin_client)
    assert offered[-1] == (DAVE, "5DAA…XFy · not in the last read")
    assert selected == DAVE

    refused = admin_client.post(f"{CHAIN_STATE_ADMIN}change/", {"override_miner_hotkey": EVE})
    assert refused.status_code == 200
    assert refused.context["adminform"].form.errors == {
        "override_miner_hotkey": [f"Select a valid choice. {EVE} is not one of the available choices."]
    }
    assert ChainState.objects.get().override_miner_hotkey == DAVE

    assert admin_client.post(f"{CHAIN_STATE_ADMIN}change/", {"override_miner_hotkey": DAVE}).status_code == 302
    assert ChainState.objects.get().override_miner_hotkey == DAVE


def test_the_admin_shows_the_factories_of_the_last_read_one_per_line(pipeline_in_use, admin_client):
    page = admin_client.get(f"{CHAIN_STATE_ADMIN}change/").content.decode()

    assert f"{BOB}, {PIPELINE}, 90.00%, in use<br>{CHARLIE}, {OPENHANDS}, 5.00%<br>{ALICE}, {ONESHOT}, 5.00%" in page


def test_staff_can_neither_add_nor_delete_the_chain_state(pipeline_in_use, admin_client):
    """The sync creates the one row on its first read."""
    assert admin_client.get("/admin/chain/chainstate/add/").status_code == 403
    assert admin_client.post(f"{CHAIN_STATE_ADMIN}delete/", {"post": "yes"}).status_code == 403
    assert ChainState.objects.count() == 1


def test_without_a_chain_turns_and_builds_name_no_factory(proposed, factory):
    proposed.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY})

    named = [call.turn.factory for call in factory.calls if isinstance(call, InterviewTurnCall)]
    named += [call.factory for call in factory.calls if isinstance(call, StartBuildCall)]
    assert named == [None, None, None]
    assert Build.objects.get().factory is None


class TestWithoutAnyFactoryChosen:
    """The facilitator follows a chain but never found a factory there: requests for the factory are refused."""

    @pytest.fixture(autouse=True)
    def no_factory_yet(self, chain: MockChainContact) -> None:
        chain.set_subnet(subnet(100, {}))

    def test_the_interview_does_not_open(self, briefed, settings, factory):
        settings.CHAIN = "refinery"
        tasks.sync_chain()

        response = briefed.post("/api/v0/project/interview/")

        assert (response.status_code, response.json()) == (503, {"detail": NO_FACTORY})
        assert (Message.objects.count(), Project.objects.get().interview_status, factory.calls) == (
            0,
            InterviewStatus.NOT_STARTED,
            [],
        )

    def test_no_message_is_sent(self, questioned, settings, factory):
        settings.CHAIN = "refinery"

        response = questioned.post("/api/v0/project/interview/messages/", {"text": "Check opening hours"})

        assert (response.status_code, response.json()) == (503, {"detail": NO_FACTORY})
        assert (Message.objects.count(), Project.objects.get().interview_status, len(factory.calls)) == (
            2,
            InterviewStatus.QUESTION,
            1,
        )

    def test_the_questions_do_not_stop(self, questioned, settings, factory):
        settings.CHAIN = "refinery"

        response = questioned.post("/api/v0/project/interview/finish/")

        assert (response.status_code, response.json()) == (503, {"detail": NO_FACTORY})
        assert (Message.objects.count(), Project.objects.get().interview_status) == (2, InterviewStatus.QUESTION)

    def test_a_failed_turn_is_not_retried(self, questioned, settings, factory):
        factory.queue_interview_replies(FactoryTurnFailedError("exited with code 1"))
        questioned.post("/api/v0/project/interview/messages/", {"text": "Check opening hours"})
        settings.CHAIN = "refinery"

        response = questioned.post("/api/v0/project/interview/retry/")

        assert (response.status_code, response.json()) == (503, {"detail": NO_FACTORY})
        assert (Project.objects.get().interview_status, len(factory.calls)) == (InterviewStatus.FAILED, 2)

    def test_no_build_starts(self, proposed, settings, factory):
        settings.CHAIN = "refinery"

        response = proposed.post("/api/v0/project/build/", {"payment_method": "byok", "api_key": API_KEY})

        assert (response.status_code, response.json()) == (503, {"detail": NO_FACTORY})
        assert (Build.objects.count(), Project.objects.get().step, len(factory.calls)) == (0, "interview", 2)

    def test_a_queued_turn_fails_with_the_reason(self, questioned, settings, factory, ids):
        """A turn requested before the facilitator followed the chain is sent once it does."""
        Project.objects.filter(pk=ids.project).update(interview_status=InterviewStatus.AWAITING_REPLY, pending_turn=2)
        settings.CHAIN = "refinery"

        request_factory_reply(str(ids.project), 2)

        interview = questioned.get("/api/v0/project/").json()["interview"]
        assert (interview["status"], interview["error"], len(factory.calls)) == ("failed", NO_FACTORY, 1)
