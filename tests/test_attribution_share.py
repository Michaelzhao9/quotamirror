"""The ATTRIBUTION total gap may only be printed as a percentage of a real view.

`scan` prints one line for the whole receipt:

    per-day view 200,000 - per-model view 200,700 - gap -700 (-0.35% of the per-model view)

Two things were wrong with the parenthetical. It dropped the sign the gap
carries, so an excess in the day view and a shortfall printed the same positive
number; and it never said which of the two views was the divisor. When the
per-model view sums to 0 the share was computed as `0.0`, so `gap -900` printed
`(0.00%)` - a percentage of nothing, which is the shape r385 removed from the
per-model rows and left standing on this line.

Three facts, three fields: the absolute share (`gap_share`, unchanged for
existing readers), the signed one (`gap_share_signed`) and the view it divides
by (`gap_share_of`). No denominator, no percentage.

All fixtures are synthetic. No real user data is stored in this repository.
"""

from test_scan import build_cache, day, usage

import quotamirror


def _attribution_text(text):
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("ATTRIBUTION"))
    block = []
    for ln in lines[start + 1 :]:
        if not ln.strip():
            break
        block.append(ln)
    return " ".join(" ".join(block).split())


def _case(models, daily):
    cache = build_cache(
        models=models,
        daily=[day("2026-05-03", **daily)],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )
    return quotamirror.summarize(cache)


def test_the_share_names_the_view_it_divides_by():
    payload = _case({"m": usage(input_tokens=10)}, {"m": 9})

    assert payload["attribution"]["gap_share_of"] == "per-model view"

    text = _attribution_text(quotamirror.render_text(payload, source="fixture"))
    assert "10.00% of the per-model view" in text
    # The bare parenthetical is what the old line printed; it must be gone.
    assert "gap 1 (10.00%) " not in text


def test_a_shortfall_and_an_excess_cannot_print_the_same_share():
    short = _case({"m": usage(input_tokens=10)}, {"m": 9})
    excess = _case({"m": usage(input_tokens=10)}, {"m": 11})

    assert short["attribution"]["gap"] == 1
    assert excess["attribution"]["gap"] == -1
    assert short["attribution"]["gap_share_signed"] > 0
    assert excess["attribution"]["gap_share_signed"] < 0

    short_text = _attribution_text(quotamirror.render_text(short, source="fixture"))
    excess_text = _attribution_text(quotamirror.render_text(excess, source="fixture"))
    assert "+10.00% of the per-model view" in short_text
    assert "-10.00% of the per-model view" in excess_text


def test_a_per_model_view_holding_no_tokens_gets_no_percentage():
    payload = _case({"m": usage(input_tokens=0)}, {"other": 900})
    attribution = payload["attribution"]
    assert attribution["gap"] == -900
    assert attribution["model_total"] == 0

    # The old field carried 0.0 here, which reads as a measured share of none.
    assert attribution["gap_share"] is None
    assert attribution["gap_share_signed"] is None
    assert attribution["gap_share_of"] is None

    text = _attribution_text(quotamirror.render_text(payload, source="fixture"))
    assert "0.00%" not in text
    assert "no percentage" in text
    assert "per-model view holds no tokens" in text


def test_a_cancelling_gap_still_names_its_divisor():
    payload = _case({"a": usage(input_tokens=10), "b": usage(input_tokens=10)}, {"a": 5, "b": 15})
    attribution = payload["attribution"]
    assert attribution["gap"] == 0
    assert attribution["reconciled_models"] == 0

    text = _attribution_text(quotamirror.render_text(payload, source="fixture"))
    assert "0.00% of the per-model view" in text
    # Zero has no direction, so it must not be stamped with a plus sign.
    assert "+0.00%" not in text


def test_no_line_of_the_block_exceeds_eighty_columns():
    for models, daily in (
        ({"m": usage(input_tokens=10)}, {"m": 9}),
        ({"m": usage(input_tokens=10)}, {"m": 11}),
        ({"m": usage(input_tokens=0)}, {"other": 900}),
    ):
        text = quotamirror.render_text(_case(models, daily), source="fixture")
        assert max(len(ln) for ln in text.splitlines()) <= 80
