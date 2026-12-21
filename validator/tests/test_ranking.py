"""Head-to-head points of the round's top group."""

from uuid import uuid4

from nexus.v1 import Hotkey

from validator.ranking import Comparison, looks_part, number_part, rank
from validator.weighing import tie_break

A, B, C, D = (Hotkey("5" + letter * 47) for letter in "abcd")


def test_looks_in_both_orders_and_close_speeds_give_85_and_15() -> None:
    parts = {"looks": looks_part(A, [A, A]), "speed": number_part(100.0, 109.0)}
    ranked = rank({A: 1.0, B: 1.0}, uuid4(), [Comparison(A, B, {k: v for k, v in parts.items() if v is not None})])
    assert [(m.miner_hotkey, m.points) for m in ranked] == [
        (A, {"total": 85.0, "looks": 70.0, "speed": 15.0}),
        (B, {"total": 15.0, "looks": 0.0, "speed": 15.0}),
    ]


def test_equal_points_fall_to_solo_score_then_hash_and_the_rest_are_not_compared() -> None:
    round_id = uuid4()
    split = {"looks": looks_part(A, [A, B]), "speed": 0.5}
    pairs = [Comparison(A, B, split), Comparison(A, C, split), Comparison(B, C, split)]
    ranked = rank({A: 0.9, B: 0.8, C: 0.8, D: 0.79}, round_id, pairs)
    assert [m.miner_hotkey for m in ranked] == [A, *sorted([B, C], key=lambda key: tie_break(round_id, key))]
    assert all(m.points["total"] == 50.0 for m in ranked)
