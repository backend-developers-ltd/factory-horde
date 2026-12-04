"""The choices the wizard offers. Adding an entry here is all it takes to offer a new choice.

The codes are the values of the factory protocol's `experience_level` and `app_type` fields.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ExperienceLevel:
    code: str
    label: str
    tagline: str
    audience: str
    example_questions: tuple[str, ...]


@dataclass(frozen=True)
class AppType:
    code: str
    label: str
    description: str


EXPERIENCE_LEVELS = (
    ExperienceLevel(
        code="layman",
        label="Layman",
        tagline="I know what I want, not how it gets built. Plain words, please.",
        audience="Little or no technical experience · shop owner, office manager",
        example_questions=(
            "What should a visitor be able to do on your site?",
            "Do you have a logo or photos you'd like to use?",
            "Should people be able to contact you from the site?",
        ),
    ),
    ExperienceLevel(
        code="intermediate",
        label="Intermediate",
        tagline="I work with developers and know the basic terms.",
        audience="Some technical understanding · designer, product owner",
        example_questions=(
            "Which pages does the site need, and what goes on each?",
            "Should visitors be able to sign in, and what can they do then?",
            "Does it need to work with any tools you already use?",
        ),
    ),
    ExperienceLevel(
        code="expert",
        label="Expert",
        tagline="I build software myself. Be precise.",
        audience="Developers, engineers and other technical roles · engineer, technical lead",
        example_questions=(
            "Which data model and persistence do you expect?",
            "What are the authentication and authorization requirements?",
            "Are there constraints on the stack, hosting or deployment?",
        ),
    ),
)

APP_TYPES = (
    AppType(
        code="static_website",
        label="Static website",
        description=(
            "Pages that show information, such as your offer, opening hours or contact details. "
            "Everyone sees the same content, and there are no user accounts."
        ),
    ),
    AppType(
        code="full_stack_web_app",
        label="Full-stack web app",
        description=(
            "An application people use: they can sign in, fill in forms and save data, "
            "and it keeps that data for later, like a booking system or an internal tool."
        ),
    ),
)

EXPERIENCE_LEVEL_CODES = tuple(level.code for level in EXPERIENCE_LEVELS)
APP_TYPE_CODES = tuple(app_type.code for app_type in APP_TYPES)


def experience_level_label(code: str) -> str:
    return next(level.label for level in EXPERIENCE_LEVELS if level.code == code)


def app_type_label(code: str) -> str:
    return next(app_type.label for app_type in APP_TYPES if app_type.code == code)
