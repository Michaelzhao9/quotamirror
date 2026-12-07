"""`quiet --since` and the axes: one window, one set of days.

`--since` clamps the window. The window line then states 26 days, but the
witness, cell and settlement blocks were still built from the receipt's whole
day table, so the next line could count 36 - the same word, two tail numbers.
A reader cannot tell whether the gap between them is a finding or a bug.

These tests pin the rule that a declared window is the window every axis is
measured on: the days it clamps away are counted as outside, and no axis may
count them again inside. Fixtures are synthetic.
"""

import json

import quotamirror


def cache_of(rows, last_computed=None):
    """rows: [(date, {model: tokens})] -> a cache with both day tables."""
    return {
        "version": 5,
        "dailyActivity": [
            {"date": date, "messageCount": 10, "sessionCount": 1, "toolCallCount": 3}
            for date, _ in rows
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": dict(models)} for date, models in rows
        ],
        **({"lastComputedDate": last_computed} if last_computed else {}),
    }


def usage_line(message_id, ts, input_tokens=1000, model="claude-test"):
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


def scan_of(tmp_path, lines, name="a.jsonl"):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    return quotamirror.scan_usage(root)


def six_day_corpus(tmp_path):
    """The receipt bills six days; the corpus holds the last three."""
    days = [f"2026-05-0{n}" for n in range(1, 7)]
    cache = cache_of([(day, {"claude-test": 1_000}) for day in days])
    scan = scan_of(
        tmp_path,
        [usage_line(f"m{n}", f"2026-05-0{n}T10:00:00Z") for n in (4, 5, 6)],
    )
    return cache, scan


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


def test_the_witness_axis_counts_only_the_days_inside_a_declared_window(tmp_path):
    cache, scan = six_day_corpus(tmp_path)

    whole = quotamirror.quiet_days(cache, scan, min_tokens=100)
    clamped = quotamirror.quiet_days(cache, scan, min_tokens=100, since="2026-05-04")

    # Over the shared span the witness sees all six billed days: three the
    # corpus can check, three it holds nothing of.
    assert whole["arbitration"]["witness"]["days"]["absent"] == 3
    assert whole["arbitration"]["witness"]["receipt_total"] == 6_000
    # Inside the declared window those three absent days are outside it, so the
    # witness must not count them again: three days, all exact, 3,000 tokens.
    assert clamped["arbitration"]["witness"]["days"]["absent"] == 0
    assert clamped["arbitration"]["witness"]["days"]["exact"] == 3
    assert clamped["arbitration"]["witness"]["receipt_total"] == 3_000


def test_the_cell_axis_counts_only_cells_inside_a_declared_window(tmp_path):
    cache, scan = six_day_corpus(tmp_path)

    whole = quotamirror.quiet_days(cache, scan, min_tokens=100)
    clamped = quotamirror.quiet_days(cache, scan, min_tokens=100, since="2026-05-04")

    assert whole["arbitration"]["cells"]["cells"] == 6
    assert whole["arbitration"]["cells"]["counts"]["no_day"] == 3
    assert clamped["arbitration"]["cells"]["cells"] == 3
    assert clamped["arbitration"]["cells"]["counts"]["no_day"] == 0
    assert clamped["arbitration"]["cells"]["receipt_tokens"] == 3_000


def test_the_settlement_names_no_day_before_a_declared_window(tmp_path):
    cache, scan = six_day_corpus(tmp_path)

    whole = quotamirror.quiet_days(cache, scan, min_tokens=100)
    clamped = quotamirror.quiet_days(cache, scan, min_tokens=100, since="2026-05-04")

    assert "2026-05-01" in [row["day"] for row in whole["arbitration"]["settlement"]["days"]]
    clamped_days = [row["day"] for row in clamped["arbitration"]["settlement"]["days"]]
    assert clamped_days == ["2026-05-04", "2026-05-05", "2026-05-06"]
    assert clamped["arbitration"]["settlement"]["receipt_tokens"] == 3_000


def test_the_payload_names_the_window_the_axes_were_measured_on(tmp_path):
    cache, scan = six_day_corpus(tmp_path)

    clamped = quotamirror.quiet_days(cache, scan, min_tokens=100, since="2026-05-04")
    whole = quotamirror.quiet_days(cache, scan, min_tokens=100)

    assert clamped["arbitration"]["axis_window"] == ["2026-05-04", "2026-05-06"]
    assert clamped["arbitration"]["axis_window_basis"] == "declared"
    # A window that was computed, not declared, is not claimed as a clip.
    assert whole["arbitration"]["axis_window"] is None
    assert whole["arbitration"]["axis_window_basis"] is None


def test_the_screen_states_no_absent_day_the_window_excluded(tmp_path):
    cache, scan = six_day_corpus(tmp_path)

    text = quotamirror.render_quiet(quotamirror.quiet_days(cache, scan, min_tokens=100, since="2026-05-04"))

    witness = row_of(text, "witness")
    assert "3 day(s) exact" in witness
    assert "absent" not in witness
    assert all(len(line) <= 80 for line in text.splitlines())
