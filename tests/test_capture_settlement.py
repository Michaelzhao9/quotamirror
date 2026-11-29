"""Tests for the meter check's settlement axis: does the receipt count records?

Every axis so far divides the receipt's day table by something the corpus holds
and then argues about the quotient. The witness axis can only say a day is
"exact" when its record sum happens to match; the record-presence axis calibrates
a rate on those days because the receipt's `messageCount` is not a record count.

There is one counter both stores write as integers and this machine can compare
without a denominator: tool calls. On this corpus the corpus's as-written
tool_use count equals the receipt's `toolCallCount` exactly on 17 of 40 days -
so a day can be called CAPTURED, not merely "close", and the days where it is
captured are exactly the days the day table matches the record sum to the token.

That gives the shortfall a falsifier: if a day holds every tool call and its
bill still differs from the record sum, the receipt is not a count of written
records and the whole story collapses. This axis states that case instead of
assuming it never happens.

All fixtures are synthetic.
"""

import json

import quotamirror


def cache_with(rows, tools):
    """rows: [(date, tokens)]; tools: {date: receipt toolCallCount}."""
    return {
        "version": 5,
        "dailyActivity": [
            {
                "date": date,
                "messageCount": 100,
                "sessionCount": 1,
                "toolCallCount": tools.get(date, 0),
            }
            for date, _ in rows
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": {"claude-test": tokens}} for date, tokens in rows
        ],
    }


def usage_line(message_id, ts, input_tokens, tool_uses=0, model="claude-test"):
    """One assistant record; `tool_uses` embeds that many tool_use blocks."""
    content = [
        {"type": "tool_use", "id": f"toolu-{message_id}-{ts}-{index}", "name": "Read", "input": {}}
        for index in range(tool_uses)
    ]
    return {
        "type": "assistant",
        "uuid": f"u-{message_id}-{ts}",
        "isSidechain": False,
        "timestamp": ts,
        "message": {
            "id": message_id,
            "model": model,
            "content": content,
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


def settlement_of(tmp_path, lines, rows, tools):
    scan = scan_of(tmp_path, lines)
    payload = quotamirror.quiet_days(cache_with(rows, tools), scan, min_tokens=0)
    return payload["arbitration"]["settlement"]


def test_scan_counts_tool_calls_on_each_records_own_day(tmp_path):
    # A message written once before midnight and once after belongs to both
    # days, because the receipt's day table does the same thing.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T23:59:00Z", 100, tool_uses=2),
            usage_line("m2", "2026-05-05T00:01:00Z", 100, tool_uses=3),
        ],
    )
    assert scan["tools_by_day"]["2026-05-04"] == 2
    assert scan["tools_by_day"]["2026-05-05"] == 3
    assert scan["raw_tokens_by_day"]["2026-05-04"] == 100
    assert scan["raw_tokens_by_day"]["2026-05-05"] == 100


def test_scan_does_not_dedupe_tool_calls_because_the_receipt_counts_writes(tmp_path):
    # The same block written twice is two written records. Deduping here would
    # print a share of 1.0 on a day the receipt and the corpus both call 2, so
    # every complete day would read as partial.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 100, tool_uses=1),
            usage_line("m1", "2026-05-04T10:00:01Z", 100, tool_uses=1),
        ],
    )
    assert scan["tools_by_day"]["2026-05-04"] == 2
    # The token side keeps its own dedupe, and the two figures are different
    # measures: the day's record sum sees both writes.
    assert scan["days"]["2026-05-04"]["total_tokens"] == 100
    assert scan["raw_tokens_by_day"]["2026-05-04"] == 200


def test_complete_day_that_matches_is_settled(tmp_path):
    block = settlement_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 700, tool_uses=4),
            usage_line("m2", "2026-05-04T11:00:00Z", 300, tool_uses=6),
        ],
        [("2026-05-04", 1_000)],
        {"2026-05-04": 10},
    )
    assert block["available"] is True
    assert block["days"][0]["state"] == "complete"
    assert block["days"][0]["corpus_tool_calls"] == 10
    assert block["days"][0]["receipt_tool_calls"] == 10
    assert block["days"][0]["gap"] == 0
    assert block["settled_days"] == 1
    assert block["gap"] == 0
    assert block["verdict"] == "no_gap"


def test_complete_day_whose_bill_does_not_match_is_contradicted(tmp_path):
    # Every tool call is on disk and the bill is still 600 tokens heavier.
    # This is the case that would refute "the day table is a record sum", so it
    # must be stated, never folded into a short day.
    block = settlement_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 400, tool_uses=10)],
        [("2026-05-04", 1_000)],
        {"2026-05-04": 10},
    )
    assert block["days"][0]["state"] == "complete"
    assert block["days"][0]["gap"] == 600
    assert block["settled_days"] == 0
    assert [row["day"] for row in block["contradicted"]] == ["2026-05-04"]
    assert block["verdict"] == "capture_contradicted"


def test_partial_capture_is_not_called_complete(tmp_path):
    # Three of ten tool calls survive. The day is short for a nameable reason,
    # and the share is printed so "partial" is a measurement, not a guess.
    block = settlement_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 300, tool_uses=3)],
        [("2026-05-04", 1_000)],
        {"2026-05-04": 10},
    )
    row = block["days"][0]
    assert row["state"] == "partial"
    assert row["share"] == 0.3
    assert row["gap"] == 700
    assert block["totals"]["partial"]["days"] == 1
    assert block["totals"]["partial"]["billed"] == 1_000
    assert block["totals"]["partial"]["record"] == 300
    assert block["verdict"] == "no_complete_day"


def test_day_with_no_tool_call_in_the_corpus_is_absent_not_complete(tmp_path):
    # 0 == 0 would read as a perfect match. A day the corpus holds nothing of
    # is absent, and its whole bill is a gap.
    block = settlement_of(
        tmp_path,
        [usage_line("m1", "2026-05-05T10:00:00Z", 900, tool_uses=1)],
        [("2026-05-04", 1_000)],
        {"2026-05-04": 10},
    )
    row = block["days"][0]
    assert row["state"] == "absent"
    assert row["share"] == 0.0
    assert row["gap"] == 1_000
    assert block["counts"]["absent"] == 1
    assert block["counts"]["complete"] == 0


def test_day_without_a_receipt_tool_count_is_counted_not_voted(tmp_path):
    # The receipt makes no statement about tool calls, so the day cannot settle
    # anything. Its gap is still measured - both numbers exist - but it never
    # votes on whether capture explains the shortfall.
    block = settlement_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 1_000, tool_uses=5)],
        [("2026-05-04", 1_000)],
        {},
    )
    row = block["days"][0]
    assert row["state"] == "no_count"
    assert row["share"] is None
    assert row["gap"] == 0
    assert row["settled"] is False
    assert block["counts"]["no_count"] == 1
    assert block["verdict"] == "no_complete_day"
    assert "no day holds every tool call" in block["reason"]


def test_a_day_below_the_floor_is_named_when_one_exists(tmp_path):
    # The quiet screen must not mention a threshold nothing failed, so the
    # reason drops the words when every day clears it. The complement has to
    # hold too, or a dropped day loses the only explanation it had.
    scan = scan_of(tmp_path, [usage_line("m1", "2026-05-04T10:00:00Z", 500, tool_uses=2)])
    payload = quotamirror.quiet_days(
        cache_with([("2026-05-04", 500)], {"2026-05-04": 2}), scan, min_tokens=1_000
    )
    block = payload["arbitration"]["settlement"]
    assert block["days_below_floor"] == 1
    assert "no day above the floor holds every tool call" in block["reason"]


def test_corpus_holding_more_calls_than_the_receipt_is_over_not_complete(tmp_path):
    # The corpus cannot hold more written records than were written. If it
    # does, the two counters are not the same unit and the day must not be
    # used as evidence either way.
    block = settlement_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 1_000, tool_uses=12)],
        [("2026-05-04", 1_000)],
        {"2026-05-04": 10},
    )
    row = block["days"][0]
    assert row["state"] == "over"
    assert row["corpus_tool_calls"] == 12
    assert block["counts"]["complete"] == 0
    assert block["settled_days"] == 0
    assert block["verdict"] == "no_complete_day"


def test_settlement_groups_partition_the_bill(tmp_path):
    # Three days, three states. Every token of the receipt's day table must land
    # in exactly one group, so the groups can be added up by hand.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 500, tool_uses=10),
            usage_line("m2", "2026-05-05T10:00:00Z", 200, tool_uses=4),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with(
            [("2026-05-04", 500), ("2026-05-05", 800), ("2026-05-06", 300)],
            {"2026-05-04": 10, "2026-05-05": 10, "2026-05-06": 7},
        ),
        scan,
        min_tokens=0,
    )
    block = payload["arbitration"]["settlement"]
    assert block["receipt_tokens"] == 1_600
    assert sum(group["billed"] for group in block["totals"].values()) == 1_600
    assert block["totals"]["complete"]["days"] == 1
    assert block["totals"]["complete"]["gap"] == 0
    assert block["totals"]["partial"]["gap"] == 600
    assert block["totals"]["absent"]["gap"] == 300
    assert block["gap"] == 900


def test_settlement_line_names_both_groups_and_fits_the_screen(tmp_path):
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 500, tool_uses=10),
            usage_line("m2", "2026-05-05T10:00:00Z", 200, tool_uses=4),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with(
            [("2026-05-04", 500), ("2026-05-05", 800), ("2026-05-06", 300)],
            {"2026-05-04": 10, "2026-05-05": 10, "2026-05-06": 7},
        ),
        scan,
        min_tokens=0,
    )
    screen = quotamirror.render_quiet(payload)
    settlement_lines = [line for line in screen.splitlines() if "settlement" in line]
    assert settlement_lines, screen
    text = "\n".join(settlement_lines)
    assert "1 of 3 day(s)" in text
    assert "partial" in text
    assert "absent" in text
    assert max(len(line) for line in screen.splitlines()) <= 80


def test_a_complete_day_below_the_floor_is_counted_out_loud(tmp_path):
    # "1 of 2 settled" above "complete 2" is a discrepancy on two adjacent
    # lines. The day that holds every call but sits under the floor has to be
    # named, or the screen disagrees with itself one row apart.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 2_000, tool_uses=10),
            usage_line("m2", "2026-05-05T10:00:00Z", 500, tool_uses=4),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with(
            [("2026-05-04", 2_000), ("2026-05-05", 500)], {"2026-05-04": 10, "2026-05-05": 4}
        ),
        scan,
        min_tokens=1_000,
    )
    block = payload["arbitration"]["settlement"]
    assert block["counts"]["complete"] == 2
    assert block["settled_days"] == 1
    text = " ".join(
        line for line in quotamirror.render_quiet(payload).splitlines() if "settlement" in line
    )
    assert "1 of 2 day(s) settled" in text
    assert "1 complete day below the floor" in text


def test_settlement_without_transcripts_is_not_measured(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    payload = quotamirror.quiet_days(
        cache_with([("2026-05-04", 1_000)], {"2026-05-04": 10}),
        quotamirror.scan_usage(empty),
        min_tokens=0,
    )
    block = payload["arbitration"]["settlement"]
    assert block["available"] is False
    assert block["verdict"] == "not_measured"
    assert block["reason"]
    screen = quotamirror.render_quiet(payload)
    # No transcript was read, so there is no fraction of anything to state.
    # The day table's own total is still printed; the settlement row is not.
    assert "settlement" not in screen


def test_partial_days_state_call_coverage_beside_their_token_share(tmp_path):
    # "partial" carries two different losses: records that are missing and
    # tokens that are missing. If the two shares are not printed side by side,
    # the screen lets a reader assume calls and tokens went missing together.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 500, tool_uses=10),
            usage_line("m2", "2026-05-05T10:00:00Z", 200, tool_uses=4),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with(
            [("2026-05-04", 500), ("2026-05-05", 800)],
            {"2026-05-04": 10, "2026-05-05": 10},
        ),
        scan,
        min_tokens=0,
    )
    # The sentence wraps across the indent column, so the whole screen is joined
    # before the phrases are looked for.
    text = " ".join(quotamirror.render_quiet(payload).splitlines())
    text = " ".join(text.split())
    # 4 of 10 calls captured, 200 of 800 tokens recorded: the call loss is 60%
    # and the token loss is 75%, so the row must not present one as the other.
    assert "40.0% of the calls the receipt counted" in text
    assert "25.0% of their bill" in text


def test_a_corpus_with_no_partial_day_states_no_call_share(tmp_path):
    scan = scan_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 500, tool_uses=10)],
    )
    payload = quotamirror.quiet_days(
        cache_with([("2026-05-04", 500)], {"2026-05-04": 10}),
        scan,
        min_tokens=0,
    )
    text = " ".join(
        line for line in quotamirror.render_quiet(payload).splitlines() if "settlement" in line
    )
    assert "1 of 1 day(s) settled" in text
    assert "of the calls the receipt counted" not in text
