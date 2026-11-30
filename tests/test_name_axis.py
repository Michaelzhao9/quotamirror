"""Tests for the meter check's model-name axis.

The cell axis puts every (day, model) cell the receipt states into a bucket,
but it can only bucket a cell the receipt named. Two name-level failures are
outside it: a name one table carries and the other never mentions, and a name
under which the same quantity appears on the other side. On a real corpus the
transcripts name claude-fable-5-2 while the receipt never lists it, and the
receipt's claude-fable-5-1 holds the same quantity to within 0.35% - so the
question "is a name missing, or is this the same spend under another name" is
answerable from the two tables alone.

Fixtures are synthetic; real totals never enter the repository.
"""

import json

import quotamirror


def cache_with_cells(rows, messages=10):
    """rows: [(date, {model: tokens})] -> a cache carrying dailyModelTokens."""
    return {
        "version": 5,
        "dailyActivity": [
            {"date": date, "messageCount": messages, "sessionCount": 1, "toolCallCount": 0}
            for date, _ in rows
        ],
        "dailyModelTokensVersion": 5,
        "dailyModelTokens": [
            {"date": date, "tokensByModel": dict(models)} for date, models in rows
        ],
    }


def usage_line(message_id, ts, input_tokens, model="claude-test", uuid=None):
    return {
        "type": "assistant",
        "uuid": uuid or f"u-{message_id}-{ts}",
        "isSidechain": False,
        "timestamp": ts,
        "message": {
            "id": message_id,
            "model": model,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


def scan_of(tmp_path, lines, name="a.jsonl"):
    root = tmp_path / "transcripts"
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(
        "\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8"
    )
    scan = quotamirror.scan_usage(root)
    return scan


def test_one_sided_name_whose_quantity_another_name_holds_is_paired(tmp_path):
    """A name on one side only, within tolerance of a sibling on the other side."""
    cache = cache_with_cells([("2026-10-09", {"claude-fable-5-1": 2_000_000_000})])
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-10-09T10:00:00Z", 1_000_000_000, model="claude-fable-5-1"),
            usage_line("m2", "2026-10-09T11:00:00Z", 2_000_000_000, model="claude-fable-5-2"),
        ],
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    assert block["verdict"] == "name_pairs_found"
    row = {r["name"]: r for r in block["rows"]}["claude-fable-5-2"]
    assert row["sides"] == "records_only"
    assert row["sibling"] == "claude-fable-5-1"
    assert row["band"] == "paired"


def test_family_name_with_a_different_quantity_is_apart(tmp_path):
    cache = cache_with_cells([("2026-10-09", {"claude-fable-5-1": 2_000_000_000})])
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-10-09T10:00:00Z", 100_000_000, model="claude-fable-5-1"),
            usage_line("m2", "2026-10-09T11:00:00Z", 200_000_000, model="claude-fable-5-2"),
        ],
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    row = {r["name"]: r for r in block["rows"]}["claude-fable-5-2"]
    assert row["sibling"] == "claude-fable-5-1"
    assert row["band"] == "apart"
    assert block["verdict"] == "one_sided_names"


def test_a_vendor_prefix_alone_is_not_a_family(tmp_path):
    """claude-haiku-4-5-20251001 and claude-opus-5-5 share only the vendor."""
    cache = cache_with_cells([("2026-10-09", {"claude-haiku-4-5-20251001": 5_000_000})])
    scan = scan_of(
        tmp_path,
        [usage_line("m1", "2026-10-09T10:00:00Z", 5_000_000, model="claude-opus-5-5")],
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    row = {r["name"]: r for r in block["rows"]}["claude-haiku-4-5-20251001"]
    assert row["sides"] == "receipt_only"
    assert row["sibling"] is None
    assert row["band"] == "no_sibling"


def test_a_shorter_name_inside_a_longer_one_is_one_family(tmp_path):
    cache = cache_with_cells([("2026-10-09", {"claude-sonnet-5-5": 3_000_000})])
    scan = scan_of(
        tmp_path,
        [usage_line("m1", "2026-10-09T10:00:00Z", 3_000_000, model="claude-sonnet-5")],
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    row = {r["name"]: r for r in block["rows"]}["claude-sonnet-5"]
    assert row["sibling"] == "claude-sonnet-5-5"
    assert row["band"] == "paired"


def test_the_same_name_on_both_tables_is_not_reported(tmp_path):
    cache = cache_with_cells([("2026-10-09", {"claude-alpha": 4_000_000})])
    scan = scan_of(
        tmp_path, [usage_line("m1", "2026-10-09T10:00:00Z", 4_000_000, model="claude-alpha")]
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    assert block["verdict"] == "names_agree"
    assert block["one_sided"] == []
    assert block["shared_names"] == 1


def test_a_receipt_with_no_model_table_refuses_and_names_the_table(tmp_path):
    cache = {"version": 5, "dailyActivity": []}
    scan = scan_of(
        tmp_path, [usage_line("m1", "2026-10-09T10:00:00Z", 4_000_000, model="claude-alpha")]
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    assert block["available"] is False
    assert block["verdict"] == "not_measured"
    assert "per-day per-model" in block["reason"]


def test_the_one_sided_row_prints_both_quantities(tmp_path):
    cache = cache_with_cells([("2026-10-09", {"claude-fable-5-1": 2_000_000_000})])
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-10-09T10:00:00Z", 1_000_000_000, model="claude-fable-5-1"),
            usage_line("m2", "2026-10-09T11:00:00Z", 3_000_000_000, model="claude-fable-5-2"),
        ],
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    text = quotamirror.render_quiet(payload)
    assert "\n    by name" in text
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if "by name" in line)
    block_lines = [line for line in lines[start:] if line.strip()]
    while block_lines and "names verdict" not in block_lines[-1]:
        block_lines.pop()
    joined = " ".join(block_lines)
    assert "3,000,000,000" in joined and "2,000,000,000" in joined
    assert "1.500x" in joined


def test_the_two_sides_of_a_one_sided_sum_are_not_added(tmp_path):
    """A receipt-only figure and a records-only figure are not one quantity."""
    cache = cache_with_cells(
        [
            ("2026-10-09", {"claude-opus-4-6": 100, "claude-alpha": 1}),
        ]
    )
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-10-09T10:00:00Z", 1, model="claude-alpha"),
            usage_line("m2", "2026-10-09T11:00:00Z", 1_000, model="claude-beta"),
        ],
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    assert block["one_sided_receipt_tokens"] == 100
    assert block["one_sided_record_tokens"] == 1_000
    text = quotamirror.render_quiet(payload)
    flat = " ".join(text.split())
    assert "1,000 token(s) on the records side, 100 on the receipt" in flat


def test_a_factor_below_a_hundredth_is_printed_as_a_bound(tmp_path):
    cache = cache_with_cells([("2026-10-09", {"claude-opus-4-7": 1_811_128_077})])
    scan = scan_of(
        tmp_path,
        [
            usage_line("m1", "2026-10-09T10:00:00Z", 1_811_128_077, model="claude-opus-4-7"),
            usage_line("m2", "2026-10-09T11:00:00Z", 190_438, model="claude-opus-4-6"),
        ],
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    text = quotamirror.render_quiet(payload)
    assert "<0.01x" in text
    assert "0.000x" not in text


def family_fixture(tmp_path, receipt, records):
    """One day whose receipt names `receipt` and whose transcripts write `records`."""
    return cache_with_cells([("2026-10-09", dict(receipt))]), scan_of(
        tmp_path,
        [
            usage_line(f"m{i}", f"2026-10-09T{10 + i:02d}:00:00Z", tokens, model=model)
            for i, (model, tokens) in enumerate(records.items())
        ],
    )


def test_two_same_family_names_inside_the_band_name_neither(tmp_path):
    """opus-4-7 and opus-4-8 both hold opus-4-6's quantity: no single pairing."""
    cache, scan = family_fixture(
        tmp_path,
        {"claude-opus-4-6": 1_000_000, "claude-opus-4-7": 1_010_000, "claude-opus-4-8": 990_000},
        {"claude-opus-4-7": 1_010_000, "claude-opus-4-8": 990_000},
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    row = {r["name"]: r for r in block["rows"]}["claude-opus-4-6"]
    assert row["band"] == "ambiguous"
    assert row["sibling"] is None
    assert sorted(row["sibling_candidates"]) == ["claude-opus-4-7", "claude-opus-4-8"]
    assert block["verdict"] == "name_pair_ambiguous"
    text = " ".join(quotamirror.render_quiet(payload).split())
    assert "claude-opus-4-6" in text
    assert "claude-opus-4-7" in text and "claude-opus-4-8" in text
    assert "no single pairing" in text


def test_one_candidate_inside_the_band_pairs_and_counts_the_other(tmp_path):
    """Only opus-4-7 holds opus-4-6's quantity; opus-4-8 fits the family, not the number."""
    cache, scan = family_fixture(
        tmp_path,
        {"claude-opus-4-6": 1_000_000, "claude-opus-4-7": 1_004_000, "claude-opus-4-8": 50_000_000},
        {"claude-opus-4-7": 1_004_000, "claude-opus-4-8": 50_000_000},
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    row = {r["name"]: r for r in payload["arbitration"]["names"]["rows"]}["claude-opus-4-6"]
    assert row["band"] == "paired"
    assert row["sibling"] == "claude-opus-4-7"
    assert sorted(row["sibling_candidates"]) == ["claude-opus-4-7", "claude-opus-4-8"]
    text = " ".join(quotamirror.render_quiet(payload).split())
    assert "1 other same-family name" in text


def test_no_candidate_inside_the_band_prints_how_many_fit_the_family(tmp_path):
    cache, scan = family_fixture(
        tmp_path,
        {"claude-opus-4-6": 1_000_000, "claude-opus-4-7": 50_000_000, "claude-opus-4-8": 70_000_000},
        {"claude-opus-4-7": 50_000_000, "claude-opus-4-8": 70_000_000},
    )
    payload = quotamirror.quiet_days(cache, scan, min_tokens=0)
    block = payload["arbitration"]["names"]
    row = {r["name"]: r for r in block["rows"]}["claude-opus-4-6"]
    assert row["band"] == "apart"
    assert row["sibling"] is None
    assert sorted(row["sibling_candidates"]) == ["claude-opus-4-7", "claude-opus-4-8"]
    assert block["verdict"] == "one_sided_names"
    text = " ".join(quotamirror.render_quiet(payload).split())
    assert "2 same-family name(s) on the records" in text
    assert "none holds its quantity" in text
