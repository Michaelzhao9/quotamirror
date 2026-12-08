"""Tests for the capture census' absent-directory cause.

An absent directory name is two findings the census used to print as one shrug:
the project's records may live under a different directory name (a renamed or
moved project - a failed join, and the join can be repaired by naming it), or
no transcript in the store may carry that working directory at all (the store
never held the project, so a rename explains nothing).

Each transcript record carries its own `cwd`, so the store can be asked. These
tests pin that answer, its scope, and its refusal when the store holds no cwd.
"""

import json
import subprocess
import sys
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


def write_records(projects, dir_name, days, cwd=None):
    """One transcript file per day; every record carries `cwd` when given."""
    folder = Path(projects) / dir_name
    folder.mkdir(parents=True, exist_ok=True)
    for day, count in days.items():
        path = folder / f"{day}.jsonl"
        with path.open("w") as handle:
            for i in range(count):
                record = {"timestamp": f"{day}T0{i % 9}:00:00Z", "type": "user"}
                if cwd:
                    record["cwd"] = cwd
                handle.write(json.dumps(record) + "\n")


def write_history(path, rows):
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


def census(tmp_path, history_rows, store):
    """store: [(dir_name, days, cwd)] -> the census block for this fixture."""
    projects = tmp_path / "projects"
    projects.mkdir()
    for dir_name, days, cwd in store:
        write_records(projects, dir_name, days, cwd=cwd)
    history = tmp_path / "history.jsonl"
    write_history(history, history_rows)
    return quotamirror.capture_census(build_cache({}), projects, history)


def test_cause_records_elsewhere_when_a_directory_carries_the_path(tmp_path):
    """The project's own path appears as another directory's cwd: the join can be repaired."""
    block = census(
        tmp_path,
        [("2026-10-01", "/Users/z/proj", 4)],
        [("-Users-z-old-name", {"2026-09-20": 3}, "/Users/z/proj")],
    )
    row = block["absent_dirs"]["rows"][0]
    assert row["cause"] == "records_elsewhere"
    assert [holder["dir"] for holder in row["holders"]] == ["-Users-z-old-name"]
    assert row["holders"][0]["records"] == 3
    assert block["absent_dirs"]["counts"]["records_elsewhere"] == 1


def test_cause_no_record_anywhere_when_no_directory_carries_the_path(tmp_path):
    """No transcript names that working directory, so a rename explains nothing."""
    block = census(
        tmp_path,
        [("2026-10-01", "/Users/z/proj", 4)],
        [("-Users-z-other", {"2026-09-20": 3}, "/Users/z/other")],
    )
    row = block["absent_dirs"]["rows"][0]
    assert row["cause"] == "no_record_anywhere"
    assert row["holders"] == []
    assert block["absent_dirs"]["counts"]["no_record_anywhere"] == 1


def test_cause_reports_its_own_scan_scope(tmp_path):
    """A count of files is not a claim about a corpus it did not open."""
    projects = tmp_path / "projects"
    projects.mkdir()
    write_records(projects, "-Users-z-a", {"2026-09-20": 1}, cwd="/Users/z/a")
    write_records(projects, "-Users-z-b", {"2026-09-20": 1}, cwd=None)
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-10-01", "/Users/z/proj", 2)])
    block = quotamirror.capture_census(build_cache({}), projects, history)
    absent = block["absent_dirs"]
    assert absent["files_scanned"] == 2
    assert absent["files_without_cwd"] == 1
    assert absent["basis"] == "first cwd in each transcript file"


def test_store_without_any_cwd_cannot_name_a_cause(tmp_path):
    """An unreadable axis prints no clause and says why, rather than guessing."""
    block = census(
        tmp_path,
        [("2026-10-01", "/Users/z/proj", 4)],
        [("-Users-z-old-name", {"2026-09-20": 3}, None)],
    )
    absent = block["absent_dirs"]
    assert absent["available"] is False
    assert absent["rows"] == []
    assert "working directory" in absent["reason"]
    line = " ".join(" ".join(quotamirror._capture_line(block)).split())
    assert "prompt_join_failed" in line
    assert "stored under" not in line
    assert "no transcript in the store carries" not in line


def test_text_names_where_the_records_are_and_where_they_are_not(tmp_path):
    """One absent name has records elsewhere, one has none: both are stated."""
    projects = tmp_path / "projects"
    projects.mkdir()
    write_records(projects, "-Users-z-old-name", {"2026-09-20": 3}, cwd="/Users/z/proj")
    write_records(projects, "-Users-z-other", {"2026-09-21": 1}, cwd="/Users/z/other")
    history = tmp_path / "history.jsonl"
    write_history(
        history,
        [("2026-10-01", "/Users/z/proj", 4), ("2026-10-02", "/Users/z/gone", 9)],
    )
    block = quotamirror.capture_census(build_cache({}), projects, history)
    line = " ".join(" ".join(quotamirror._capture_line(block)).split())
    assert "stored under -Users-z-old-name" in line
    assert "no transcript in the store carries" in line


def test_absent_dir_clause_fits_the_screen(tmp_path):
    """The clause folds inside 80 columns like every other quiet row."""
    projects = tmp_path / "projects"
    projects.mkdir()
    long_dir = "-Users-z-" + "very-long-project-name-" * 4
    write_records(projects, long_dir, {"2026-09-20": 3}, cwd="/Users/z/proj")
    history = tmp_path / "history.jsonl"
    write_history(
        history,
        [("2026-10-01", "/Users/z/proj", 4000), ("2026-10-02", "/Users/z/gone", 2500)],
    )
    block = quotamirror.capture_census(build_cache({}), projects, history)
    lines = quotamirror._capture_line(block)
    assert lines
    assert max(len(line) for line in lines) <= 80


def test_cli_capture_prints_the_cause(tmp_path):
    """The command itself, not only the function, carries the sentence."""
    projects = tmp_path / "projects"
    projects.mkdir()
    write_records(projects, "-Users-z-old-name", {"2026-09-20": 3}, cwd="/Users/z/proj")
    history = tmp_path / "history.jsonl"
    write_history(history, [("2026-10-01", "/Users/z/proj", 4)])
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps(build_cache({})))
    result = subprocess.run(
        [
            sys.executable,
            str(Path(quotamirror.__file__)),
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
    )
    assert result.returncode == 0, result.stderr
    assert "stored under -Users-z-old-name" in result.stdout
