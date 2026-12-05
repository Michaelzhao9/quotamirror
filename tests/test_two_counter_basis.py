"""The two-counter residual must name WHICH of the scan's two totals it divides.

`compare --claude-transcripts` prints the cache day table and the transcript
window, then one sentence on the days both counters hold. The transcript scan
carries two totals for the same days: a deduped one (one count per message) and
a record sum (every usage record). The sentence compared the cache with the
deduped figure only and called it "the transcript scan", so on a screen that
also says "16 of 27 day(s) match the record sum" a reader was handed 22.68B as
"the scan reads less" when the record sum reads 17.04B less -- two true
sentences about the same days that could not be reconciled without the source.

Worse, when the cache equalled the deduped figure the sentence claimed "the two
agree exactly" while the record sum disagreed by every repeated write.

All fixtures here are synthetic.
"""

import json

import quotamirror


def usage_line(message_id, ts, input_tokens=10):
    return {
        "type": "assistant",
        "uuid": f"u-{message_id}-{ts}",
        "isSidechain": False,
        "timestamp": ts,
        "message": {
            "id": message_id,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


def transcript_root(tmp_path, lines):
    root = tmp_path / "projects"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    return root


def cache_with_day(total):
    return {
        "modelUsage": {"opus": {"inputTokens": total, "costUSD": 0.0}},
        "dailyModelTokens": [{"date": "2026-05-01", "tokensByModel": {"opus": total}}],
    }


def one_day_with_a_repeated_write(amount=10, unique=30):
    """merged 10+30 = 40, record sum 10+10+30 = 50: five tokens of repeated writes."""
    return [
        usage_line("m1", "2026-05-01T10:00:00Z", amount),
        usage_line("m1", "2026-05-01T10:00:01Z", amount),
        usage_line("m2", "2026-05-01T11:00:00Z", unique),
    ]


def residual_of(tmp_path, cache_total, lines=None):
    lines = one_day_with_a_repeated_write() if lines is None else lines
    transcripts = transcript_root(tmp_path, lines)
    payload = quotamirror.compare_harnesses(
        tmp_path, cache_with_day(cache_total), claude_transcripts=transcripts
    )
    return payload["claude_window"]["residual"]


def collapsed(text):
    return " ".join(text.split())


def test_the_residual_reports_both_scan_figures_and_names_each(tmp_path):
    """Cache 44 against merged 40 / record sum 50: the two gaps point opposite ways."""
    residual = residual_of(tmp_path, 44)
    note = collapsed(residual["note"])

    assert residual["gap"] == -4
    assert residual["record_sum_gap"] == 6
    assert "deduped" in note
    assert "record sum" in note
    assert "4 token(s) less" in note
    assert "6 token(s) more" in note


def test_the_two_scan_figures_are_apart_by_the_repeated_writes(tmp_path):
    """The pair of gaps is not free-floating: their distance is the duplicate tokens."""
    residual = residual_of(tmp_path, 44)

    assert residual["duplicate_tokens_on_shared_days"] == 10
    assert residual["record_sum_gap"] - residual["gap"] == 10
    assert residual["record_sum_tokens"] - residual["transcript_tokens"] == 10


def test_a_zero_gap_on_one_figure_is_not_printed_as_the_counters_agreeing(tmp_path):
    """Cache 40 == merged 40 while the record sum is 50: only ONE figure agrees."""
    residual = residual_of(tmp_path, 40)
    note = collapsed(residual["note"])

    assert residual["gap"] == 0
    assert residual["record_sum_gap"] == 10
    assert "the two agree exactly" not in note
    assert "its record sum" in note
    assert "10 token(s) more" in note


def test_when_both_figures_agree_the_older_sentence_survives(tmp_path):
    """No repeated writes anywhere: one figure, and the 0.96.0 wording is still true."""
    lines = [
        usage_line("m1", "2026-05-01T10:00:00Z", 40),
        usage_line("m2", "2026-05-01T11:00:00Z", 10),
    ]
    residual = residual_of(tmp_path, 50, lines)
    note = collapsed(residual["note"])

    assert residual["gap"] == 0
    assert residual["record_sum_gap"] == 0
    assert residual["duplicate_tokens_on_shared_days"] == 0
    assert "the two agree exactly" in note


def test_without_repeated_writes_one_number_is_not_called_two(tmp_path):
    """Merged 40 == record sum 40 against cache 44: one figure, one direction.

    Both of the scan's totals carry the same number here, so the sentence must not
    print two "different" gaps or claim they differ.
    """
    lines = [
        usage_line("m1", "2026-05-01T10:00:00Z", 40),
        usage_line("m2", "2026-05-01T11:00:00Z", 10),
    ]
    residual = residual_of(tmp_path, 54, lines)
    note = collapsed(residual["note"])

    assert residual["gap"] == residual["record_sum_gap"] == -4
    assert residual["duplicate_tokens_on_shared_days"] == 0
    assert "both of the scan's totals read 4 token(s) less" in note
    assert "not the same number" not in note

