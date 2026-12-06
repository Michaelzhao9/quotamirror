"""Tests for the meter check's per-message row.

The meter check divides the receipt's bill by the transcripts' deduped total and
prints the factor (on this machine, 1.9x-2.3x). A factor between two totals says
nothing about *where* the difference sits: the receipt may count more messages,
or the same number of larger ones, and the screen has never said which. Both
stores state a message count, so this row divides each side's tokens by its own
count and states the two factors beside the token factor.

The decomposition is only honest on days the receipt itself states a message
count for; days without one cannot supply a denominator and must be left out of
both sides rather than silently divided by the corpus's count.

All fixtures are synthetic.
"""

import json

import quotamirror


def cache_with_messages(rows):
    """rows: [(date, {model: tokens}, message_count)]"""
    activity = []
    for date, _models, count in rows:
        row = {"date": date, "sessionCount": 1, "toolCallCount": 0}
        if count is not None:
            row["messageCount"] = count
        activity.append(row)
    return {
        "version": 5,
        "dailyActivity": activity,
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": dict(models)} for date, models, _ in rows
        ],
    }


def usage_line(message_id, ts, input_tokens, model="claude-test"):
    return {
        "type": "assistant",
        "uuid": f"u-{message_id}",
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


def scan_of(tmp_path, lines):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    return quotamirror.scan_usage(root)


def messages_of(count, day="2026-05-04", tokens=100):
    """`count` distinct message ids on one day, each carrying `tokens`."""
    return [
        usage_line(f"{day}-m{index}", f"{day}T10:{index:02d}:00Z", tokens)
        for index in range(count)
    ]


def test_the_gap_is_attributed_to_the_message_count_when_each_message_costs_the_same(
    tmp_path,
):
    # 40 messages at 100 tokens each = 4,000 billed; the corpus holds 20 of them
    # at the same size. The 2.00x is entirely a difference in how many messages
    # each side counts, and the row has to say so instead of leaving the reader
    # to assume the tokens themselves are bigger.
    scan = scan_of(tmp_path, messages_of(20))
    payload = quotamirror.quiet_days(
        cache_with_messages([("2026-05-04", {"claude-test": 4_000}, 40)]),
        scan,
        min_tokens=0,
    )
    row = payload["arbitration"]["per_message"]
    assert row["available"] is True
    assert row["receipt_messages"] == 40
    assert row["transcript_messages"] == 20
    assert row["ratio_messages"] == 2.0
    assert row["ratio_tokens_per_message"] == 1.0
    assert row["verdict"] == "message_count"


def test_the_gap_is_attributed_to_message_size_when_both_sides_count_the_same_messages(
    tmp_path,
):
    # 20 messages on both sides, but each billed at 200 tokens against the
    # corpus's 100. Same count, twice the size: the opposite attribution.
    scan = scan_of(tmp_path, messages_of(20))
    payload = quotamirror.quiet_days(
        cache_with_messages([("2026-05-04", {"claude-test": 4_000}, 20)]),
        scan,
        min_tokens=0,
    )
    row = payload["arbitration"]["per_message"]
    assert row["ratio_messages"] == 1.0
    assert row["ratio_tokens_per_message"] == 2.0
    assert row["verdict"] == "message_size"


def test_a_day_without_a_message_count_is_left_out_of_both_sides(tmp_path):
    # Dividing the whole bill by only the counted days' messages would invent a
    # rate nobody wrote. The uncounted day is named, and neither side includes
    # its tokens.
    scan = scan_of(
        tmp_path,
        messages_of(10, day="2026-05-04") + messages_of(10, day="2026-05-05"),
    )
    payload = quotamirror.quiet_days(
        cache_with_messages(
            [
                ("2026-05-04", {"claude-test": 1_000}, 10),
                ("2026-05-05", {"claude-test": 9_000}, None),
            ]
        ),
        scan,
        min_tokens=0,
    )
    row = payload["arbitration"]["per_message"]
    assert row["days_without_message_count"] == 1
    assert row["days_decomposed"] == 1
    assert row["receipt_tokens"] == 1_000
    assert row["transcript_tokens"] == 1_000
    assert row["receipt_messages"] == 10


def test_the_row_states_the_token_factor_of_the_days_it_divides(tmp_path):
    # The factor printed above the row covers every deciding day; this row can
    # only divide the days that state a message count. When those differ, the
    # reader must not carry the top factor down to the row's own days, so the
    # subset's token factor is printed beside the two counts.
    scan = scan_of(
        tmp_path,
        messages_of(10, day="2026-05-04") + messages_of(10, day="2026-05-05"),
    )
    payload = quotamirror.quiet_days(
        cache_with_messages(
            [
                ("2026-05-04", {"claude-test": 1_000}, 10),
                ("2026-05-05", {"claude-test": 9_000}, None),
            ]
        ),
        scan,
        min_tokens=0,
    )
    row = payload["arbitration"]["per_message"]
    assert row["ratio_tokens"] == 1.0
    text = quotamirror.render_quiet(payload)
    flat = " ".join(text.split())
    assert "1 of 2 deciding day(s) divide" in flat
    assert "the factor above covers all of them" in flat
    assert "together 1.00x" in flat


def test_a_receipt_that_states_no_message_count_prints_no_rate(tmp_path):
    # No denominator on the receipt's side means no per-message figure at all -
    # an absent measurement, never a zero rate.
    scan = scan_of(tmp_path, messages_of(5))
    payload = quotamirror.quiet_days(
        cache_with_messages([("2026-05-04", {"claude-test": 500}, None)]),
        scan,
        min_tokens=0,
    )
    row = payload["arbitration"]["per_message"]
    assert row["available"] is False
    text = quotamirror.render_quiet(payload)
    assert "per message" not in text


def test_the_row_prints_both_counts_and_their_own_rates(tmp_path):
    scan = scan_of(tmp_path, messages_of(20))
    payload = quotamirror.quiet_days(
        cache_with_messages([("2026-05-04", {"claude-test": 4_000}, 40)]),
        scan,
        min_tokens=0,
    )
    text = quotamirror.render_quiet(payload)
    flat = " ".join(text.split())
    assert "\n    per message" in text
    assert "40 receipt vs 20 transcript message(s)" in flat
    assert "2.000x more messages" in flat
    assert "1.000x tokens each" in flat
    assert "in how many messages each side counts" in flat
    wide = [line for line in text.splitlines() if len(line) > 80]
    assert wide == []


def test_the_two_printed_factors_multiply_out_to_the_printed_factor(tmp_path):
    # The row sits directly under `receipt / deduped 2.00x`. Two 2-decimal
    # factors can multiply to a third decimal that is not the factor above
    # (11.44 x 0.79 reads as 9.04x against a printed 8.99x), which is the
    # adjacent-figures-disagree defect this screen keeps fixing. Three decimals
    # and the product printed from unrounded values keep the arithmetic
    # checkable on screen.
    scan = scan_of(tmp_path, messages_of(20))
    payload = quotamirror.quiet_days(
        cache_with_messages([("2026-05-04", {"claude-test": 4_000}, 40)]),
        scan,
        min_tokens=0,
    )
    text = quotamirror.render_quiet(payload)
    flat = " ".join(text.split())
    assert "per message" in flat
    assert "2.000x more messages" in flat
    assert "1.000x tokens each" in flat
    assert "together 2.00x" in flat
    ratio_line = next(line for line in text.splitlines() if "receipt / deduped" in line)
    assert ratio_line.strip().endswith("2.00x")


def test_the_day_table_counts_distinct_messages_not_writes(tmp_path):
    # A streamed response writes its usage twice; the day's message count must
    # be one, or the per-message rate would be divided by the writes.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 100),
            usage_line("m1", "2026-05-04T10:00:05Z", 100),
            usage_line("m2", "2026-05-04T11:00:00Z", 100),
        ],
    )
    day = scan["days"]["2026-05-04"]
    assert day["messages"] == 2
    assert day["records"] == 3
