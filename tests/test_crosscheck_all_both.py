"""Tests for the branch that fires when no day matched one total ALONE.

`crosscheck_days` used to reach its `no_match` sentence whenever neither
`record_sum_days` nor `merged_days` was above zero - including the case where
every comparable day sat inside BOTH tolerance bands. A fresh installation has
no repeated writes, so merged == record sum == cache on every day: the screen
then printed "no comparable day matched either total (0 matching neither out of
2 compared)" directly under three identical totals, which is a false sentence
about a corpus that matched both totals everywhere.

These tests pin the two situations apart: every day in both bands, and a mix of
both/no-day, while the sentence the branch was written for stays byte-identical.
"""

from test_crosscheck_both import collapsed, day, scan

import quotamirror


def test_all_days_in_both_bands_is_not_reported_as_no_match():
    # A first week with nothing written twice: the two transcript figures are
    # the same number, so no day can prefer one of them.
    cache = {"2026-10-01": 5_000_000_000, "2026-10-02": 4_000_000_000}
    transcripts = scan(
        {
            "2026-10-01": day(5_000_000_000),
            "2026-10-02": day(4_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    text = collapsed(result["reason"])

    assert result["days_matching_both"] == 2
    assert result["verdict"] == "both_totals_confirmed"
    assert "no comparable day matched either total" not in text
    assert "every one of 2 comparable day(s) matches both the record sum and the merged total" in text
    # The figure that shows WHY they cannot be told apart, with its own span.
    assert "largest duplicate share on a comparable day is 0%" in text


def test_both_days_and_neither_days_are_both_counted():
    cache = {
        "2026-10-01": 5_000_000_000,  # inside both bands
        "2026-10-02": 4_000_000_000,  # inside both bands
        "2026-10-03": 1_000_000_000,  # neither
    }
    transcripts = scan(
        {
            "2026-10-01": day(5_000_000_000),
            "2026-10-02": day(4_000_000_000),
            "2026-10-03": day(2_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    text = collapsed(result["reason"])

    assert result["days_matching_both"] == 2
    assert result["days_matching_neither"] == 1
    assert result["verdict"] == "no_single_total"
    assert "no comparable day matched either total" not in text
    assert "2 match both totals" in text
    assert "1 match neither (3 = 3)" in text


def test_the_branch_that_was_written_for_no_match_keeps_its_wording():
    cache = {"2026-10-01": 1_000_000_000, "2026-10-02": 1_000_000_000}
    transcripts = scan(
        {
            "2026-10-01": day(2_000_000_000, naive_tokens=5_000_000_000),
            "2026-10-02": day(2_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    text = collapsed(result["reason"])

    assert result["days_matching_both"] == 0
    assert result["verdict"] == "no_match"
    assert text.startswith(
        "no comparable day matched either total (2 matching neither out of 2 compared), "
        "so neither shape is supported by a day"
    )


def test_the_rendered_verdict_line_carries_the_new_word():
    cache = {"2026-10-01": 5_000_000_000}
    transcripts = scan({"2026-10-01": day(5_000_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    lines = []
    quotamirror._render_crosscheck(result, lines)
    verdict_lines = [line for line in lines if line.strip().startswith("verdict:")]

    assert len(verdict_lines) == 1
    assert "both_totals_confirmed" in verdict_lines[0]
