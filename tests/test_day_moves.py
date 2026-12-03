"""The day table books each message id once, on its earliest day.

That rule was declared only in the JSON (`day_attribution`), so a screen saying
"this day is short by N tokens" never stated whether N could have been booked
on a neighbouring day instead. These tests pin the measurement that answers it:
how many ids the corpus records on more than one day, and how many of their
records sit on a day later than the one the table books.

All fixtures are synthetic.
"""

import json

import quotamirror

WIDTH = 80


def cache_with(rows, messages=10):
    """rows: [(date, tokens)]"""
    return {
        "version": 5,
        "dailyActivity": [
            {"date": date, "messageCount": messages, "sessionCount": 1, "toolCallCount": 0}
            for date, _ in rows
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": {"claude-test": tokens}} for date, tokens in rows
        ],
    }


def usage_line(message_id, ts, input_tokens, model="claude-test"):
    return {
        "type": "assistant",
        "uuid": f"u-{message_id}-{ts}-{input_tokens}",
        "isSidechain": False,
        "timestamp": ts,
        "message": {
            "id": message_id,
            "model": model,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


def scan_of(tmp_path, files):
    """files: {name: [line, ...]}"""
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    for name, lines in files.items():
        (root / name).write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
        )
    return quotamirror.scan_usage(root)


def test_a_message_recorded_on_two_days_counts_its_later_day_records(tmp_path):
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 700),
                usage_line("m1", "2026-05-05T10:00:00Z", 300),
            ]
        },
    )
    moves = quotamirror._day_moves(scan)
    assert moves["multi_day_ids"] == 1
    assert moves["later_day_tokens"] == 300


def test_a_message_recorded_twice_on_one_day_moves_nothing(tmp_path):
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 700),
                usage_line("m1", "2026-05-04T11:00:00Z", 700),
            ]
        },
    )
    moves = quotamirror._day_moves(scan)
    assert moves["multi_day_ids"] == 0
    assert moves["later_day_tokens"] == 0


def test_a_message_recorded_in_two_files_on_one_day_is_counted_as_a_file_repeat(tmp_path):
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 700)],
            "b.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 700)],
        },
    )
    moves = quotamirror._day_moves(scan)
    assert moves["multi_file_ids"] == 1
    assert moves["multi_day_ids"] == 0
    assert moves["later_day_tokens"] == 0


def test_the_move_counts_stay_inside_the_days_the_caller_names(tmp_path):
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 700),
                usage_line("m1", "2026-05-05T10:00:00Z", 300),
            ],
            "b.jsonl": [
                usage_line("m2", "2026-06-01T10:00:00Z", 500),
                usage_line("m2", "2026-06-02T10:00:00Z", 400),
            ],
        },
    )
    moves = quotamirror._day_moves(scan, days={"2026-06-01", "2026-06-02"})
    assert moves["multi_day_ids"] == 1
    assert moves["later_day_tokens"] == 400


def two_day_scan(tmp_path):
    """m1 straddles both days; m2 keeps the later day in the merged day table."""
    return scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 700),
                usage_line("m1", "2026-05-05T10:00:00Z", 300),
                usage_line("m2", "2026-05-05T12:00:00Z", 400),
            ]
        },
    )


def test_the_quiet_payload_names_the_rule_and_what_it_moves(tmp_path):
    scan = two_day_scan(tmp_path)
    cache = cache_with([("2026-05-04", 700), ("2026-05-05", 1000)])
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    attribution = payload["arbitration"]["attribution"]
    assert attribution["rule"] == "earliest_recorded_day"
    assert attribution["multi_day_ids"] == 1
    assert attribution["later_day_tokens"] == 300
    assert attribution["hidden_days"] == 0
    assert attribution["verdict"] == "moves_measured"


def test_the_line_says_no_id_is_recorded_twice_when_that_is_true(tmp_path):
    scan = scan_of(
        tmp_path,
        {"a.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 700)]},
    )
    payload = quotamirror.quiet_days(cache_with([("2026-05-04", 700)]), scan, min_tokens=0)
    lines = quotamirror._attribution_lines(payload["arbitration"]["attribution"])
    text = " ".join(" ".join(lines).split())
    assert "no message id" in text
    assert "earliest_recorded_day" in text
    assert "%" not in text


def test_a_zero_inside_the_window_names_the_corpus_it_is_a_zero_of(tmp_path):
    # m1 straddles two days but the receipt bills only one of them, so nothing
    # is moved inside the compared days while the corpus still moves 300.
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 700),
                usage_line("m1", "2026-05-05T10:00:00Z", 300),
            ]
        },
    )
    cache = cache_with([("2026-05-04", 700)])
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    attribution = payload["arbitration"]["attribution"]
    assert attribution["multi_day_ids"] == 0
    assert attribution["corpus_multi_day_ids"] == 1
    text = " ".join(" ".join(quotamirror._attribution_lines(attribution)).split())
    assert "across the whole corpus" in text
    assert "300" in text
    assert "%" not in text


def test_a_share_is_printed_only_when_a_gap_can_be_its_denominator(tmp_path):
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 700),
                usage_line("m1", "2026-05-05T10:00:00Z", 300),
            ]
        },
    )
    cache = cache_with([("2026-05-04", 700), ("2026-05-05", 300)])
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    attribution = payload["arbitration"]["attribution"]
    assert attribution["short_gap"] == 0
    lines = quotamirror._attribution_lines(attribution)
    text = " ".join(" ".join(lines).split())
    assert "300" in text
    assert "%" not in text


def test_a_gap_free_corpus_gets_no_percentage_and_says_why():
    # A block with moved tokens but no gap: there is no denominator, so the
    # sentence replaces the percentage instead of dividing by nothing.
    block = {
        "available": True,
        "rule": "earliest_recorded_day",
        "multi_day_ids": 1,
        "later_day_tokens": 300,
        "short_gap": 0,
        "later_day_share": None,
        "hidden_days": 0,
        "hidden_tokens": 0,
    }
    text = " ".join(" ".join(quotamirror._attribution_lines(block)).split())
    assert "300" in text
    assert "%" not in text
    assert "no short-day gap" in text


def test_a_billed_day_holding_only_moved_records_is_counted_not_dropped(tmp_path):
    # Only m1 exists, so the merged day table ends on 2026-05-04 and the receipt
    # bills a later day whose records were booked on the earlier one. That day
    # cannot be compared with any transcript total, so it is counted.
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 700),
                usage_line("m1", "2026-05-05T10:00:00Z", 300),
            ]
        },
    )
    cache = cache_with([("2026-05-04", 700), ("2026-05-05", 300)])
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    attribution = payload["arbitration"]["attribution"]
    assert attribution["hidden_days"] == 1
    assert attribution["hidden_tokens"] == 300
    text = " ".join(" ".join(quotamirror._attribution_lines(attribution)).split())
    assert "no transcript total exists" in text


def test_the_share_names_the_gap_it_divides(tmp_path):
    scan = two_day_scan(tmp_path)
    # The receipt bills 1,000 on the later day while the merged table holds 400
    # there, so that day is short and the attribution line has a denominator.
    cache = cache_with([("2026-05-04", 700), ("2026-05-05", 1000)])
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    attribution = payload["arbitration"]["attribution"]
    assert attribution["short_gap"] == 600
    assert attribution["later_day_share"] == 0.5
    text = " ".join(" ".join(quotamirror._attribution_lines(attribution)).split())
    assert "short-day gap" in text
    assert "%" in text
    assert "600" in text


def test_the_line_fits_the_screen(tmp_path):
    scan = two_day_scan(tmp_path)
    cache = cache_with([("2026-05-04", 700), ("2026-05-05", 1000)])
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    lines = quotamirror._attribution_lines(payload["arbitration"]["attribution"])
    assert lines
    assert max(len(line) for line in lines) <= WIDTH
