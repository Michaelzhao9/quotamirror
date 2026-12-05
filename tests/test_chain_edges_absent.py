"""A name that was absent before *and* after is not a name that came back.

`blink` is defined as gone and back (README): present, absent, present. The
classifier had no other word for a name seen only inside the chain, so a name
that entered on reading 2 and left on reading 4 of a five-reading chain was
counted as `blinked` too - and its screen row printed the interior absence
only, leaving `absent on ` with no reading after it when the name was absent
at the ends and nowhere in between:

    blink         b.jsonl -- on reading(s) 2, 3, 4, absent on

That sentence names an absence it does not then name, and the summary above it
counts a file that never returned as a blink. These fixtures are synthetic; the
five-reading chain that exposed it was taken over real bytes (see the run
report).
"""

import quotamirror


def entry(name, size=10, mtime=1, digest="0123456789abcdef"):
    return [name, size, mtime, digest]


def reading(names, content="aaaa"):
    manifest = {name: entry(name) for name in names}
    return {
        "files": len(manifest),
        "bytes": 10 * len(manifest),
        "records": 2,
        "digest": "path-" + content,
        "content_digest": content,
        "digest_basis": "name+size+mtime_ns",
        "content_basis": "name+sha256(bytes)",
        "manifest": sorted(manifest.values()),
        "manifest_total": len(manifest),
        "manifest_truncated": False,
    }


def row(chain, name):
    return next(item for item in chain["names"]["files"] if item["name"] == name)


def five(names_a, names_b, names_c, names_d, names_e):
    """A five-reading chain: four priors and this run."""
    return quotamirror.reading_chain(
        [
            reading(names_a),
            reading(names_b),
            reading(names_c),
            reading(names_d),
        ],
        reading(names_e),
    )


# --- the word ---------------------------------------------------------------


def test_a_name_seen_only_inside_the_chain_is_not_a_blink():
    chain = five(
        ["a.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl"],
    )
    names = chain["names"]

    assert row(chain, "b.jsonl")["state"] == "visit"
    assert names["blink"] == 0
    assert names["visit"] == 1
    assert names["changed"] == 1


def test_a_name_that_returns_is_still_a_blink():
    chain = five(
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl"],
        ["a.jsonl"],
        ["a.jsonl"],
        ["a.jsonl", "b.jsonl"],
    )
    names = chain["names"]

    assert row(chain, "b.jsonl")["state"] == "blink"
    assert names["blink"] == 1
    assert names["visit"] == 0


# --- the absences -----------------------------------------------------------


def test_a_row_names_every_reading_the_name_was_absent_on():
    chain = five(
        ["a.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl"],
    )

    assert row(chain, "b.jsonl")["absent"] == [1, 5]


def test_a_blink_names_its_holes_on_both_sides_of_the_return():
    chain = five(
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl"],
    )

    assert row(chain, "b.jsonl")["state"] == "blink"
    assert row(chain, "b.jsonl")["absent"] == [3, 5]


def test_the_screen_never_prints_an_absence_with_no_reading_after_it():
    chain = five(
        ["a.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl"],
    )

    lines = quotamirror._chain_lines(chain)
    text = "\n".join(lines)

    assert "absent on\n" not in text
    assert not text.rstrip().endswith("absent on")
    assert "absent on 1, 5" in text


def test_the_summary_counts_a_visit_separately_from_a_blink():
    chain = five(
        ["a.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl", "b.jsonl"],
        ["a.jsonl"],
    )

    summary = "\n".join(quotamirror._chain_lines(chain))

    assert "0 blinked" in summary
    assert "1 seen only inside the chain" in summary
