from argparse import ArgumentParser

from django.core.management.base import BaseCommand

from facilitator.factory.testing import fake_runner


class Command(BaseCommand):
    help = "Run the fake factory runner for local development; see fake_runner.py for its scripted behaviour."

    def add_arguments(self, parser: ArgumentParser) -> None:
        fake_runner.add_arguments(parser)

    def handle(
        self,
        *args: object,
        host: str,
        port: int,
        reply_seconds: float,
        build_seconds: float,
        no_interview: bool,
        no_change: bool,
        **options: object,
    ) -> None:
        fake_runner.serve(
            host,
            port,
            reply_seconds=reply_seconds,
            build_seconds=build_seconds,
            no_interview=no_interview,
            no_change=no_change,
        )
