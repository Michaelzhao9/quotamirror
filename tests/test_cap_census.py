"""Tests for the `--max-files` cap: a total over the newest N files must say so.

`--max-files` truncates the inventory before anything is read. Every screen it
produced carried no hint of it, so `recent --max-files 5` printed
`transcripts : 5 file(s)` and a TOTAL - a claim about five files presented as a
claim about the corpus, which is the shape this tool exists to reject. The
fixtures below are synthetic.
"""

import json

import quotamirror


def line(message_id, uuid, output_tokens=10, text="hello"):
    return {
        "type": "assistant",
        "uuid": uuid,
        "isSidechain": False,
        "sessionId": "s1",
        "message": {
            "id": message_id,
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
            "usage": {
                "input_tokens": 0,
                "output_tokens": output_tokens,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


def write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.writelines(json.dumps(record) + "\n" for record in records)
    return path


def two_file_corpus(tmp_path):
    write(tmp_path / "a.jsonl", [line("m1", "u1", output_tokens=10)])
    write(tmp_path / "b.jsonl", [line("m2", "u2", output_tokens=20)])
    return tmp_path


def test_a_capped_audit_declares_how_many_files_the_corpus_held(tmp_path):
    root = two_file_corpus(tmp_path)

    payload = quotamirror.nested_audit(root, max_files=1)

    assert payload["files"] == 1
    assert payload["files_available"] == 2
    assert payload["files_capped"] == 1


def test_the_nested_screen_says_the_total_covers_only_the_newest_n(tmp_path):
    root = two_file_corpus(tmp_path)

    text = quotamirror.render_nested(quotamirror.nested_audit(root, max_files=1))

    assert (
        "capped        : 1 of 2 file(s) -- newest 1 read, other 1 never read"
    ) in text


def test_the_capped_line_states_both_counts_even_when_the_corpus_is_large(tmp_path):
    for index in range(6):
        write(tmp_path / f"f{index}.jsonl", [line(f"m{index}", f"u{index}")])

    text = quotamirror.render_nested(quotamirror.nested_audit(tmp_path, max_files=3))

    assert "capped        : 3 of 6 file(s) -- newest 3 read, other 3 never read" in text
    assert all(len(row) <= 80 for row in text.splitlines())


def test_an_uncapped_screen_does_not_grow_a_capped_line(tmp_path):
    root = two_file_corpus(tmp_path)

    text = quotamirror.render_nested(quotamirror.nested_audit(root))

    assert "capped" not in text


def test_the_recent_screen_says_the_total_covers_only_the_newest_n(tmp_path):
    one = dict(line("m1", "u1", output_tokens=10), timestamp="2026-05-01T10:00:00Z")
    two = dict(line("m2", "u2", output_tokens=20), timestamp="2026-05-02T10:00:00Z")
    write(tmp_path / "a.jsonl", [one])
    write(tmp_path / "b.jsonl", [two])

    payload = quotamirror.recent_window(tmp_path, days=7, max_files=1)
    text = quotamirror.render_recent_window(payload)

    assert payload["files_available"] == 2
    assert payload["files_capped"] == 1
    assert (
        "capped        : 1 of 2 file(s) -- newest 1 read, other 1 never read"
    ) in text


def usage(ts, ident):
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "id": ident,
            "model": "claude-test",
            "usage": {
                "input_tokens": 10,
                "output_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
        },
    }


CAPPED_SENTENCE = "capped        : 1 of 2 file(s) -- newest 1 read, other 1 never read"


def test_the_quiet_reading_says_the_corpus_it_read_was_capped(tmp_path):
    cache = {
        "version": 5,
        "dailyActivity": [
            {"date": "2026-05-01", "messageCount": 4, "sessionCount": 1, "toolCallCount": 0}
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [{"date": "2026-05-01", "tokensByModel": {"claude-test": 100}}],
    }
    root = tmp_path / "projects"
    root.mkdir()
    for name, ts in (("a.jsonl", "2026-05-01T10:00:00Z"), ("b.jsonl", "2026-05-02T10:00:00Z")):
        (root / name).write_text(json.dumps(usage(ts, name)) + "\n", encoding="utf-8")

    scan = quotamirror.scan_usage(root, max_files=1)
    payload = quotamirror.quiet_days(cache, scan)

    reading = payload["arbitration"]["reading"]
    assert reading["files_available"] == 2
    assert reading["files_capped"] == 1
    assert CAPPED_SENTENCE in quotamirror.render_quiet(payload)


def test_the_loop_screen_says_the_corpus_it_read_was_capped(tmp_path):
    for name, ident in (("a.jsonl", "toolu_a"), ("b.jsonl", "toolu_b")):
        write(
            tmp_path / name,
            [
                {
                    "type": "assistant",
                    "sessionId": "s1",
                    "uuid": ident,
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "id": ident, "name": "Bash", "input": {"command": "ls"}}
                        ],
                    },
                }
            ],
        )

    payload = quotamirror.loop_audit(tmp_path, max_files=1)

    assert payload["files_available"] == 2
    assert payload["files_capped"] == 1
    assert CAPPED_SENTENCE in quotamirror.render_loop(payload)
