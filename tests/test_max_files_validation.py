"""Tests for `--max-files` validation: a cap that cannot mean anything must be refused.

`_transcript_files` truncated the inventory with `files[-max_files:]`, so the flag
accepted values that are not a count at all:

    0   -> files[-0:] == files[0:]  -> the WHOLE corpus was read while the reader
           asked for none, and nothing on screen said so (7 s of work, a full total,
           no `capped` line).
    -1  -> files[1:]                -> "newest -1 read, other 1 never read", a
           sentence built out of a negative slice.

Both are the Shape this tool exists to reject: an argument silently reinterpreted,
then reported as a fact. The fixtures below are synthetic.
"""

import json

import pytest

import quotamirror


def line(message_id, uuid):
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
                "input_tokens": 10,
                "output_tokens": 10,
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


@pytest.fixture()
def corpus(tmp_path):
    for index in range(3):
        write(tmp_path / f"s{index}.jsonl", [line(f"m{index}", f"u{index}")])
    return tmp_path


@pytest.fixture()
def receipt(tmp_path):
    path = tmp_path / "stats-cache.json"
    path.write_text(
        json.dumps(
            {
                "version": 5,
                "lastComputedDate": "2026-12-01",
                "modelUsage": {"m": {"inputTokens": 10, "outputTokens": 0, "costUSD": 0}},
                "dailyActivity": [
                    {"date": "2026-12-01", "messageCount": 1, "sessionCount": 1, "toolCallCount": 0}
                ],
                "dailyModelTokens": [{"date": "2026-12-01", "tokensByModel": {"m": 10}}],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_transcript_files_refuses_zero(corpus):
    with pytest.raises(ValueError) as caught:
        quotamirror._transcript_files(corpus, max_files=0)
    assert "max_files" in str(caught.value)
    assert "at least 1" in str(caught.value)


def test_transcript_files_refuses_negative(corpus):
    with pytest.raises(ValueError) as caught:
        quotamirror._transcript_files(corpus, max_files=-1)
    assert "max_files" in str(caught.value)
    assert "-1" in str(caught.value)


@pytest.mark.parametrize("name", ["loop", "recent", "quiet", "nested"])
def test_every_capped_command_refuses_zero(name, corpus, receipt, capsys):
    argv = [name, "--max-files", "0"]
    if name == "quiet":
        argv += ["--path", str(receipt), "--transcripts", str(corpus)]
    else:
        argv += ["--path", str(corpus)]
    assert quotamirror.main(argv) == 2
    err = capsys.readouterr().err
    assert "--max-files" in err
    assert "at least 1" in err
    assert "0" in err


def test_negative_is_refused_by_name_and_value(corpus, capsys):
    assert quotamirror.main(["loop", "--path", str(corpus), "--max-files", "-4"]) == 2
    err = capsys.readouterr().err
    assert "-4" in err


def test_one_file_is_still_allowed_and_declared(corpus, capsys):
    payload_text = None
    assert quotamirror.main(["nested", "--path", str(corpus), "--max-files", "1", "--json"]) == 0
    payload_text = capsys.readouterr().out
    payload = json.loads(payload_text)
    assert payload["files"] == 1
    assert payload["files_available"] == 3
    assert payload["files_capped"] == 1


def test_refusal_text_fits_a_line():
    message = "quotamirror: --max-files must be at least 1, got -4"
    assert len(message) <= 80
