"""A rename that changed bytes has a direction, and the screen must name it.

`_pair_moves` pairs a name that left with one that entered when their first
4 KiB agree - the axis an append leaves alone. What the pairing proves is only
that the two names are one file; it does not prove the file grew. Both screens
used that one word for all three cases:

    moved 1: x.jsonl -> y.jsonl (appended, 47,821 -> 47,821 bytes)

is a real pair of readings from this machine - one digit rewritten past the
prefix, the file renamed - and the sentence calls a same-size rewrite an append.
A truncating rename prints `appended, 194,403 -> 186,403 bytes`, a decrease
called an append. The size is in the row already; the word has to be read off
it instead of asserted.

These fixtures are synthetic. The two real readings behind the sentences above
are quoted in the run report.
"""

import quotamirror


def _index(name, size, digest, head):
    return {name: {"size": size, "mtime": 0, "digest": digest, "head": head}}


HEAD = "1111111111111111"


# --- pairing ----------------------------------------------------------------


def test_a_same_size_rename_is_rewritten_not_appended():
    prior = _index("old.jsonl", 5000, "aaaaaaaaaaaaaaaa", HEAD)
    now = _index("new.jsonl", 5000, "bbbbbbbbbbbbbbbb", HEAD)

    moved, added, removed, _ambiguous, grown = quotamirror._pair_moves(
        ["new.jsonl"], ["old.jsonl"], now, prior
    )

    assert len(moved) == 1
    assert moved[0]["shape"] == "rewritten"
    assert moved[0]["grown"] is False
    assert grown == 0
    assert added == [] and removed == []


def test_a_truncating_rename_is_a_shortening():
    prior = _index("old.jsonl", 5000, "aaaaaaaaaaaaaaaa", HEAD)
    now = _index("new.jsonl", 4200, "bbbbbbbbbbbbbbbb", HEAD)

    moved, _added, _removed, _ambiguous, grown = quotamirror._pair_moves(
        ["new.jsonl"], ["old.jsonl"], now, prior
    )

    assert moved[0]["shape"] == "shortened"
    assert moved[0]["grown"] is False
    assert grown == 0
    assert (moved[0]["size_from"], moved[0]["size"]) == (5000, 4200)


def test_the_attribution_counts_the_three_shapes_apart():
    prior = _reading([_entry("old.jsonl", 5000, 1, "aaaaaaaaaaaaaaaa", HEAD)], "c1")
    current = _reading(
        [_entry("new.jsonl", 5000, 2, "bbbbbbbbbbbbbbbb", HEAD)], "c2"
    )

    attribution = quotamirror._name_changes(current, prior)

    assert attribution["moved_total"] == 1
    assert attribution["moved_rewritten_total"] == 1
    assert attribution["moved_shortened_total"] == 0
    assert attribution["moved_grown_total"] == 0


# --- the pair screen --------------------------------------------------------


def _entry(name, size, mtime, digest, head):
    return [name, size, mtime, digest, head]


def _reading(entries, content):
    listing = sorted(entries)
    return {
        "available": True,
        "files": len(listing),
        "bytes": sum(item[1] for item in listing),
        "records": 2,
        "digest": "path-" + content,
        "content_digest": content,
        "digest_basis": "name+size+mtime_ns",
        "content_basis": "name+sha256(bytes)",
        "manifest": listing,
        "manifest_total": len(listing),
        "manifest_truncated": False,
    }


def _pair_text(prior_entries, now_entries):
    prior = _reading(prior_entries, "c1")
    current = _reading(now_entries, "c2")
    block = quotamirror.compare_readings(current, prior)
    return "\n".join(quotamirror._compare_lines(block))


def test_the_pair_screen_does_not_call_a_same_size_rewrite_an_append():
    text = _pair_text(
        [_entry("x.jsonl", 47821, 1, "aaaaaaaaaaaaaaaa", HEAD)],
        [_entry("y.jsonl", 47821, 2, "bbbbbbbbbbbbbbbb", HEAD)],
    )

    assert "rewritten" in text
    assert "appended" not in text
    assert "47,821 bytes on both sides" in text


def test_the_pair_screen_calls_a_shrinking_rename_a_shortening():
    text = _pair_text(
        [_entry("p.jsonl", 194403, 1, "aaaaaaaaaaaaaaaa", HEAD)],
        [_entry("q.jsonl", 186403, 2, "bbbbbbbbbbbbbbbb", HEAD)],
    )

    assert "shortened" in text
    assert "appended" not in text
    # The line wraps at 80 columns, so the two sizes land on either side of it.
    assert "194,403" in text and "186,403 bytes" in text
    assert all(len(line) <= 80 for line in text.splitlines())


# --- the chain screen -------------------------------------------------------


def test_the_chain_names_a_truncating_rename_as_a_shortening():
    before = [_entry("a.jsonl", 5000, 1, "aaaaaaaaaaaaaaaa", HEAD)]
    kept = [_entry("a.jsonl", 5000, 1, "aaaaaaaaaaaaaaaa", HEAD)]
    after = [_entry("renamed.jsonl", 4200, 2, "bbbbbbbbbbbbbbbb", HEAD)]
    chain = quotamirror.reading_chain(
        [_reading(before, "c1"), _reading(kept, "c2"), _reading(after, "c3")],
        _reading(after, "c3"),
    )
    names = chain["names"]

    assert names["renamed_total"] == 1
    assert names["renamed_shortened_total"] == 1
    assert names["renamed_grown_total"] == 0
    text = "\n".join(quotamirror._chain_lines(chain))
    assert "shortened" in text
    assert "bytes grew" not in text


def test_the_chain_limit_names_all_three_shapes():
    limit = quotamirror._CHAIN_NAMES_LIMIT
    assert "shortened" in limit
    assert "rewritten" in limit
