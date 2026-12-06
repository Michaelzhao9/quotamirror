"""One screen, one way of showing a name that does not fit.

The chain block has shortened manifest names since 0.53: a name too long for
the line is cut in the middle with an ellipsis, and a `names full` row says how
many names were shortened and that the full name is in --json. The single-pair
`named` row never learned that - it printed every name whole, so a long
transcript path produced a 105-column line on the same 80-column screen.

These tests pin the shared contract: on the single-pair screen a name too long
for the line is shortened, the reader is told, and the full name stays in the
payload. When every name fits, nothing about the line changes.

All fixtures are synthetic.
"""

import json

import quotamirror

LONG_DIR = "2026-05-04-a-session-directory-name-long-enough-to-overflow"
LONG_FILE = "a-transcript-file-name-long-enough-that-it-cannot-fit-on-one-line.jsonl"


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


def rendered(root, prior):
    return "\n".join(quotamirror._compare_lines(compared(root, prior)))


def add_long_file(root):
    directory = root / LONG_DIR
    directory.mkdir(parents=True, exist_ok=True)
    (directory / LONG_FILE).write_text(
        json.dumps(usage_line("m-long", "2026-05-04T11:00:00Z", 10)) + "\n", encoding="utf-8"
    )
    return f"{LONG_DIR}/{LONG_FILE}"


def test_a_long_name_on_the_single_pair_screen_is_shortened_and_the_reader_is_told(tmp_path):
    root = corpus(tmp_path)
    prior = prior_of(root)
    name = add_long_file(root)
    block = compared(root, prior)
    assert block["attribution"]["added"] == [name]

    lines = quotamirror._compare_lines(block)
    screen = "\n".join(lines)
    prose = " ".join(screen.split())

    assert max(len(line) for line in lines) <= 80
    assert name not in screen
    assert "\u2026" in screen
    assert "1 name(s) shortened to fit; the full name is in --json" in prose
    # the payload keeps the whole name, so nothing is lost off the screen
    assert block["attribution"]["added"] == [name]


def test_a_long_rename_is_shortened_on_both_sides_of_the_arrow(tmp_path):
    root = corpus(tmp_path)
    name = add_long_file(root)
    prior = prior_of(root)
    old = root / name
    new = old.with_name("a-renamed-transcript-file-name-just-as-long-as-the-first-one.jsonl")
    old.rename(new)
    block = compared(root, prior)
    assert block["attribution"]["moved_total"] == 1

    lines = quotamirror._compare_lines(block)
    screen = "\n".join(lines)
    prose = " ".join(screen.split())

    assert max(len(line) for line in lines) <= 80
    assert block["attribution"]["moved"][0]["from"] == name
    assert block["attribution"]["moved"][0]["to"] == f"{LONG_DIR}/{new.name}"
    assert name not in screen
    assert "2 name(s) shortened to fit; the full name is in --json" in prose


def test_short_names_still_print_whole_and_no_shortening_row_appears(tmp_path):
    root = corpus(tmp_path)
    before = root / "b.jsonl"
    before.write_text(
        json.dumps(usage_line("m2", "2026-05-04T11:00:00Z", 10)) + "\n", encoding="utf-8"
    )
    prior = prior_of(root)
    before.rename(root / "c.jsonl")

    block = compared(root, prior)
    screen = "\n".join(quotamirror._compare_lines(block))

    assert "moved 1: b.jsonl -> c.jsonl" in screen
    assert "shortened" not in screen
