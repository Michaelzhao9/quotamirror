"""A path is measured in columns, like a name.

The name was the first thing taught this: `_fit_name` shortens a transcript
name by the terminal columns it takes, because a 41-character Chinese path
occupies 81 columns and pushed its row past the 80 the screen promises. The
screens that lay out *paths* never learned the same lesson -- the store rows
shorten and wrap a directory by counting characters, so a home directory
holding East Asian characters prints a line wider than the contract while
looking short enough to fit.

These tests pin the contract in columns, at the only place it can be measured:
the rendered line. Every directory here is synthetic.
"""

import quotamirror

WIDE = "中" * 20  # 20 characters, 40 terminal columns


def columns(line):
    return quotamirror._display_width(line)


def store_block(directory):
    return {
        "dir": directory,
        "kept": 3,
        "name": "2026-05-04T10:00:00Z.json",
        "pruned": 1,
        "skipped": 0,
        "prior": {"name": "2026-05-03T10:00:00Z.json", "taken_at": "2026-05-03T10:00:00Z"},
    }


def test_a_store_row_holding_a_wide_directory_fits_eighty_columns():
    directory = f"/Users/{WIDE}/.cache/quotamirror"
    lines = quotamirror._store_lines(store_block(directory))

    assert max(columns(line) for line in lines) <= 80


def test_a_wide_directory_is_shortened_from_the_left_and_says_so():
    directory = f"/Users/{WIDE}/Library/Caches/quotamirror"
    lines = quotamirror._store_lines(store_block(directory))
    prose = " ".join(" ".join(lines).split())

    # the end of a path is the part that identifies it, so that is what is kept
    assert "quotamirror" in prose
    assert "..." in prose
    assert "full path in --json" in prose
    assert directory not in prose


def test_a_short_ascii_directory_prints_whole_and_is_not_called_shortened():
    directory = "/tmp/qm-store"
    lines = quotamirror._store_lines(store_block(directory))
    prose = " ".join(" ".join(lines).split())

    assert f"3 reading(s) held for this corpus in {directory}" in prose
    assert "..." not in prose
    assert "full path in --json" not in prose


def test_the_quiet_reflow_folds_a_line_whose_characters_fit_but_columns_do_not():
    row = "    by model     largest gap " + "模" * 24 + " -- 1 of 2 agree"
    assert len(row) <= 80 < columns(row)

    folded = quotamirror._fold_lines([row])

    assert max(columns(line) for line in folded) <= 80
    # a reflow moves whitespace and nothing else
    assert " ".join(" ".join(folded).split()) == " ".join(row.split())


def test_an_ascii_row_under_the_width_is_not_folded_at_all():
    row = "    by model     1 of 2 model(s) agree | 1 receipt-heavy, 0 transcript-heavy"
    assert quotamirror._fold_lines([row]) == [row]


def test_every_receipt_fits_eighty_columns_when_a_value_is_wide():
    # _receipt is the chokepoint every command's screen leaves through, so the
    # column rule is measured here and not per command.
    row = "  model: " + "模" * 40 + " (1 of 2 model(s))"
    assert len(row) <= 80 < columns(row)

    screen = quotamirror._receipt(["model usage", row])

    assert max(columns(line) for line in screen.splitlines()) <= 80
    assert " ".join(screen.split()) == " ".join(f"model usage {row}".split())
