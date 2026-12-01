"""Tests for the same-day proximity test on a receipt cell no record names.

The cell axis puts every (day, model) cell the receipt states into one bucket.
The `no_model` bucket is the one that reads like an accusation: the records
reach that day, and not one of them names this model. Two very different facts
produce it:

* the spend is under a different name that day (a rename, a renamed model, a
  vendor relabelling), which leaves a quantity on that day with nobody to hold
  it; or
* the spend was never written to this corpus at all, and no name on that day
  holds anything near its size.

Before this axis the screen said only "no model", so a reader could not tell
one from the other, and a rename could be claimed from a bucket that never
measured one. The test is the one the name axis already uses: another name on
the SAME day holding the same quantity inside the tolerance band. A quantity
alone is a coincidence; only a name in the same family makes it a hypothesis.

Fixtures are synthetic; transcripts are written as real jsonl so the scan
decides what a day holds.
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


def proximity_of(payload):
    return payload["arbitration"]["cells"]["no_model_proximity"]


def test_a_same_family_name_holding_the_quantity_is_the_only_hypothesis(tmp_path):
    # The records reach 2026-05-04 and hold 1,000,000 under the next generation
    # of the same model. That is the one shape that makes "the same spend under
    # a different name" a hypothesis rather than a guess.
    scan = scan_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000, model="claude-fable-5-2")],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells([("2026-05-04", {"claude-fable-5-1": 1_000_000})]),
        scan,
        min_tokens=0,
    )
    cells = payload["arbitration"]["cells"]
    assert cells["counts"]["no_model"] == 1
    block = proximity_of(payload)
    assert block["available"] is True
    assert block["cells"] == 1
    assert block["tokens"] == 1_000_000
    assert block["with_candidate"] == 1
    assert block["with_family"] == 1
    assert block["single_family"] == 1
    assert block["verdict"] == "family_candidate"
    row = block["rows"][0]
    assert row["day"] == "2026-05-04"
    assert row["model"] == "claude-fable-5-1"
    assert row["candidates"] == ["claude-fable-5-2"]
    assert row["nearest"] == "claude-fable-5-2"
    assert row["nearest_ratio"] == 1.0


def test_a_near_quantity_under_another_family_is_only_a_coincidence(tmp_path):
    # Same quantity, wrong family: nothing in the name says this is the same
    # model, so the cell must not be promoted to a rename hypothesis.
    scan = scan_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000, model="claude-opus-5-5")],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells([("2026-05-04", {"claude-fable-5-1": 1_000_000})]),
        scan,
        min_tokens=0,
    )
    block = proximity_of(payload)
    assert block["with_candidate"] == 1
    assert block["with_family"] == 0
    assert block["single_family"] == 0
    assert block["verdict"] == "quantity_only"
    text = quotamirror.render_quiet(payload)
    assert "another family" in text or "no same-family name" in text


def test_two_same_family_names_in_the_band_name_no_hypothesis(tmp_path):
    # Two generations of the family both hold the quantity: the screen must not
    # pick the larger one, the same rule the name axis was fixed to obey.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T10:00:00Z", 1_000_000, model="claude-fable-5-2"),
            usage_line("m2", "2026-05-04T10:00:01Z", 1_000_000, model="claude-fable-5-3"),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells([("2026-05-04", {"claude-fable-5-1": 1_000_000})]),
        scan,
        min_tokens=0,
    )
    block = proximity_of(payload)
    assert block["with_family"] == 1
    assert block["single_family"] == 0
    assert block["verdict"] == "family_ambiguous"
    assert sorted(block["rows"][0]["candidates"]) == ["claude-fable-5-2", "claude-fable-5-3"]


def test_no_near_quantity_states_the_nearest_figure(tmp_path):
    # The corpus reaches the day and holds 1,000 tokens for another model while
    # the receipt bills 1,000,000. The nearest same-day figure has to be named
    # with its factor, so "no near quantity" is a measured statement.
    scan = scan_of(
        tmp_path,
        [usage_line("m1", "2026-05-04T10:00:00Z", 1_000, model="claude-opus-5-5")],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells([("2026-05-04", {"claude-fable-5-1": 1_000_000})]),
        scan,
        min_tokens=0,
    )
    block = proximity_of(payload)
    assert block["with_candidate"] == 0
    assert block["with_family"] == 0
    assert block["verdict"] == "no_candidate"
    assert block["rows"][0]["nearest"] == "claude-opus-5-5"
    # The ratio is the one this tool prints everywhere else: billed / written.
    # A record holding a thousandth of the bill reads 1000.0x, not 0.001x.
    assert block["rows"][0]["nearest_ratio"] == 1000.0
    text = quotamirror.render_quiet(payload)
    # The screen folds this row, so the sentence is checked with its whitespace
    # flattened rather than against one unwrapped line.
    flat = " ".join(text.split())
    assert "the closest any name came that day is claude-opus-5-5 at 1000.000x" in flat
    wide = [line for line in text.splitlines() if len(line) > 80]
    assert wide == []


def test_no_model_cells_leave_the_test_unavailable_with_a_reason(tmp_path):
    # Every cell matches, so there is no no-model cell and nothing to test. An
    # absence must be an absence, not a zero.
    scan = scan_of(
        tmp_path, [usage_line("m1", "2026-05-04T10:00:00Z", 400, model="claude-alpha")]
    )
    payload = quotamirror.quiet_days(
        cache_with_cells([("2026-05-04", {"claude-alpha": 400})]), scan, min_tokens=0
    )
    block = proximity_of(payload)
    assert block["available"] is False
    assert block["verdict"] == "not_measured"
    assert "no_model" in block["reason"] or "no cell" in block["reason"]
    text = quotamirror.render_quiet(payload)
    assert "by cell" in text
    assert "closest any name came" not in text


def test_a_cell_below_the_floor_is_counted_but_does_not_speak(tmp_path):
    # A 674k-token cell can match by accident. It is counted in the block and
    # named as non-voting, and the verdict is taken over the cells above the
    # floor only. The day itself is above the floor, so the meter check renders
    # and the row has somewhere to print.
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-05-04T09:00:00Z", 4_325_774, model="claude-alpha"),
            usage_line("m2", "2026-05-04T10:00:00Z", 674_226, model="claude-fable-5-2"),
        ],
    )
    payload = quotamirror.quiet_days(
        cache_with_cells(
            [("2026-05-04", {"claude-alpha": 4_325_774, "claude-fable-5-1": 674_226})]
        ),
        scan,
        min_tokens=1_000_000,
    )
    block = proximity_of(payload)
    assert block["cells"] == 1
    assert block["tokens"] == 674_226
    assert block["voting_cells"] == 0
    assert block["below_floor_cells"] == 1
    assert block["verdict"] == "all_below_floor"
    text = quotamirror.render_quiet(payload)
    assert "below the floor" in text
    wide = [line for line in text.splitlines() if len(line) > 80]
    assert wide == []
