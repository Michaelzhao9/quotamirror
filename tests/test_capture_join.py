"""The capture row's two absences, and the window it never named.

`capture` answers one question: was a day with no transcript ever written, or
was it never written at all? Its evidence is a prompt history joined to the
transcript tree by directory name. Two different things can make that join come
back empty, and the row used to print one number for both:

* the directory exists on disk and holds no transcript -> the transcripts were
  captured and removed, which is evidence;
* no directory with that name exists on disk -> the join failed (a renamed or
  moved project), and a missing transcript there says nothing about removal.

The same row also counted prompts over the whole history, so inside a reading
narrowed by `--since` it printed a day count larger than the window with no
span beside it.
"""

import json
from pathlib import Path

import quotamirror


def build_cache(days):
    return {
        "version": 5,
        "lastComputedDate": max(days) if days else "2026-10-25",
        "dailyActivity": [{"date": d, "messageCount": 10} for d in days],
        "dailyModelTokens": [
            {"date": d, "tokensByModel": {"m": t}} for d, t in days.items()
        ],
        "modelUsage": {},
    }


def write_history(path, rows):
    """rows: [(day, project, prompts)] -> history.jsonl entries."""
    with Path(path).open("w") as handle:
        for day, project, count in rows:
            for i in range(count):
                handle.write(
                    json.dumps(
                        {
                            "display": f"prompt {i}",
                            "project": project,
                            "sessionId": f"{day}-{i}",
                            "timestamp": quotamirror.epoch_millis(day),
                        }
                    )
                    + "\n"
                )


def make_dir(projects, project):
    """Create the empty project directory the history's name maps to."""
    folder = Path(projects) / quotamirror.project_dir_name(project)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# --- the two kinds of empty join -------------------------------------------


def test_a_directory_on_disk_with_no_transcript_is_counted_as_removal(tmp_path):
    projects = tmp_path / "projects"
    make_dir(projects, "/Users/dev/api")
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-03-02", "/Users/dev/api", 2)])
    cache = build_cache({"2026-03-02": 100})

    block = quotamirror.capture_census(cache, projects, history)

    row = block["dirs"][0]
    assert row["dir_exists"] is True
    assert row["matched"] is False
    assert block["prompts_without_records"] == 2
    assert block["prompt_days_without_records"] == 1
    assert block["dirs_missing"] == 0
    assert block["prompts_without_directory"] == 0
    assert block["verdict"] == "prompt_unbacked"


def test_prompts_in_a_directory_that_does_not_exist_are_not_a_removal_claim(tmp_path):
    projects = tmp_path / "projects"
    projects.mkdir(parents=True)
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-03-02", "/Users/dev/gone", 3)])
    cache = build_cache({"2026-03-02": 100})

    block = quotamirror.capture_census(cache, projects, history)

    row = block["dirs"][0]
    assert row["dir_exists"] is False
    assert block["prompts_without_records"] == 0
    assert block["dirs_missing"] == 1
    assert block["prompts_without_directory"] == 3
    # Nothing can be concluded about removal from a join that never happened.
    assert block["verdict"] == "prompt_join_failed"


def test_the_row_counts_the_joined_days_and_names_the_failed_joins(tmp_path):
    projects = tmp_path / "projects"
    make_dir(projects, "/Users/dev/api")
    history = tmp_path / "history.jsonl"
    write_history(
        history,
        [("2026-03-02", "/Users/dev/api", 2), ("2026-03-03", "/Users/dev/renamed", 4)],
    )
    cache = build_cache({"2026-03-02": 100, "2026-03-03": 100})

    block = quotamirror.capture_census(cache, projects, history)
    text = " ".join(" ".join(quotamirror._capture_line(block)).split())

    assert block["verdict"] == "prompt_unbacked"
    assert block["prompts_without_records"] == 2
    assert block["prompts_without_directory"] == 4
    # The removal claim names its own count, its span, and what it left out.
    assert "2 prompt(s) over 1 day(s) (2026-03-02..2026-03-02)" in text
    assert "4 prompt(s) in 1 directory name(s)" in text
    assert "no directory on disk" in text
    assert "failed join" in text
    assert all(len(line) <= 80 for line in quotamirror._capture_line(block))


# --- the window the row never named ---------------------------------------


def test_a_declared_window_is_named_and_the_subset_counted(tmp_path):
    projects = tmp_path / "projects"
    make_dir(projects, "/Users/dev/api")
    history = tmp_path / "history.jsonl"
    write_history(
        history,
        [
            ("2026-01-05", "/Users/dev/api", 1),
            ("2026-03-02", "/Users/dev/api", 2),
            ("2026-03-04", "/Users/dev/api", 3),
        ],
    )
    cache = build_cache({"2026-03-02": 100, "2026-03-04": 100})

    block = quotamirror.capture_census(
        cache, projects, history, window=("2026-03-01", "2026-03-31")
    )
    text = " ".join(" ".join(quotamirror._capture_line(block)).split())

    assert block["window"] == ["2026-03-01", "2026-03-31"]
    assert block["prompts_without_records"] == 6
    assert block["prompts_without_records_in_window"] == 5
    assert block["prompt_days_without_records_in_window"] == 2
    assert "5 of them on 2 day(s) inside 2026-03-01..2026-03-31" in text
    assert all(len(line) <= 80 for line in quotamirror._capture_line(block))


def test_no_prompt_day_inside_the_window_says_so_instead_of_zero(tmp_path):
    projects = tmp_path / "projects"
    make_dir(projects, "/Users/dev/api")
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-01-05", "/Users/dev/api", 2)])
    cache = build_cache({"2026-03-02": 100})

    block = quotamirror.capture_census(
        cache, projects, history, window=("2026-03-01", "2026-03-31")
    )
    text = " ".join(" ".join(quotamirror._capture_line(block)).split())

    assert block["prompts_without_records_in_window"] == 0
    assert block["prompt_days_without_records_in_window"] == 0
    assert "none of them falls inside 2026-03-01..2026-03-31" in text


def test_without_a_window_the_row_is_byte_identical_to_before(tmp_path):
    projects = tmp_path / "projects"
    make_dir(projects, "/Users/dev/api")
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-03-02", "/Users/dev/api", 2)])
    cache = build_cache({"2026-03-02": 100})

    block = quotamirror.capture_census(cache, projects, history)
    text = " ".join(quotamirror._capture_line(block))

    assert block["window"] is None
    assert block["prompts_without_records_in_window"] is None
    assert "inside" not in text
    assert "2026-03-02..2026-03-02" in text
    assert "-- prompt_unbacked" in text


# --- the capture screen must not answer "removed" for a join that failed ----


def test_the_capture_screen_does_not_call_a_failed_join_a_lost_day(tmp_path):
    projects = tmp_path / "projects"
    projects.mkdir(parents=True)
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-03-02", "/Users/dev/gone", 3)])
    cache = build_cache({"2026-03-02": 100})

    block = quotamirror.capture_census(cache, projects, history)
    screen = quotamirror.render_capture(block).splitlines()
    text = " ".join(" ".join(screen).split())

    assert "no directory on disk" in text
    assert "the store lost" not in text
    assert "what removed it is not answered here" in text


def test_a_removal_still_reads_as_a_loss_on_the_same_screen(tmp_path):
    projects = tmp_path / "projects"
    make_dir(projects, "/Users/dev/api")
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-03-02", "/Users/dev/api", 2)])
    cache = build_cache({"2026-03-02": 100})

    block = quotamirror.capture_census(cache, projects, history)
    text = " ".join(quotamirror.render_capture(block).split())

    assert "the store lost" in text
    assert "no directory on disk" not in text
