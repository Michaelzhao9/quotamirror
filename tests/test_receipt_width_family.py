"""Every receipt fits a terminal, not only `nested`.

0.82.0 gave `nested` an 80-column contract. The other commands were never
measured. On a real cache and a real transcript corpus seven of ten printed
rows wider than 80 columns -- `compare` 28 of 56 lines (max 218), `recent`
11 of 25 (158), `scan` 6 of 30 (142), `loop` 3 of 18 (132), `units` 4 of 16
(122), `drift` 11 of 37 (118), `revise` 71 of 84 (91) -- while `capture` and
`quiet` fit already. The widest rows are the ones carrying the verdict, so
the number that decides the claim is the one that scrolls off.

These tests hold the whole family to the same contract: reflow, never
reword. Every line fits, and the words that survive the reflow are the same
words, in the same order -- a long model name is never broken, never dropped.

All fixtures are synthetic.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import quotamirror

LONG = "claude-opus-4-6-20260101-an-unreasonably-long-model-identifier"


def build_cache():
    return {
        "version": 5,
        "dailyModelTokensVersion": 5,
        "lastComputedDate": "2026-05-09",
        "totalSessions": 1,
        "totalMessages": 2,
        "dailyActivity": [
            {"date": "2026-05-09", "messageCount": 2, "sessionCount": 1, "toolCallCount": 0}
        ],
        "dailyModelTokens": [
            {"date": "2026-05-09", "tokensByModel": {LONG: 1_234_567, "claude-haiku": 7_654}}
        ],
        "modelUsage": {
            LONG: {
                "inputTokens": 11,
                "outputTokens": 1_234_556,
                "cacheReadInputTokens": 8_000_000,
                "cacheCreationInputTokens": 0,
                "webSearchRequests": 0,
                "costUSD": 0,
                "contextWindow": 0,
                "maxOutputTokens": 0,
            },
            "claude-haiku": {
                "inputTokens": 7,
                "outputTokens": 7_647,
                "cacheReadInputTokens": 0,
                "cacheCreationInputTokens": 0,
                "webSearchRequests": 0,
                "costUSD": 0,
                "contextWindow": 0,
                "maxOutputTokens": 0,
            },
        },
    }


def usage_line(tokens, ts, session="s1", model=LONG):
    return {
        "type": "assistant",
        "sessionId": session,
        "timestamp": ts,
        "message": {
            "id": f"msg_{ts}_{tokens}",
            "model": model,
            "usage": {
                "input_tokens": tokens,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


def write_corpus(tmp_path):
    cache = tmp_path / "stats-cache.json"
    cache.write_text(json.dumps(build_cache()), encoding="utf-8")

    transcripts = tmp_path / "projects"
    transcripts.mkdir()
    (transcripts / "a.jsonl").write_text(
        "".join(
            json.dumps(usage_line(1_000_000, f"2026-05-0{d}T10:00:00Z")) + "\n"
            for d in (7, 8, 9)
        ),
        encoding="utf-8",
    )
    (transcripts / "b.jsonl").write_text(
        json.dumps(usage_line(500_000, "2026-05-09T11:00:00Z", session="s2")) + "\n",
        encoding="utf-8",
    )

    rollouts = tmp_path / "rollouts"
    rollouts.mkdir()
    (rollouts / "rollout-2026-05-09T00-00-00.jsonl").write_text(
        "".join(
            json.dumps(line) + "\n"
            for line in (
                {"timestamp": "2026-05-09T10:00:00Z", "type": "session_meta",
                 "payload": {"session_id": "c1", "timestamp": "2026-05-09T10:00:00Z"}},
                {"timestamp": "2026-05-09T10:01:00Z", "type": "turn_context",
                 "payload": {"model": "gpt-5.1-codex", "turn_id": "t1"}},
                {"timestamp": "2026-05-09T10:02:00Z", "type": "event_msg",
                 "payload": {"type": "token_count", "info": {
                     "total_token_usage": {"total_tokens": 900_000, "input_tokens": 900_000},
                     "last_token_usage": {"total_tokens": 900_000, "input_tokens": 900_000}}}},
            )
        ),
        encoding="utf-8",
    )
    older = tmp_path / "stats-cache-old.json"
    old = build_cache()
    old["version"] = 4
    old["modelUsage"][LONG].pop("maxOutputTokens")
    old["modelUsage"][LONG].pop("cacheCreationInputTokens")
    older.write_text(json.dumps(old), encoding="utf-8")
    return cache, transcripts, rollouts, older


# The same corpus, same code, with `_fit` stubbed out: that screen is the
# unfitted word stream the fitted one must reproduce exactly.
UNFIT = (
    "import sys, quotamirror\n"
    "quotamirror._fit = lambda lines, width=80: list(lines)\n"
    "raise SystemExit(quotamirror.main(sys.argv[1:]))\n"
)


def run_fitted(args):
    proc = subprocess.run(
        [sys.executable, str(Path(quotamirror.__file__)), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def run_unfitted(args, repo):
    env = dict(os.environ, PYTHONPATH=str(repo))
    proc = subprocess.run(
        [sys.executable, "-c", UNFIT, *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


COMMANDS = {
    "scan": lambda p: ["scan", "--path", str(p[0])],
    "units": lambda p: ["units", "--path", str(p[0])],
    "recent": lambda p: ["recent", "--path", str(p[1])],
    "compare": lambda p: ["compare", "--path", str(p[0]),
                          "--claude-transcripts", str(p[1]), "--codex", str(p[2])],
    "loop": lambda p: ["loop", "--path", str(p[1])],
    # drift diffs this receipt against the last OTHER version recorded, so the
    # fixture records v5 first and then rewrites the file as v4 with one priced
    # field gone -- otherwise the screen is a two-line `no_baseline`.
    "drift": lambda p: ["drift", "--path", str(p[4]), "--store", str(p[3]),
                        "--no-record"],
    "revise": lambda p: ["revise", "--path", str(p[0]), "--store", str(p[3]),
                         "--no-record"],
}


@pytest.fixture
def corpus(tmp_path):
    cache, transcripts, rollouts, older = write_corpus(tmp_path)
    store = tmp_path / "shapes.json"
    # record v5 so the v4 file drawn from the same builder has a baseline
    first = subprocess.run(
        [sys.executable, str(Path(quotamirror.__file__)), "drift",
         "--path", str(cache), "--store", str(store)],
        capture_output=True, text=True, check=False,
    )
    assert first.returncode == 0, first.stderr
    return str(cache), str(transcripts), str(rollouts), str(store), str(older)


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_the_screen_fits_eighty_columns_keeping_every_word(corpus, name):
    args = COMMANDS[name](corpus)
    repo = Path(quotamirror.__file__).parent
    fitted = run_fitted(args)
    unfitted = run_unfitted(args, repo)

    wide = [(len(line), line) for line in fitted.splitlines() if len(line) > 80]
    # A path or an identifier is one word; splitting it would print something
    # that is not the value, so a line holding exactly one over-long token is
    # allowed and every other over-wide line is a defect.
    offending = [row for row in wide if len(row[1].split()) > 1]
    assert offending == [], f"{name} printed {len(offending)} wrap-able line(s) over 80: {offending[:3]}"

    # Reflow, not reword: same words, same order, only the break points move.
    assert fitted.split() == unfitted.split(), f"{name} changed the words while fitting"
