"""Tests for the record-presence rate: is a short day short of records, or of tokens?

The meter block already says *how much* of the bill a day's records hold. It has
never said *what kind* of shortfall that is, and two very different findings read
the same on screen:

* the corpus holds every record the day produced, and each record covers fewer
  tokens than the receipt bills - a counting difference;
* the corpus holds only a few of the day's records, and each of those is an
  ordinary record - whole records are absent.

The receipt states its own message count per day, and the corpus counts records
per day, so the two can be put in one rate. Days whose token totals agree
exactly are the calibration: whatever that rate is on those days is the rate the
receipt's message table and the corpus produce for the same work. A short day
holding a fraction of that rate is missing records; a short day holding the same
rate is missing tokens the records themselves do not show.

All fixtures are synthetic.
"""

import json

import quotamirror


def row_of(text, label):
    """The row starting with `label`, with the lines it folded into joined back."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith(label):
            parts = [line.strip()]
            for following in lines[index + 1 :]:
                indent = len(following) - len(following.lstrip())
                if not following.strip() or indent < 8:
                    break
                parts.append(following.strip())
            return " ".join(parts)
    raise AssertionError(f"no row for {label!r} in:\n{text}")


def cache_of(rows):
    """rows: [(date, billed_tokens, message_count)]"""
    return {
        "version": 5,
        "dailyActivity": [
            {"date": date, "messageCount": messages, "sessionCount": 1, "toolCallCount": 0}
            for date, _, messages in rows
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": {"claude-test": billed}}
            for date, billed, _ in rows
        ],
    }


def usage_line(message_id, ts, tokens):
    return {
        "type": "assistant",
        "uuid": f"u-{message_id}",
        "isSidechain": False,
        "timestamp": ts,
        "message": {
            "id": message_id,
            "model": "claude-test",
            "usage": {
                "input_tokens": tokens,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


def scan_of(tmp_path, lines):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    return quotamirror.scan_usage(root)


def test_short_day_missing_records_reads_records_absent(tmp_path):
    # 2026-05-04 agrees exactly: two records, four billed messages, one record
    # per two messages. 2026-05-05 bills four times what one record holds and
    # states twenty messages, so it holds one record where twelve are expected.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000),
            usage_line("m2", "2026-05-04T10:00:01Z", 1_000_000),
            usage_line("m3", "2026-05-05T10:00:00Z", 1_000_000),
        ],
    )
    result = quotamirror.quiet_days(
        cache_of([("2026-05-04", 2_000_000, 4), ("2026-05-05", 4_000_000, 20)]),
        scan,
        min_tokens=0,
    )
    block = result["arbitration"]["record_presence"]
    assert block["verdict"] == "records_absent"
    assert block["exact_days"] == 1 and block["short_days"] == 1
    assert block["exact_rate"] == 0.5
    assert block["short_rate"] == 0.05
    text = quotamirror.render_quiet(result)
    row = row_of(text, "record rate")
    assert "1 of 20" in row or "0.05" in row
    assert "per billed message" in row
    assert "records_absent" in row


def test_short_day_with_the_same_record_rate_reads_records_present(tmp_path):
    # Both days hold two records for four billed messages. The second day's bill
    # is larger than its records say, but its record count is not short - so the
    # shortfall is in what the records carry, not in how many arrived.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000),
            usage_line("m2", "2026-05-04T10:00:01Z", 1_000_000),
            usage_line("m3", "2026-05-05T10:00:00Z", 1_000_000),
            usage_line("m4", "2026-05-05T10:00:01Z", 1_000_000),
        ],
    )
    result = quotamirror.quiet_days(
        cache_of([("2026-05-04", 2_000_000, 4), ("2026-05-05", 3_000_000, 4)]),
        scan,
        min_tokens=0,
    )
    block = result["arbitration"]["record_presence"]
    assert block["verdict"] == "records_present"
    assert block["exact_rate"] == block["short_rate"] == 0.5
    row = row_of(quotamirror.render_quiet(result), "record rate")
    assert "records_present" in row


def test_absent_day_is_counted_and_never_enters_a_rate(tmp_path):
    # A day the receipt bills with no record at all is an absence. Dividing zero
    # by its message count would print a rate of 0.00 and read as "a few
    # records"; it is counted on its own and kept out of both rates.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000),
            usage_line("m2", "2026-05-04T10:00:01Z", 1_000_000),
            usage_line("m3", "2026-05-05T10:00:00Z", 1_000_000),
        ],
    )
    result = quotamirror.quiet_days(
        cache_of(
            [
                ("2026-05-04", 2_000_000, 4),
                ("2026-05-05", 4_000_000, 20),
                ("2026-05-06", 2_000_000, 8),
            ]
        ),
        scan,
        min_tokens=0,
    )
    block = result["arbitration"]["record_presence"]
    assert block["absent_days"] == 1
    assert block["short_days"] == 1
    assert block["short_rate"] == 0.05


def test_day_without_a_message_count_is_not_read_as_zero(tmp_path):
    # The transcripts reach 2026-05-05 but the receipt's activity table has no
    # message count for it. A missing denominator is not a zero, so the short
    # rate is reported as unmeasured and the reason names the day.
    cache = cache_of([("2026-05-04", 2_000_000, 4)])
    cache["dailyModelTokens"].append(
        {"date": "2026-05-05", "tokensByModel": {"claude-test": 4_000_000}}
    )
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000),
            usage_line("m2", "2026-05-04T10:00:01Z", 1_000_000),
            usage_line("m3", "2026-05-05T10:00:00Z", 1_000_000),
        ],
    )
    result = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = result["arbitration"]["record_presence"]
    assert block["verdict"] == "not_measured"
    assert block["days_without_message_count"] == 1
    assert block["short_rate"] is None
    row = row_of(quotamirror.render_quiet(result), "record rate")
    assert "not measured" in row


def test_record_presence_row_stays_within_the_screen_width(tmp_path):
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 1_234_567_890),
            usage_line("m2", "2026-05-05T10:00:00Z", 987_654_321),
        ],
    )
    result = quotamirror.quiet_days(
        cache_of(
            [("2026-05-04", 2_469_135_780, 12_345), ("2026-05-05", 9_876_543_210, 67_890)]
        ),
        scan,
        min_tokens=0,
    )
    text = quotamirror.render_quiet(result)
    over = [line for line in text.splitlines() if len(line) > 80]
    assert not over, over
    assert "record rate" in text


def test_closing_reason_points_at_the_row_when_records_are_absent(tmp_path):
    # The meter check closes with "the remainder is not explained here". Once the
    # record rate is measured and reads `records_absent`, that sentence is false
    # about its own payload: the remainder is located on absent records. It may
    # still say the cause is unanswered, and it must, because it is.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000),
            usage_line("m2", "2026-05-04T10:00:01Z", 1_000_000),
            usage_line("m3", "2026-05-05T10:00:00Z", 1_000_000),
        ],
    )
    result = quotamirror.quiet_days(
        cache_of([("2026-05-04", 2_000_000, 4), ("2026-05-05", 4_000_000, 20)]),
        scan,
        min_tokens=0,
    )
    block = result["arbitration"]
    assert block["record_presence"]["verdict"] == "records_absent"
    assert "record rate row" in block["reason"]
    assert "is not answered here" in block["reason"]
