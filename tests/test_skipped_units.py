"""Two ways a corpus can be short, and the one field that must not blur them.

An unreadable file and an unparseable line are different losses: the first is a
file this run never opened (its whole content is missing from every total), the
second is a single record inside a file that was read. Both `nested` and `recent`
published one number for both of them:

* `nested --json` put the sum in a field named `skipped_lines`;
* `recent --json` put the same sum in a field named `files_skipped`;
* `nested` printed it as "N unparseable line(s) counted, not fatal".

So one locked file with no bad line inside it still printed as one unparseable
line, and the two commands disagreed about the unit of the same quantity. The
observation line was wrong in the same direction: it called every enumerated file
"read", including the one the open() refused.

Every fixture here is synthetic; the locked file is a real chmod 000 file, so the
OSError path is exercised rather than mocked.
"""

import json
import os
import stat

import pytest

import quotamirror


def usage_line(message_id, day, input_tokens=100, output_tokens=10):
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": f"{day}T10:00:00Z",
            "message": {
                "id": message_id,
                "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
            },
        }
    )


def write_transcript(path, lines):
    path.write_text("\n".join(lines) + "\n")
    return path


@pytest.fixture()
def corpus_one_line_and_one_locked_file(tmp_path):
    """One readable transcript holding one unparseable usage line, one locked file."""
    root = tmp_path / "projects"
    root.mkdir()
    write_transcript(
        root / "ok.jsonl",
        [
            usage_line("m1", "2026-11-20"),
            '{"type":"assistant","message":{"id":"m2","usage":{"input_tokens":5}',
        ],
    )
    locked = write_transcript(root / "locked.jsonl", [usage_line("m3", "2026-11-21", 7, 1)])
    os.chmod(locked, 0)
    try:
        yield root
    finally:
        os.chmod(locked, stat.S_IRUSR | stat.S_IWUSR)


@pytest.fixture()
def corpus_only_a_locked_file(tmp_path):
    """A corpus whose only file cannot be opened: no line inside it can be parsed."""
    root = tmp_path / "projects"
    root.mkdir()
    write_transcript(root / "ok.jsonl", [usage_line("m1", "2026-11-20")])
    locked = write_transcript(root / "locked.jsonl", [usage_line("m3", "2026-11-21", 7, 1)])
    os.chmod(locked, 0)
    try:
        yield root
    finally:
        os.chmod(locked, stat.S_IRUSR | stat.S_IWUSR)


def test_nested_keeps_an_unreadable_file_out_of_the_line_count(corpus_one_line_and_one_locked_file):
    payload = quotamirror.nested_audit(corpus_one_line_and_one_locked_file)

    assert payload["files"] == 2, "both files were enumerated by the walk"
    assert payload["files_skipped"] == 1, "one file could not be opened"
    assert payload["skipped_lines"] == 1, "one usage line was unparseable"


def test_recent_keeps_an_unparseable_line_out_of_the_file_count(corpus_one_line_and_one_locked_file):
    payload = quotamirror.recent_window(corpus_one_line_and_one_locked_file)

    assert payload["files"] == 2
    assert payload["files_skipped"] == 1
    assert payload["skipped_lines"] == 1


def test_transcript_window_keeps_the_two_losses_apart(corpus_one_line_and_one_locked_file):
    payload = quotamirror.transcript_window(corpus_one_line_and_one_locked_file)

    assert payload["files"] == 2
    assert payload["files_skipped"] == 1
    assert payload["skipped_lines"] == 1


def test_nested_screen_does_not_call_an_unreadable_file_a_line(corpus_only_a_locked_file):
    payload = quotamirror.nested_audit(corpus_only_a_locked_file)
    screen = quotamirror.render_nested(payload)

    assert "unparseable line" not in screen, (
        "no line was unparseable in this corpus -- the only loss is a file that "
        "could not be opened"
    )
    assert "1 file(s) could not be read" in screen


def test_nested_screen_prints_each_loss_with_its_own_unit(corpus_one_line_and_one_locked_file):
    payload = quotamirror.nested_audit(corpus_one_line_and_one_locked_file)
    screen = quotamirror.render_nested(payload)

    assert "1 file(s) could not be read" in screen
    assert "1 unparseable line(s) counted, not fatal" in screen
    assert "2 unparseable line(s)" not in screen


def test_nested_observation_reads_only_the_files_that_opened(corpus_one_line_and_one_locked_file):
    payload = quotamirror.nested_audit(corpus_one_line_and_one_locked_file)
    observation = payload["observation"]

    assert observation["files"] == 2, "the walk enumerated two files"
    assert observation["files_read"] == 1, "only one open() succeeded"
    assert observation["unread"] == 1
    assert (
        "usage_observed -- 1 of 2 file(s) read, 1 usage record(s) read"
        in quotamirror.render_nested(payload)
    )


def test_recent_observation_reads_only_the_files_that_opened(corpus_one_line_and_one_locked_file):
    payload = quotamirror.recent_window(corpus_one_line_and_one_locked_file)
    observation = payload["observation"]

    assert observation["files_read"] == 1
    assert observation["unread"] == 1
    assert (
        "usage_observed -- 1 of 2 file(s) read, 1 usage record(s) read"
        in quotamirror.render_recent_window(payload)
    )


def test_a_clean_corpus_keeps_the_plain_observation_sentence(tmp_path):
    """The unread clause is a correction, not a permanent prefix."""
    root = tmp_path / "projects"
    root.mkdir()
    write_transcript(root / "ok.jsonl", [usage_line("m1", "2026-11-20")])

    payload = quotamirror.recent_window(root)

    assert payload["observation"]["unread"] == 0
    assert (
        "usage_observed -- 1 file(s) read, 1 usage record(s) read"
        in quotamirror.render_recent_window(payload)
    )


def test_compare_reason_counts_only_the_files_that_opened(tmp_path):
    """The refusal sentence is a claim about reads, so it uses files_read."""
    root = tmp_path / "projects"
    root.mkdir()
    write_transcript(root / "empty.jsonl", [json.dumps({"type": "summary", "summary": "no usage"})])
    locked = write_transcript(root / "locked.jsonl", [usage_line("m3", "2026-11-21", 7, 1)])
    os.chmod(locked, 0)
    try:
        pair = quotamirror._claude_window_pair([], None, root)
    finally:
        os.chmod(locked, stat.S_IRUSR | stat.S_IWUSR)

    assert pair["available"] is False
    assert pair["observation"]["verdict"] == "no_usage_records"
    assert "1 transcript file(s) were read" in pair["reason"], pair["reason"]
    assert "2 transcript file(s)" not in pair["reason"]


def test_nested_transcripts_line_names_which_files_the_record_count_came_from(
    corpus_one_line_and_one_locked_file,
):
    """`2 file(s), 1 usage record(s)` read as "two files put in that record".

    It was the count the walk enumerated, not the count that opened; the record
    sum beside it only ever came from the files that opened. The line now says
    which, as `_observation_text` already does one line further down.
    """
    payload = quotamirror.nested_audit(corpus_one_line_and_one_locked_file)
    words = " ".join(quotamirror.render_nested(payload).split())

    assert "transcripts : 1 of 2 file(s) read, 1 usage record(s)" in words
    assert "transcripts : 2 file(s)," not in words


def test_a_clean_corpus_keeps_the_plain_transcripts_count(tmp_path):
    """The `of` clause is a correction, not a permanent prefix."""
    root = tmp_path / "projects"
    root.mkdir()
    write_transcript(root / "ok.jsonl", [usage_line("m1", "2026-11-20")])

    payload = quotamirror.nested_audit(root)
    words = " ".join(quotamirror.render_nested(payload).split())

    assert payload["files_skipped"] == 0
    assert "transcripts : 1 file(s), 1 usage record(s)" in words
