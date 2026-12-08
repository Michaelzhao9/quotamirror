"""The token-meter row: one day count, one sum, and the span each belongs to.

The row used to read `38 day(s) with a per-day total; 34,863,942,431 in the
window`. The count came from the whole receipt table and the sum from the
window, so the two numbers on one line had different spans: dividing the sum by
the count gave 917M a day on a machine whose window really held 1,341M a day.
That is the arithmetic this tool refuses everywhere else - two totals printed
side by side invite a subtraction - so the row has to say which days the sum is
over.

Three shapes are pinned here:

* the count is larger than the window's share: the row names the count with the
  receipt's own span and the sum with the number of days that hold it;
* every billed day lies in the window: the row keeps its short form, because
  there the two numbers do have one span;
* no billed day lies in the window: the row says so instead of printing a zero
  under a whole-file count.

All fixtures are synthetic.
"""

import json

import quotamirror


def cache_with(tokens, messages=10):
    days = sorted({date for date, _ in tokens})
    return {
        "version": 3,
        "dailyActivity": [
            {"date": date, "messageCount": messages, "sessionCount": 1, "toolCallCount": 0}
            for date in days
        ],
        "dailyModelTokensVersion": 3,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": {"claude-test": total}} for date, total in tokens
        ],
    }


def usage_line(message_id, ts, input_tokens=10):
    return {
        "type": "assistant",
        "uuid": f"u-{message_id}",
        "isSidechain": False,
        "timestamp": ts,
        "message": {
            "id": message_id,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


def corpus(tmp_path, days):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    for index, day in enumerate(days):
        (root / f"f{index}.jsonl").write_text(
            json.dumps(usage_line(f"m{index}", f"{day}T10:00:00Z")) + "\n",
            encoding="utf-8",
        )
    return root


def payload_of(cache, root, since=None):
    scan = quotamirror.scan_usage(root)
    return quotamirror.quiet_days(cache, scan, min_tokens=0, since=since)


def meter_lines(payload):
    """The meter row and its continuation lines, up to the next label."""
    lines = quotamirror.render_quiet(payload).splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("  token meter"))
    block = [lines[start]]
    for line in lines[start + 1:]:
        if not line.startswith("              "):
            break
        block.append(line)
    return block


def test_a_sum_whose_window_holds_fewer_days_than_the_table_says_which_days_it_covers(tmp_path):
    # Four billed days; the transcripts only reach the last two, so the window
    # holds two of them and the sum is over those two.
    cache = cache_with(
        [("2026-05-01", 1_000_000), ("2026-05-02", 1_000_000),
         ("2026-05-06", 2_000_000), ("2026-05-07", 2_000_000)]
    )
    root = corpus(tmp_path, ["2026-05-06", "2026-05-07"])
    payload = payload_of(cache, root)

    assert payload["receipt_token_days"] == 4
    assert payload["receipt_token_days_in_window"] == 2
    assert payload["receipt_tokens_in_window"] == 4_000_000

    screen = "\n".join(quotamirror.render_quiet(payload).splitlines()[:8])
    prose = " ".join(screen.split())

    assert "4 day(s) with a per-day total over 2026-05-01 .. 2026-05-07" in prose
    assert "(2 of them in the window); 4,000,000 over those 2" in prose
    # The count printed beside the sum is the one the sum divides by.
    assert "4 day(s) with a per-day total; 4,000,000 in the window" not in prose
    assert max(len(line) for line in quotamirror.render_quiet(payload).splitlines()) <= 80


def test_every_billed_day_inside_the_window_keeps_the_short_row(tmp_path):
    cache = cache_with([("2026-05-06", 2_000_000), ("2026-05-07", 2_000_000)])
    root = corpus(tmp_path, ["2026-05-06", "2026-05-07"])
    payload = payload_of(cache, root)

    assert payload["receipt_token_days"] == 2
    assert payload["receipt_token_days_in_window"] == 2

    rows = meter_lines(payload)
    assert rows == ["  token meter 2 day(s) with a per-day total; 4,000,000 in the window"]


def test_a_window_that_holds_no_billed_day_says_so_instead_of_printing_zero(tmp_path):
    cache = cache_with([("2026-05-01", 1_000_000), ("2026-05-02", 1_000_000)])
    root = corpus(tmp_path, ["2026-05-06", "2026-05-07"])
    payload = payload_of(cache, root, since="2026-05-06")

    assert payload["receipt_token_days"] == 2
    assert payload["receipt_token_days_in_window"] == 0

    prose = " ".join("\n".join(meter_lines(payload)).split())
    assert "2 day(s) with a per-day total over 2026-05-01 .. 2026-05-02" in prose
    assert "none of them lie in the window" in prose
    assert "0 in the window" not in prose
