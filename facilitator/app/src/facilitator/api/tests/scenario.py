"""The sample project the API tests walk through: a bakery's website."""

import io
import struct
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from facilitator.factory.values import (
    BuildStatusReport,
    FactoryOption,
    FactoryProposal,
    FactoryQuestion,
    FactoryRefusal,
    Money,
    OptionImage,
    ProgressEntry,
    RunnerBuildStatus,
)
from facilitator.projects.models import Message

BRIEF = {
    "experience_level": "layman",
    "app_type": "static_website",
    "name": "Maple Street Bakery",
    "description": "A simple website for my bakery, so people can see what we sell and when we're open.",
}
OPENING_MESSAGE = (
    "Application name: Maple Street Bakery\n\n"
    "A simple website for my bakery, so people can see what we sell and when we're open."
)

FIRST_QUESTION = FactoryQuestion(
    text="What should a visitor be able to do on the site?",
    suggestions=("Check opening hours", "Order online"),
)
SECOND_QUESTION = FactoryQuestion(text="Do you have a logo or photos you'd like to use?", suggestions=())
# pictures as a factory sends them: the first bytes of a JPEG and of a PNG file
WARM_PICTURE = OptionImage(media_type="image/jpeg", data=b"\xff\xd8\xff\xe0\x00\x10JFIF\x00warm bakery front page")
CLEAN_PICTURE = OptionImage(media_type="image/png", data=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR clean front page")
LOOK_QUESTION = FactoryQuestion(
    text="Which of these feels most like your bakery?",
    suggestions=("Warm and handmade", "Clean and modern", "Plain", "Show me others"),
    options=(
        FactoryOption(label="Warm and handmade", description="Calm and homely.", image=WARM_PICTURE),
        FactoryOption(label="Clean and modern", description="Lots of white, big letters.", image=CLEAN_PICTURE),
        FactoryOption(label="Plain", description=None, image=None),
    ),
)
SPECIFICATION = "# Maple Street Bakery website\n\n## What's on the page\n\n- Opening hours\n- Today's offer\n"
PROPOSAL = FactoryProposal(
    summary="A single-page site with opening hours and today's offer.",
    specification=SPECIFICATION,
    estimated_cost=Money(amount=Decimal("5.00"), currency="USD"),
)
UPDATED_PROPOSAL = FactoryProposal(
    summary="A single-page site with opening hours, today's offer and a contact form.",
    specification=SPECIFICATION + "- A contact form\n",
    estimated_cost=None,
)
REFUSAL = FactoryRefusal(text="The factory's interview budget is used up.")

API_KEY = "sk-ant-api03-test-key-0123456789abcdefghijklmnopqrstuvwxyz"
FREE_BUILD_API_KEY = "sk-facilitator-own-test-key"

PLANNING = ProgressEntry(time=datetime(2026, 12, 3, 10, 15, tzinfo=UTC), text="Planning the project")
WRITING = ProgressEntry(time=datetime(2026, 12, 3, 10, 21, 30, tzinfo=UTC), text="Writing the code")
# the runner's time limit for the sample build
DEADLINE = datetime(2026, 12, 3, 11, 0, tzinfo=UTC)
DEADLINE_JSON = "2026-12-03T11:00:00Z"
RUNNING = BuildStatusReport(
    status=RunnerBuildStatus.RUNNING, progress=(PLANNING, WRITING), error=None, run_instructions=None, deadline=DEADLINE
)
RUN_INSTRUCTIONS = "1. Unzip the file.\n2. Open `index.html` in your browser.\n"
COMPLETED = BuildStatusReport(
    status=RunnerBuildStatus.COMPLETED,
    progress=(PLANNING, WRITING),
    error=None,
    run_instructions=RUN_INSTRUCTIONS,
    deadline=DEADLINE,
)
PROGRESS_JSON = [
    {"time": "2026-12-03T10:15:00Z", "text": "Planning the project"},
    {"time": "2026-12-03T10:21:30Z", "text": "Writing the code"},
]


def zip_archive(files: dict[str, str], compression: int = zipfile.ZIP_STORED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


ARCHIVE = zip_archive({"README.md": "Open index.html.\n", "index.html": "<h1>Maple Street Bakery</h1>"})


def with_encrypted_first_member(archive: bytes) -> bytes:
    """The archive with its first member flagged as encrypted, which zipfile cannot read without a password."""
    data = bytearray(archive)
    data[6] |= 0x1  # general purpose flags of the first local file header
    data[data.find(b"PK\x01\x02") + 8] |= 0x1  # and of its central directory entry
    return bytes(data)


def with_deflate64_first_member(archive: bytes) -> bytes:
    """The archive with its first member marked as Deflate64-compressed, a method zipfile does not support."""
    data = bytearray(archive)
    struct.pack_into("<H", data, 8, 9)
    struct.pack_into("<H", data, data.find(b"PK\x01\x02") + 10, 9)
    return bytes(data)


def with_damaged_first_member(archive: bytes, offset: int = 0) -> bytes:
    """The archive with six bytes of its first member's compressed data, from `offset` on, overwritten."""
    data = bytearray(archive)
    name_length, extra_length = struct.unpack_from("<HH", data, 26)  # of the first local file header
    start = 30 + name_length + extra_length + offset
    data[start : start + 6] = b"\xff" * 6
    return bytes(data)


def with_unsupported_zip_version(archive: bytes) -> bytes:
    """The archive with its first central directory entry requiring zip version 13.0, which zipfile refuses."""
    data = bytearray(archive)
    struct.pack_into("<H", data, data.find(b"PK\x01\x02") + 6, 130)  # version needed to extract
    return bytes(data)


def with_central_directory_offset_too_large(archive: bytes) -> bytes:
    """The archive whose end record places the central directory 4 bytes late, so entries start before byte 0."""
    data = bytearray(archive)
    end_record = data.rfind(b"PK\x05\x06")
    (offset,) = struct.unpack_from("<I", data, end_record + 16)
    struct.pack_into("<I", data, end_record + 16, offset + 4)
    return bytes(data)


def with_undecodable_readme_name(archive: bytes) -> bytes:
    """The archive with README.md renamed to bytes that are not UTF-8 while its entry is flagged as UTF-8."""
    data = bytearray(archive.replace(b"README.md", b"READ\xff\xfe.md"))
    data[data.find(b"PK\x01\x02") + 9] |= 0x08  # bit 11 of the central directory entry's flags: UTF-8 name
    return bytes(data)


CREATED_AT = "2026-12-03T10:00:00Z"


def expected_interview(**fields: Any) -> dict[str, Any]:
    """The `interview` part of a project response, with the given fields changed."""
    return {
        "status": "not_started",
        "error": None,
        "can_send": False,
        "can_finish": False,
        "can_retry": False,
        "messages": [],
        **fields,
    }


def expected_project(project_id: UUID, **fields: Any) -> dict[str, Any]:
    """A project response for the sample brief, with the given fields changed."""
    return {
        "id": str(project_id),
        "step": "experience",
        **BRIEF,
        "locked": False,
        "interview": expected_interview(),
        "plan": None,
        "can_review": False,
        "build": None,
        "versions": [],
        "can_change": False,
        "change_blocker": "There is no finished version to change yet.",
        "private_token": None,
        **fields,
    }


def chat_message(
    project_id: UUID,
    sequence: int,
    kind: str,
    text: str,
    *,
    suggestions: tuple[str, ...] = (),
    options: tuple[FactoryOption, ...] = (),
    current: bool = False,
) -> dict[str, Any]:
    """A chat message of a project response; its ID, and its options' IDs, are the ones the database assigned."""
    message = Message.objects.get(project_id=project_id, sequence=sequence)
    option_ids = [option.id for option in message.options.all()]
    return {
        "id": message.id,
        "author": "factory" if kind in {"question", "proposal", "refusal"} else "customer",
        "kind": kind,
        "text": text,
        "suggestions": list(suggestions),
        "options": [
            {
                "label": option.label,
                "description": option.description,
                "image_url": f"/api/v0/project/interview/options/{option_id}/image/" if option.image else None,
            }
            for option, option_id in zip(options, option_ids, strict=True)
        ],
        "is_current_proposal": current,
        "created_at": CREATED_AT,
    }


def expected_plan(project_id: UUID, sequence: int, proposal: FactoryProposal, **fields: Any) -> dict[str, Any]:
    cost = proposal.estimated_cost
    return {
        "message_id": Message.objects.get(project_id=project_id, sequence=sequence).id,
        "summary": proposal.summary,
        "specification": proposal.specification,
        "estimated_cost": {"amount": f"{cost.amount}", "currency": cost.currency} if cost else None,
        "later_changes": [],
        **fields,
    }


def expected_build(**fields: Any) -> dict[str, Any]:
    """The first build of the sample plan, paid with the user's own key, with the given fields changed."""
    return {
        "share_token": "share-token-1",
        "status": "waiting",
        "status_known": True,
        "error": None,
        "project_name": BRIEF["name"],
        "app_type": BRIEF["app_type"],
        "summary": PROPOSAL.summary,
        "specification": SPECIFICATION,
        "estimated_cost": {"amount": "5.00", "currency": "USD"},
        "payment_method": "byok",
        "factory": None,
        "paid_with": None,
        "progress": [],
        "created_at": CREATED_AT,
        "finished_at": None,
        "deadline": None,
        "archive": None,
        "run_instructions": None,
        "site_url": None,
        "version": None,
        "base_version": None,
        "change_request": None,
        **fields,
    }
