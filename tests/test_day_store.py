"""Tests for keeping the comparable day rows on disk, and for what moved since.

A comparable-bill total with no per-day rows under it is a number that cannot be
audited after the fact: the next run prints a different total and nobody can say
whether the corpus changed, the floor moved a day out, or the same days were
counted differently. These tests pin the rows, their store, and the movement
decomposition that has to add up to the printed delta.

All fixtures are synthetic.
"""

import json
import stat

import quotamirror

# A corpus key is the first 12 hex characters of the resolved path digest.
CORPUS = "abc123abc123"


def line(message_id, uuid, output_tokens=0, ts=None):
    record = {
        "type": "assistant",
        "uuid": uuid,
        "isSidechain": False,
        "sessionId": "s1",
        "message": {
            "id": message_id,
            "role": "assistant",
            "content": [{"type": "text", "text": "hello"}],
            "usage": {
                "input_tokens": 0,
                "output_tokens": output_tokens,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }
    if ts is not None:
        record["timestamp"] = ts
    return record


def write_transcripts(root, lines):
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in lines), encoding="utf-8"
    )
    return root


def cache_with_day_totals(day_totals):
    return {
        "modelUsage": {"m": {"inputTokens": 5}},
        "dailyModelTokens": [
            {"date": day, "tokensByModel": {"m": tokens}}
            for day, tokens in sorted(day_totals.items())
        ],
        "dailyActivity": [],
    }


def table(rows, cache_only=(), transcript_only=(), below_floor=(), declared=None):
    """A day table shaped like the one `day_table_of` writes."""
    comparable = [
        {
            "date": date,
            "cache": cache,
            "merged": max(cache - 1, 0),
            "naive": cache,
            "closer_to": closer,
            "neither_shape": None,
        }
        for date, cache, closer in rows
    ]
    return {
        "kind": "day-table",
        "schema": 1,
        "floor": 1_000_000,
        "tolerance": 0.02,
        "comparable": comparable,
        "below_floor": list(below_floor),
        "cache_only": list(cache_only),
        "transcript_only": list(transcript_only),
        "comparable_cache_tokens": (
            sum(row["cache"] for row in comparable) if declared is None else declared
        ),
    }


def audit(tmp_path, day_totals, min_tokens=1, transcript_days=None):
    days = sorted(day_totals if transcript_days is None else transcript_days)
    write_transcripts(
        tmp_path,
        [
            line(
                f"m-{day}",
                f"u-{day}",
                output_tokens=day_totals.get(day, 5),
                ts=f"{day}T09:00:00Z",
            )
            for day in days
        ],
    )
    cache = cache_with_day_totals(day_totals)
    return quotamirror.nested_audit(tmp_path, cache=cache, min_tokens=min_tokens)


def test_the_day_table_keeps_the_comparable_rows_under_their_total(tmp_path):
    payload = audit(tmp_path, {"2026-05-01": 2_000_000, "2026-05-02": 3_000_000})

    document = quotamirror.day_table_of(payload)

    assert document["kind"] == "day-table"
    assert [row["date"] for row in document["comparable"]] == ["2026-05-01", "2026-05-02"]
    assert document["comparable"][0]["cache"] == 2_000_000
    assert document["comparable"][0]["closer_to"] in {"record_sum", "merged", "both", "neither"}
    arbitration = payload["inflation"]["arbitration"]
    assert document["comparable_cache_tokens"] == arbitration["cache_tokens"]
    assert document["floor"] == arbitration["min_tokens"]


def test_the_day_table_names_below_floor_and_one_sided_days_without_calling_them_shared(tmp_path):
    payload = audit(
        tmp_path,
        {"2026-05-01": 2_000_000, "2026-05-02": 5, "2026-05-03": 9_000_000},
        min_tokens=1_000_000,
        transcript_days=["2026-05-01", "2026-05-02"],
    )

    document = quotamirror.day_table_of(payload)

    assert document["below_floor"] == ["2026-05-02"]
    assert document["cache_only"] == ["2026-05-03"]
    assert document["transcript_only"] == []
    assert [row["date"] for row in document["comparable"]] == ["2026-05-01"]


def test_the_day_table_carries_no_paths_so_it_can_be_handed_around(tmp_path):
    payload = audit(tmp_path, {"2026-05-01": 2_000_000})
    payload["source"] = str(tmp_path)
    payload["cache_source"] = "/Users/someone/.claude/stats-cache.json"

    document = quotamirror.day_table_of(payload)

    text = json.dumps(document)
    assert str(tmp_path) not in text
    assert "/Users/" not in text
    assert "source" not in document


def test_a_stored_day_table_round_trips_and_is_private(tmp_path):
    document = table([("2026-05-01", 2_000_000, "record_sum")])
    store = tmp_path / "days"

    written = quotamirror.store_day_table(store, CORPUS, document, taken_at="2026-12-03T09:00:00Z")
    loaded, name, taken_at, skipped = quotamirror.load_day_table(store, CORPUS)

    assert written["kept"] == 1
    assert skipped == 0
    assert name == written["name"]
    assert taken_at == "2026-12-03T09:00:00Z"
    assert loaded["comparable"] == document["comparable"]
    mode = stat.S_IMODE((store / name).stat().st_mode)
    assert mode == 0o600


def test_an_unreadable_stored_table_is_skipped_and_the_older_one_is_used(tmp_path):
    store = tmp_path / "days"
    good = table([("2026-05-01", 2_000_000, "record_sum")])
    quotamirror.store_day_table(store, CORPUS, good, taken_at="2026-12-02T09:00:00Z")
    (store / f"days-{CORPUS}-20261203T090000Z.json").write_text("{not json", encoding="utf-8")

    loaded, _name, taken_at, skipped = quotamirror.load_day_table(store, CORPUS)

    assert skipped == 1
    assert taken_at == "2026-12-02T09:00:00Z"
    assert loaded["comparable_cache_tokens"] == 2_000_000


def test_the_store_keeps_only_the_newest_five_tables(tmp_path):
    store = tmp_path / "days"
    document = table([("2026-05-01", 2_000_000, "record_sum")])
    for day in range(1, 8):
        quotamirror.store_day_table(
            store, CORPUS, document, taken_at=f"2026-12-0{day}T09:00:00Z"
        )

    names = sorted(path.name for path in store.glob(f"days-{CORPUS}-*.json"))

    assert len(names) == 5
    assert names[0].startswith(f"days-{CORPUS}-20261203")


def test_a_day_that_left_the_comparison_is_named_with_the_tokens_it_carried():
    prior = table(
        [
            ("2026-05-01", 2_000_000, "record_sum"),
            ("2026-05-02", 3_000_000, "neither"),
            ("2026-05-03", 4_000_000, "record_sum"),
        ]
    )
    current = table(
        [("2026-05-01", 2_000_000, "record_sum"), ("2026-05-03", 4_000_000, "record_sum")],
        cache_only=["2026-05-02"],
    )

    movement = quotamirror.day_movement(prior, current)

    assert movement["available"] is True
    assert movement["delta_tokens"] == -3_000_000
    assert movement["left"] == [{"date": "2026-05-02", "tokens": 3_000_000, "now": "cache_only"}]
    assert movement["entered"] == []
    assert movement["reconciled"] is True
    assert movement["residual_tokens"] == 0


def test_entered_left_and_restated_add_up_to_the_printed_delta():
    prior = table(
        [("2026-05-01", 1_000_000, "record_sum"), ("2026-05-02", 2_000_000, "record_sum")]
    )
    current = table(
        [("2026-05-01", 1_500_000, "record_sum"), ("2026-05-03", 7_000_000, "neither")]
    )

    movement = quotamirror.day_movement(prior, current)

    assert movement["delta_tokens"] == 5_500_000
    assert movement["entered"] == [{"date": "2026-05-03", "tokens": 7_000_000, "was": "absent"}]
    assert movement["left"] == [{"date": "2026-05-02", "tokens": 2_000_000, "now": "absent"}]
    assert movement["restated"] == [
        {"date": "2026-05-01", "before": 1_000_000, "after": 1_500_000, "delta": 500_000}
    ]
    assert movement["reconciled"] is True


def test_a_prior_table_that_does_not_reproduce_its_own_total_is_flagged_not_papered_over():
    prior = table([("2026-05-01", 2_000_000, "record_sum")], declared=36_688_065_493)
    current = table([("2026-05-01", 2_000_000, "record_sum")])

    movement = quotamirror.day_movement(prior, current)

    assert movement["inconsistent_prior"] is True
    assert movement["prior_residual_tokens"] == 36_688_065_493 - 2_000_000
    # the stated total is what the move is measured against, so rows that do not
    # reproduce it cannot reconcile - the flag and the residual both say so
    assert movement["reconciled"] is False
    assert movement["residual_tokens"] == -36_686_065_493


def test_nested_prints_no_movement_line_when_no_store_was_given(tmp_path):
    payload = audit(tmp_path, {"2026-05-01": 2_000_000})

    text = quotamirror.render_nested(payload)

    assert "earlier day table" not in text
    assert all(len(one) <= 80 for one in text.splitlines())


def test_nested_prints_the_move_with_its_reason_and_no_line_over_80_columns(tmp_path):
    prior = table(
        [
            ("2026-05-01", 20_000_000, "record_sum"),
            ("2026-05-02", 18_463_087_709, "neither"),
        ]
    )
    current = table([("2026-05-01", 20_000_000, "record_sum")], cache_only=["2026-05-02"])
    payload = audit(tmp_path, {"2026-05-01": 20_000_000})
    payload["day_store"] = {
        "available": True,
        "name": f"days-{CORPUS}-20261203T090000Z.json",
        "taken_at": "2026-12-03T09:00:00Z",
        "movement": quotamirror.day_movement(prior, current),
    }

    text = quotamirror.render_nested(payload)

    assert "earlier day table" in text
    assert "18,463,087,709" in text
    assert "cache table" in text
    assert all(len(one) <= 80 for one in text.splitlines())


def test_a_symlinked_store_is_refused_rather_than_written_through(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)

    try:
        quotamirror.store_day_table(link, CORPUS, table([("2026-05-01", 1, "record_sum")]))
    except ValueError as exc:
        assert "symlink" in str(exc)
    else:
        raise AssertionError("a symlinked store was written through")


def test_two_cli_runs_say_what_moved_between_them(tmp_path, capsys):
    root = tmp_path / "projects"
    cache_path = tmp_path / "stats-cache.json"
    store = tmp_path / "days"
    write_transcripts(
        root,
        [
            line("m1", "u1", output_tokens=2_000_000, ts="2026-05-01T09:00:00Z"),
            line("m2", "u2", output_tokens=3_000_000, ts="2026-05-02T09:00:00Z"),
        ],
    )
    cache_path.write_text(
        json.dumps(cache_with_day_totals({"2026-05-01": 2_000_000, "2026-05-02": 3_000_000})),
        encoding="utf-8",
    )
    argv = [
        "nested",
        "--path",
        str(root),
        "--cache",
        str(cache_path),
        "--days-store",
        str(store),
        "--min-tokens",
        "1",
    ]

    assert quotamirror.main(argv) == 0
    first = capsys.readouterr().out
    assert "earlier day table" in first
    assert "no earlier day table is stored" in first
    assert "were stored as" in first
    assert "days-" in first

    assert quotamirror.main(argv) == 0
    second = capsys.readouterr().out
    assert "earlier day table" in second
    assert "no day entered, left or changed" in second

    (root / "a.jsonl").write_text(
        (root / "a.jsonl").read_text(encoding="utf-8")
        + json.dumps(line("m3", "u3", output_tokens=9_000_000, ts="2026-05-03T09:00:00Z"))
        + "\n",
        encoding="utf-8",
    )
    cache_path.write_text(
        json.dumps(
            cache_with_day_totals(
                {"2026-05-01": 2_000_000, "2026-05-02": 3_000_000, "2026-05-03": 9_000_000}
            )
        ),
        encoding="utf-8",
    )
    assert quotamirror.main(argv) == 0
    third = capsys.readouterr().out
    assert "1 entered carrying" in third
    assert "9,000,000" in third
    assert all(len(one) <= 80 for one in third.splitlines())


def test_a_run_that_compared_no_day_has_no_move_to_report(tmp_path):
    # A capped transcript read can leave the two windows disjoint: the
    # arbitration then holds zero comparable days. Two such tables agree about
    # nothing, and the tool used to print "moved +0 ... the two runs counted the
    # same days the same way" over an empty comparison.
    prior = table([])
    current = table([])

    movement = quotamirror.day_movement(prior, current)

    assert movement["verdict"] == "no_rows_compared"
    assert movement["rows_before"] == 0
    assert movement["rows_after"] == 0

    payload = audit(tmp_path, {"2026-05-01": 2_000_000})
    payload["day_store"] = {
        "available": True,
        "taken_at": "2026-12-04T15:06:04Z",
        "movement": movement,
    }
    text = quotamirror.render_nested(payload)

    flat = " ".join(text.split())
    assert "moved" not in text
    assert "same days the same way" not in text
    assert "this run compared no day at all" in flat
    assert all(len(one) <= 80 for one in text.splitlines())


def test_an_earlier_table_that_compared_nothing_does_not_make_this_run_a_move(tmp_path):
    # The stored table was written by a capped run whose window did not
    # intersect the receipt; calling the next run's rows "entered" would present
    # a change of scope as a change in the corpus.
    prior = table([])
    current = table([("2026-05-01", 2_000_000, "record_sum")])

    movement = quotamirror.day_movement(prior, current)

    assert movement["verdict"] == "no_prior_rows"
    assert movement["rows_before"] == 0
    assert movement["rows_after"] == 1

    payload = audit(tmp_path, {"2026-05-01": 2_000_000})
    payload["day_store"] = {
        "available": True,
        "taken_at": "2026-12-04T15:06:04Z",
        "movement": movement,
    }
    text = quotamirror.render_nested(payload)

    flat = " ".join(text.split())
    assert "entered" not in text
    assert "moved" not in text
    assert "the earlier table compared no day at all" in flat
    assert all(len(one) <= 80 for one in text.splitlines())


def test_a_real_comparison_still_reports_its_verdict():
    prior = table([("2026-05-01", 2_000_000, "record_sum")])
    same = table([("2026-05-01", 2_000_000, "record_sum")])
    later = table([("2026-05-01", 2_000_000, "record_sum"), ("2026-05-02", 5, "neither")])

    assert quotamirror.day_movement(prior, same)["verdict"] == "unchanged"
    assert quotamirror.day_movement(prior, later)["verdict"] == "moved"


def test_a_moved_token_floor_is_named_instead_of_blaming_the_corpus(tmp_path):
    # Real screen before this test: "25 day(s) left the comparison carrying
    # 16,392,735,289 (25 below the token floor)" with no word that the floor
    # itself moved 1,000,000 -> 3,000,000,000, so a rule change reads as a
    # corpus shrink.
    prior = table(
        [
            ("2026-05-01", 20_000_000, "record_sum"),
            ("2026-05-02", 18_000_000_000, "neither"),
        ]
    )
    current = table([("2026-05-01", 20_000_000, "record_sum")], below_floor=["2026-05-02"])
    current["floor"] = 3_000_000_000

    movement = quotamirror.day_movement(prior, current)

    assert movement["floor_before"] == 1_000_000
    assert movement["floor_after"] == 3_000_000_000
    assert movement["floor_changed"] is True

    payload = audit(tmp_path, {"2026-05-01": 20_000_000})
    payload["day_store"] = {
        "available": True,
        "taken_at": "2026-12-04T15:10:08Z",
        "movement": movement,
    }
    text = quotamirror.render_nested(payload)
    flat = " ".join(text.split())

    assert "1,000,000 then vs 3,000,000,000 now" in flat
    assert "change of rule" in flat
    assert all(len(one) <= 80 for one in text.splitlines())


def test_two_tables_at_the_same_floor_and_tolerance_say_nothing_about_them():
    prior = table([("2026-05-01", 2_000_000, "record_sum")])
    current = table([("2026-05-01", 2_000_000, "record_sum")])

    movement = quotamirror.day_movement(prior, current)

    assert movement["floor_changed"] is False
    assert movement["tolerance_changed"] is False
    lines = quotamirror._day_store_lines(
        {"available": True, "taken_at": "2026-12-04T15:10:08Z", "movement": movement}
    )
    flat = " ".join(" ".join(lines).split())
    assert "token floor" not in flat
    assert "tolerance" not in flat


def test_an_earlier_table_without_a_floor_is_reported_as_unknown_not_equal():
    prior = table([("2026-05-01", 2_000_000, "record_sum")])
    prior.pop("floor")
    current = table([("2026-05-01", 2_000_000, "record_sum")])

    movement = quotamirror.day_movement(prior, current)

    assert movement["floor_before"] is None
    assert movement["floor_changed"] is None

    lines = quotamirror._day_store_lines(
        {"available": True, "taken_at": "2026-12-04T15:10:08Z", "movement": movement}
    )
    flat = " ".join(" ".join(lines).split())
    assert "records no token floor" in flat
    assert "cannot be told" in flat
    assert all(len(one) <= 80 for one in lines)


def test_a_wider_tolerance_is_named_as_the_rule_behind_a_restatement():
    prior = table([("2026-05-01", 2_000_000, "record_sum")])
    current = table([("2026-05-01", 2_100_000, "record_sum")])
    current["tolerance"] = 0.05

    movement = quotamirror.day_movement(prior, current)

    assert movement["tolerance_changed"] is True
    assert movement["tolerance_before"] == 0.02
    assert movement["tolerance_after"] == 0.05

    lines = quotamirror._day_store_lines(
        {"available": True, "taken_at": "2026-12-04T15:10:08Z", "movement": movement}
    )
    flat = " ".join(" ".join(lines).split())
    assert "2% then vs 5% now" in flat
    assert all(len(one) <= 80 for one in lines)


def test_a_rule_change_with_the_same_rows_does_not_say_the_runs_agreed():
    # Identical rows under a different floor: the rows did not move, but the
    # tables are not the same measurement, so "the two runs counted the same
    # days the same way" would be the wrong summary.
    prior = table([("2026-05-01", 2_000_000, "record_sum")])
    current = table([("2026-05-01", 2_000_000, "record_sum")])
    current["floor"] = 3_000_000

    movement = quotamirror.day_movement(prior, current)

    assert movement["verdict"] == "unchanged"
    assert movement["floor_changed"] is True

    lines = quotamirror._day_store_lines(
        {"available": True, "taken_at": "2026-12-04T15:10:08Z", "movement": movement}
    )
    flat = " ".join(" ".join(lines).split())

    assert "same days the same way" not in flat
    assert "the rule named above is the only difference" in flat
    assert all(len(one) <= 80 for one in lines)
