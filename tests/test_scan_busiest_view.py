"""The busiest-day figure names the table it was read from, and a day alone
holding more than the lifetime total says so.

`scan` prints a lifetime TOTAL from `modelUsage` and a busiest day from
`dailyModelTokens`. The two views need not cover the same models: when the day
table names a model the per-model view does not carry, one day's figure can be
larger than the lifetime total printed directly above it, and the old line -
`busiest day D with N tokens` - named no view, so nothing on the screen said
which table the day was a share of.

All fixtures are synthetic. No real user data is stored in this repository.
"""

from test_scan import build_cache, day, usage

import quotamirror


def _screen(cache):
    return quotamirror.render_text(quotamirror.summarize(cache), source="fixture")


def _busiest_line(text):
    return next(ln for ln in text.splitlines() if "busiest day" in ln)


def _lines_below_busiest(text):
    """The lines after the busiest-day line, up to the end of the TOKENS block."""
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if "busiest day" in ln)
    block = []
    for ln in lines[start + 1 :]:
        if not ln.strip():
            break
        block.append(ln)
    return block


def test_busiest_day_names_the_day_table_it_was_read_from():
    cache = build_cache(
        models={"claude-a": usage(input_tokens=600)},
        daily=[
            day("2026-05-01", **{"claude-a": 100}),
            day("2026-05-02", **{"claude-a": 500}),
        ],
        activity=[{"date": "2026-05-02", "messageCount": 1}],
    )

    line = _busiest_line(_screen(cache))

    assert line.strip() == "busiest day 2026-05-02 with 500 tokens in the day table"
    assert not _lines_below_busiest(_screen(cache))


def test_a_day_alone_larger_than_the_lifetime_total_says_so():
    # The day table counts a model the per-model view has no row for, so the
    # single day holds 1,000 + 900 while the lifetime TOTAL above prints 1,000.
    cache = build_cache(
        models={"claude-a": usage(input_tokens=1000)},
        daily=[day("2026-05-03", **{"claude-a": 1000, "ghost-model": 900})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )
    text = _screen(cache)

    payload_total = quotamirror.summarize(cache)["tokens"]["total"]
    assert payload_total == 1000
    assert "busiest day 2026-05-03 with 1,900 tokens in the day table" in text

    below = " ".join(_lines_below_busiest(text))
    assert "more than the lifetime total above" in below
    assert "1,900" in below
    assert "1,000" in below
    assert "gap rows below name which" in below


def test_a_day_table_that_differs_without_any_day_exceeding_stays_quiet():
    # Two days, the ghost model's tokens split so no single day outruns 1,200.
    cache = build_cache(
        models={"claude-a": usage(input_tokens=1200)},
        daily=[
            day("2026-05-03", **{"claude-a": 600, "ghost-model": 100}),
            day("2026-05-04", **{"claude-a": 600, "ghost-model": 100}),
        ],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )
    text = _screen(cache)

    assert "busiest day" in text
    assert "more than the lifetime total above" not in text
    assert not _lines_below_busiest(text)


def test_a_receipt_with_no_per_model_row_still_names_the_view():
    # No modelUsage at all: the lifetime total is an absence, the day view is a
    # measurement, and the busiest day is still read from a table with a name.
    cache = build_cache(
        models={},
        daily=[day("2026-05-03", **{"claude-a": 400})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
    )
    text = _screen(cache)

    assert "busiest day 2026-05-03 with 400 tokens in the day table" in text
    assert "more than the lifetime total above" not in text


def _one_day_cache():
    return build_cache(
        models={"claude-a": usage(input_tokens=10)},
        daily=[day("2026-05-03", **{"claude-a": 10})],
        activity=[{"date": "2026-05-03", "messageCount": 1}],
        last="2026-05-03",
    )


def _flat(text):
    """Folding only moves whitespace, so a phrase is checked across the fold."""
    return " ".join(text.split())


def test_a_count_of_one_uses_the_tools_own_day_s_form():
    # The screen already says "38 day(s)", "3 day(s)", "1 day(s)": the plural is
    # dodged on purpose. Two places wrote a bare "days", so a count of one read
    # "1 days before today" and "token records 1 days" - a third convention that
    # misstates the count it stands beside.
    cache = _one_day_cache()

    text = _flat(
        quotamirror.render_text(
            quotamirror.summarize(cache, today="2026-05-04"), source="fixture"
        )
    )

    assert "(1 day(s) before today)" in text
    assert "activity 1 day(s)" in text
    assert "token records 1 day(s)" in text
    assert "1 days before today" not in text


def test_the_same_form_holds_for_a_count_above_one():
    cache = _one_day_cache()

    text = quotamirror.render_text(
        quotamirror.summarize(cache, today="2026-05-05"), source="fixture"
    )

    # One convention, not two: the same "day(s)" form at every count.
    assert "(2 day(s) before today)" in text
