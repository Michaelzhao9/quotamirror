"""A leave beside an enter is printed with the reason the pairing stopped.

Pairing needs an axis both sides share: identical bytes, or identical first
4 KiB. Two blind spots used to share a single sentence - a rewrite inside that
prefix, and a file under it whose whole content changed - so a reader could not
tell which one their row was in. Each unpaired pair now carries its own reason,
and the counts that cannot be tied to one pair are printed separately.

Every fixture here is synthetic; the names and sizes are made up.
"""

import quotamirror

PREFIX = quotamirror.HEAD_PREFIX_BYTES


def entry(name, size, digest, head):
    return [name, size, 1, digest, head]


def reading(items, records=2):
    """A normalised reading as `_prior_reading` hands it to the chain."""
    listing = sorted(items)
    return {
        "files": len(listing),
        "bytes": sum(item[1] for item in listing),
        "records": records,
        "digest": "path-" + str(len(listing)),
        "content_digest": "content-" + str(len(listing)),
        "digest_basis": "name+size+mtime_ns",
        "content_basis": "name+sha256(bytes)",
        "manifest": listing,
        "manifest_total": len(listing),
        "manifest_truncated": False,
    }


def test_one_name_each_way_under_the_prefix_is_named_as_a_total_rewrite():
    chain = quotamirror.reading_chain(
        [reading([entry("old.jsonl", 120, "d1", "d1")])],
        reading([entry("new.jsonl", 300, "d2", "d2")]),
    )
    names = chain["names"]
    assert names["available"] is True
    assert names["unpaired_pairs"] == [
        {
            "from": "old.jsonl",
            "to": "new.jsonl",
            "step": 2,
            "reason": "below_prefix",
            "short_side": "from",
            "size_from": 120,
            "size": 300,
        }
    ]


def test_one_name_each_way_above_the_prefix_names_the_rewrite_not_the_file():
    chain = quotamirror.reading_chain(
        [reading([entry("old.jsonl", PREFIX + 100, "d1", "h1")])],
        reading([entry("new.jsonl", PREFIX + 900, "d2", "h2")]),
    )
    pair = chain["names"]["unpaired_pairs"][0]
    assert pair["reason"] == "prefix_differs"
    assert pair["short_side"] is None
    assert pair["size_from"] == PREFIX + 100
    assert pair["size"] == PREFIX + 900


def test_two_names_each_way_are_counted_and_never_paired():
    chain = quotamirror.reading_chain(
        [
            reading(
                [
                    entry("old-a.jsonl", 120, "d1", "d1"),
                    entry("old-b.jsonl", 140, "d1", "d1"),
                ]
            )
        ],
        reading(
            [
                entry("new-a.jsonl", 300, "d2", "d2"),
                entry("new-b.jsonl", 320, "d2", "d2"),
            ]
        ),
    )
    names = chain["names"]
    assert names["unpaired_pairs"] == []
    assert names["unpaired_counts"]["left_below_prefix"] == 2
    assert names["unpaired_counts"]["entered_below_prefix"] == 2
    assert names["unpaired_counts"]["left_at_or_above"] == 0


def test_the_counted_row_says_how_many_steps_it_came_from():
    """A step count of zero beside two departures is a contradiction on screen."""
    chain = quotamirror.reading_chain(
        [
            reading(
                [
                    entry("old-a.jsonl", 120, "d1", "d1"),
                    entry("old-b.jsonl", 140, "d1", "d1"),
                ]
            ),
            reading(
                [
                    entry("old-a.jsonl", 120, "d1", "d1"),
                    entry("old-b.jsonl", 140, "d1", "d1"),
                ]
            ),
        ],
        reading(
            [
                entry("new-a.jsonl", 300, "d2", "d2"),
                entry("new-b.jsonl", 320, "d2", "d2"),
            ]
        ),
    )
    names = chain["names"]
    assert names["unpaired_unnamed"]["steps"] == 1
    # Where the wrap falls is the width test's business; this one is about the
    # number the sentence carries.
    rendered = " ".join(" ".join(quotamirror._chain_lines(chain, width=80)).split())
    assert "on 1 step(s) without a one-to-one candidate" in rendered


def test_a_side_without_a_prefix_hash_says_the_axis_was_absent():
    chain = quotamirror.reading_chain(
        [reading([entry("old.jsonl", 9000, "d1", None)])],
        reading([entry("new.jsonl", 9100, "d2", "h2")]),
    )
    pair = chain["names"]["unpaired_pairs"][0]
    assert pair["reason"] == "no_prefix"
    assert chain["names"]["unpaired_counts"]["without_prefix_hash"] == 1


def test_the_general_limit_states_the_two_blind_spots_separately():
    limit = quotamirror._CHAIN_NAMES_LIMIT
    assert "rewrite inside the first 4 KiB" in limit
    assert "under the 4 KiB prefix" in limit
    assert "and any file shorter than it" not in limit


def test_the_unpaired_reason_is_printed_within_the_width():
    """One side under the prefix only: the short side is the one worth naming."""
    chain = quotamirror.reading_chain(
        [
            reading([entry("old.jsonl", 120, "d1", "d1")]),
            reading([entry("old.jsonl", 120, "d1", "d1")]),
        ],
        reading([entry("new.jsonl", PREFIX + 900, "d2", "h2")]),
    )
    lines = quotamirror._chain_lines(chain, width=80)
    flat = " ".join("\n".join(lines).split())
    assert "old.jsonl left at 120 bytes, under the 4 KiB prefix" in flat
    assert max(len(line) for line in lines) <= 80


def test_one_name_each_way_with_both_under_the_prefix_says_both_were_read_in_full():
    """Under 4 KiB on *both* sides the narrow-axis sentence is wrong twice over.

    It names a single short side and says no byte of it survived, which reads as
    if the other side still had part of an axis left to compare. Both heads are
    that file's whole content, so the difference is total on both ends - and the
    two names still cannot be tied to one file.
    """
    chain = quotamirror.reading_chain(
        [reading([entry("old.jsonl", 400, "d1", "d1")])],
        reading([entry("new.jsonl", 900, "d2", "d2")]),
    )
    pair = chain["names"]["unpaired_pairs"][0]
    assert pair["reason"] == "below_prefix"
    assert (pair["size_from"], pair["size"]) == (400, 900)
    text = quotamirror._unpaired_text(pair)
    assert text.startswith("both sides were under the 4 KiB prefix (400 -> 900 bytes)")
    assert "each head hash is that file's whole content" in text
    assert "no byte of it survived" not in text


def test_one_name_each_way_with_only_one_side_under_the_prefix_keeps_the_short_side():
    chain = quotamirror.reading_chain(
        [reading([entry("old.jsonl", 400, "d1", "d1")])],
        reading([entry("new.jsonl", PREFIX + 900, "d2", "h2")]),
    )
    pair = chain["names"]["unpaired_pairs"][0]
    assert pair["reason"] == "below_prefix"
    assert pair["short_side"] == "from"
    text = quotamirror._unpaired_text(pair)
    assert "old.jsonl left at 400 bytes, under the 4 KiB prefix" in text
    assert "no byte of it survived" in text


def test_the_both_under_the_prefix_reason_keeps_its_whole_sentence_at_80_columns():
    chain = quotamirror.reading_chain(
        [
            reading([entry("old.jsonl", 400, "d1", "d1")]),
            reading([entry("old.jsonl", 400, "d1", "d1")]),
        ],
        reading([entry("new.jsonl", 900, "d2", "d2")]),
    )
    lines = quotamirror._chain_lines(chain, width=80)
    flat = " ".join("\n".join(lines).split())
    assert max(len(line) for line in lines) <= 80
    assert "both sides were under the 4 KiB prefix (400 -> 900 bytes)" in flat
    assert "a delete beside a create read the same" in flat
