"""A refusal is read off the same terminal as a receipt.

Every screen leaves through `_receipt` and folds to 80 columns; every refusal
leaves through `_refuse`. argparse's own refusals left through neither. Measured
before this test existed, `quotamirror badcmd` printed a 170-column error line
and an 85-column usage line, next to `--max-files` refusals that print one
54-column sentence. A refusal nobody finishes reading is a refusal nobody
follows, whatever wrote it.

These tests drive the real parser and read the real stderr, so they fail for
the reason the reader would notice: a line that runs off the screen.
"""

import pytest

from quotamirror import _display_width, main

# (argv, token the refusal must still name)
PARSE_REFUSALS = [
    (["badcmd"], "badcmd"),
    (["quiet", "--max-files", "abc"], "abc"),
    (["scan", "--nosuchflag"], "--nosuchflag"),
]


@pytest.mark.parametrize("argv,needle", PARSE_REFUSALS)
def test_a_parse_refusal_fits_80_columns(argv, needle, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(argv)

    captured = capsys.readouterr()

    assert excinfo.value.code == 2
    assert captured.out == "", "a refusal writes nothing to stdout"
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert lines, "the refusal printed nothing at all"

    over = [(len(line), line) for line in lines if _display_width(line) > 80]
    assert over == [], f"line(s) wider than the screen: {over}"
    assert needle in captured.err, "the refusal must name what it rejected"
