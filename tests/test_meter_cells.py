"""Tests for the meter check's (day, model) cell axis.

The aggregate, per-day and per-model axes each take a sum across something:
every model, every day, or both. None of them partitions the bill. A day can
agree while one of its models is far short, and a model total can agree while
one of its days holds nothing - in both cases the rows disagree with no line
accounting for the difference.

The receipt's second day table names a model per day, so the finest unit the
receipt itself states is one cell: (day, model). This axis puts EVERY cell in
exactly one bucket - matched, short, over, no day, no model - so the buckets
sum to the receipt's own total and no token of the bill is left unaccounted.

Fixtures are synthetic; the corpus is written as real transcripts so the scan
decides what a cell holds.
"""

import json

import quotamirror


def cache_with_cells(rows, messages=10):
    """rows: [(date, {model: tokens})] -> a cache carrying dailyModelTokens."""
    return {
        "version": 5,
        "dailyActivity": [
            {"date": date, "messageCount": messages, "sessionCount": 1, "toolCallCount": 0}
            for date, _ in rows
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": dict(models)} for date, models in rows
        ],
    }


def usage_line(message_id, ts, input_tokens, model="claude-test", uuid=None):
    return {
        "type": "assistant",
        "uuid": uuid or f"u-{message_id}-{ts}",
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


def scan_of(tmp_path, lines, name="a.jsonl"):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    return quotamirror.scan_usage(root)


def test_scan_keeps_a_record_sum_per_day_and_model(tmp_path):
    # A streamed response writes the same message id more than once. The day
    # axis already keeps `naive_tokens` beside the deduped total; without the
    # same pair per model, a cell can only be compared with the deduped figure,
    # which is known not to be what the receipt's day table counts.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 100),
            usage_line("m1", "2026-05-04T10:00:01Z", 100),
        ],
    )
    day = scan["days"]["2026-05-04"]
    assert day["by_model"]["claude-test"]["total_tokens"] == 100
    assert day["model_record_tokens"]["claude-test"] == 200


def test_cell_partition_sums_to_the_receipt_total(tmp_path):
    # One cell matches the record sum, one is short. Every token of the bill
    # must land in exactly one bucket.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 400, model="claude-alpha"),
            usage_line("m2", "2026-05-05T10:00:00Z", 60, model="claude-alpha"),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells(
            [("2026-05-04", {"claude-alpha": 400}), ("2026-05-05", {"claude-alpha": 600})]
        ),
        scan,
        min_tokens=0,
    )
    cells = payload["arbitration"]["cells"]
    assert cells["available"] is True
    assert cells["receipt_tokens"] == 1_000
    assert sum(cells["tokens"].values()) == cells["receipt_tokens"]
    assert cells["tokens"]["matched"] == 400
    assert cells["tokens"]["short"] == 600
    assert cells["counts"]["matched"] == 1
    assert cells["counts"]["short"] == 1
    assert cells["cells"] == 2


def test_cell_counts_deduped_agreement_beside_the_record_sum(tmp_path):
    # A repeated write makes the record sum twice the deduped total. The
    # receipt matches the record sum; the by-model row above divides by the
    # deduped figure and will say nothing agrees. Both counts have to be on the
    # same line or the two rows read as a contradiction.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 500),
            usage_line("m1", "2026-05-04T10:00:01Z", 500),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells([("2026-05-04", {"claude-test": 1_000})]), scan, min_tokens=0
    )
    cells = payload["arbitration"]["cells"]
    assert cells["counts"]["matched"] == 1
    assert cells["matched_deduped"] == 0
    assert cells["basis"] == "record_sum"


def test_cell_separates_a_missing_day_from_a_missing_model(tmp_path):
    # "The transcripts hold nothing for this day" and "this day's transcripts
    # never name this model" are different findings: the first is a hole, the
    # second is a model the corpus does not attribute to that day.
    scan = scan_of(tmp_path, [usage_line("m1", "2026-05-04T10:00:00Z", 100)])
    payload = quotamirror.quiet_days(
        cache_with_cells(
            [
                ("2026-05-04", {"claude-other": 700}),
                ("2026-05-07", {"claude-test": 300}),
            ]
        ),
        scan,
        min_tokens=0,
    )
    cells = payload["arbitration"]["cells"]
    assert cells["counts"]["no_model"] == 1
    assert cells["counts"]["no_day"] == 1
    assert cells["tokens"]["no_model"] == 700
    assert cells["tokens"]["no_day"] == 300
    assert cells["verdict"] == "no_record_anywhere"


def test_a_cell_below_the_floor_is_counted_but_does_not_decide(tmp_path):
    # A 10-token cell that matches must not outvote a 1,000,000-token cell that
    # does not. It still belongs to the partition: dropping it would make the
    # buckets sum to less than the bill.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 10),
            usage_line("m2", "2026-05-05T10:00:00Z", 1_000),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells(
            [("2026-05-04", {"claude-test": 10}), ("2026-05-05", {"claude-test": 1_000_000})]
        ),
        scan,
        min_tokens=1_000,
    )
    cells = payload["arbitration"]["cells"]
    assert cells["below_floor_cells"] == 1
    assert cells["tokens"]["matched"] == 10
    assert cells["verdict"] == "no_cell_matches"
    assert cells["largest_short"][0]["day"] == "2026-05-05"


def test_cell_verdict_confirms_when_the_deciding_cells_match(tmp_path):
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 5_000, model="claude-alpha"),
            usage_line("m2", "2026-05-04T11:00:00Z", 5_000, model="claude-beta"),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells(
            [("2026-05-04", {"claude-alpha": 5_000, "claude-beta": 5_000})]
        ),
        scan,
        min_tokens=1_000,
    )
    cells = payload["arbitration"]["cells"]
    assert cells["verdict"] == "record_sum_confirmed"
    assert cells["shares"]["matched"] == 1.0


def test_quiet_row_states_the_partition_and_its_figures(tmp_path):
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 400, model="claude-alpha"),
            usage_line("m2", "2026-05-05T10:00:00Z", 60, model="claude-alpha"),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells(
            [("2026-05-04", {"claude-alpha": 400}), ("2026-05-05", {"claude-alpha": 600})]
        ),
        scan,
        min_tokens=0,
    )
    text = quotamirror.render_quiet(payload)
    assert "\n    by cell" in text
    assert "1 of 2 cell(s) match the record sum" in text
    assert "1,000" in text
    assert "largest short 2026-05-05 claude-alpha" in text
    wide = [line for line in text.splitlines() if len(line) > 80]
    assert wide == []


def test_a_cell_record_sum_follows_the_day_the_day_table_attributed(tmp_path):
    # The day axis attributes a message written twice to its earlier day, and
    # the day's record sum is the sum of its writes. A cell axis that counted
    # each write on the day it was written would print cells adding up to a
    # different total than the day they sit in - the two rows would then
    # disagree about the same corpus without either being wrong.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 100),
            usage_line("m1", "2026-05-05T09:00:00Z", 100),
        ],
    )
    day = scan["days"]["2026-05-04"]
    assert day["naive_tokens"] == 200
    assert sum(day["model_record_tokens"].values()) == day["naive_tokens"]
    assert "2026-05-05" not in scan["days"]
