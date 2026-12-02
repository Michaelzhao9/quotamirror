"""A gap row may only print a division when both sides were measured.

`scan` prints each unreconciled model as `daily of model_total (share)`. When the
per-model view has no row for a model the day table names, that denominator does
not exist: printing `900 of 0` states a ratio whose bottom is the absence of a
measurement, and the `gap -900` beside it then reads as a measured shortfall of
zero. The same happens when the per-model row exists but holds 0 tokens.

Both cases are measured here. `no per-model row` and `per-model row holds 0` are
different claims and get different words.

All fixtures are synthetic. No real user data is stored in this repository.
"""

from test_scan import build_cache, day, usage

import quotamirror


def _attribution_lines(text):
    """Only the ATTRIBUTION block: model names also appear in the TOKENS table."""
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("ATTRIBUTION"))
    block = []
    for ln in lines[start + 1 :]:
        if not ln.strip():
            break
        block.append(ln)
    return block


def _gap_line(text, model):
    return next(ln for ln in _attribution_lines(text) if model in ln)


def _ghost_attribution():
    cache = build_cache(
        models={"claude-a": usage(input_tokens=1000)},
        daily=[day("2026-05-03", **{"claude-a": 1000, "ghost-model": 900})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )
    return quotamirror.summarize(cache)["attribution"]


def test_a_model_with_no_per_model_row_is_not_printed_as_a_division():
    cache = build_cache(
        models={"claude-a": usage(input_tokens=1000)},
        daily=[day("2026-05-03", **{"claude-a": 1000, "ghost-model": 900})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )

    text = quotamirror.render_text(quotamirror.summarize(cache), source="fixture")

    line = _gap_line(text, "ghost-model")
    assert "900 of 0" not in line
    assert "no per-model row" in line
    assert "900 in the day view" in line


def test_json_says_which_side_of_the_gap_has_no_row():
    row = next(g for g in _ghost_attribution()["gaps"] if g["model"] == "ghost-model")

    assert row["model_rows"] == 0
    assert row["direction"] == "day_only"
    assert row["coverage"] is None


def test_a_per_model_row_holding_zero_is_not_a_denominator():
    cache = build_cache(
        models={"claude-a": usage(input_tokens=1000), "claude-z": usage(input_tokens=0)},
        daily=[day("2026-05-03", **{"claude-a": 1000, "claude-z": 900})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )

    payload = quotamirror.summarize(cache)
    row = next(g for g in payload["attribution"]["gaps"] if g["model"] == "claude-z")
    assert row["model_rows"] == 1
    assert row["direction"] == "day_only"
    assert row["coverage"] is None

    text = quotamirror.render_text(payload, source="fixture")
    line = _gap_line(text, "claude-z")
    assert "900 of 0" not in line
    assert "per-model row holds 0" in line


def test_a_measured_denominator_still_prints_the_share():
    cache = build_cache(
        models={"claude-a": usage(input_tokens=1000)},
        daily=[day("2026-05-03", **{"claude-a": 150})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )

    payload = quotamirror.summarize(cache)
    row = payload["attribution"]["gaps"][0]
    assert row["model_rows"] == 1
    assert row["direction"] == "both"

    text = quotamirror.render_text(payload, source="fixture")
    line = _gap_line(text, "claude-a")
    assert "150 of 1,000 (15.00%)" in line


def test_a_model_with_no_day_row_is_still_named_as_such():
    cache = build_cache(
        models={"claude-a": usage(input_tokens=1000), "claude-b": usage(input_tokens=300)},
        daily=[day("2026-05-03", **{"claude-a": 1000})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )

    payload = quotamirror.summarize(cache)
    row = next(g for g in payload["attribution"]["gaps"] if g["model"] == "claude-b")
    assert row["direction"] == "model_only"
    assert row["model_rows"] == 1

    text = quotamirror.render_text(payload, source="fixture")
    line = _gap_line(text, "claude-b")
    assert "no day row" in line
