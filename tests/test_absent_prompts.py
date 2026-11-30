"""Tests for joining the settlement's absent days to the prompt history.

`settlement` prints `absent N day(s): X billed, no record at all`, and that
group is the largest block of unattributed spend on the screen. The capture
census already reads a second store that survives transcript cleanup, so the
question this join answers is narrow: for each absent day, did anyone type a
prompt that day? A day with a prompt and no record is a day the store lost; a
day with neither is a day nothing local shows work on - and a day outside the
history's span is not evidence either way.

Fixtures are synthetic: a settlement block and a capture block.
"""

import json
from pathlib import Path

import quotamirror


def absent_settlement(rows):
    """rows: [(day, billed)] -> a settlement block whose days are all absent."""
    days = [
        {
            "day": day,
            "state": "absent",
            "share": 0.0,
            "receipt_tool_calls": 10,
            "corpus_tool_calls": 0,
            "billed": billed,
            "record": 0,
            "gap": billed,
            "above_floor": True,
            "settled": False,
        }
        for day, billed in rows
    ]
    totals = {
        state: {"days": 0, "billed": 0, "record": 0, "gap": 0}
        for state in quotamirror.CAPTURE_STATES
    }
    counts = {state: 0 for state in quotamirror.CAPTURE_STATES}
    for row in days:
        group = totals["absent"]
        group["days"] += 1
        group["billed"] += row["billed"]
        group["gap"] += row["billed"]
        counts["absent"] += 1
    billed = sum(row["billed"] for row in days)
    return {
        "available": True,
        "verdict": "capture_settles_gap",
        "tolerance": 0.02,
        "min_tokens": 1000000,
        "days": days,
        "counts": counts,
        "totals": totals,
        "settled_days": 0,
        "contradicted": [],
        "days_below_floor": 0,
        "receipt_tokens": billed,
        "corpus_tokens": 0,
        "gap": billed,
        "gap_above_floor": billed,
        "biggest_gap": None,
        "reason": "test fixture",
    }


def capture_block(prompt_dates, window):
    return {
        "available": True,
        "verdict": "capture_holes",
        "prompt_dates": list(prompt_dates),
        "history_window": list(window) if window else None,
        "reason": "test fixture",
    }


def test_each_absent_day_is_classified_by_the_prompt_history():
    settlement = absent_settlement(
        [("2026-09-30", 700), ("2026-10-01", 500), ("2026-10-02", 300)]
    )
    join = quotamirror.absent_prompts(
        settlement, capture_block(["2026-10-01"], ("2026-10-01", "2026-10-02"))
    )

    assert join["available"] is True
    assert join["counts"] == {"prompted": 1, "unprompted": 1, "uncovered": 1}
    # Days stay in the order the settlement printed them.
    assert [row["prompt"] for row in join["days"]] == [
        "uncovered",
        "prompted",
        "unprompted",
    ]
    assert join["tokens"]["prompted"] == 500
    assert join["tokens"]["uncovered"] == 700
    assert join["history_window"] == ["2026-10-01", "2026-10-02"]


def test_a_join_without_a_history_says_which_side_is_missing():
    settlement = absent_settlement([("2026-10-01", 500)])
    join = quotamirror.absent_prompts(
        settlement,
        {"available": False, "reason": "~/.claude/history.jsonl is absent, so ..."},
    )

    assert join["available"] is False
    assert join["days"] == []
    assert "history.jsonl is absent" in join["reason"]


def test_a_settlement_with_no_absent_day_has_nothing_to_join():
    join = quotamirror.absent_prompts(
        absent_settlement([]), capture_block(["2026-10-01"], ("2026-10-01", "2026-10-02"))
    )

    assert join["available"] is False
    assert "no day" in join["reason"]


def test_a_capture_that_kept_no_day_list_refuses_to_classify():
    join = quotamirror.absent_prompts(
        absent_settlement([("2026-10-01", 500)]),
        {"available": True, "verdict": "capture_holes", "reason": "x"},
    )

    assert join["available"] is False
    assert "which day" in join["reason"]


def test_the_line_names_prompts_covered_and_uncovered_days():
    settlement = absent_settlement(
        [("2026-09-30", 700), ("2026-10-01", 500), ("2026-10-02", 300)]
    )
    join = quotamirror.absent_prompts(
        settlement, capture_block(["2026-10-01"], ("2026-10-01", "2026-10-02"))
    )

    line = quotamirror._absent_prompt_line(join)

    assert "1 hold a prompt typed that day" in line
    assert "1 hold none" in line
    assert "outside the history's span" in line


def record_day(day, billed=10):
    """A non-absent settlement row, so a fixture's day table has a real span."""
    return {
        "day": day,
        "state": "complete",
        "share": 0.0,
        "receipt_tool_calls": 5,
        "corpus_tool_calls": 5,
        "billed": billed,
        "record": billed,
        "gap": 0,
        "above_floor": True,
        "settled": True,
    }


def test_an_unprompted_day_reports_the_promptless_record_days_it_is_read_against():
    """A day with no prompt is not a day without work, and the corpus can say so.

    On the machine this was measured on, most days that hold a record hold no
    prompt, so the old clause ("nothing local shows work on it") asserted more
    than the store can witness. The join now carries the neighbouring count.
    """
    settlement = absent_settlement([("2026-10-02", 300)])
    for day in ("2026-10-03", "2026-10-04", "2026-10-05"):
        settlement["days"].append(record_day(day))
    capture = capture_block(["2026-10-01"], ("2026-10-01", "2026-10-02"))
    capture["record_dates"] = [
        "2026-10-01",
        "2026-10-03",
        "2026-10-04",
        "2026-10-05",
    ]

    join = quotamirror.absent_prompts(settlement, capture)
    line = quotamirror._absent_prompt_line(join)

    assert join["record_days"] == 4
    assert join["record_days_without_prompts"] == 3
    assert join["record_days_in_span"] == 3
    assert join["record_days_without_prompts_in_span"] == 3
    assert "nothing local shows work" not in line
    assert (
        "3 of the 3 day(s) holding a record in 2026-10-02..2026-10-05 hold no prompt"
        in line
    )
    assert "1 hold none" in line


def test_the_base_rate_is_counted_inside_the_receipt_span_it_answers_for():
    """The base rate must declare its own denominator span, not lean on README.

    Every absent day sits inside the receipt's own day table, while the record
    days the prompt history happens to hold can run wider than that table.
    Counting the base rate over the whole history answers a wider question than
    the sentence asks, so the figure is counted inside the receipt's span, that
    span is printed beside the numbers, and the wider count is labelled with
    the span it belongs to.
    """
    settlement = absent_settlement([("2026-10-04", 300)])
    for day in ("2026-10-01", "2026-10-02", "2026-10-03"):
        settlement["days"].append(record_day(day))
    capture = capture_block(["2026-10-01"], ("2026-09-01", "2026-10-31"))
    capture["record_dates"] = [
        "2026-09-02",
        "2026-09-03",
        "2026-10-01",
        "2026-10-02",
        "2026-10-03",
    ]

    join = quotamirror.absent_prompts(settlement, capture)
    line = quotamirror._absent_prompt_line(join)

    assert join["base_span"] == ["2026-10-01", "2026-10-04"]
    assert join["record_days_in_span"] == 3
    assert join["record_days_without_prompts_in_span"] == 2
    assert join["record_days"] == 5
    assert (
        "2 of the 3 day(s) holding a record in 2026-10-01..2026-10-04 hold no prompt"
        in line
    )
    assert "5 over the history's span 2026-09-01..2026-10-31" in line


def test_a_receipt_span_with_no_record_day_names_that_limit():
    """A base rate inside a zero-day span is not a rate; say so, then go wider."""
    settlement = absent_settlement([("2026-10-02", 300)])
    capture = capture_block(["2026-10-01"], ("2026-10-01", "2026-10-05"))
    capture["record_dates"] = ["2026-10-04", "2026-10-05"]

    join = quotamirror.absent_prompts(settlement, capture)
    line = quotamirror._absent_prompt_line(join)

    assert join["record_days_in_span"] == 0
    assert "no day inside the receipt's span 2026-10-02..2026-10-02 holds a record" in line
    assert (
        "2 of the 2 day(s) holding a record across the history's span "
        "2026-10-01..2026-10-05 hold no prompt" in line
    )


def test_a_capture_without_record_days_does_not_claim_the_base_rate():
    """An older payload carries no record days; the line must not invent them."""
    settlement = absent_settlement([("2026-10-02", 300)])
    join = quotamirror.absent_prompts(
        settlement, capture_block(["2026-10-01"], ("2026-10-01", "2026-10-02"))
    )

    line = quotamirror._absent_prompt_line(join)

    assert "nothing local shows work" not in line
    assert "not measured" in line
    assert "hold no prompt" not in line


def test_a_fully_covered_join_says_nothing_about_a_span():
    settlement = absent_settlement([("2026-10-01", 500), ("2026-10-02", 300)])
    join = quotamirror.absent_prompts(
        settlement, capture_block(["2026-10-01"], ("2026-10-01", "2026-10-02"))
    )

    line = quotamirror._absent_prompt_line(join)

    assert "span" not in line


def test_the_absent_group_row_carries_the_join_and_fits():
    settlement = absent_settlement(
        [("2026-09-30", 700), ("2026-10-01", 500), ("2026-10-02", 300)]
    )
    settlement["absent_prompts"] = quotamirror.absent_prompts(
        settlement, capture_block(["2026-10-01"], ("2026-10-01", "2026-10-02"))
    )

    lines = quotamirror._settlement_lines(settlement)

    assert any("hold a prompt typed that day" in line for line in lines)
    assert all(len(line) <= 80 for line in lines)


def test_no_join_key_means_no_join_line():
    settlement = absent_settlement([("2026-10-01", 500)])

    lines = quotamirror._settlement_lines(settlement)

    assert not any("hold a prompt" in line for line in lines)
    assert any("absent 1 day(s)" in line for line in lines)


def test_capture_keeps_the_prompt_days_and_the_unwitnessed_billed_days(tmp_path):
    projects = tmp_path / "projects"
    folder = Path(projects) / quotamirror.project_dir_name("/Users/dev/api")
    folder.mkdir(parents=True)
    with (folder / "2026-10-01.jsonl").open("w") as handle:
        for i in range(2):
            handle.write(
                json.dumps({"timestamp": f"2026-10-01T0{i}:00:00Z", "type": "user"})
                + "\n"
            )
    history = tmp_path / "history.jsonl"
    with history.open("w") as handle:
        for day in ("2026-10-03", "2026-10-14"):
            handle.write(
                json.dumps(
                    {
                        "display": "prompt",
                        "project": "/Users/dev/api",
                        "sessionId": day,
                        "timestamp": quotamirror.epoch_millis(day),
                    }
                )
                + "\n"
            )
    cache = {
        "version": 5,
        "lastComputedDate": "2026-10-16",
        "dailyActivity": [{"date": day, "messageCount": 1} for day in ("2026-10-01", "2026-10-03", "2026-10-14", "2026-10-16")],
        "dailyModelTokens": [
            {"date": day, "tokensByModel": {"m": 100}}
            for day in ("2026-10-01", "2026-10-03", "2026-10-14", "2026-10-16")
        ],
        "modelUsage": {},
    }

    block = quotamirror.capture_census(cache, projects, history)

    assert block["prompt_dates"] == ["2026-10-03", "2026-10-14"]
    assert block["history_window"] == ["2026-10-03", "2026-10-14"]
    assert block["no_record_billed_days"] == [
        "2026-10-03",
        "2026-10-14",
        "2026-10-16",
    ]


def test_capture_keeps_the_record_days_the_prompt_days_are_weighed_against(tmp_path):
    """The join needs the days that hold a record, not only the days that hold a prompt.

    Without them the census can say a day has no prompt but not how often a day
    with no prompt still holds a record - the count that stops "no prompt" from
    being read as "no work".
    """
    projects = tmp_path / "projects"
    folder = Path(projects) / quotamirror.project_dir_name("/Users/dev/api")
    folder.mkdir(parents=True)
    written = {"2026-10-01": 2, "2026-10-02": 1}
    for day, count in written.items():
        with (folder / f"{day}.jsonl").open("w") as handle:
            for i in range(count):
                handle.write(
                    json.dumps({"timestamp": f"{day}T0{i}:00:00Z", "type": "user"})
                    + "\n"
                )
    history = tmp_path / "history.jsonl"
    with history.open("w") as handle:
        handle.write(
            json.dumps(
                {
                    "display": "prompt",
                    "project": "/Users/dev/api",
                    "sessionId": "s1",
                    "timestamp": quotamirror.epoch_millis("2026-10-01"),
                }
            )
            + "\n"
        )
    cache = {
        "version": 5,
        "lastComputedDate": "2026-10-02",
        "dailyActivity": [
            {"date": day, "messageCount": 1} for day in ("2026-10-01", "2026-10-02")
        ],
        "dailyModelTokens": [],
        "modelUsage": {},
    }

    block = quotamirror.capture_census(cache, projects, history)

    assert block["record_dates"] == ["2026-10-01", "2026-10-02"]
