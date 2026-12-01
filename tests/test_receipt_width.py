"""RED for r375: the nested receipt must fit a 80-column terminal.

The tool's whole claim is that a person can read the receipt in one screen.
At a real corpus the nested screen printed 17 of 27 lines wider than 80 columns
(longest 230), so the numbers that carry the claim were the ones scrolled off.
Wrapping must regroup words, never drop them, and a wrapped continuation must
stay under the label it belongs to.
"""

import quotamirror


def _payload(tmp_path):
    return quotamirror.nested_audit(tmp_path)


def test_a_line_wider_than_80_is_wrapped_under_its_own_label():
    label = "  sidechain share: "
    text = "54.1% of 260,882,213 non_cache_read_tokens over 47,444 messages (24,261 of 47,444 are sidechain messages, 51.1%)"

    out = quotamirror._fit([label + text])

    assert len(out) > 1
    assert out[0].startswith(label)
    for continuation in out[1:]:
        assert continuation.startswith(" " * len(label))
    assert all(len(line) <= 80 for line in out)


def test_a_line_without_a_label_is_wrapped_under_its_own_indent():
    text = "  " + "word " * 40

    out = quotamirror._fit([text])

    assert len(out) > 1
    assert all(len(line) <= 80 for line in out)
    assert all(line.startswith("  ") and not line.startswith("   ") for line in out)


def test_wrapping_never_drops_a_word():
    text = "  " + " ".join(f"w{i}" for i in range(60))

    out = quotamirror._fit([text])

    assert " ".join(out).split() == text.split()


def test_the_nested_receipt_fits_80_columns(tmp_path):
    screen = quotamirror.render_nested(_payload(tmp_path))

    wide = [line for line in screen.splitlines() if len(line) > 80]

    assert wide == []


def test_the_fitted_receipt_keeps_the_rule_paragraph_verbatim(tmp_path):
    rule = (
        "a total must declare includes_descendants (root / sidechain / root+sidechain), "
        "accounting (delta / cumulative) and a window with its basis "
        "(record_timestamp / declared_attribution); a share must print the count it was taken over"
    )

    screen = quotamirror.render_nested(_payload(tmp_path))
    collapsed = " ".join(screen.split())

    assert rule in collapsed
