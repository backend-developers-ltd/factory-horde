from datetime import timedelta
from uuid import UUID

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.utils import timezone

from facilitator.builds.models import Build
from facilitator.core.identifiers import ShareToken
from facilitator.factory.testing.mock_contact import ForgetConversationCall
from facilitator.factory.values import ConversationId
from facilitator.projects.models import InterviewStatus, Project
from facilitator.projects.tasks import delete_abandoned_drafts, fail_stalled_turns

TIMED_OUT = "The factory did not answer in time. Try again."


def project_id(number: int) -> UUID:
    return UUID(int=number)


def awaiting(number: int, *, started_ago: timedelta | None = None, queued_ago: timedelta) -> Project:
    now = timezone.now()
    return Project.objects.create(
        id=project_id(number),
        interview_status=InterviewStatus.AWAITING_REPLY,
        awaiting_since=now - queued_ago,
        turn_started_at=now - started_ago if started_ago is not None else None,
    )


def untouched_for(project: Project, age: timedelta) -> Project:
    Project.objects.filter(pk=project.pk).update(updated_at=timezone.now() - age)
    return project


@pytest.fixture
def pending_turns(db, clock) -> None:
    awaiting(1, started_ago=timedelta(seconds=561), queued_ago=timedelta(seconds=570))
    awaiting(2, started_ago=timedelta(seconds=559), queued_ago=timedelta(seconds=570))
    awaiting(3, queued_ago=timedelta(seconds=901))
    awaiting(4, queued_ago=timedelta(seconds=899))
    Project.objects.create(id=project_id(5), interview_status=InterviewStatus.QUESTION)


@pytest.fixture
def drafts(db, clock) -> None:
    month_and_a_day = timedelta(days=31)
    untouched_for(Project.objects.create(id=project_id(1), interview_status=InterviewStatus.QUESTION), month_and_a_day)
    untouched_for(Project.objects.create(id=project_id(2)), month_and_a_day)
    untouched_for(
        Project.objects.create(id=project_id(3), interview_status=InterviewStatus.PROPOSAL), timedelta(days=29)
    )
    paid = untouched_for(
        Project.objects.create(id=project_id(4), interview_status=InterviewStatus.PROPOSAL), month_and_a_day
    )
    Build.objects.create(
        id=project_id(40),
        share_token=ShareToken("paid-build"),
        project=paid,
        project_name="Paid",
        app_type="static_website",
        summary="A site.",
        specification="# Site",
        payment_method="byok",
        archive_filename="paid.zip",
    )


@pytest.mark.usefixtures("pending_turns")
def test_turns_without_a_reply_in_time_fail_so_that_they_can_be_retried():
    fail_stalled_turns()

    assert dict(Project.objects.values_list("id", "interview_status")) == {
        project_id(1): InterviewStatus.FAILED,
        project_id(2): InterviewStatus.AWAITING_REPLY,
        project_id(3): InterviewStatus.FAILED,
        project_id(4): InterviewStatus.AWAITING_REPLY,
        project_id(5): InterviewStatus.QUESTION,
    }
    failed = Project.objects.filter(interview_status=InterviewStatus.FAILED)
    assert list(failed.values_list("interview_error", flat=True)) == [TIMED_OUT, TIMED_OUT]


@pytest.mark.usefixtures("drafts")
def test_abandoned_unpaid_drafts_are_deleted_and_forgotten_by_the_factory(factory):
    delete_abandoned_drafts()

    assert sorted(Project.objects.values_list("id", flat=True)) == [project_id(3), project_id(4)]
    assert factory.calls == [ForgetConversationCall(ConversationId(project_id(1)))]


def test_expired_sessions_are_cleared(db, factory):
    expired, current = SessionStore(), SessionStore()
    for session in (expired, current):
        session["facilitator_project_id"] = str(project_id(1))
        session.save()
    Session.objects.filter(session_key=expired.session_key).update(expire_date=timezone.now() - timedelta(days=1))

    delete_abandoned_drafts()

    assert list(Session.objects.values_list("session_key", flat=True)) == [current.session_key]
