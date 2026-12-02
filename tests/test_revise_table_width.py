"""`revise` prints a table; the table must fit, and a table that does not fit
must stack, never truncate.

The earlier table padded its key column to a hardcoded 44 characters and each
number column to 14, which is 91 columns before any annotation -- so on a real
cache 71 of 84 lines were wider than a terminal (max 91), and a word-wrapping
pass applied to them would have collapsed the column gaps and left a table that
is no longer a table.

The rule these tests hold: columns are sized from the content; a row whose key
alone is wider than the room is printed stacked under its key, with the same
three numbers and the same words; no row is ever truncated.
"""

import re

import quotamirror

LONG_KEY = "day:2026-10-20:claude-opus-4-6-20260101-an-unreasonably-long-model-identifier"


def wrap_able(lines):
    """A path or an identifier is one token: it is printed whole, never split."""
    return [line for line in lines if len(line) > 80 and len(line.split()) > 1]


def receipt(tokens=1200, model="claude-sonnet-4-5", last="2026-10-25", day="2026-10-20"):
    return {
        "version": 5,
        "dailyModelTokensVersion": 5,
        "lastComputedDate": last,
        "dailyActivity": [{"date": day, "messageCount": 3, "sessionCount": 1}],
        "dailyModelTokens": [{"date": day, "tokensByModel": {model: tokens}}],
        "modelUsage": {
            model: {"inputTokens": 10, "outputTokens": 4, "costUSD": 0.0}
        },
        "totalSessions": 12,
        "totalMessages": 340,
    }


def report(tmp_path, earlier, now):
    cache = tmp_path / "stats-cache.json"
    store_file = tmp_path / "readings.json"
    quotamirror.record_reading(
        store_file, cache, earlier, recorded_at="2026-10-31T18:00:00Z"
    )
    payload = quotamirror.revise_report(quotamirror.load_readings(store_file), cache, now)
    assert payload["compared"] == 2, payload["rows"]  # the day key and the model key
    return payload, quotamirror.render_revise(payload)


def test_the_table_columns_are_sized_from_the_content(tmp_path):
    earlier = receipt(tokens=1200)
    now = receipt(tokens=900)
    _, text = report(tmp_path, earlier, now)

    assert wrap_able(text.splitlines()) == []

    lines = text.splitlines()
    header = next(line for line in lines if "earlier" in line and "delta" in line)
    # a right-aligned column means the number ends where the header word ends
    columns = [header.index(word) + len(word) for word in ("earlier", "now", "delta")]

    body = [line for line in lines if re.match(r"\s+(day|model):", line)]
    assert body, lines
    for row in body:
        ends = [match.end() for match in re.finditer(r"-?[\d,]*\d", row)]
        # the key itself carries digits: only the last three numbers are columns
        assert ends[-3:] == columns, (row, ends[-3:], columns)


def test_a_key_wider_than_the_room_is_stacked_not_truncated(tmp_path):
    earlier = receipt(tokens=1200, model=LONG_KEY.split(":")[-1])
    now = receipt(tokens=900, model=LONG_KEY.split(":")[-1])
    _, text = report(tmp_path, earlier, now)

    lines = text.splitlines()
    assert wrap_able(lines) == []
    assert LONG_KEY in text, "the key was truncated or dropped"

    start = next(i for i, line in enumerate(lines) if LONG_KEY in line)
    stacked = " ".join(lines[start:start + 4])
    # a stacked row keeps every label beside its number: an unlabelled column of
    # numbers would make the reader guess which reading each one is
    assert "earlier 1,200" in stacked
    assert "now 900" in stacked
    assert "delta -300" in stacked
