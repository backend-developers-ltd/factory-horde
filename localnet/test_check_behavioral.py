"""Visual grading of the bakery controls must discriminate the variants and repeat for one variant."""

import pytest

from localnet.check_behavioral import visual_agreement


def row(variant: int, *verdicts: str) -> tuple[int, dict[str, str]]:
    return variant, dict(zip(("render", "layout", "finish", "imagery"), verdicts, strict=True))


def test_visual_agreement_accepts_ordered_consistent_variants() -> None:
    visual_agreement(
        [
            row(0, "met", "met", "met", "met"),
            row(0, "met", "met", "met", "partial"),
            row(1, "partial", "partial", "unmet", "unmet"),
            row(1, "partial", "partial", "partial", "unmet"),
            row(2, "unmet", "unmet", "unmet", "unmet"),
        ]
    )


@pytest.mark.parametrize(
    "rows",
    [
        [
            row(0, "met", "met", "met", "met"),
            row(1, "met", "met", "met", "met"),
            row(2, "unmet", "unmet", "unmet", "unmet"),
        ],
        [
            row(0, "met", "met", "met", "met"),
            row(0, "met", "unmet", "met", "met"),
            row(1, "partial", "unmet", "unmet", "unmet"),
            row(2, "unmet", "unmet", "unmet", "unmet"),
        ],
        [
            row(0, "met", "met", "met", "met"),
            row(0, "met", "partial", "partial", "met"),
            row(1, "partial", "unmet", "unmet", "unmet"),
            row(2, "unmet", "unmet", "unmet", "unmet"),
        ],
    ],
    ids=["unordered", "two-tier-difference", "two-criteria-difference"],
)
def test_visual_agreement_rejects_disorder_and_disagreement(rows: list[tuple[int, dict[str, str]]]) -> None:
    with pytest.raises(RuntimeError, match="Visual"):
        visual_agreement(rows)
