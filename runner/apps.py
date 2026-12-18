"""Full-stack apps: their types and the customer's compose file."""

from pathlib import Path

# The customer's compose.yaml and services.yaml, which runs its services next to a factory.
FOLDER = Path(__file__).resolve().parent / "full_stack"
FULL_STACK = "full_stack_web_app"
APP_TYPES = ("static_website", FULL_STACK)


def compose(name: str) -> str:
    """The customer's compose.yaml for the app called name."""
    return f"name: {name}\n" + (FOLDER / "compose.yaml").read_text(encoding="utf-8")
