"""One exit for stderr, and a test that notices when a second one appears.

`_refuse` is the only writer of refusals. Before it existed, 33 call sites
called print(..., file=sys.stderr) by hand, and a long path escaped the
80-column contract through whichever one its author had not folded. A
chokepoint is only a chokepoint while nothing bypasses it, so the surface is
pinned here rather than remembered.

This test locks a property the code already has: it was shown to discriminate
by adding one `print(..., file=sys.stderr)` to another function and watching it
fail, then removing it.
"""

import re
from pathlib import Path

import quotamirror

SOURCE = Path(quotamirror.__file__).read_text(encoding="utf-8")


def _enclosing_function(source, offset):
    head = source[:offset]
    matches = list(re.finditer(r"^def (\w+)", head, re.MULTILINE))
    return matches[-1].group(1) if matches else None


def test_stderr_is_named_once_and_inside_refuse():
    hits = [m.start() for m in re.finditer(r"sys\.stderr", SOURCE)]

    assert len(hits) == 1, (
        f"sys.stderr is named {len(hits)} time(s): every refusal must leave "
        "through _refuse, so a second writer is a bypass"
    )
    assert _enclosing_function(SOURCE, hits[0]) == "_refuse", (
        "the only stderr write is not inside _refuse"
    )
