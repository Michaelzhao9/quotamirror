"""Tests for the fourth bucket: a day that sits inside BOTH tolerance bands.

`crosscheck_days` classifies every comparable day as record_sum, merged, both or
neither, but only three of those four words were ever counted. A day inside both
bands was counted in no column, so the numbers on the line did not add up to the
days compared, and a verdict could print "none match the merged total" on a run
where one day did. These tests pin the fourth bucket and the sentences it
repairs; the older shorter sentence must survive untouched when no such day
exists.
"""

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


def collapsed(text):
    return " ".join(text.split())


def test_a_day_inside_both_bands_is_counted_and_is_not_printed_as_none():
    cache = {
        "2026-10-01": 5_000_000_000,  # record sum only
        "2026-10-02": 5_000_000_000,  # inside both bands
        "2026-10-03": 1_000_000_000,  # neither
    }
    transcripts = scan(
        {
            "2026-10-01": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-02": day(5_000_000_000, naive_tokens=5_000_000_000),
            "2026-10-03": day(2_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    text = collapsed(result["reason"])

    assert result["verdict"] == "record_sum_confirmed"
    assert result["days_matching_both"] == 1
    # The day inside the merged band is not a vote for the merged shape alone,
    # so the verdict must not move.
    assert result["days_matching_merged"] == 0
    assert "none match the merged total" not in text
    assert "1 match both totals" in text
    assert "match the record sum alone" in text


def test_the_four_buckets_add_up_to_the_days_compared_under_a_record_sum_verdict():
    cache = {
        "2026-10-01": 5_000_000_000,
        "2026-10-02": 5_000_000_000,
        "2026-10-03": 1_000_000_000,
    }
    transcripts = scan(
        {
            "2026-10-01": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-02": day(5_000_000_000, naive_tokens=5_000_000_000),
            "2026-10-03": day(2_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    total = (
        result["days_matching_record_sum"]
        + result["days_matching_merged"]
        + result["days_matching_both"]
        + result["days_matching_neither"]
    )

    assert total == result["days_compared"] == 3
    assert f"{total} = {result['days_compared']}" in collapsed(result["reason"])


def test_a_tied_verdict_names_the_both_bucket_and_still_adds_up():
    cache = {
        "2026-10-01": 5_000_000_000,  # record sum
        "2026-10-02": 2_500_000_000,  # merged
        "2026-10-03": 5_000_000_000,  # inside both bands
    }
    transcripts = scan(
        {
            "2026-10-01": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-02": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-03": day(5_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    text = collapsed(result["reason"])

    assert result["verdict"] == "mixed"
    assert result["days_matching_both"] == 1
    assert "1 match both totals" in text
    assert "3 = 3" in text


def test_a_merged_verdict_does_not_say_none_match_the_record_sum():
    cache = {
        "2026-10-01": 2_500_000_000,  # merged only
        "2026-10-02": 5_000_000_000,  # inside both bands
    }
    transcripts = scan(
        {
            "2026-10-01": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-02": day(5_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    text = collapsed(result["reason"])

    assert result["verdict"] == "merged_confirmed"
    assert "none match the record sum" not in text
    assert "match the merged total alone" in text
    assert "1 match both totals" in text


def test_without_a_both_band_day_the_older_sentence_is_unchanged():
    cache = {
        "2026-10-01": 5_000_000_000,
        "2026-10-02": 1_000_000_000,
    }
    transcripts = scan(
        {
            "2026-10-01": day(2_500_000_000, naive_tokens=5_000_000_000),
            "2026-10-02": day(2_000_000_000, naive_tokens=5_000_000_000),
        }
    )

    result = quotamirror.crosscheck_days(cache, transcripts, min_tokens=1_000_000)
    text = collapsed(result["reason"])

    assert result["days_matching_both"] == 0
    assert "1 of 2 comparable day(s) match the record sum and none match the merged total" in text
    assert "both totals" not in text
