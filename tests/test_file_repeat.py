"""Tests for the cross-file repeat axis: of the tokens the dedupe takes away,
how many are a message written into more than one transcript file?

`_replay_axis` answers a question about *days*: on a day whose record set is
demonstrably complete, the difference between the record sum and the deduped
total is the same message written again. That share needs a witnessed day, so it
is refused on a corpus that has none.

Resumed and compacted transcripts raise a different question, and it can be
answered on any corpus: the same message id written into two files. The dedupe
already books each id once, so this is not a total - it says *where* the repeats
sit. The two questions share a numerator but never a denominator, so this axis
keeps its own block and its own line.

All fixtures are synthetic.
"""

import json

import quotamirror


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
        "uuid": f"u-{message_id}-{ts}",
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


def scan_of_files(tmp_path, files):
    """files: {"a.jsonl": [line, ...], ...}"""
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    for name, lines in files.items():
        (root / name).write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
        )
    return quotamirror.scan_usage(root)


def test_a_message_written_into_two_files_is_counted_as_a_cross_file_repeat(tmp_path):
    scan = scan_of_files(
        tmp_path,
        {
            "a.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 1000)],
            "b.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 1000)],
        },
    )
    axis = quotamirror._file_repeat_axis(scan)
    assert axis["available"] is True
    assert axis["repeat_tokens"] == 1000
    assert axis["multi_file_ids"] == 1
    assert axis["multi_file_repeat_tokens"] == 1000
    assert axis["multi_file_share"] == 1.0
    assert axis["verdict"] == "repeat_measured"


def test_a_message_written_twice_in_one_file_is_not_a_cross_file_repeat(tmp_path):
    scan = scan_of_files(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 1000),
                usage_line("m1", "2026-05-04T10:00:01Z", 1000),
            ],
        },
    )
    axis = quotamirror._file_repeat_axis(scan)
    assert axis["repeat_tokens"] == 1000
    assert axis["multi_file_ids"] == 0
    assert axis["multi_file_repeat_tokens"] == 0
    assert axis["multi_file_share"] == 0.0
    assert axis["verdict"] == "no_multi_file_repeat"


def test_a_corpus_that_writes_nothing_twice_says_it_measured_that(tmp_path):
    scan = scan_of_files(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 1000),
                usage_line("m2", "2026-05-04T10:05:00Z", 400),
            ],
        },
    )
    axis = quotamirror._file_repeat_axis(scan)
    assert axis["repeat_tokens"] == 0
    assert axis["multi_file_share"] is None
    assert axis["verdict"] == "no_repeat_observed"


def test_only_the_repeat_of_the_cross_file_message_enters_the_share(tmp_path):
    # m1 repeats across two files (1,000 away); m2 repeats inside one file
    # (500 away). The share must divide by BOTH and count only m1.
    scan = scan_of_files(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 1000),
                usage_line("m2", "2026-05-04T11:00:00Z", 500),
                usage_line("m2", "2026-05-04T11:00:01Z", 500),
            ],
            "b.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 1000)],
        },
    )
    axis = quotamirror._file_repeat_axis(scan)
    assert axis["repeat_tokens"] == 1500
    assert axis["multi_file_repeat_tokens"] == 1000
    assert axis["multi_file_share"] == round(1000 / 1500, 4)


def test_no_scan_is_not_measured_rather_than_zero():
    axis = quotamirror._file_repeat_axis(None)
    assert axis["available"] is False
    assert axis["verdict"] == "not_measured"
    assert axis["reason"]


def test_the_quiet_payload_and_screen_carry_the_cross_file_line(tmp_path):
    scan = scan_of_files(
        tmp_path,
        {
            "a.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 1000)],
            "b.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 1000)],
        },
    )
    payload = quotamirror.quiet_days(cache_with([("2026-05-04", 1000)]), scan, min_tokens=0)
    block = payload["arbitration"]["file_repeat"]
    assert block["multi_file_repeat_tokens"] == 1000
    assert block["repeat_tokens"] == 1000
    text = quotamirror.render_quiet(payload)
    # The row wraps at 80 columns, so a phrase is matched over the whole screen
    # rather than inside one physical line.
    flat = " ".join(text.split())
    assert "repeat/files" in flat
    assert "more than one transcript file" in flat
    # The block this row sits in is scoped to the receipt window, and this
    # figure is not: the row has to say which corpus it is over, or a reader
    # compares it with the day-scoped repeat row above it.
    assert "in the whole corpus read" in flat
    assert "100.0%" in flat
    assert all(len(line) <= 80 for line in text.splitlines())


def test_a_repeat_inside_one_file_is_not_reported_as_a_second_file(tmp_path):
    scan = scan_of_files(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 1000),
                usage_line("m1", "2026-05-04T10:00:01Z", 1000),
            ],
        },
    )
    payload = quotamirror.quiet_days(cache_with([("2026-05-04", 1000)]), scan, min_tokens=0)
    text = quotamirror.render_quiet(payload)
    flat = " ".join(text.split())
    assert "repeat/files" in flat
    assert "inside a single file" in flat
    assert "in the whole corpus read" in flat
    assert "more than one transcript file (" not in flat
    assert all(len(line) <= 80 for line in text.splitlines())


def test_a_corpus_that_never_writes_twice_prints_a_measured_zero(tmp_path):
    scan = scan_of_files(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-04T10:00:00Z", 1000),
                usage_line("m2", "2026-05-04T10:05:00Z", 400),
            ],
        },
    )
    payload = quotamirror.quiet_days(cache_with([("2026-05-04", 1400)]), scan, min_tokens=0)
    text = quotamirror.render_quiet(payload)
    flat = " ".join(text.split())
    assert "repeat/files" in flat
    assert "no token is written twice" in flat
    assert all(len(line) <= 80 for line in text.splitlines())


def test_the_row_counts_repeats_outside_the_receipt_window(tmp_path):
    # The row's scope is the whole corpus read, not the days the receipt
    # bills: a repeat on a day the day table never mentions still prints,
    # because "where do the repeats sit" is a question about the files.
    scan = scan_of_files(
        tmp_path,
        {
            "old.jsonl": [usage_line("m0", "2026-04-01T09:00:00Z", 700)],
            "copy.jsonl": [usage_line("m0", "2026-04-01T09:00:00Z", 700)],
            "a.jsonl": [usage_line("m1", "2026-05-04T10:00:00Z", 1000)],
        },
    )
    payload = quotamirror.quiet_days(cache_with([("2026-05-04", 1000)]), scan, min_tokens=0)
    assert payload["arbitration"]["file_repeat"]["multi_file_repeat_tokens"] == 700
    flat = " ".join(quotamirror.render_quiet(payload).split())
    assert "repeat/files" in flat
    assert "700 of the 700 repeated token(s)" in flat
