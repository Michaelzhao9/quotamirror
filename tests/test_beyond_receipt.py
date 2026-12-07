"""`scan` calls its totals "lifetime" over a receipt that stopped being written.

On this machine `~/.claude/stats-cache.json` was last written 2026-10-25 while the
transcript store runs on to 2026-12-07: 35 days and 17,223,015,348 token(s) that no
lifetime figure in `scan` includes, and nothing on that screen says so unless the
reader also runs `quiet` and reads its tail line.

`scan --claude-transcripts DIR` measures that second window and states it beside the
receipt's own totals. The two numbers are not the same measure (the receipt declares
an attribution total, the transcripts count usage records), so the block must refuse
to add them into one "real" lifetime figure.

All fixtures are synthetic.
"""

import json

from test_scan import build_cache, day, usage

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


def write_transcripts(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for name, lines in files.items():
        body = "".join(json.dumps(line) + "\n" for line in lines)
        (root / name).write_text(body, encoding="utf-8")
    return root


def write_cache(tmp_path, last="2026-01-05"):
    cache = build_cache(
        models={"m": usage(input_tokens=1000)},
        daily=[day("2026-01-05", m=1000)],
        activity=[{"date": "2026-01-05", "messageCount": 1}],
        last=last,
    )
    path = tmp_path / "stats-cache.json"
    path.write_text(json.dumps(cache), encoding="utf-8")
    return path


def block(text, heading):
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(heading))
    out = []
    for ln in lines[start + 1 :]:
        if not ln.strip():
            break
        out.append(ln)
    return " ".join(" ".join(out).split())


def test_days_after_the_receipt_are_named_with_their_tokens(tmp_path, capsys):
    cache = write_cache(tmp_path)
    corpus = write_transcripts(
        tmp_path / "projects",
        {
            "a.jsonl": [
                usage_line("m-1", "2026-01-05T10:00:00Z", 700),
                usage_line("m-2", "2026-01-07T10:00:00Z", 200),
                usage_line("m-3", "2026-01-08T10:00:00Z", 300),
            ]
        },
    )

    assert (
        quotamirror.main(
            ["scan", "--path", str(cache), "--claude-transcripts", str(corpus)]
        )
        == 0
    )
    text = capsys.readouterr().out

    assert "BEYOND THIS RECEIPT" in text
    line = block(text, "BEYOND THIS RECEIPT")
    assert "2 day(s)" in line
    assert "2026-01-07 .. 2026-01-08" in line
    assert "500" in line
    # The reader must be told the totals above do not include these days.
    assert "no lifetime figure above includes them" in line.lower()


def test_the_json_names_the_same_two_days_and_tokens(tmp_path, capsys):
    cache = write_cache(tmp_path)
    corpus = write_transcripts(
        tmp_path / "projects",
        {
            "a.jsonl": [
                usage_line("m-2", "2026-01-07T10:00:00Z", 200),
                usage_line("m-3", "2026-01-08T10:00:00Z", 300),
            ]
        },
    )

    assert (
        quotamirror.main(
            [
                "scan",
                "--path",
                str(cache),
                "--claude-transcripts",
                str(corpus),
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)

    beyond = payload["beyond_receipt"]
    assert beyond["days"] == 2
    assert beyond["first"] == "2026-01-07"
    assert beyond["last"] == "2026-01-08"
    assert beyond["tokens"] == 500
    # Two different measures: nothing here may pretend they add to one total.
    assert beyond["same_measure"] is False


def test_a_receipt_day_past_last_computed_is_not_called_beyond(tmp_path, capsys):
    """`quiet` ends the receipt at its newest day row, not at lastComputedDate.

    A cache can carry a day row past the day it says it was computed on. `quiet`
    takes the far end of that table, so its tail starts after it; a block that
    only read lastComputedDate would count that day as beyond and the two
    commands would print different tails for the same corpus.
    """
    cache = build_cache(
        models={"m": usage(input_tokens=1000)},
        daily=[day("2026-01-05", m=1000)],
        activity=[
            {"date": "2026-01-05", "messageCount": 1},
            {"date": "2026-01-10", "messageCount": 2},
        ],
        last="2026-01-09",
    )
    path = tmp_path / "stats-cache.json"
    path.write_text(json.dumps(cache), encoding="utf-8")
    corpus = write_transcripts(
        tmp_path / "projects",
        {
            "a.jsonl": [
                usage_line("m-1", "2026-01-10T10:00:00Z", 400),
                usage_line("m-2", "2026-01-12T10:00:00Z", 300),
            ]
        },
    )

    assert (
        quotamirror.main(
            ["scan", "--path", str(path), "--claude-transcripts", str(corpus), "--json"]
        )
        == 0
    )
    beyond = json.loads(capsys.readouterr().out)["beyond_receipt"]

    # 2026-01-10 is a day the receipt's own table reaches; it is not beyond it.
    assert beyond["receipt_last_day"] == "2026-01-10"
    assert beyond["days"] == 1
    assert beyond["first"] == "2026-01-12"
    assert beyond["tokens"] == 300


def test_the_two_commands_print_the_same_tail(tmp_path, capsys):
    """`quiet`'s tail line and this block must not disagree about one corpus."""
    cache = build_cache(
        models={"m": usage(input_tokens=1000)},
        daily=[day("2026-01-05", m=1000)],
        activity=[
            {"date": "2026-01-05", "messageCount": 1},
            {"date": "2026-01-10", "messageCount": 2},
        ],
        last="2026-01-09",
    )
    path = tmp_path / "stats-cache.json"
    path.write_text(json.dumps(cache), encoding="utf-8")
    corpus = write_transcripts(
        tmp_path / "projects",
        {
            "a.jsonl": [
                usage_line("m-1", "2026-01-10T10:00:00Z", 400),
                usage_line("m-2", "2026-01-12T10:00:00Z", 300),
                usage_line("m-3", "2026-01-13T10:00:00Z", 100),
            ]
        },
    )

    assert quotamirror.main(["quiet", "--path", str(path), "--transcripts", str(corpus), "--json"]) == 0
    quiet = json.loads(capsys.readouterr().out)
    assert (
        quotamirror.main(
            ["scan", "--path", str(path), "--claude-transcripts", str(corpus), "--json"]
        )
        == 0
    )
    beyond = json.loads(capsys.readouterr().out)["beyond_receipt"]

    assert beyond["tokens"] == quiet["transcript_tail_tokens"]
    assert beyond["days"] == quiet["days_after_receipt"]
    assert [beyond["first"], beyond["last"]] == quiet["transcript_tail"]


def test_no_day_after_the_receipt_is_a_measured_statement(tmp_path, capsys):
    cache = write_cache(tmp_path)
    corpus = write_transcripts(
        tmp_path / "projects",
        {"a.jsonl": [usage_line("m-1", "2026-01-05T10:00:00Z", 700)]},
    )

    assert (
        quotamirror.main(
            ["scan", "--path", str(cache), "--claude-transcripts", str(corpus)]
        )
        == 0
    )
    text = capsys.readouterr().out

    line = block(text, "BEYOND THIS RECEIPT")
    assert "no transcript day after 2026-01-05" in line
    # A measured zero says what it was measured over, never a bare "0".
    assert "1 file(s)" in line or "file(s) read" in line
