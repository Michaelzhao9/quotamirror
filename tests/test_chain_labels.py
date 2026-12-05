"""One position, one label.

`reading_chain` labelled the saved priors "1", "2", ... and the freshly taken
reading "this run". A five-reading chain therefore printed

    4 -> this run  file_set_differs (files +890, ...)

while, five lines below on the same screen, the name rows numbered that same
side:

    left  x.jsonl -- last on reading 4, absent on reading 5

Two vocabularies for one position invite the reader to ask whether "this run"
is a reading at all, and which of the two rows to trust. The fixtures here are
synthetic; the screen that exposed it was taken over real bytes.
"""

import quotamirror


def reading(tag, files=2):
    return {
        "files": files,
        "bytes": 100 * files,
        "records": 3,
        "digest": "path-" + tag,
        "content_digest": tag,
    }


def two_priors_and_a_run():
    return quotamirror.reading_chain([reading("a"), reading("b")], reading("c"))


def test_the_current_reading_carries_its_position_as_its_label():
    chain = two_priors_and_a_run()
    assert [side["label"] for side in chain["readings"]] == ["1", "2", "3"]


def test_exactly_one_side_is_stamped_current():
    chain = two_priors_and_a_run()
    assert [side["current"] for side in chain["readings"]] == [False, False, True]


def test_pair_rows_do_not_carry_a_second_label_for_the_same_position():
    lines = quotamirror._chain_lines(two_priors_and_a_run())
    row = next(line for line in lines if line.startswith("    2 -> "))
    assert "2 -> 3" in row
    assert "this run" not in row


def test_the_phrase_this_run_appears_once_and_before_the_pair_rows():
    lines = quotamirror._chain_lines(two_priors_and_a_run())
    first_pair = next(
        index for index, line in enumerate(lines) if line.startswith("    2 -> ")
    )
    header = lines[:first_pair]
    assert any("this run" in line for line in header)
    assert "\n".join(lines).count("this run") == 1


def test_the_header_names_the_position_that_is_this_run():
    lines = quotamirror._chain_lines(two_priors_and_a_run())
    order = next(index for index, line in enumerate(lines) if line.startswith("    order"))
    header = " ".join(lines[:order])
    assert "reading 3 is this run" in header


def test_no_chain_line_is_wider_than_the_screen():
    lines = quotamirror._chain_lines(two_priors_and_a_run())
    assert max(len(line) for line in lines) <= 80
