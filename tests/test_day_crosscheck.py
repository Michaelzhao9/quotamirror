"""Tests for `crosscheck_days`: does a cache day hold records or messages?

Synthetic repeated transcript writes make a cache day match the naive record
sum rather than the merged message total. The rule compares both views, and
only days above a token floor may decide the verdict so tiny days cannot
outvote the day carrying the measured quantity.
"""

import json
from pathlib import Path

import quotamirror


def day(total_tokens, naive_tokens=None):
    naive = total_tokens if naive_tokens is None else naive_tokens
    return {
        "total_tokens": total_tokens,
        "naive_tokens": naive,
        "duplicate_tokens": naive - total_tokens,
        "records": 1,
        "by_bucket": {"input_tokens": total_tokens},
        "by_model": {},
    }


def scan(days):
    return {
        "days": days,
        "files": [],
        "records": 0,
        "messages": 0,
        "naive_tokens": sum(d["naive_tokens"] for d in days.values()),
        "tokens": {},
        "unattributed_tokens": 0,
    }


def test_cache_day_that_matches_the_record_sum_is_named_as_such():
    cache = {"2026-10-09": 5_415_374_398}
    transcripts = scan({"2026-10-09": day(2_500_000_000, naive_tokens=5_415_374_398)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["verdict"] == "record_sum_confirmed"
    assert result["days"][0]["closer_to"] == "record_sum"
    assert result["days"][0]["cache"] == 5_415_374_398
    assert result["days"][0]["merged"] == 2_500_000_000
    assert result["days"][0]["naive"] == 5_415_374_398


def test_cache_day_that_matches_the_merged_total_is_not_called_a_record_sum():
    cache = {"2026-10-10": 2_500_000_000}
    transcripts = scan({"2026-10-10": day(2_500_000_000, naive_tokens=5_415_374_398)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["verdict"] == "merged_confirmed"
    assert result["days"][0]["closer_to"] == "merged"


def test_days_below_the_token_floor_do_not_decide_the_verdict():
    cache = {"2026-10-01": 999_999, "2026-10-09": 5_415_374_398}
    transcripts = scan(
        {
            "2026-10-01": day(1, naive_tokens=999_999),  # a record sum, but tiny
            "2026-10-09": day(2_500_000_000, naive_tokens=5_415_374_398),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["verdict"] == "record_sum_confirmed"
    assert result["days_compared"] == 1
    assert result["days_below_floor"] == 1


def test_no_transcript_scan_is_unavailable_not_zero():
    result = quotamirror.crosscheck_days({"2026-10-09": 10}, None)

    assert result["available"] is False
    assert result["verdict"] == "unavailable"
    assert result["reason"]


def test_a_day_present_in_one_source_only_is_counted_not_compared():
    cache = {"2026-10-09": 5_415_374_398}
    transcripts = scan({"2026-10-20": day(9_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["verdict"] == "no_overlap"
    assert result["days_compared"] == 0
    assert result["days_cache_only"] == 1
    assert result["days_transcript_only"] == 1


def test_worst_day_names_the_largest_duplicate_pile_not_the_largest_day():
    cache = {"2026-10-05": 1_000_000_000, "2026-10-09": 600_000_000}
    transcripts = scan(
        {
            "2026-10-05": day(990_000_000, naive_tokens=1_000_000_000),
            "2026-10-09": day(200_000_000, naive_tokens=600_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["worst_day"]["date"] == "2026-10-09"
    assert result["worst_day"]["duplicate_tokens"] == 400_000_000


def test_compare_payload_carries_the_crosscheck_when_transcripts_are_given(tmp_path):
    cache = {
        "dailyModelTokens": [
            {"date": "2026-10-09", "tokensByModel": {"claude-opus-4": 5_000_000_000}}
        ],
        "modelUsage": {"claude-opus-4": {"inputTokens": 5_000_000_000}},
    }
    cache_path = tmp_path / "stats-cache.json"
    cache_path.write_text(json.dumps(cache), encoding="utf-8")

    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    record = {
        "type": "assistant",
        "timestamp": "2026-10-09T10:00:00Z",
        "message": {
            "id": "msg_1",
            "model": "claude-opus-4",
            "usage": {"input_tokens": 2_500_000_000, "output_tokens": 0},
        },
    }
    line = json.dumps(record)
    # The same message written twice, as a streaming partial write does.
    (transcripts / "session.jsonl").write_text(line + "\n" + line + "\n", encoding="utf-8")

    payload = quotamirror.compare_harnesses(
        tmp_path / "no-codex", cache, claude_transcripts=transcripts
    )

    assert payload["claude_day_crosscheck"]["available"] is True
    assert payload["claude_day_crosscheck"]["verdict"] == "record_sum_confirmed"


def test_render_compare_says_the_crosscheck_was_not_measured_without_transcripts(tmp_path):
    cache = {
        "dailyModelTokens": [
            {"date": "2026-10-09", "tokensByModel": {"claude-opus-4": 5_000_000_000}}
        ],
        "modelUsage": {"claude-opus-4": {"inputTokens": 5_000_000_000}},
    }
    cache_path = tmp_path / "stats-cache.json"
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    payload = quotamirror.compare_harnesses(tmp_path / "no-codex", cache)
    text = quotamirror.render_compare(payload)

    assert "DAY CROSS-CHECK" in text
    assert "not measured" in text
    assert payload["claude_day_crosscheck"]["verdict"] == "unavailable"


def test_render_states_the_cache_over_merged_ratio_and_says_none_when_zero():
    cache = {"2026-10-09": 5_000_000_000}
    transcripts = scan({"2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    lines = []
    quotamirror._render_crosscheck(result, lines)
    text = "\n".join(lines)

    assert "2.000x" in text
    assert "none match the merged" in text


def test_a_neither_day_above_every_record_says_so():
    # cache bills 10x what the surviving records hold: records are missing, not repeated.
    cache = {"2026-10-10": 8_000_000_000}
    transcripts = scan({"2026-10-10": day(800_000_000, naive_tokens=800_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    row = result["days"][0]
    assert row["closer_to"] == "neither"
    assert row["neither_shape"] == "above_record_sum"


def test_a_neither_day_between_the_two_totals_says_so():
    cache = {"2026-10-11": 3_000_000_000}
    transcripts = scan({"2026-10-11": day(1_000_000_000, naive_tokens=5_000_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["days"][0]["closer_to"] == "neither"
    assert result["days"][0]["neither_shape"] == "between_totals"


def test_a_neither_day_below_the_merged_total_says_so():
    cache = {"2026-10-12": 1_000_000_000}
    transcripts = scan({"2026-10-12": day(4_000_000_000, naive_tokens=6_000_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["days"][0]["closer_to"] == "neither"
    assert result["days"][0]["neither_shape"] == "below_merged"


def test_a_matched_day_carries_no_neither_shape():
    cache = {"2026-10-09": 5_000_000_000}
    transcripts = scan({"2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["days"][0]["neither_shape"] is None


def _neither_mix():
    """One record-sum day, one merged-neither day, one between, one below."""
    cache = {
        "2026-10-09": 5_000_000_000,
        "2026-10-10": 8_000_000_000,
        "2026-10-11": 3_000_000_000,
        "2026-10-12": 1_000_000_000,
    }
    transcripts = scan(
        {
            "2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-10": day(800_000_000, naive_tokens=800_000_000),
            "2026-10-11": day(1_000_000_000, naive_tokens=5_000_000_000),
            "2026-10-12": day(4_000_000_000, naive_tokens=6_000_000_000),
        }
    )
    return cache, transcripts


def test_the_neither_days_are_counted_by_direction():
    cache, transcripts = _neither_mix()

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["days_matching_neither"] == 3
    assert result["neither_above_record_sum"] == 1
    assert result["neither_between_totals"] == 1
    assert result["neither_below_merged"] == 1
    assert result["neither_above_tokens"] == 8_000_000_000


def test_one_sentence_names_the_direction_of_the_neither_days():
    cache, transcripts = _neither_mix()

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    reason = result["reason"]
    assert "3 day(s) matching neither" in reason
    assert "1 bill more than every surviving record" in reason
    assert "1 sit between the two totals" in reason
    assert "1 bill below the deduped total" in reason


def test_when_every_neither_day_is_above_the_sentence_says_all():
    cache = {
        "2026-10-09": 5_000_000_000,
        "2026-10-10": 8_000_000_000,
    }
    transcripts = scan(
        {
            "2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-10": day(800_000_000, naive_tokens=800_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["verdict"] == "record_sum_confirmed"
    assert "the 1 day(s) matching neither all bill more than every surviving record" in result["reason"]


def test_no_sentence_about_neither_days_when_every_day_matches():
    cache = {"2026-10-09": 5_000_000_000}
    transcripts = scan({"2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["days_matching_neither"] == 0
    assert "neither" not in result["reason"]


def test_direction_counts_are_zero_and_tokens_null_free_when_nothing_matched_neither():
    cache = {"2026-10-09": 5_000_000_000}
    transcripts = scan({"2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000)})

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["neither_above_record_sum"] == 0
    assert result["neither_between_totals"] == 0
    assert result["neither_below_merged"] == 0
    assert result["neither_above_tokens"] == 0


def test_a_tie_where_no_day_matched_either_total_does_not_claim_a_split():
    # 2.5e9 and 5e9 are the two totals; the cache bills 7e9 and 1e9, so no day
    # is within tolerance of either one. "zero record sum, zero merged" is not a
    # tie between two shapes -- there is nothing to split.
    cache = {"2026-10-09": 7_000_000_000, "2026-10-10": 1_000_000_000}
    transcripts = scan(
        {
            "2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-10": day(4_000_000_000, naive_tokens=6_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["days_matching_neither"] == 2
    assert "split evenly" not in result["reason"]
    assert "no comparable day matched either total" in result["reason"]
    assert result["verdict"] not in ("record_sum_confirmed", "merged_confirmed")


def test_a_tie_names_the_direction_of_the_days_that_matched_neither():
    cache = {
        "2026-10-09": 5_000_000_000,  # record sum
        "2026-10-10": 2_500_000_000,  # merged
        "2026-10-11": 3_000_000_000,  # between the two totals
    }
    transcripts = scan(
        {
            "2026-10-09": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-10": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-11": day(1_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)

    assert result["verdict"] == "mixed"
    assert "1 day(s) matching neither" in result["reason"]
    assert "1 sit between the two totals" in result["reason"]
