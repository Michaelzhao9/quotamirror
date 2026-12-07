"""Tests for the capture census (`capture`).

The witness axis says a billed day holds no record. It cannot say whether the
day's transcript was ever written. The prompt history is a second local store
that survives transcript cleanup: if it records prompts typed in a project
directory on days that directory's transcripts do not cover, the transcripts
are missing rather than the day being idle.

Fixtures are synthetic: a receipt day table, a project tree, and a history file.
"""

import json
import subprocess
import sys
from pathlib import Path

import quotamirror


def build_cache(days):
    """days: {date: tokens} -> a stats-cache with a dailyModelTokens table."""
    return {
        "version": 5,
        "lastComputedDate": max(days) if days else "2026-10-25",
        "dailyActivity": [{"date": d, "messageCount": 10} for d in days],
        "dailyModelTokens": [
            {"date": d, "tokensByModel": {"m": t}} for d, t in days.items()
        ],
        "modelUsage": {},
    }


def write_records(projects, project, days):
    """One transcript file per day holding `days[day]` timestamped records."""
    folder = Path(projects) / quotamirror.project_dir_name(project)
    folder.mkdir(parents=True, exist_ok=True)
    for day, count in days.items():
        path = folder / f"{day}.jsonl"
        with path.open("w") as handle:
            for i in range(count):
                handle.write(
                    json.dumps(
                        {"timestamp": f"{day}T0{i % 9}:00:00Z", "type": "user"}
                    )
                    + "\n"
                )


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


def test_hole_days_count_prompt_days_without_a_transcript(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api", {"2026-10-28": 3, "2026-10-29": 2})
    history = tmp_path / "history.jsonl"
    write_history(
        history,
        [
            ("2026-10-03", "/Users/dev/api", 4),
            ("2026-10-04", "/Users/dev/api", 2),
            ("2026-10-28", "/Users/dev/api", 5),
        ],
    )
    cache = build_cache({"2026-10-03": 100, "2026-10-28": 200})

    block = quotamirror.capture_census(cache, projects, history)

    row = block["dirs"][0]
    assert row["project"] == "/Users/dev/api"
    assert row["prompt_days"] == 3
    assert row["record_days"] == 2
    assert row["hole_days"] == 2
    assert row["prompts_on_hole_days"] == 6
    assert row["verdict"] == "hole"
    assert block["verdict"] == "capture_holes"


def test_a_directory_covered_on_every_prompt_day_has_no_hole(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api2", {"2026-10-03": 1, "2026-10-04": 1})
    history = tmp_path / "history.jsonl"
    write_history(
        history,
        [("2026-10-03", "/Users/dev/api2", 2), ("2026-10-04", "/Users/dev/api2", 1)],
    )
    cache = build_cache({"2026-10-03": 100, "2026-10-04": 100})

    block = quotamirror.capture_census(cache, projects, history)

    row = block["dirs"][0]
    assert row["hole_days"] == 0
    assert row["verdict"] == "covered"
    assert block["verdict"] == "no_hole"


def test_billed_days_with_no_record_are_split_by_prompt_witness(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api", {"2026-10-01": 2})
    history = tmp_path / "history.jsonl"
    write_history(
        history,
        [("2026-10-03", "/Users/dev/api", 1), ("2026-10-14", "/Users/dev/api", 3)],
    )
    cache = build_cache(
        {
            "2026-10-01": 100,
            "2026-10-03": 100,
            "2026-10-14": 100,
            "2026-10-16": 100,
        }
    )

    block = quotamirror.capture_census(cache, projects, history)

    assert block["billed_days_without_records"] == 3
    assert block["of_which_prompted"] == 2
    assert block["of_which_unwitnessed"] == 1


def test_a_project_with_no_directory_is_reported_not_dropped(tmp_path):
    projects = tmp_path / "projects"
    (projects / "-Users-dev-other").mkdir(parents=True)
    assert quotamirror.project_dir_name("/Users/dev/clients/acme-bot") == (
        "-Users-dev-clients-acme-bot"
    )
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-02-10", "/Users/dev/clients/acme-bot", 2)])
    cache = build_cache({"2026-02-10": 100})

    block = quotamirror.capture_census(cache, projects, history)

    row = block["dirs"][0]
    assert row["matched"] is False
    assert row["verdict"] == "no_records"
    assert block["unmatched_projects"] == 1
    # Nothing survives for that directory, so no within-directory calibration
    # exists - and the directory itself is not on disk, so the empty join is a
    # failed join: the prompt history alone cannot say the transcripts were
    # removed. (Before 0.110 this read prompt_unbacked, which claimed removal
    # from a directory that was never found.)
    assert row["dir_exists"] is False
    assert block["verdict"] == "prompt_join_failed"


def test_missing_history_is_not_measured(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api", {"2026-10-28": 1})
    cache = build_cache({"2026-10-28": 100})

    block = quotamirror.capture_census(cache, projects, tmp_path / "absent.jsonl")

    assert block["available"] is False
    assert block["verdict"] == "not_measured"
    assert "history" in block["reason"]


def test_the_closing_sentence_stops_calling_the_gap_unexplained(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api", {"2026-10-28": 2})
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-10-03", "/Users/dev/api", 3), ("2026-10-28", "/Users/dev/api", 1)])
    block = quotamirror.capture_census(
        build_cache({"2026-10-03": 100, "2026-10-28": 100}), projects, history
    )

    clause = quotamirror._capture_clause(block)

    assert "capture row" in clause
    assert "removed" in clause
    # A census that measured nothing may not silently drop the old sentence
    # that says the cause is not answered here.
    assert quotamirror._capture_clause({"available": False}) == ""
    assert quotamirror._capture_clause({"available": True, "verdict": "no_hole"}) == ""


def test_the_quiet_row_names_the_directory_and_fits(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api", {"2026-10-28": 2})
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-10-03", "/Users/dev/api", 3), ("2026-10-28", "/Users/dev/api", 1)])
    cache = build_cache({"2026-10-03": 100, "2026-10-28": 100})
    block = quotamirror.capture_census(cache, projects, history)

    row = quotamirror._capture_line(block)

    assert row
    assert all(len(line) <= 80 for line in row)
    assert "/Users/dev/api" in "\n".join(row)
    assert "captured and removed" in " ".join(row)


def test_a_census_with_no_history_has_no_quiet_row(tmp_path):
    block = quotamirror.capture_census(
        build_cache({"2026-10-28": 100}), tmp_path / "projects", tmp_path / "absent.jsonl"
    )
    assert quotamirror._capture_line(block) == []


def test_cli_capture_prints_json_and_lines_fit(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api", {"2026-10-28": 2})
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-10-03", "/Users/dev/api", 3), ("2026-10-28", "/Users/dev/api", 1)])
    cache = tmp_path / "stats-cache.json"
    cache.write_text(json.dumps(build_cache({"2026-10-03": 100, "2026-10-28": 100})))

    run = subprocess.run(
        [
            sys.executable,
            "quotamirror.py",
            "capture",
            "--path",
            str(cache),
            "--projects",
            str(projects),
            "--history",
            str(history),
            "--json",
        ],
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parent.parent),
    )
    assert run.returncode == 0, run.stderr
    payload = json.loads(run.stdout)
    assert payload["verdict"] == "capture_holes"

    text = subprocess.run(
        [
            sys.executable,
            "quotamirror.py",
            "capture",
            "--path",
            str(cache),
            "--projects",
            str(projects),
            "--history",
            str(history),
        ],
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parent.parent),
    ).stdout
    assert text.strip()
    assert all(len(line) <= 80 for line in text.splitlines())


def test_a_capture_row_rewrites_a_sentence_that_still_called_the_gap_unexplained(tmp_path):
    projects = tmp_path / "projects"
    write_records(projects, "/Users/dev/api", {"2026-10-28": 2})
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-10-03", "/Users/dev/api", 3), ("2026-10-28", "/Users/dev/api", 1)])
    capture = quotamirror.capture_census(
        build_cache({"2026-10-03": 100, "2026-10-28": 100}), projects, history
    )

    arbitration = {
        "verdict": "neither",
        "reason": (
            "neither transcript figure is within tolerance of the receipt, so repeated writes "
            "do not account for the gap on their own and the remainder is not explained here"
        ),
    }
    quotamirror.close_capture_gap(arbitration, capture)

    assert "not explained here" not in arbitration["reason"]
    assert "capture row" in arbitration["reason"]

    # A census that measured nothing leaves the sentence exactly as it was.
    untouched = {"verdict": "neither", "reason": "the remainder is not explained here"}
    quotamirror.close_capture_gap(untouched, {"available": False})
    assert untouched["reason"] == "the remainder is not explained here"

    # A verdict that already names its own cause is not rewritten either.
    matched = {"verdict": "record_sum_matches", "reason": "the gap is a repeated-write artifact"}
    quotamirror.close_capture_gap(matched, capture)
    assert matched["reason"] == "the gap is a repeated-write artifact"
