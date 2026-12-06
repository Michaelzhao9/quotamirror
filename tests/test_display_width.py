"""A shortened name must fit the screen, not just the character count.

`_fit_name` cuts a manifest name so a row stays inside 80 columns. Until now it
counted characters, so a name made of East Asian wide characters could sit at
41 characters - under the 54-character room - and still take 81 columns on a
terminal, pushing the row past the width the rest of the screen keeps.

These tests pin the contract in display columns: a wide name is shortened when
its columns do not fit, the screen stays inside 80 columns, and an ASCII name
that already fit prints byte for byte as it did before (the shortening must not
change any name that was already inside the room).

All fixtures are synthetic.
"""

import json
import unicodedata

import quotamirror

WIDE_DIR = "\u4e2d\u6587\u76ee\u5f55\u540d\u79f0\u7684\u957f\u5ea6\u8db3\u591f\u5360\u6ee1\u4e00\u884c"  # 16 wide chars
WIDE_FILE = "\u8f6c\u5f55\u6587\u4ef6\u540d\u5b57\u4e5f\u5f88\u957f\u5f88\u957f\u7684.jsonl"  # 11 wide + 6 ascii


def display_width(text):
    """Columns a terminal gives the text: wide/fullwidth 2, everything else 1."""
    return sum(
        2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text
    )


def usage_line(message_id, ts, input_tokens, model="claude-test"):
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


def cache_with(rows, messages=10):
    return {
        "version": 5,
        "dailyActivity": [
            {"date": date, "messageCount": messages, "sessionCount": 1, "toolCallCount": 0}
            for date, _ in rows
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": {"claude-test": tokens}} for date, tokens in rows
        ],
    }


def corpus(tmp_path):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.jsonl").write_text(
        json.dumps(usage_line("m1", "2026-05-04T10:00:00Z", 600)) + "\n", encoding="utf-8"
    )
    return root


def reading_of(root, manifest=True):
    scan = quotamirror.scan_usage(root, manifest=manifest)
    payload = quotamirror.quiet_days(cache_with([("2026-05-04", 600)]), scan, min_tokens=0)
    return payload["arbitration"]["reading"]


def prior_of(root, manifest=True):
    return quotamirror._prior_reading(json.loads(json.dumps(reading_of(root, manifest))))


def compared(root, prior, manifest=True):
    scan = quotamirror.scan_usage(root, manifest=manifest)
    payload = quotamirror.quiet_days(
        cache_with([("2026-05-04", 600)]), scan, min_tokens=0, prior=prior
    )
    return payload["reading_compare"]


def add_wide_file(root):
    directory = root / WIDE_DIR
    directory.mkdir(parents=True, exist_ok=True)
    (directory / WIDE_FILE).write_text(
        json.dumps(usage_line("m-wide", "2026-05-04T11:00:00Z", 10)) + "\n", encoding="utf-8"
    )
    return f"{WIDE_DIR}/{WIDE_FILE}"


def test_a_fit_counts_columns_not_characters():
    name = "\u540d" * 40  # 40 characters, 80 columns
    fitted = quotamirror._fit_name(name, 54)

    assert len(name) <= 54, "the fixture must be inside the old character room"
    assert display_width(name) > 54
    assert display_width(fitted) <= 54
    assert "\u2026" in fitted
    assert fitted.startswith("\u540d")
    assert fitted.endswith("\u540d")


def test_a_wide_name_still_fitting_every_column_is_left_whole():
    name = "\u540d" * 27  # exactly 54 columns
    assert quotamirror._fit_name(name, 54) == name


def test_ascii_names_are_shortened_exactly_as_before():
    long_name = "a" * 30 + "/" + "b" * 40
    assert display_width(long_name) > 54
    assert quotamirror._fit_name(long_name, 54) == long_name[:26] + "\u2026" + long_name[-27:]
    assert quotamirror._fit_name("short.jsonl", 54) == "short.jsonl"


def test_a_wide_name_on_the_single_pair_screen_stays_inside_80_columns(tmp_path):
    root = corpus(tmp_path)
    prior = prior_of(root)
    name = add_wide_file(root)
    block = compared(root, prior)
    assert block["attribution"]["added"] == [name]

    lines = quotamirror._compare_lines(block)
    screen = "\n".join(lines)
    prose = " ".join(screen.split())

    assert max(display_width(line) for line in lines) <= 80
    assert name not in screen
    assert "\u2026" in screen
    assert "1 name(s) shortened to fit; the full name is in --json" in prose
    assert block["attribution"]["added"] == [name]
