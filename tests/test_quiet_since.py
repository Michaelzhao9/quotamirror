"""`quiet --since`: a window the caller declares, and the day it leaves out.

The default window is the two stores' shared span. That is the right window when
the question is "where do these two stores disagree", but it is the wrong window
when the question is "is *last month* consistent": a six-month receipt whose
older days no longer have records drags every ratio toward the missing months,
and the reader cannot tell a month's own disagreement from a year's attrition.

So `--since` clamps the start of the shared window and says, in the payload and
on screen, that the start was declared rather than computed. Two rules follow
from that and are tested here:

* what is clamped out is counted, not dropped - the receipt span stays the
  receipt's own span and the excluded days are counted as outside the window;
* a declared start that leaves no shared day is refused by name, because an
  empty window would otherwise print as zero measured days, which reads as
  agreement.

All fixtures are synthetic.
"""

import json

import quotamirror


def cache_with(days, last_computed=None, tokens=None):
    payload = {
        "version": 3,
        "dailyActivity": [
            {"date": date, "messageCount": messages, "sessionCount": 1, "toolCallCount": 0}
            for date, messages in days
        ],
    }
    if tokens is not None:
        payload["dailyModelTokensVersion"] = 3
        payload["dailyModelTokens"] = [
            {"date": date, "tokensByModel": {"claude-test": total}} for date, total in tokens
        ]
    if last_computed is not None:
        payload["lastComputedDate"] = last_computed
    return payload


def usage_line(message_id, ts, input_tokens=10):
    return {
        "type": "assistant",
        "uuid": f"u-{message_id}",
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


def scan_of(tmp_path, lines_by_file):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    for name, lines in lines_by_file.items():
        (root / name).write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
        )
    return quotamirror.scan_usage(root)


def two_sided_corpus(tmp_path):
    """Records on 05-01, 05-04 and 05-06; the receipt states all three days."""
    scan = scan_of(
        tmp_path,
        {
            "a.jsonl": [
                usage_line("m1", "2026-05-01T10:00:00Z", 100),
                usage_line("m2", "2026-05-04T10:00:00Z", 200),
                usage_line("m3", "2026-05-06T10:00:00Z", 300),
            ]
        },
    )
    cache = cache_with(
        [("2026-05-01", 10), ("2026-05-04", 20), ("2026-05-06", 30)],
        tokens=[("2026-05-01", 1_000), ("2026-05-04", 2_000), ("2026-05-06", 3_000)],
    )
    return cache, scan


def test_a_declared_start_clamps_the_window_and_keeps_the_spans(tmp_path):
    cache, scan = two_sided_corpus(tmp_path)

    result = quotamirror.quiet_days(cache, scan, since="2026-05-04")

    # The window is what was asked for, not what the stores happen to share.
    assert result["window"] == ["2026-05-04", "2026-05-06"]
    assert result["days_in_window"] == 3
    assert result["window_basis"] == "declared"
    assert result["declared_start"] == "2026-05-04"
    # The receipt's own span is not redefined by the question asked of it.
    assert result["receipt_span"] == ["2026-05-01", "2026-05-06"]
    # 05-01's 1,000 tokens are outside the window and are not counted in it.
    assert result["receipt_tokens_in_window"] == 5_000
    # Every row is inside the declared start; 05-05 holds a record on neither
    # side and is still listed, as a silent day and not as a dropped one.
    assert [row["date"] for row in result["rows"]] == ["2026-05-05"]
    assert result["rows"][0]["kind"] == "silent"


def test_the_days_a_declared_start_clamps_out_are_counted_not_dropped(tmp_path):
    cache, scan = two_sided_corpus(tmp_path)

    clamped = quotamirror.quiet_days(cache, scan, since="2026-05-04")
    whole = quotamirror.quiet_days(cache, scan)

    # One day (05-01) leaves the window on each of the three tables it appears in
    # - activity, token table and transcripts - so the count moves by three and
    # the day is accounted for rather than silently absent.
    assert whole["days_outside_window"] == 0
    assert clamped["days_outside_window"] == 3
    # 05-01..05-06 is six days, 05-04..05-06 is three: the three days the clamp
    # removes are the three the outside count gained, so the window still adds up.
    assert whole["days_in_window"] == 6
    assert clamped["days_in_window"] == 3


def test_a_declared_start_with_no_shared_day_left_is_refused_by_name(tmp_path):
    cache, scan = two_sided_corpus(tmp_path)

    result = quotamirror.quiet_days(cache, scan, since="2026-06-01")

    assert result["verdict"] == "empty_declared_window"
    assert result["days_in_window"] == 0
    assert "2026-06-01" in result["reason"]
    assert "2026-05-06" in result["reason"]
    assert result["rows"] == []


def row_of(text, label):
    """The row starting with `label`, with the lines it folded into joined back."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith(label):
            parts = [line.strip()]
            for following in lines[index + 1 :]:
                indent = len(following) - len(following.lstrip())
                if not following.strip() or indent < 8:
                    break
                parts.append(following.strip())
            return " ".join(parts)
    raise AssertionError(f"no row for {label!r} in:\n{text}")


def test_the_screen_names_the_declared_start_and_stays_inside_the_width(tmp_path):
    cache, scan = two_sided_corpus(tmp_path)

    text = quotamirror.render_quiet(quotamirror.quiet_days(cache, scan, since="2026-05-04"))

    window = row_of(text, "window")
    assert "2026-05-04 .. 2026-05-06" in window
    assert "declared from --since" in window
    # The start that was cut away is named on the same row, so the clamp cannot
    # be read as a shared span that happens to start there.
    assert "2026-05-01" in window
    assert all(len(line) <= 80 for line in text.splitlines())
    # A computed window must not claim to have been declared.
    plain = quotamirror.render_quiet(quotamirror.quiet_days(cache, scan))
    assert "declared from --since" not in plain


def test_the_cli_refuses_a_start_that_is_not_a_date(tmp_path, capsys):
    cache, scan = two_sided_corpus(tmp_path)
    path = tmp_path / "stats-cache.json"
    path.write_text(json.dumps(cache), encoding="utf-8")

    code = quotamirror.main(
        [
            "quiet",
            "--path",
            str(path),
            "--transcripts",
            str(tmp_path / "transcripts"),
            "--since",
            "2026-13-40",
        ]
    )

    assert code == 2
    err = capsys.readouterr().err
    assert "--since" in err
    assert "YYYY-MM-DD" in err
