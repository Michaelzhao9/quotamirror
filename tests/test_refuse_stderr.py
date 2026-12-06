"""A refusal is read on a narrow terminal too: stderr must honour the columns.

Every screen the tool prints goes through `_receipt` -> `_fit`, so a keyboard
receipt never runs off an 80-column terminal. The refusals did not: a store path
holding East Asian characters, or a sentence that was hand-wrapped to the wrong
width, printed a line the reader had to scroll sideways to finish. A message
nobody can finish reading is the same as no message, so the same folding rule
covers stderr.

All fixtures are synthetic; no real corpus is read.
"""

import contextlib
import io
import json
import unicodedata


def _width(text):
    return sum(
        2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text)
    )


def _stderr_of(call):
    buffer = io.StringIO()
    with contextlib.redirect_stderr(buffer):
        code = call()
    return code, buffer.getvalue()


def test_refuse_folds_a_wide_message_to_columns():
    import quotamirror

    store = "/tmp/" + "中文目录" * 4
    message = f"refusing symlink reading store: {store} because a reading that cannot name its file cannot be chained"
    code, err = _stderr_of(lambda: quotamirror._refuse(message))

    assert code is None or code == 2
    lines = [line for line in err.splitlines() if line]
    assert lines, "a refusal must say something"
    assert max(_width(line) for line in lines) <= 80, [
        (_width(line), line) for line in lines
    ]
    # Refolding is not editing: every word of the sentence survives, in order.
    assert " ".join(err.split()) == " ".join(f"quotamirror: {message}".split())


def test_a_single_wide_token_is_never_split():
    import quotamirror

    # A path is one word: splitting it would print something that is not the
    # path. The one honest outcome is that the token gets its own line and is
    # the only line wider than the screen.
    store = "/tmp/" + "中文用户目录" * 6 + "/reading"
    _code, err = _stderr_of(lambda: quotamirror._refuse(f"refusing symlink reading store: {store}"))

    lines = [line for line in err.splitlines() if line]
    over = [line for line in lines if _width(line) > 80]
    assert len(over) == 1, [(_width(line), line) for line in lines]
    assert over[0].strip() == store


def test_short_refusal_prints_byte_identically():
    import quotamirror

    _code, err = _stderr_of(lambda: quotamirror._refuse("no transcripts at /nope"))

    assert err == "quotamirror: no transcripts at /nope\n"


def test_quiet_store_without_manifest_folds_its_refusal(tmp_path):
    import quotamirror

    cache = tmp_path / "stats-cache.json"
    cache.write_text(json.dumps({"modelUsage": {}, "dailyActivity": []}), encoding="utf-8")
    root = tmp_path / "transcripts"
    root.mkdir()
    (root / "a.jsonl").write_text("", encoding="utf-8")
    store = tmp_path / "中文用户目录" / "reading"
    store.mkdir(parents=True)

    code, err = _stderr_of(
        lambda: quotamirror.main(
            [
                "quiet",
                "--path",
                str(cache),
                "--transcripts",
                str(root),
                "--store",
                str(store),
            ]
        )
    )

    assert code == 2
    lines = [line for line in err.splitlines() if line]
    assert max(_width(line) for line in lines) <= 80, [
        (_width(line), line) for line in lines
    ]
    assert "--store needs --manifest" in " ".join(err.split())
