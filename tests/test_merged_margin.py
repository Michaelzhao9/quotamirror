"""The arbitration says how far the merged total landed from the band.

`record_sum_confirmed` used to print a bare count: "16 of 27 comparable day(s)
match the record sum and none match the merged total". A reader cannot tell a
day that missed the merged figure by a rounding error from one that missed it by
40 times the tolerance, so "merged never wins" reads as a rule that is broken
rather than as a measurement. Each comparable day now carries the distance it
sat outside the band, and the verdict names the smallest of them.

All fixtures are synthetic.
"""

import json

import quotamirror


def line(message_id, uuid, output_tokens=0, ts=None):
    return {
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
        **({"timestamp": ts} if ts is not None else {}),
    }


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


def two_days_merged_loses():
    """Day 1: one message written twice (merged 110, record sum 200, cache 200).

    Day 2: one single write (merged 10, record sum 10, cache 11 -- just outside
    the 2% band on both figures). merged wins nothing, so the verdict is
    record_sum_confirmed and the merged column never lands inside the band.
    """
    return [
        line("m1", "u1", output_tokens=100, ts="2026-05-01T09:00:00Z"),
        line("m1", "u1", output_tokens=100, ts="2026-05-01T09:00:01Z"),
        line("m2", "u2", output_tokens=10, ts="2026-05-02T09:00:00Z"),
    ]


def payload_for(tmp_path, day_totals):
    write_transcripts(tmp_path / "projects", two_days_merged_loses())
    cache = cache_with_day_totals(day_totals)
    return quotamirror.nested_audit(tmp_path / "projects", cache=cache, min_tokens=1)


def test_each_comparable_day_carries_how_far_the_merged_total_sat_outside_the_band(tmp_path):
    payload = payload_for(tmp_path, {"2026-05-01": 200, "2026-05-02": 11})

    rows = {row["date"]: row for row in payload["inflation"]["arbitration"]["days"]}

    # |200 - 100| / 100 = 1.0 -> 50.0 times a 2% band.
    assert rows["2026-05-01"]["merged_band_miss"] == 50.0
    # |11 - 10| / 10 = 0.10 -> 5.0 times the band.
    assert rows["2026-05-02"]["merged_band_miss"] == 5.0
    # The duplicate share each day carries beside it.
    assert rows["2026-05-01"]["duplicate_share"] == 0.5
    assert rows["2026-05-02"]["duplicate_share"] == 0.0


def test_the_arbitration_payload_names_the_closest_miss_and_its_day(tmp_path):
    payload = payload_for(tmp_path, {"2026-05-01": 200, "2026-05-02": 11})

    arbitration = payload["inflation"]["arbitration"]

    assert arbitration["verdict"] == "record_sum_confirmed"
    assert arbitration["days_matching_merged"] == 0
    assert arbitration["merged_band_miss_min"] == 5.0
    assert arbitration["merged_band_miss_day"] == "2026-05-02"
    assert arbitration["duplicate_share_min"] == 0.0
    # 50% on day 1, 0% on day 2.
    assert arbitration["duplicate_share_max"] == 0.5


def test_the_verdict_says_a_day_could_not_have_chosen_the_merged_total(tmp_path):
    """A bare "none match the merged total" is the sentence this replaces."""
    payload = payload_for(tmp_path, {"2026-05-01": 200, "2026-05-02": 11})

    text = quotamirror.render_nested(payload)
    collapsed = " ".join(text.split())

    assert "none match the merged total" in collapsed
    assert "the closest any comparable day came to the merged total was 5.0 times the 2% band" in collapsed


def test_a_day_that_did_match_the_merged_total_is_not_called_impossible(tmp_path):
    """When merged wins a day the clause must not claim no day could choose it.

    Day 1's cache figure is the merged total (110), not the record sum (200), so
    merged wins that day outright and the verdict is merged_confirmed.
    """
    payload = payload_for(tmp_path, {"2026-05-01": 100, "2026-05-02": 11})

    arbitration = payload["inflation"]["arbitration"]
    collapsed = " ".join(quotamirror.render_nested(payload).split())

    assert arbitration["days_matching_merged"] == 1
    assert arbitration["verdict"] == "merged_confirmed"
    assert "times the 2% band" not in collapsed


def test_a_day_with_no_merged_tokens_reports_no_distance_rather_than_zero(tmp_path):
    """Zero is a placeholder, not a distance: a 0-token merged day measures nothing."""
    payload = payload_for(tmp_path, {"2026-05-01": 200, "2026-05-02": 11})
    arbitration = payload["inflation"]["arbitration"]

    # Force the degenerate case through the same code path the renderer reads.
    arbitration["days"][0]["merged"] = 0
    arbitration["days"][0]["merged_band_miss"] = None
    text = quotamirror.render_nested(payload)
    assert isinstance(text, str)

    empty = quotamirror.crosscheck_days(
        {"2026-05-01": 200},
        {"days": {"2026-05-01": {"total_tokens": 0, "naive_tokens": 0}}},
        min_tokens=1,
    )
    row = empty["days"][0]
    assert row["merged"] == 0
    assert row["merged_band_miss"] is None
    assert row["duplicate_share"] is None
