"""quotamirror: a receipt for agent usage meters that cannot answer in dollars."""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import textwrap
import unicodedata
from pathlib import Path
from typing import Any

from datetime import date, datetime, timedelta, timezone

TOKEN_BUCKETS = (
    "inputTokens",
    "outputTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
)


def _tokens_for(usage):
    return sum(int(usage.get(b) or 0) for b in TOKEN_BUCKETS)


def summarize(cache, today=None):
    models = cache.get("modelUsage") or {}

    by_model = {}
    for name, usage in models.items():
        by_model[name] = {"tokens": _tokens_for(usage)}
    total = sum(m["tokens"] for m in by_model.values())
    for entry in by_model.values():
        entry["share"] = (entry["tokens"] / total) if total else 0.0

    priced = {}
    unpriced = []
    for name, usage in models.items():
        cost = float(usage.get("costUSD") or 0)
        if cost > 0:
            priced[name] = cost
        elif by_model[name]["tokens"] > 0:
            unpriced.append(name)

    if priced:
        dollars = {
            "status": "vendor_reported",
            "usd": round(sum(priced.values()), 6),
            "models_with_zero_unpriced": len(unpriced),
            "reason": (
                f"{len(unpriced)} of {len(by_model)} models carry costUSD = 0.00 "
                "while their token counts are non-zero; the sum covers only priced models"
            ),
        }
    else:
        models_seen = len(by_model)
        dollars = {
            "status": "unknown",
            "usd": None,
            "models_with_zero_unpriced": len(unpriced),
            "reason": (
                "this receipt carries no modelUsage entries, so no model carries a "
                "price and 0.00 is an absent meter, not a free one"
                if not models_seen
                else (
                    f"{len(unpriced)} of {models_seen} models record costUSD = 0.00 while "
                    f"{total:,} tokens were seen; 0.00 is the meter's placeholder, not a price"
                )
            ),
        }

    _, daily_per_day = _daily_totals(cache)
    day_series = [{"date": name, "tokens": daily_per_day[name]} for name in sorted(daily_per_day)]
    busiest_day = max(day_series, key=lambda d: d["tokens"]) if day_series else None

    # An empty `modelUsage` makes the lifetime total an empty sum, not a measurement.
    # Report the absence instead, and name the day view when that view does hold tokens.
    measured = bool(by_model)
    day_view_total = sum(daily_per_day.values())

    return {
        "tokens": {
            "total": total,
            "by_model": by_model,
            "measured": measured,
            "reason": None
            if measured
            else (
                "this receipt carries no modelUsage entries, so the file holds no "
                "lifetime total to report"
            ),
            "day_view_total": day_view_total,
            "day_view_days": len(daily_per_day),
        },
        "dollars": dollars,
        "models_total": len(by_model),
        "attribution": _attribution(cache, by_model),
        "coverage": _coverage(cache, daily_per_day),
        "days": day_series,
        "busiest_day": busiest_day,
        "as_of": cache.get("lastComputedDate"),
        "stale_days": _stale_days(cache.get("lastComputedDate"), today),
    }


def _stale_days(as_of, today):
    if not as_of or not today:
        return None
    return (date.fromisoformat(str(today)) - date.fromisoformat(str(as_of))).days


def _coverage(cache, daily_per_day):
    activity_days = sorted(
        row.get("date")
        for row in cache.get("dailyActivity") or []
        if row.get("date")
    )
    token_days = sorted(daily_per_day)
    return {
        "activity_days": len(activity_days),
        "token_days": len(token_days),
        "activity_without_tokens": sorted(set(activity_days) - set(token_days)),
        "tokens_without_activity": sorted(set(token_days) - set(activity_days)),
        "activity_first": activity_days[0] if activity_days else None,
        "activity_last": activity_days[-1] if activity_days else None,
        "tokens_first": token_days[0] if token_days else None,
        "tokens_last": token_days[-1] if token_days else None,
    }


def _daily_totals(cache):
    per_model = {}
    per_day = {}
    for row in cache.get("dailyModelTokens") or []:
        date = row.get("date")
        tokens_by_model = row.get("tokensByModel") or {}
        day_total = 0
        for model, tokens in tokens_by_model.items():
            value = int(tokens or 0)
            per_model[model] = per_model.get(model, 0) + value
            day_total += value
        if date:
            per_day[date] = per_day.get(date, 0) + day_total
    return per_model, per_day


CAPACITY_FIELDS = ("contextWindow", "maxOutputTokens")


def _any_tokens(models):
    return any(_tokens_for(entry) > 0 for entry in models.values() if isinstance(entry, dict))


def _declared_totals(cache):
    return {
        "totalMessages": cache.get("totalMessages"),
        "totalSessions": cache.get("totalSessions"),
    }


def _classify_series(name, total, declared):
    matches = [
        key
        for key, value in declared.items()
        if value is not None and total != 0 and int(value) == total
    ]
    if matches:
        return {
            "name": name,
            "sum": total,
            "verdict": "unit_inferred",
            "unit": "messages" if matches[0] == "totalMessages" else "sessions",
            "matched_total": matches[0],
        }
    return {
        "name": name,
        "sum": total,
        "verdict": "no_declared_total",
        "unit": None,
        "matched_total": None,
    }


def _series(cache):
    declared = _declared_totals(cache)
    columns = {}
    for row in cache.get("dailyActivity") or []:
        for key, value in row.items():
            if key == "date" or isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                columns[key] = columns.get(key, 0) + int(value)
    series = [
        _classify_series(f"dailyActivity.{name}", total, declared)
        for name, total in columns.items()
    ]
    hours = cache.get("hourCounts") or {}
    if hours:
        series.append(
            _classify_series("hourCounts", sum(int(v or 0) for v in hours.values()), declared)
        )
    return series


PERCENT_WORDS = {
    "pct",
    "percent",
    "percentage",
    "utilization",
    "utilisation",
    "ratio",
    "share",
}

WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def _words(name):
    words = []
    for part in re.split(r"[^A-Za-z0-9]+", str(name)):
        words.extend(match.group(0).lower() for match in WORD_RE.finditer(part))
    return words


def _is_percent_name(name):
    return any(word in PERCENT_WORDS for word in _words(name))


def _walk_numbers(node, prefix=""):
    if isinstance(node, dict):
        for key, value in node.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            yield from _walk_numbers(value, name)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_numbers(value, prefix)
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        yield prefix, node


def _percent_audit(cache):
    seen = {}
    for name, value in _walk_numbers(cache):
        leaf = name.rsplit(".", 1)[-1]
        if not _is_percent_name(leaf):
            continue
        seen[name] = max(seen.get(name, value), value)
    suspect = [
        {"field": name, "max": value, "verdict": "suspect_fraction"}
        for name, value in sorted(seen.items())
        if 0 < value <= 1
    ]
    return {"audited": len(seen), "suspect": suspect}


def audit_units(cache):
    models = cache.get("modelUsage") or {}
    zeros = []
    if _any_tokens(models):
        for field in CAPACITY_FIELDS:
            present = [
                int(entry.get(field) or 0)
                for entry in models.values()
                if isinstance(entry, dict) and field in entry
            ]
            if present and all(value == 0 for value in present):
                zeros.append(
                    {
                        "field": field,
                        "models": len(models),
                        "present": len(present),
                        "zeros": len(present),
                        "verdict": "all_zero",
                    }
                )
    audit = {
        "zeros": zeros,
        "series": _series(cache),
        "percents": _percent_audit(cache),
        "capacity": {
            "models": len([e for e in models.values() if isinstance(e, dict)]),
            "audited": bool(_any_tokens(models)),
        },
    }
    return audit


def _capacity_absence(payload):
    """The sentence for the case where no zero field was found.

    It must name the population it was taken over: 'nothing is wrong' over zero
    models is not an all-clear, it is a claim about a file nobody read.
    """
    capacity = payload.get("capacity") or {}
    models = capacity.get("models", 0)
    if models == 0:
        return (
            "0 modelUsage entries in this receipt - no capacity field can be audited, "
            "and none is claimed to be absent"
        )
    if not capacity.get("audited", True):
        return (
            f"{models} model(s) carry no tokens, so a zero capacity cannot be told apart "
            "from an unreported one - not audited"
        )
    return f"none of {models} model(s) has a field that is zero on every model"


def render_units(payload):
    lines = ["UNITS - magnitude audit of the meter's own fields", ""]
    lines.append("CAPACITY (a field that is present where zero is not a possible value)")
    zeros = payload.get("zeros") or []
    if not zeros:
        lines.append(f"  {_capacity_absence(payload)}")
    for row in zeros:
        lines.append(
            f"  {row['field']:<24} {row['zeros']} of {row['present']} present values are zero "
            f"across {row['models']} models"
        )
        lines.append(
            "    zero everywhere: any consumer that divides tokens by this field either "
            "crashes on divide-by-zero or reports 0% forever"
        )
    lines.append("")

    lines.append("SERIES (what each count is counting, inferred by exact arithmetic)")
    series = payload.get("series") or []
    if not series:
        lines.append("  no aggregate series in this file")
    for row in series:
        if row["verdict"] == "unit_inferred":
            lines.append(
                f"  {row['name']:<28} sums to {_fmt(row['sum'])} = {row['unit']} "
                f"(matches {row['matched_total']})"
            )
        else:
            lines.append(
                f"  {row['name']:<28} sums to {_fmt(row['sum'])} - no declared total matches, "
                "unit unknown"
            )
    lines.append("")

    lines.append("PERCENTS (a fraction printed as a percent is off by 100x)")
    percents = payload.get("percents") or {"audited": 0, "suspect": []}
    if not percents["suspect"]:
        lines.append(
            f"  no percent-named field holds a fraction in (0, 1] "
            f"({percents['audited']} audited)"
        )
    for row in percents["suspect"]:
        lines.append(
            f"  {row['field']:<24} max {row['max']} - suspect_fraction: "
            "if the reader multiplies by 100 this is a 100x overstatement"
        )
    return _receipt(lines)


CUMULATIVE_RATIO_FLOOR = 1.25
CUMULATIVE_GROWTH_FLOOR = 1.5
DATE_WORDS = ("date", "day")


def _date_series(cache):
    """Every date-keyed list in the receipt, flattened to {name: [values in date order]}.

    Numeric columns stay one series each; a column holding a map of numbers
    (a per-model breakdown of one day) collapses to a single series, because
    the question this audit asks is about the *day total*, not a model split.
    """
    series = {}
    for key, rows in cache.items():
        if not isinstance(rows, list) or not rows:
            continue
        if not all(isinstance(row, dict) for row in rows):
            continue
        columns = set()
        for row in rows:
            columns.update(row)
        date_key = next(
            (name for name in sorted(columns) if any(w in str(name).lower() for w in DATE_WORDS)),
            None,
        )
        if date_key is None:
            continue
        ordered = sorted(rows, key=lambda row: str(row.get(date_key)))
        for column in sorted(columns):
            if column == date_key:
                continue
            values = [row.get(column) for row in ordered]
            if all(isinstance(v, bool) for v in values) or all(v is None for v in values):
                continue
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
                series[f"{key}.{column}"] = [int(v) for v in values]
            elif all(isinstance(v, dict) for v in values):
                series[f"{key}.{column}"] = [
                    sum(
                        int(x)
                        for x in v.values()
                        if isinstance(x, (int, float)) and not isinstance(x, bool)
                    )
                    for v in values
                ]
    return series


def _series_shape(name, values, declared):
    total = sum(values)
    last = values[-1] if values else 0
    row = {
        "name": name,
        "points": len(values),
        "sum": total,
        "first": values[0] if values else 0,
        "last": last,
        "max": max(values) if values else 0,
        "monotone": False,
        "last_matches": None,
        "sum_over_last": None,
        "verdict": "insufficient",
    }
    if len(values) < 3:
        return row
    row["monotone"] = all(b >= a for a, b in zip(values, values[1:]))
    if not row["monotone"]:
        row["verdict"] = "incremental"
        return row
    matched = next(
        (
            key
            for key, value in declared.items()
            if value is not None and last > 0 and int(value) == last and total != last
        ),
        None,
    )
    if matched:
        row["verdict"] = "cumulative_snapshot"
        row["last_matches"] = matched
        row["sum_over_last"] = total / last
        return row
    grew = last > 0 and (values[0] == 0 or last >= values[0] * CUMULATIVE_GROWTH_FLOOR)
    if grew and total >= last * CUMULATIVE_RATIO_FLOOR:
        row["verdict"] = "cumulative_suspect"
        row["sum_over_last"] = total / last
        return row
    row["verdict"] = "incremental"
    return row


def _cumulative_crosschecks(cache, totals):
    declared = _declared_totals(cache)
    coarse = {
        "dailyActivity.messageCount": ("totalMessages", declared.get("totalMessages")),
        "dailyActivity.sessionCount": ("totalSessions", declared.get("totalSessions")),
    }
    models = cache.get("modelUsage") or {}
    if models:
        coarse["dailyModelTokens.tokensByModel"] = (
            "modelUsage",
            sum(_tokens_for(entry) for entry in models.values() if isinstance(entry, dict)),
        )
    rows = []
    for name, total in totals.items():
        coarse_name, coarse_total = coarse.get(name, (None, None))
        row = {
            "fine": name,
            "fine_total": total,
            "coarse": coarse_name,
            "coarse_total": coarse_total,
            "delta": None,
            "factor": None,
            "verdict": "no_coarse_total",
        }
        if coarse_total is not None:
            row["delta"] = total - int(coarse_total)
            row["factor"] = (total / coarse_total) if coarse_total else None
            if total > coarse_total:
                row["verdict"] = "double_counted"
            elif total < coarse_total:
                row["verdict"] = "missing_granularity"
            else:
                row["verdict"] = "reconciled"
        rows.append(row)
    return rows


def audit_cumulative(cache):
    """Three exact tests for one arithmetic failure: a running total summed as a delta."""
    declared = _declared_totals(cache)
    series = _date_series(cache)
    shapes = [_series_shape(name, values, declared) for name, values in series.items()]
    totals = {name: sum(values) for name, values in series.items()}
    return {
        "series": shapes,
        "crosschecks": _cumulative_crosschecks(cache, totals),
    }


def _ratio(value):
    """A ratio near 1 needs four decimals: "1.00x" hides a 0.35% gap."""
    return f"{value:.4f}x" if 0.99 <= value <= 1.01 else f"{value:.2f}x"


def render_cumulative(payload):
    lines = ["CUMULATIVE (a running total summed as if it were a daily increment)", ""]
    lines.append(
        "  denominator: every ratio below compares a fine-grained sum with the same quantity"
    )
    lines.append(
        "  declared at a coarser level in this same file; no ratio is printed without the pair"
    )
    lines.append(
        "  it compares. Token quantities are counted input + output, where input side ="
    )
    lines.append("  inputTokens + cacheReadInputTokens + cacheCreationInputTokens.")
    lines.append("")

    shapes = payload.get("series") or []
    lines.append("SHAPE (is any date series a running total read as a daily increment?)")
    flagged = [row for row in shapes if row["verdict"].startswith("cumulative")]
    if not shapes:
        lines.append("  no date-keyed series in this receipt")
    elif not flagged:
        lines.append("  no series in this receipt has the cumulative shape")
    for row in flagged:
        lines.append(
            f"  {row['name']}  {row['points']} points, never decreases, "
            f"last {_fmt(row['last'])}, sum {_fmt(row['sum'])}"
        )
        if row["verdict"] == "cumulative_snapshot":
            lines.append(
                f"    cumulative_snapshot: the last value equals {row['last_matches']} while the "
                f"sum does not, so this is one counter read on every date and re-summed -"
            )
            lines.append(
                f"    summing it counts every earlier date again, {row['sum_over_last']:.2f}x the "
                "counter's own final value."
            )
        else:
            lines.append(
                "    cumulative_suspect: never decreasing and the sum is "
                f"{row['sum_over_last']:.2f}x the last value. If this is one running counter, the "
                "sum is an overstatement and the last value is the total;"
            )
            lines.append(
                "    nothing in this file declares the total, so the shape is all that is proven."
            )
    lines.append("")

    lines.append("CROSS-CHECK (fine-grained sum vs the same quantity declared once)")
    rows = payload.get("crosschecks") or []
    if not rows:
        lines.append("  nothing to cross-check")
    for row in rows:
        if row["verdict"] == "no_coarse_total":
            lines.append(
                f"  {row['fine']}  sums to {_fmt(row['fine_total'])} - no coarser declaration of "
                "the same quantity, so no verdict"
            )
            continue
        lines.append(
            f"  {row['fine']}  {_fmt(row['fine_total'])} of {row['coarse']} "
            f"{_fmt(int(row['coarse_total']))}  delta {row['delta']:+,}  {_ratio(row['factor'])}"
        )
        if row["verdict"] == "double_counted":
            lines.append(
                f"    double_counted: the fine-grained sum exceeds the coarse total by "
                f"{row['delta']:+,} ({_ratio(row['factor'])}). A cumulative counter summed over its "
                "own dates produces exactly this; the coarse total is the one to print."
            )
        elif row["verdict"] == "missing_granularity":
            lines.append(
                f"    short by {abs(row['delta']):,} ({_ratio(row['factor'])} of the coarse total). "
                "The fine-grained series is missing records; this is NOT double counting, and a "
                "reader who calls the gap inflation is wrong in the other direction."
            )
        else:
            lines.append("    reconciled: the fine-grained sum and the coarse total agree exactly.")
    return _receipt(lines)


def _attribution(cache, by_model):
    daily_per_model, _ = _daily_totals(cache)
    rows_naming = {}
    day_dates = []
    for row in cache.get("dailyModelTokens") or []:
        if not isinstance(row, dict):
            continue
        if _day_of(row.get("date")) is not None:
            day_dates.append(str(row.get("date"))[:10])
        for model, tokens in (row.get("tokensByModel") or {}).items():
            if not isinstance(model, str) or not model:
                continue
            try:
                int(tokens or 0)
            except (TypeError, ValueError):
                continue
            rows_naming[model] = rows_naming.get(model, 0) + 1
    activity_dates = sorted(day.isoformat() for day in _receipt_day_table(cache))
    day_dates.sort()
    day_table_first = day_dates[0] if day_dates else None
    day_table_last = day_dates[-1] if day_dates else None
    activity_first = activity_dates[0] if activity_dates else None
    activity_last = activity_dates[-1] if activity_dates else None
    # A day row for every day of use is what makes the per-day view a second
    # lifetime total. When the table starts after the receipt's first activity
    # row, the per-day figure is a floor over its own span, and the gap against
    # the per-model view is an artefact of that span - not evidence that the two
    # views disagree. The span is read from the receipt's own two tables, never
    # assumed.
    if day_table_first is None or activity_first is None:
        span_verdict = "not_comparable"
        days_before = 0
    else:
        days_before = sum(1 for day in activity_dates if day < day_table_first)
        span_verdict = "day_view_is_a_floor" if days_before else "same_span"

    model_total = sum(m["tokens"] for m in by_model.values())
    daily_total = sum(daily_per_model.values())

    gaps = []
    reconciled = 0
    for model in sorted(set(by_model) | set(daily_per_model)):
        seen_by_day = daily_per_model.get(model, 0)
        seen_by_model = by_model.get(model, {}).get("tokens", 0)
        if seen_by_day == seen_by_model:
            reconciled += 1
            continue
        presence = "day_rows" if rows_naming.get(model) else "no_day_row"
        # A coverage ratio needs a measured denominator. Membership is the
        # question, not the value: a model with a per-model row holding 0 and a
        # model with no per-model row at all are two different claims, and
        # neither one licenses `daily of 0`.
        model_rows = 1 if model in by_model else 0
        # `direction` says where the tokens are; `model_rows` says whether a row
        # exists at all. A model whose per-model row holds 0 still has its
        # tokens only in the day view.
        if not seen_by_day:
            direction = "model_only"
        elif not seen_by_model:
            direction = "day_only"
        else:
            direction = "both"
        gaps.append(
            {
                "model": model,
                "daily": seen_by_day,
                "model_total": seen_by_model,
                "model_rows": model_rows,
                "direction": direction,
                "gap": seen_by_model - seen_by_day,
                "day_rows": rows_naming.get(model, 0),
                # `no_day_row` is the absence of a row, which is not the same
                # claim as a row that measured zero: only the second one is a
                # measurement, and only one of them can be printed as a number.
                "presence": presence,
                "coverage": (
                    round(seen_by_day / seen_by_model, 4)
                    if seen_by_model and presence == "day_rows"
                    else None
                ),
            }
        )
    gaps.sort(key=lambda g: abs(g["gap"]), reverse=True)

    gap = model_total - daily_total
    # A share needs a denominator. When the per-model view sums to 0 there is no
    # view to divide by, and `0.0` would read as a measured share of nothing -
    # the same shape the per-model rows stopped printing in 0.85.0.
    gap_share = (abs(gap) / model_total) if model_total else None
    gap_share_signed = (gap / model_total) if model_total else None
    return {
        "daily_total": daily_total,
        "model_total": model_total,
        "gap": gap,
        "gap_share": gap_share,
        "gap_share_signed": gap_share_signed,
        "gap_share_of": "per-model view" if model_total else None,
        "reconciled_models": reconciled,
        "models_compared": len(set(by_model) | set(daily_per_model)),
        "gap_models": len(gaps),
        "gap_models_without_day_rows": sum(
            1 for g in gaps if g["presence"] == "no_day_row"
        ),
        "gaps": gaps,
        "day_table_first": day_table_first,
        "day_table_last": day_table_last,
        "activity_first": activity_first,
        "activity_last": activity_last,
        "days_before_day_table": days_before,
        "day_table_truncated": span_verdict == "day_view_is_a_floor",
        "span_verdict": span_verdict,
    }

def _fmt(n):
    return f"{n:,}" if isinstance(n, int) else str(n)


def _signed_share(fraction):
    """A percentage keeps the sign of the gap it divides; zero has no direction.

    `gap +800` and `gap -800` used to print the same `(800.00%)`, so the
    parenthetical could not tell a shortfall from an excess. A gap that rounds
    to 0.00% is printed without a sign rather than as `+0.00%`.
    """
    pct = fraction * 100
    return f"{pct:+.2f}%" if round(pct, 2) else f"{abs(pct):.2f}%"


def redact_home(value: Any, home=None) -> Any:
    """Replace the current home prefix in report strings, including nested JSON."""
    home_text = str(Path.home() if home is None else home).rstrip(os.sep)
    if isinstance(value, str):
        if value == home_text:
            return "~"
        return value.replace(home_text + os.sep, "~" + os.sep)
    if isinstance(value, list):
        return [redact_home(item, home_text) for item in value]
    if isinstance(value, dict):
        return {
            redact_home(key, home_text) if isinstance(key, str) else key: redact_home(item, home_text)
            for key, item in value.items()
        }
    return value


def render_text(payload, source="(unknown)"):
    source = redact_home(source)
    lines = []
    lines.append("quotamirror scan - usage meter receipt")
    lines.append(f"source: {source}")

    as_of = payload.get("as_of")
    stale = payload.get("stale_days")
    if as_of and stale is not None:
        lines.append(
            f"as of: {as_of} ({stale} day(s) before today) - totals are a snapshot, not live use"
        )
    elif as_of:
        lines.append(f"as of: {as_of} (staleness unknown: pass --today to measure)")
    else:
        lines.append("as of: unknown - the cache carries no lastComputedDate")
    lines.append("")

    tokens = payload["tokens"]
    lines.append("TOKENS (lifetime, all four buckets)")
    if tokens["measured"]:
        ranked = sorted(tokens["by_model"].items(), key=lambda kv: kv[1]["tokens"], reverse=True)
        for model, entry in ranked:
            lines.append(f"  {model:<26}{_fmt(entry['tokens']):>16}  {entry['share'] * 100:5.1f}%")
        lines.append(f"  {'TOTAL':<26}{_fmt(tokens['total']):>16}")
    else:
        lines.append(f"  not measured - {tokens['reason']}")
        if tokens["day_view_days"]:
            lines.append(
                f"  the day view in the same file sums to {_fmt(tokens['day_view_total'])} "
                f"over {tokens['day_view_days']} day(s) - that number is a lower bound "
                "on the days it covers, not the lifetime total"
            )
    busiest = payload.get("busiest_day")
    if busiest:
        # The day figure and the TOTAL above are read from two different tables.
        # Naming the table is what stops a reader taking a day's tokens for a
        # share of the lifetime total - they are not the same denominator.
        lines.append(
            f"  busiest day {busiest['date']} with {_fmt(busiest['tokens'])} tokens "
            "in the day table"
        )
        if tokens["measured"] and busiest["tokens"] > tokens["total"]:
            # A part larger than the whole is a contradiction a reader will catch,
            # so it is stated and pointed at the rows that explain the difference.
            lines.append(
                "  that day alone holds more than the lifetime total above "
                f"({_fmt(busiest['tokens'])} > {_fmt(tokens['total'])}): the two views "
                "count different models, and the gap rows below name which"
            )
    lines.append("")

    dollars = payload["dollars"]
    label = "unknown" if dollars["status"] == "unknown" else "vendor-reported"
    lines.append(f"DOLLARS  {label}")
    if dollars["status"] == "unknown":
        lines.append(f"  {dollars['reason']}")
    else:
        lines.append(f"  {dollars['usd']} as recorded by the meter; {dollars['reason']}")
    lines.append("")

    attribution = payload["attribution"]
    lines.append("ATTRIBUTION (the two lifetime views in the same file)")
    if attribution["models_compared"]:
        share = attribution.get("gap_share_signed")
        tail = f" ({_signed_share(share)} of the per-model view)" if share is not None else ""
        lines.append(
            f"  per-day view {_fmt(attribution['daily_total'])} - "
            f"per-model view {_fmt(attribution['model_total'])} - "
            f"gap {_fmt(attribution['gap'])}{tail}"
        )
        if share is None:
            lines.append(
                "  the per-model view holds no tokens, so this gap has no "
                "percentage - a share needs a denominator"
            )
        lines.append(
            f"  {attribution['reconciled_models']} of {attribution['models_compared']} "
            "models reconcile"
        )
        if attribution.get("span_verdict") == "day_view_is_a_floor":
            lines.append(
                f"  {attribution['days_before_day_table']} day(s) of activity sit before "
                f"the day table ({attribution['day_table_first']}); the per-day view is a "
                "floor over the days it covers, not a second lifetime total"
            )
        elif attribution.get("span_verdict") == "same_span":
            lines.append(
                f"  day table and activity rows both start {attribution['day_table_first']} "
                "- the two views cover the same span"
            )
        else:
            lines.append(
                "  span not comparable - the receipt holds no activity row, so there is "
                "no first day to compare the day table against"
            )
    else:
        lines.append(
            "  not comparable - the receipt carries no modelUsage entries, so there is "
            "only one view here; nothing can be said about a gap"
        )
    for gap in attribution["gaps"]:
        if gap.get("presence") == "no_day_row":
            lines.append(
                f"    {gap['model']:<26} no day row  "
                f"model {_fmt(gap['model_total']):>14}  gap {_fmt(gap['gap']):>14}"
            )
        elif not gap.get("model_rows", 1):
            lines.append(
                f"    {gap['model']}: {_fmt(gap['daily'])} in the day view, "
                "no per-model row - no denominator"
            )
        elif not gap.get("model_total"):
            lines.append(
                f"    {gap['model']}: {_fmt(gap['daily'])} in the day view, "
                "per-model row holds 0 - not a denominator"
            )
        else:
            coverage = gap.get("coverage")
            share = f" ({coverage * 100:.2f}%)" if coverage is not None else ""
            lines.append(
                f"    {gap['model']:<26} "
                f"{_fmt(gap['daily'])} of {_fmt(gap['model_total'])}{share}  "
                f"gap {_fmt(gap['gap']):>14}"
            )
    lines.append("")

    coverage = payload["coverage"]
    lines.append("COVERAGE")
    if coverage["activity_days"] or coverage["token_days"]:
        lines.append(
            f"  activity {coverage['activity_days']} day(s) "
            f"({_range(coverage['activity_first'], coverage['activity_last'])}) - "
            f"token records {coverage['token_days']} day(s) "
            f"({_range(coverage['tokens_first'], coverage['tokens_last'])})"
        )
        missing = coverage["activity_without_tokens"]
        if missing:
            lines.append(
                f"  {len(missing)} day(s) with messages but no token record: "
                f"{', '.join(missing)}"
            )
        elif coverage["activity_days"]:
            lines.append("  every activity day has a token record")
    else:
        lines.append("  none recorded in this receipt - there is no day to reconcile")

    beyond = payload.get("beyond_receipt")
    if beyond is not None:
        lines.append("")
        lines.append("BEYOND THIS RECEIPT (measured from the transcripts, not declared by the receipt)")
        if not beyond["measured"]:
            lines.append(f"  not measured - {beyond['reason']}")
        elif beyond["days"]:
            lines.append(
                f"  {beyond['days']} day(s) after {beyond['receipt_last_day']} "
                f"({_range(beyond['first'], beyond['last'])}), "
                f"{_fmt(beyond['tokens'])} token(s) in usage records"
            )
            lines.append(
                "  -- no lifetime figure above includes them; a receipt token and a "
                "record token are not the same measure"
            )
            lines.append(
                f"  reading {beyond['files']} file(s), "
                f"{_fmt(beyond['records'])} usage record(s)"
            )
        else:
            lines.append(
                f"  no transcript day after {beyond['receipt_last_day']} "
                f"({beyond['files']} file(s) read, {_fmt(beyond['records'])} usage "
                "record(s)) - the receipt is the newest reading in this store"
            )
    return _receipt(lines)


def _sample(items, limit):
    """The first `limit` items, and how many were left out.

    Every list this tool prints has a count on the same line. A list that simply
    stops therefore reads as the whole list of a count it contradicts: the real
    corpus printed "38 day(s) ... here:" followed by 8 dates and nothing else.
    One sentence, so it cannot drift into three conventions (a bare "...", or no
    marker at all, both of which survived here until this helper existed).
    """
    items = list(items)
    shown = ", ".join(str(item) for item in items[:limit])
    rest = len(items) - limit
    return f"{shown}, +{rest} more" if rest > 0 else shown


def _range(first, last):
    """A date range, or 'none' - never the word None in a reader-facing line."""
    if first is None and last is None:
        return "none"
    return f"{first} .. {last}"


def _date_runs(days):
    """Group sorted ISO dates into contiguous runs: [(first, last, count), ...].

    A first..last range describes a set only when the set has no holes. This
    machine's 138 silent days sit in 8 runs inside a 167-day span, so the range
    alone would let a reader count 167 dates against a printed 138 and would
    read the 29 record days inside that span as silent.
    """
    runs = []
    for day in days:
        if runs and (date.fromisoformat(runs[-1][1]) + timedelta(days=1)).isoformat() == day:
            runs[-1] = (runs[-1][0], day, runs[-1][2] + 1)
        else:
            runs.append((day, day, 1))
    return runs


def _span_days(first, last):
    """Inclusive day count of a first..last span, for arithmetic a reader can redo."""
    return (date.fromisoformat(last) - date.fromisoformat(first)).days + 1


KNOWN_KEYS = ("dailyActivity", "dailyModelTokens", "modelUsage")


TRANSCRIPT_TYPES = ("assistant",)
COPY_TYPES = ("api-request-blob", "api-request", "api-request-shape")


def _canonical(value):
    """Order-independent rendering of a tool's arguments, for hashing only."""
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(value)


def _digest(tool, value):
    payload = f"{tool}\x00{_canonical(value)}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:12]


def _transcript_files(root, max_files=None, census=None):
    root = Path(root)
    if root.is_file():
        if census is not None:
            census["available"] = 1
        return [root]
    files = [p for p in root.rglob("*.jsonl") if p.is_file()]
    files.sort(key=lambda p: (p.stat().st_mtime, str(p)))
    # `--max-files` truncates before anything is read, so a count taken after the
    # cut cannot say how much of the directory a total covers. The census records
    # the width of the cut and can be filled by every caller that takes one.
    if census is not None:
        census["available"] = len(files)
    if max_files is not None:
        # A cap of 0 is `files[-0:]` == every file, and a negative cap is a slice
        # from the other end: both are a count the reader did not ask for, so they
        # are refused instead of quietly measuring the corpus.
        if max_files < 1:
            raise ValueError(f"max_files must be at least 1, got {max_files}")
        files = files[-max_files:]
    return files


def _blocks(record):
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else record.get("content")
    return content if isinstance(content, list) else []


def loop_audit(root, max_files=None):
    """Count repeated tool calls per session. Arguments are hashed, never kept."""
    census = {}
    files = _transcript_files(root, max_files=max_files, census=census)
    streams = {}
    ordered = {}
    seen = set()
    calls = 0
    sidechain_calls = 0
    skipped_lines = 0
    skipped_copies = 0
    tool_of = {}

    for path in files:
        try:
            handle = open(path, "r", encoding="utf-8", errors="replace")
        except OSError:
            skipped_lines += 1
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    skipped_lines += 1
                    continue
                kind = record.get("type")
                if kind in COPY_TYPES:
                    skipped_copies += sum(
                        1 for b in _blocks(record) if isinstance(b, dict) and b.get("type") == "tool_use"
                    )
                    continue
                if kind not in TRANSCRIPT_TYPES:
                    continue
                session = record.get("sessionId") or path.stem
                sidechain = bool(record.get("isSidechain"))
                stream_key = (session, sidechain)
                file_stream = (str(path), session, sidechain)
                for block in _blocks(record):
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    block_id = block.get("id") or record.get("uuid") or f"{path.name}:{calls}"
                    dedupe_key = (stream_key, block_id)
                    if dedupe_key in seen:
                        continue
                    seen.add(dedupe_key)
                    tool = block.get("name") or "(unnamed)"
                    digest = _digest(tool, block.get("input") or {})
                    tool_of[digest] = tool
                    streams.setdefault(stream_key, []).append(digest)
                    ordered.setdefault(file_stream, []).append(digest)
                    calls += 1
                    if sidechain:
                        sidechain_calls += 1

    repeat_calls = 0
    consecutive = 0
    longest_run = 0
    extra_by_digest = {}
    distinct_calls = 0
    for seq in streams.values():
        counts = {}
        for digest in seq:
            counts[digest] = counts.get(digest, 0) + 1
        distinct_calls += len(counts)
        for digest, n in counts.items():
            if n > 1:
                repeat_calls += n - 1
                extra_by_digest[digest] = extra_by_digest.get(digest, 0) + (n - 1)

    # Consecutive means adjacent in one continuous transcript. A resumed session
    # spans files, and a gap of hours is not a back-to-back retry.
    for seq in ordered.values():
        run = 1
        for i in range(1, len(seq)):
            if seq[i] == seq[i - 1]:
                consecutive += 1
                run += 1
            else:
                run = 1
            longest_run = max(longest_run, run)
        longest_run = max(longest_run, min(1, len(seq)))

    repeated = [
        {
            "tool": tool_of.get(digest, "(unnamed)"),
            "hash": digest,
            "calls": extra + 1,
            "extra_calls": extra,
        }
        for digest, extra in sorted(extra_by_digest.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    by_tool = {}
    for row in repeated:
        by_tool[row["tool"]] = by_tool.get(row["tool"], 0) + row["extra_calls"]
    by_tool_rows = [
        {"tool": tool, "extra_calls": n}
        for tool, n in sorted(by_tool.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    if calls == 0:
        verdict = "no_data"
    elif repeat_calls == 0:
        verdict = "no_repeat_evidence"
    else:
        verdict = "repeat_observed"

    return {
        "root": str(root),
        "files": len(files),
        "files_available": census.get("available", len(files)),
        "files_capped": max_files,
        "sessions": len({stream[0] for stream in streams}),
        "calls": calls,
        "sidechain_calls": sidechain_calls,
        "distinct_calls": distinct_calls,
        "repeat_calls": repeat_calls,
        "repeat_rate": (repeat_calls / calls) if calls else None,
        "longest_consecutive_run": longest_run,
        "consecutive_repeat_calls": consecutive,
        "repeated": repeated[:5],
        "by_tool": by_tool_rows[:10],
        "double_count": {
            "skipped_tool_use": skipped_copies,
            "reason": "same call recorded inside request-body copies; counting every record overstates calls",
        },
        "skipped_lines": skipped_lines,
        "verdict": verdict,
        "redaction": "arguments are hashed (sha256, 12 hex) and never stored or printed",
    }


def render_loop(payload):
    payload = redact_home(payload)
    lines = [
        "LOOP - repeated tool calls in session transcripts",
        "  arguments are hashed, never printed: this report cannot leak prompt text",
        "",
    ]
    if payload["calls"] == 0:
        lines.append(f"  no transcript tool calls found under {payload['root']}")
        cap = _cap_text(payload)
        if cap:
            lines.append(cap)
        lines.append("  nothing measured: an absent rate is not a zero rate")
        return _receipt(lines)

    lines.append(
        f"  {_fmt(payload['calls'])} tool calls over {payload['sessions']} sessions "
        f"({payload['files']} files), {_fmt(payload['distinct_calls'])} distinct"
    )
    cap = _cap_text(payload)
    if cap:
        lines.append(cap)
    rate = payload["repeat_rate"] * 100
    lines.append(f"  repeats: {_fmt(payload['repeat_calls'])} ({rate:.1f}% of calls)")
    if payload["verdict"] == "no_repeat_evidence":
        lines.append("  verdict: no repeated tool call in this sample")
    else:
        lines.append(
            f"  longest identical run: {payload['longest_consecutive_run']} "
            f"({_fmt(payload['consecutive_repeat_calls'])} back-to-back repeats)"
        )
        for row in payload["repeated"]:
            lines.append(
                f"    {row['tool']:<28} {row['calls']}x same arguments  hash {row['hash']}"
            )
    lines.append("")
    lines.append("DOUBLE COUNT")
    skipped = payload["double_count"]["skipped_tool_use"]
    if skipped:
        lines.append(
            f"  {_fmt(skipped)} tool_use blocks skipped: they are copies inside request bodies. "
            "Summing every record would overstate calls by that much."
        )
    else:
        lines.append("  no request-body copies in this sample")
    lines.append("")
    lines.append(
        "LIMIT: only identical arguments count. A retry that adds one flag is a different "
        "call here, so this is a floor, not a loop detector."
    )
    lines.append("")
    lines.append(f"  {_fmt(payload['sidechain_calls'])} of those calls are subagent (sidechain) calls")
    return _receipt(lines)


_DATE_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MODEL_KEYED_FIELDS = {"modelUsage", "tokensByModel"}


def _type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        # a price that is 0 in one build and 0.0 in the next is not a schema change
        return "number"
    if isinstance(value, str):
        return "str"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "list"
    return type(value).__name__


def _shape_walk(node, prefix=""):
    """Walk a receipt into (shape, presence).

    `shape` maps every path to a type name. `presence` maps a path whose key was
    collapsed into `<model>` or `<date>` to [carried, family_size]: how many
    members of that family carry it. A priced field that one of nine models kept
    is [1, 9], and that is precisely the fact a bare "present" was hiding.
    """
    shape, presence = {}, {}
    if isinstance(node, dict):
        parent = prefix.rstrip(".").rsplit(".", 1)[-1].rstrip("[]")
        groups = {}
        for key, value in node.items():
            if parent in _MODEL_KEYED_FIELDS:
                segment = "<model>"
            else:
                segment = "<date>" if _DATE_KEY.match(str(key)) else str(key)
            groups.setdefault(segment, []).append(value)

        for segment, members in groups.items():
            child = f"{prefix}{segment}"
            member_shapes = []
            owned_deeper = set()
            for value in members:
                member_shape, member_presence = _shape_walk(value, f"{child}.")
                member_shapes.append(member_shape)
                owned_deeper.update(member_presence)
                shape.update(member_shape)
                for path, counts in member_presence.items():
                    total = presence.setdefault(path, [0, 0])
                    total[0] += counts[0]
                    total[1] += counts[1]
            shape[child] = _type_name(members[-1])
            if segment in ("<model>", "<date>") and len(members) > 1:
                every_path = {path for member in member_shapes for path in member}
                for path in every_path - owned_deeper:
                    carried = sum(1 for member in member_shapes if path in member)
                    presence[path] = [carried, len(members)]
    elif isinstance(node, list):
        member_shapes = []
        owned_deeper = set()
        for item in node:
            member_shape, member_presence = _shape_walk(item, prefix=f"{prefix[:-1]}[].")
            member_shapes.append(member_shape)
            owned_deeper.update(member_presence)
            shape.update(member_shape)
            for path, counts in member_presence.items():
                total = presence.setdefault(path, [0, 0])
                total[0] += counts[0]
                total[1] += counts[1]
        if len(node) > 1:
            # A field that one day of a 38-day list carries and 37 do not is the
            # same blind spot the model family had: present, but on 1 of 38.
            every_path = {path for member in member_shapes for path in member}
            for path in every_path - owned_deeper:
                carried = sum(1 for member in member_shapes if path in member)
                presence[path] = [carried, len(node)]
    return shape, presence


def shape_of(receipt, prefix=""):
    """Map every path in a receipt to its type name. Values are never kept."""
    return _shape_walk(receipt, prefix)[0]


def shape_presence(receipt):
    """path -> [carried, family_size] inside the collapsed model/date families."""
    return _shape_walk(receipt, "")[1]


def shape_digest(shape):
    """A short identity for a field set, so a suspicion can be re-recognised.

    Not reversible and not a shape: a pending read must not add a second copy of
    the receipt's field names to the store just to be remembered.
    """
    payload = json.dumps(sorted(shape.items()), separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _shape_is_strict_subset(base, current):
    """True when `current` holds fewer fields and none of the shared ones changed.

    That is what a read of a half-written receipt looks like. It is also what a
    vendor deleting a subtree looks like - one read cannot tell them apart, which
    is why this only raises a suspicion and never a verdict.
    """
    if not base or not current:
        return False
    if not set(current) < set(base):
        return False
    return all(base[path] == current[path] for path in current)


STORE_SCHEMA = 6



def path_identity(path):
    """Return a stable, non-reversible identity without storing the local path."""
    canonical = str(Path(path).expanduser().resolve(strict=False))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _version_of(receipt):
    version = receipt.get("version")
    daily = receipt.get("dailyModelTokensVersion")
    key = f"{version if version is not None else '?'}/{daily if daily is not None else '?'}"
    return key, (version is not None and daily is not None and version != daily)


def load_store(store_path):
    try:
        with open(store_path, "r", encoding="utf-8") as handle:
            store = json.load(handle)
    except FileNotFoundError:
        return {"schema": STORE_SCHEMA, "caches": {}}
    if not isinstance(store, dict) or not isinstance(store.get("caches"), dict):
        raise ValueError(f"{store_path} is not a quotamirror shape store")
    return store


def _utc_stamp():
    """One timestamp format for everything this tool writes to disk."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _migrate_store(store):
    """Upgrade a shape store in place. Entries that predate presence are kept.

    Wiping a baseline to gain a field would delete the only copy of the shape a
    future version has to be compared against; a baseline without presence is
    still a valid shape baseline, it just cannot answer the newer question.
    """
    if store.get("schema") not in (2, 3, 4, 5, STORE_SCHEMA):
        return {"schema": STORE_SCHEMA, "caches": {}}
    store["schema"] = STORE_SCHEMA
    return store


def record_shape(store_path, cache_path, receipt, captured_at=None):
    """Persist a receipt's shape and per-family presence under its declared version.

    Values never reach disk - only paths, type names, and how many models (or
    days) carried each path, which is a count, not a value.
    """
    if store_path.is_symlink():
        raise ValueError(f"refusing symlink shape store: {store_path}")
    store = _migrate_store(load_store(store_path))
    key, _ = _version_of(receipt)
    versions = store["caches"].setdefault(path_identity(cache_path), {}).setdefault("versions", {})
    shape = shape_of(receipt)
    presence = shape_presence(receipt)
    stamp = captured_at or _utc_stamp()
    previous = versions.get(key) or {}
    digest = shape_digest(shape)
    previous_digest = shape_digest(previous["shape"]) if previous.get("shape") else None
    previous_reads = previous.get("reads")
    challenged = previous.get("pending_partial") or {}
    confirmed = challenged.get("shape_digest") == digest
    previous_shape = previous.get("shape") or {}
    # A read that keeps every path and type but carries fewer members of a family.
    # Nothing on the shape axis can see it - which is why it needs its own challenge.
    narrowed_now = _narrowed_rows(
        previous_shape, shape, previous.get("presence"), presence
    )
    narrowing_only = (
        bool(narrowed_now)
        and set(previous_shape) == set(shape)
        and all(previous_shape[p] == shape[p] for p in shape)
    )

    if not confirmed and _shape_is_strict_subset(previous.get("shape") or {}, shape):
        # Shorter than the record at this same version. A vendor that dropped a
        # field would have changed the version it declares; a read taken while the
        # file was being written looks exactly like this. So the baseline stays and
        # only the challenge is written - a second identical read is what turns it
        # into a removal somebody can check.
        previous["pending_partial"] = {
            "shape_digest": digest,
            "fields": len(shape),
            "at": stamp,
        }
        versions.pop(key, None)
        versions[key] = previous
    elif narrowing_only:
        # Every path and type survived; only the number of family members carrying
        # them fell. A receipt being written incrementally looks exactly like this
        # (two of three model objects emitted), so the older presence stays the
        # baseline and only the challenge is written. The same narrower counts read
        # twice are what become the record.
        pending_narrowing = previous.get("pending_narrowed") or {}
        narrowing_digest = _narrowing_digest(narrowed_now)
        if pending_narrowing.get("presence_digest") == narrowing_digest:
            versions.pop(key, None)
            versions[key] = {
                "shape": shape,
                "presence": presence,
                "presence_lists": True,
                "reads": 2,
                "at": stamp,
                "narrowing_confirmed_at": stamp,
            }
        else:
            previous["pending_narrowed"] = {
                "presence_digest": narrowing_digest,
                "rows": len(narrowed_now),
                "at": stamp,
            }
            versions.pop(key, None)
            versions[key] = previous
    else:
        # How many reads have produced this exact shape at this version. One read is
        # a record nobody has agreed with yet, which is why a later fuller read has
        # to be reported as an ambiguity rather than as a vendor addition.
        if confirmed:
            reads = 2  # the challenge read and this one
        elif previous_digest == digest:
            reads = (previous_reads if isinstance(previous_reads, int) else 1) + 1
        else:
            reads = 1
        versions.pop(key, None)
        versions[key] = {
            "shape": shape,
            "presence": presence,
            # schema 4: presence also counts list members. A schema-3 baseline has
            # counts for keyed families only, and has to say so rather than imply
            # the list axis was measured.
            "presence_lists": True,
            "reads": reads,
            "at": stamp,
        }

    store_path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{store_path.name}.", dir=store_path.parent)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(store, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        if store_path.is_symlink():
            raise ValueError(f"refusing symlink shape store: {store_path}")
        os.replace(temporary, store_path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return store, key


METER_WORDS = (
    "cost",
    "usd",
    "price",
    "dollar",
    "spend",
    "allowance",
    "credit",
    "quota",
    "bill",
    "charge",
)


def _is_meter_path(path):
    leaf = path.rsplit(".", 1)[-1].rstrip("[]").lower()
    return any(word in leaf for word in METER_WORDS)


def _list_name(path):
    """The list a collapsed path lives in, or None when it holds no list member."""
    if "[]" not in path:
        return None
    head = path.rsplit("[]", 1)[0]
    return head.split(".")[-1] or None


def _family_of(path):
    """Which family a narrowed count is about - the innermost one in the path."""
    marks = []
    if "<model>" in path:
        marks.append((path.rfind("<model>"), "<model>"))
    if "<date>" in path:
        marks.append((path.rfind("<date>"), "<date>"))
    if "[]" in path:
        marks.append((path.rfind("[]"), f"list:{_list_name(path)}"))
    if not marks:
        return "<date>"
    return max(marks)[1]


def _family_noun(segment):
    if segment == "<model>":
        return "model(s)"
    if segment.startswith("list:"):
        return f"{segment[len('list:'):]} member(s)"
    return "day(s)"


def _narrowed_rows(base, current, base_presence, current_presence):
    """Fields still present, but on fewer family members than the baseline had.

    A family that shrank on its own - a model left the receipt entirely - is not
    a narrowing: every field loses exactly one carrier at once, and calling that
    "9 fields narrowed" would drown the one case this is for. So a row only
    counts when the family is still at least as large as the old carrier count.
    """
    if not base_presence or not current_presence:
        return []
    rows = []
    for path in sorted(set(base) & set(current)):
        was = base_presence.get(path)
        now = current_presence.get(path)
        if not was or not now:
            continue
        if now[0] < was[0] and now[1] >= was[0]:
            rows.append(
                {
                    "path": path,
                    "family": _family_of(path),
                    "was": list(was),
                    "now": list(now),
                }
            )
    return rows


def _regained_rows(base, current, base_presence, current_presence):
    """Fields on MORE family members than the record had.

    The mirror of a narrowing, and the only way a narrowing is ever undone: the
    record said a field had lost a carrier, and this read has it back. A family
    that grew on its own is not this - a new model arriving with the field raises
    both counts at once, and calling that "one carrier returned" would invent a
    reversal. So a row only counts while the family size is the same on both
    sides; a changed size is reported by the shape and by nothing here.
    """
    if not base_presence or not current_presence:
        return []
    rows = []
    for path in sorted(set(base) & set(current)):
        was = base_presence.get(path)
        now = current_presence.get(path)
        if not was or not now:
            continue
        if now[0] > was[0] and now[1] == was[1]:
            rows.append(
                {
                    "path": path,
                    "family": _family_of(path),
                    "was": list(was),
                    "now": list(now),
                }
            )
    return rows


def _narrowing_digest(rows):
    """Identity of one narrowing reading: which paths, which two counts.

    A narrowing leaves the path set - and so the shape digest - intact, so the
    shape axis cannot tell one narrowing reading from another. The counts are the
    only thing that changed, which is exactly what has to be recognised twice.
    """
    joined = "|".join(
        f"{row['path']}:{row['was'][0]}/{row['was'][1]}->{row['now'][0]}/{row['now'][1]}"
        for row in sorted(rows, key=lambda row: row["path"])
    )
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]


def _shape_diff(
    base,
    current,
    base_presence=None,
    current_presence=None,
    presence_compared=False,
    list_presence_compared=None,
    detect_regain=False,
    regain_basis="same_version",
):
    """What changed between two shapes. Used by both drift axes."""
    if list_presence_compared is None:
        list_presence_compared = presence_compared
    removed = sorted(set(base) - set(current))
    added = sorted(set(current) - set(base))
    type_changed = [
        {"path": path, "was": base[path], "now": current[path]}
        for path in sorted(set(base) & set(current))
        if base[path] != current[path]
    ]
    meter_removed = [path for path in removed if _is_meter_path(path)]
    meter_altered = [row["path"] for row in type_changed if _is_meter_path(row["path"])]
    narrowed = _narrowed_rows(base, current, base_presence, current_presence)
    meter_narrowed = [row["path"] for row in narrowed if _is_meter_path(row["path"])]
    # Only the same-version axis asks for this: a regain is a statement about the
    # record this run has at THIS version, and the cross-version axis has no
    # policy for it yet (README, LIMIT).
    regained = (
        _regained_rows(base, current, base_presence, current_presence)
        if detect_regain
        else []
    )
    meter_regained = [row["path"] for row in regained if _is_meter_path(row["path"])]
    if meter_removed:
        verdict = "meter_field_removed"
    elif meter_altered:
        verdict = "meter_field_altered"
    elif meter_narrowed:
        verdict = "meter_field_narrowed"
    elif narrowed:
        verdict = "field_narrowed"
    elif meter_regained:
        verdict = (
            "meter_field_regained_across_versions"
            if regain_basis == "cross_version"
            else "meter_field_regained"
        )
    elif regained:
        verdict = (
            "field_regained_across_versions"
            if regain_basis == "cross_version"
            else "field_regained"
        )
    elif removed or added or type_changed:
        verdict = "schema_changed"
    elif not (presence_compared and list_presence_compared):
        # the shape axis is clean, but at least one presence axis was never
        # recorded for this baseline - an all-clear here would be a claim about
        # a measurement nobody made
        verdict = "unchanged_shape_only"
    else:
        verdict = "unchanged"
    unmeasured = [
        name
        for name, compared in (("map", presence_compared), ("list", list_presence_compared))
        if not compared
    ]
    return {
        "verdict": verdict,
        "removed": removed,
        "added": added,
        "type_changed": type_changed,
        "meter_fields_removed": meter_removed,
        "meter_fields_altered": meter_altered,
        "narrowed": narrowed,
        "meter_fields_narrowed": meter_narrowed,
        "regained": regained,
        "meter_fields_regained": meter_regained,
        "regain_basis": regain_basis,
        "presence_compared": presence_compared,
        "list_presence_compared": list_presence_compared,
        "presence_axes_unmeasured": unmeasured,
    }


WITHIN_REASONS = {
    "no_shape_recorded_at_this_version": (
        "no shape is recorded at this version - either nothing has been recorded for"
        " this file, or --no-record left the store untouched"
    ),
}


def within_version_report(versions, current, current_key, current_presence=None):
    """This version against the last shape recorded at the same version.

    Fed the store as it is *before* this run records, so `entry["shape"]` is the
    previous shape at this version rather than the one just written.
    """
    entry = versions.get(current_key) or {}
    payload = {
        "measurable": False,
        "reason": "no_shape_recorded_at_this_version",
        "reason_text": WITHIN_REASONS["no_shape_recorded_at_this_version"],
        "baseline_at": None,
        "fields_baseline": 0,
        "verdict": "not_measured",
        "removed": [],
        "added": [],
        "type_changed": [],
        "meter_fields_removed": [],
        "meter_fields_altered": [],
        "narrowed": [],
        "meter_fields_narrowed": [],
        "regained": [],
        "meter_fields_regained": [],
        "presence_compared": False,
        "list_presence_compared": False,
        "presence_axes_unmeasured": [],
        "same_as_recorded_at": None,
        "partial_read": None,
        "short_baseline": None,
        "baseline_reads": None,
        "confirmed_removal": False,
        "possible_narrowing": None,
        "confirmed_narrowing": False,
        "reversed_narrowing_at": None,
    }
    base = entry.get("shape")
    if not base:
        return payload
    base_presence = entry.get("presence")
    diff = _shape_diff(
        base,
        current,
        base_presence,
        current_presence,
        presence_compared=base_presence is not None and current_presence is not None,
        list_presence_compared=bool(entry.get("presence_lists"))
        and current_presence is not None,
        detect_regain=True,
    )
    digest = shape_digest(current)
    challenged = entry.get("pending_partial") or {}
    confirmed = challenged.get("shape_digest") == digest
    suspected = not confirmed and _shape_is_strict_subset(base, current)
    reads = entry.get("reads")
    # Grew past the record, changed nothing the record already had, and the record
    # came from a single read. A vendor addition and a short first read are the same
    # picture here, so neither name is allowed.
    short_baseline = bool(
        reads == 1 and diff["added"] and not diff["removed"] and not diff["type_changed"]
    )
    payload.update(diff)
    payload.update(
        {
            "measurable": True,
            "reason": None,
            "reason_text": None,
            "baseline_at": entry.get("at"),
            "fields_baseline": len(base),
            "baseline_reads": reads,
            "same_as_recorded_at": entry.get("at")
            if diff["verdict"] == "unchanged"
            else None,
        }
    )
    if diff["regained"]:
        # A record can be narrowed without having been confirmed twice (an older
        # baseline from before r100), so this stamp is optional rather than
        # required; when it exists it names the sentence this read contradicts.
        payload["reversed_narrowing_at"] = entry.get("narrowing_confirmed_at")
    if suspected or confirmed:
        payload["partial_read"] = {
            "confirmed": confirmed,
            "shape_digest": digest,
            "fields_baseline": len(base),
            "fields_now": len(current),
            "fields_unconfirmed": diff["removed"],
            "priced_unconfirmed": diff["meter_fields_removed"]
            + [
                row["path"]
                for row in diff["narrowed"]
                if _is_meter_path(row["path"])
                and row["path"] not in diff["meter_fields_removed"]
            ],
            "recorded_at": entry.get("at"),
        }
    if suspected:
        # The shape axis saw fields disappear, but this read is shorter than the
        # record at the same version, which is what a half-written file looks like.
        # Refusing to name a verdict is the only honest report: the removal is not
        # checkable until the same smaller shape is seen again.
        payload["verdict"] = "possible_partial_read"
    if confirmed:
        payload["confirmed_removal"] = True
    if short_baseline:
        # The mirror case: one unconfirmed record, then a read that only has more.
        # Recording the fuller shape is right - a truncation cannot grow past the
        # record it truncated. Naming the difference a vendor addition is not.
        payload["verdict"] = "possible_short_baseline"
        payload["short_baseline"] = {
            "shape_digest": digest,
            "fields_baseline": len(base),
            "fields_now": len(current),
            "fields_unconfirmed": diff["added"],
            "recorded_at": entry.get("at"),
            "reads": reads,
        }
    narrowed_rows = diff["narrowed"]
    narrowing_only = (
        bool(narrowed_rows)
        and not diff["added"]
        and not diff["removed"]
        and not diff["type_changed"]
    )
    challenged_narrowing = entry.get("pending_narrowed") or {}
    confirmed_narrowing = (
        narrowing_only
        and challenged_narrowing.get("presence_digest")
        == _narrowing_digest(narrowed_rows)
    )
    if narrowing_only and not confirmed_narrowing:
        # Every path and type is still there; only the family counts fell. That is
        # what a receipt written incrementally looks like as well as what a vendor
        # narrowing a field looks like, and one read cannot separate them. The
        # baseline keeps the older counts; the same narrower counts read again are
        # what make it a narrowing.
        payload["verdict"] = "possible_narrowing"
        priced = list(diff["meter_fields_removed"])
        for row in narrowed_rows:
            if _is_meter_path(row["path"]) and row["path"] not in priced:
                priced.append(row["path"])
        payload["possible_narrowing"] = {
            "rows": narrowed_rows,
            "priced_unconfirmed": priced,
            "fields_baseline": len(base),
            "fields_now": len(current),
            "recorded_at": entry.get("at"),
            "reads": reads,
        }
    elif confirmed_narrowing:
        # These exact counts were already read once at this version and the read
        # was recorded as a suspicion. A second identical reading is what an
        # incrementally written file cannot produce.
        payload["confirmed_narrowing"] = True
    return payload


def drift_report(store, cache_path, receipt):
    """Compare a receipt's current shape with the last shape recorded at another version."""
    caches = store.get("caches", {})
    versions = caches.get(path_identity(cache_path), {}).get("versions", {})
    if not versions:
        versions = caches.get(str(cache_path), {}).get("versions", {})
    current_key, disagree = _version_of(receipt)
    current = shape_of(receipt)
    current_presence = shape_presence(receipt)
    others = {k: v for k, v in versions.items() if k != current_key}
    payload = {
        "source": str(cache_path),
        "version_key": current_key,
        "version_fields_disagree": disagree,
        "versions_recorded": sorted(versions),
        "fields_now": len(current),
        "baseline_version_key": None,

        "measurable": False,
        "verdict": "no_baseline",
        "removed": [],
        "added": [],
        "type_changed": [],
        "meter_fields_removed": [],
        "meter_fields_altered": [],
        "narrowed": [],
        "meter_fields_narrowed": [],
        "regained": [],
        "meter_fields_regained": [],
        "regain_basis": None,
        "baseline_reads": None,
        "presence_compared": False,
        "list_presence_compared": False,
        "presence_axes_unmeasured": [],
        "cross_version_unconfirmed": None,
    }
    payload["within_version"] = within_version_report(
        versions, current, current_key, current_presence
    )
    payload["partial_read"] = payload["within_version"]["partial_read"]
    payload["short_baseline"] = payload["within_version"]["short_baseline"]
    if not others:
        return payload

    baseline_key = next(reversed(others))
    baseline = others[baseline_key]
    base = baseline.get("shape") or {}
    base_presence = baseline.get("presence")
    diff = _shape_diff(
        base,
        current,
        base_presence,
        current_presence,
        presence_compared=base_presence is not None and current_presence is not None,
        list_presence_compared=bool(baseline.get("presence_lists"))
        and current_presence is not None,
        detect_regain=True,
        regain_basis="cross_version",
    )
    removed = diff["removed"]
    added = diff["added"]
    type_changed = diff["type_changed"]
    meter_removed = diff["meter_fields_removed"]
    meter_altered = diff["meter_fields_altered"]
    verdict = diff["verdict"]
    payload.update(
        {
            "baseline_version_key": baseline_key,

            "measurable": True,
            "verdict": verdict,
            "removed": removed,
            "added": added,
            "type_changed": type_changed,
            "meter_fields_removed": meter_removed,
            "meter_fields_altered": meter_altered,
            "narrowed": diff["narrowed"],
            "meter_fields_narrowed": diff["meter_fields_narrowed"],
            "regained": diff["regained"],
            "meter_fields_regained": diff["meter_fields_regained"],
            "regain_basis": diff["regain_basis"],
            "baseline_reads": baseline.get("reads"),
            "presence_compared": diff["presence_compared"],
            "list_presence_compared": diff["list_presence_compared"],
            "presence_axes_unmeasured": diff["presence_axes_unmeasured"],
            "fields_baseline": len(base),
        }
    )
    within_verdict = payload["within_version"]["verdict"]
    if within_verdict in (
        "possible_partial_read",
        "possible_short_baseline",
        "possible_narrowing",
    ) and (added or removed or type_changed or diff["narrowed"]):
        # The same read fed this axis, and this axis has a difference of its own that
        # the suspect record produced. Naming a vendor change from it would be the
        # r89 defect stated across versions. A clean cross-version comparison is left
        # alone: it rests on the other version's record, not on this one.
        payload["verdict"] = within_verdict
    # The upgrade case: version A has a record, version B was just published, and
    # this is the first read at B. A difference that only subtracts - whole paths
    # gone, or a field gone from part of a family - cannot be told from a read
    # taken while the file was being rewritten, and the within-version axis has
    # nothing at B to check it against. Naming a vendor change from that one read
    # would be the r89 defect stated across versions. Both lists are reported
    # unconfirmed, and the read is still recorded: the same shape read twice at B
    # is what makes it a removal or a narrowing (tests/test_cross_version_*).
    narrowing = diff["narrowed"]
    if (
        within_verdict not in ("possible_partial_read", "possible_short_baseline")
        and not added
        and not type_changed
        and (removed or narrowing)
    ):
        entry_here = versions.get(current_key) or {}
        seen_here = bool(entry_here.get("shape")) and shape_digest(
            entry_here["shape"]
        ) == shape_digest(current)
        if not seen_here:
            priced = list(meter_removed)
            for row in narrowing:
                if _is_meter_path(row["path"]) and row["path"] not in priced:
                    priced.append(row["path"])
            payload["verdict"] = (
                "removal_unconfirmed" if removed else "narrowing_unconfirmed"
            )
            payload["cross_version_unconfirmed"] = {
                "version_key": current_key,
                "baseline_version_key": baseline_key,
                "baseline_at": baseline.get("at"),
                "fields_baseline": len(base),
                "fields_now": len(current),
                "fields_unconfirmed": removed,
                "priced_unconfirmed": priced,
                "narrowed_unconfirmed": narrowing,
                "reads_at_current": entry_here.get("reads"),
            }
    return payload


def _regain_reads_line(reads):
    """How many times the other version's record was read, in words."""
    if reads is None:
        return "  the other version's record carries no read count, so its carriers were never checked twice."
    if reads <= 1:
        return "  that record was read once; one read cannot tell a short record from a narrowed one."
    return f"  that record was read {reads} times."


def _regain_block(rows, priced, basis="same_version", reads=None):
    """Header plus one line per regained field, shared by both render paths.

    The header has to carry which axis found this. Inside one version a return is
    a reversal of a narrowing the record itself reported; across versions the older
    record only had fewer carriers, and a short record looks exactly the same. Two
    different claims, two different sentences.
    """
    if basis == "cross_version":
        lines = [
            f"REGAINED ACROSS VERSIONS ({len(rows)}) - the other version's record had"
            " fewer carriers than this read does"
        ]
    else:
        lines = [
            f"REGAINED ({len(rows)}) - the record had fewer carriers than this read does"
        ]
    for row in rows:
        marker = "!" if row["path"] in priced else " "
        lines.append(
            f"  {marker} {row['path']}: {row['now'][0]} of {row['now'][1]} "
            f"{_family_noun(row['family'])} (was {row['was'][0]} of {row['was'][1]})"
        )
    if basis == "cross_version":
        lines.append(_regain_reads_line(reads))
        lines.append(
            "  A vendor putting a carrier back and a record written while the file was"
        )
        lines.append(
            "  still being written produce the same two counts, so nothing here says the"
        )
        lines.append("  vendor restored it.")
    return lines


def _presence_gap_lines(unmeasured):
    """Why a clean shape is not a clean receipt when a presence axis is missing.

    Two axes are now counted - keyed families (model / day) and list members -
    and a baseline can have one without the other. Naming which one is missing
    is the difference between 'unmeasured' and a clean bill.
    """
    head = "  the shape is identical, but presence was not recorded for the baseline"
    if len(unmeasured) > 1 or not unmeasured:
        return [
            head + " at all, so a field dropped",
            "  from one model or one list member would look exactly like this. That axis is",
            "  unmeasured, not clean.",
        ]
    if unmeasured == ["list"]:
        return [
            head + "'s",
            "  list members, so a field dropped from one day of a list would look exactly",
            "  like this. That axis is unmeasured, not clean.",
        ]
    return [
        head + "'s",
        "  model / day counts, so a field dropped from one of those would look exactly",
        "  like this. That axis is unmeasured, not clean.",
    ]


def render_drift(payload):
    payload = redact_home(payload)
    lines = ["RECEIPT SCHEMA DRIFT"]
    lines.append(f"  source:  {payload['source']}")
    lines.append(f"  version: {payload['version_key']}   shape: {_fmt(payload['fields_now'])} fields")
    if payload["version_fields_disagree"]:
        lines.append(
            "  WARNING: `version` and `dailyModelTokensVersion` disagree - "
            "this receipt is mid-migration"
        )
    lines.append("")
    if not payload["measurable"]:
        lines.append("  baseline: none at another version")
        lines.append("")
        lines.append("VERDICT: no_baseline")
        lines.append(
            "  No other receipt version has a shape recorded for this file, so a change"
        )
        lines.append(
            "  across versions is unmeasurable here - that needs the harness to publish a"
        )
        lines.append(
            "  different version. This version against its own last shape is measured below."
        )
        lines.append("")
        versions = ", ".join(payload["versions_recorded"]) or "none"
        lines.append(f"  versions recorded for this file: {versions}")
    else:
        lines.append(
            f"  baseline: {payload['baseline_version_key']} "
            f"({_fmt(payload['fields_baseline'])} fields)"
        )
        lines.append("")
        lines.append(f"VERDICT: {payload['verdict']}")
        if payload.get("regain_basis") == "cross_version" and payload["regained"]:
            lines.extend(
                _regain_block(
                    payload["regained"],
                    payload["meter_fields_regained"],
                    basis="cross_version",
                    reads=payload.get("baseline_reads"),
                )
            )
            lines.append("")
        if payload["verdict"] == "possible_short_baseline":
            part = payload.get("short_baseline") or {}
            lines.append(
                f"  this read holds {_fmt(part.get('fields_now', 0))} fields against the "
                f"{_fmt(part.get('fields_baseline', 0))} recorded at version "
                f"{payload['version_key']}, and changed nothing the record already had."
            )
            lines.append(
                "  Fields appearing at an unchanged version are what a vendor addition looks"
            )
            lines.append(
                "  like - and they are also what a single short read looks like once it is"
            )
            lines.append("  written down as this version's baseline. Only one read produced")
            lines.append("  that record, so it cannot settle which one this is:")
            for path in part.get("fields_unconfirmed") or []:
                lines.append(f"  + {path} (unconfirmed)")
            lines.append(
                "  The fuller read is what gets recorded: a truncated read cannot grow past"
            )
            lines.append("  the record it truncated, so this one is strictly more information.")
            lines.append(
                "  Run drift again on the settled file - the same shape twice makes it a"
            )
            lines.append("  baseline a later change can be measured against.")
        elif payload["verdict"] == "possible_partial_read":
            part = payload.get("partial_read") or {}
            lines.append(
                f"  this read holds {_fmt(part.get('fields_now', 0))} of the "
                f"{_fmt(part.get('fields_baseline', 0))} fields recorded at version "
                f"{payload['version_key']}, and nothing it kept changed type."
            )
            lines.append(
                "  A shorter but valid receipt is what a read taken while the file was being"
            )
            lines.append(
                "  written looks like - and it is also what a vendor deleting a subtree looks"
            )
            lines.append(
                "  like. Both axes below used this one read, so neither can name a deletion"
            )
            lines.append("  from it. The evidence, not yet a verdict:")
            for path in part.get("fields_unconfirmed") or []:
                marker = "!" if path in (part.get("priced_unconfirmed") or []) else " "
                lines.append(f"  {marker} {path} (unconfirmed)")
            lines.append(
                "  Run drift again on the settled file: the same smaller shape twice is a"
            )
            lines.append("  removal, the full shape again means this read was the partial one.")
        elif payload["verdict"] == "removal_unconfirmed":
            part = payload.get("cross_version_unconfirmed") or {}
            lines.append(
                f"  this is the first read at version {part.get('version_key')}. It holds "
                f"{_fmt(part.get('fields_now', 0))} of the"
            )
            lines.append(
                f"  {_fmt(part.get('fields_baseline', 0))} fields recorded at version "
                f"{part.get('baseline_version_key')}, and nothing it kept changed type."
            )
            lines.append(
                "  A vendor that removed a subtree and a read taken while the file was being"
            )
            lines.append(
                "  rewritten produce the same picture in one read, and this version has no"
            )
            lines.append("  earlier record to settle it. So no deletion is named here:")
            for path in part.get("fields_unconfirmed") or []:
                marker = "!" if path in (part.get("priced_unconfirmed") or []) else " "
                lines.append(f"  {marker} {path} (unconfirmed)")
            for row in part.get("narrowed_unconfirmed") or []:
                marker = "!" if row["path"] in (part.get("priced_unconfirmed") or []) else " "
                lines.append(
                    f"  {marker} {row['path']}: {row['now'][0]} of {row['now'][1]} "
                    f"{_family_noun(row['family'])} (was {row['was'][0]} of "
                    f"{row['was'][1]}) (unconfirmed)"
                )
            lines.append(
                "  Run drift again on the settled file: the same smaller shape twice at this"
            )
            lines.append(
                "  version is a removal; the fuller shape again means this read was the short one."
            )
        elif payload["verdict"] == "narrowing_unconfirmed":
            part = payload.get("cross_version_unconfirmed") or {}
            rows = part.get("narrowed_unconfirmed") or []
            lines.append(
                f"  this is the first read at version {part.get('version_key')}. Every field"
            )
            lines.append(
                f"  recorded at version {part.get('baseline_version_key')} is still there and"
            )
            lines.append("  nothing it kept changed type, but the fields below sit on fewer")
            lines.append("  family members than they did:")
            for row in rows:
                marker = "!" if row["path"] in (part.get("priced_unconfirmed") or []) else " "
                lines.append(
                    f"  {marker} {row['path']}: {row['now'][0]} of {row['now'][1]} "
                    f"{_family_noun(row['family'])} (was {row['was'][0]} of "
                    f"{row['was'][1]}) (unconfirmed)"
                )
            lines.append(
                "  A vendor that narrowed a field and a read taken while the file was being"
            )
            lines.append(
                "  rewritten produce the same picture in one read, and this version has no"
            )
            lines.append("  earlier record to settle it. So no narrowing is named here.")
            lines.append(
                "  Run drift again on the settled file: the same narrower shape twice at this"
            )
            lines.append(
                "  version is a narrowing; the fuller shape again means this read was the short one."
            )
        elif payload["meter_fields_removed"]:
            lines.append(
                f"  {len(payload['meter_fields_removed'])} removed field(s) carry a price "
                "(marked ! below):"
            )
            lines.append(
                "  A meter that reads a removed field shows nothing, not an error - this is the"
            )
            lines.append(
                "  opencode 2.2.0 shape: no spend at all for a session that was billed."
            )
        if payload["meter_fields_narrowed"] and payload["verdict"] not in (
            "narrowing_unconfirmed",
            "possible_narrowing",
        ):
            lines.append(
                "  A field that carries a price is still in the receipt, just not on every model:"
            )
            lines.append(
                "  a meter that sums across models now undercounts by the ones that lost it,"
            )
            lines.append("  and nothing in the payload says so.")
        if payload["meter_fields_altered"]:
            lines.append("  A field that carries a price changed type:")
            for row in payload["type_changed"]:
                if row["path"] in payload["meter_fields_altered"]:
                    lines.append(f"    {row['path']}: {row['was']} -> {row['now']}")
        if payload["narrowed"] and payload["verdict"] not in (
            "narrowing_unconfirmed",
            "removal_unconfirmed",
            "possible_narrowing",
        ):
            lines.append("")
            lines.append(
                f"NARROWED ({len(payload['narrowed'])}) - still there, on fewer members than before"
            )
            for row in payload["narrowed"]:
                marker = "!" if row["path"] in payload["meter_fields_narrowed"] else " "
                lines.append(
                    f"  {marker} {row['path']}: {row['now'][0]} of {row['now'][1]} "
                    f"{_family_noun(row['family'])} (was {row['was'][0]} of {row['was'][1]})"
                )
        if payload["removed"]:
            lines.append("")
            lines.append(f"REMOVED ({len(payload['removed'])})")
            for path in payload["removed"]:
                marker = "!" if path in payload["meter_fields_removed"] else " "
                lines.append(f"  {marker} {path}")
        if payload["added"] and payload["verdict"] != "possible_short_baseline":
            lines.append("")
            lines.append(f"ADDED ({len(payload['added'])})")
            for path in payload["added"]:
                lines.append(f"  + {path}")
        if payload["type_changed"]:
            other = [
                r for r in payload["type_changed"] if r["path"] not in payload["meter_fields_altered"]
            ]
            if other:
                lines.append("")
                lines.append(f"TYPE CHANGED ({len(other)})")
                for row in other:
                    lines.append(f"  ~ {row['path']}: {row['was']} -> {row['now']}")
    lines.append("")
    within = payload["within_version"]
    lines.append(f"SINCE THE LAST SHAPE AT THIS VERSION ({payload['version_key']})")
    if not within["measurable"]:
        lines.append(f"  not measured -- {within['reason_text']}")
    else:
        when = within["baseline_at"] or "before timestamps were kept"
        lines.append(f"  baseline: recorded {when} ({_fmt(within['fields_baseline'])} fields)")
        lines.append(f"VERDICT: {within['verdict']}")
        if within["verdict"] == "unchanged":
            lines.append(
                f"  identical to the shape recorded {when}: 0 removed, 0 added,"
                " 0 retyped, no priced field lost a carrier."
            )
        elif within["verdict"] == "unchanged_shape_only":
            lines.extend(_presence_gap_lines(within["presence_axes_unmeasured"]))
        elif within["verdict"] == "possible_short_baseline":
            part = within["short_baseline"]
            lines.append(
                f"  this read holds {_fmt(part['fields_now'])} fields against the "
                f"{_fmt(part['fields_baseline'])} recorded {when}, and changed nothing the"
            )
            lines.append("  record already had - it only has more.")
            lines.append("")
            lines.append(
                "  Fields appearing at an unchanged version are what a vendor addition looks"
            )
            lines.append(
                "  like. They are also what this tool looks like when its single earlier read"
            )
            lines.append(
                "  was short. One unconfirmed record cannot separate those two, so nothing"
            )
            lines.append("  below is reported as added yet:")
            for path in part["fields_unconfirmed"]:
                lines.append(f"    + {path} (unconfirmed)")
            lines.append("")
            lines.append(
                "  The fuller read becomes the baseline - it keeps every field and type the"
            )
            lines.append(
                "  old one had, and a truncated read cannot grow past the record it truncated."
            )
            lines.append(
                "  Run drift again: the same shape twice makes it a record, and only then is a"
            )
            lines.append("  difference measured against it a vendor change.")
        elif within["verdict"] == "possible_partial_read":
            part = within["partial_read"]
            lines.append(
                f"  baseline kept ({_fmt(part['fields_baseline'])} fields, recorded {when});"
                f" this read holds {_fmt(part['fields_now'])}."
            )
            lines.append(
                "  A valid receipt missing a whole subtree is what a read taken while the file"
            )
            lines.append(
                "  was being written looks like. It is also what a vendor deletion looks like,"
            )
            lines.append(
                "  and one read cannot separate the two - so the baseline was not replaced by"
            )
            lines.append("  this one, and nothing below is reported as removed yet:")
            for path in part["fields_unconfirmed"]:
                marker = "!" if path in part["priced_unconfirmed"] else " "
                lines.append(f"    {marker} {path} (unconfirmed)")
            lines.append("")
            lines.append(
                "  Run drift again on the settled file. The same smaller shape twice makes the"
            )
            lines.append(
                "  removal real; the full shape again makes this read the partial one."
            )
        elif within["verdict"] == "possible_narrowing":
            part = within["possible_narrowing"]
            lines.append(
                f"  baseline kept ({_fmt(part['fields_baseline'])} fields, recorded {when});"
                " every path and type is still here."
            )
            lines.append(
                "  What fell is the number of family members carrying them. A vendor"
                " narrowing a field and a receipt read while it was being written - two of"
            )
            lines.append(
                "  three model objects emitted - produce this same picture in one read, so"
                " no narrowing is named here:"
            )
            for row in part["rows"]:
                marker = "!" if row["path"] in part["priced_unconfirmed"] else " "
                lines.append(
                    f"    {marker} {row['path']}: {row['now'][0]} of {row['now'][1]} "
                    f"{_family_noun(row['family'])}"
                    f" (was {row['was'][0]} of {row['was'][1]}) (unconfirmed)"
                )
            lines.append("")
            lines.append(
                "  Run drift again on the settled file: the same narrower counts twice make"
            )
            lines.append(
                "  the narrowing the record; the older counts again mean this read was the"
            )
            lines.append("  short one.")
        elif within["meter_fields_removed"]:
            lines.append(
                "  a field that carried a price was removed WITHOUT a version change:"
            )
            for path in within["meter_fields_removed"]:
                lines.append(f"    ! {path}")
        elif within["narrowed"]:
            lines.append(
                "  a field is still present but on fewer members, WITHOUT a version change:"
            )
            for row in within["narrowed"]:
                marker = "!" if row["path"] in within["meter_fields_narrowed"] else " "
                lines.append(
                    f"    {marker} {row['path']}: {row['now'][0]} of {row['now'][1]} "
                    f"{_family_noun(row['family'])} (was {row['was'][0]} of {row['was'][1]})"
                )
        elif within["regained"]:
            when_record = within.get("reversed_narrowing_at")
            lines.extend(_regain_block(within["regained"], within["meter_fields_regained"]))
            lines.append("")
            if when_record:
                lines.append(
                    f"  The narrowing that made this the record was confirmed at {when_record}:"
                )
                lines.append(
                    "  the field lost a carrier on a second agreeing read. This read has it back."
                )
            else:
                lines.append(
                    "  The record had lost this carrier; this read has it again. Nothing here"
                )
                lines.append("  says when it came back.")
            lines.append(
                "  A stale copy of the older bytes and a record that was simply wrong look the"
            )
            lines.append(
                "  same from here, so the return is not attributed to the vendor."
            )
        else:
            if within["meter_fields_altered"]:
                lines.append("  a field that carries a price changed type, same version:")
                for row in within["type_changed"]:
                    if row["path"] in within["meter_fields_altered"]:
                        lines.append(f"    {row['path']}: {row['was']} -> {row['now']}")
            lines.append(
                f"  removed {len(within['removed'])}, added {len(within['added'])},"
                f" retyped {len(within['type_changed'])}"
            )
            for path in within["removed"]:
                lines.append(f"    - {path}")
        if within["regained"] and within["verdict"] not in (
            "meter_field_regained",
            "field_regained",
        ):
            # The dispatch above gave the screen to a removal, a type change or a
            # guard. A presence gain is still a measured fact about this record and
            # must not vanish because a bigger verdict took the paragraph.
            lines.append("")
            lines.extend(_regain_block(within["regained"], within["meter_fields_regained"]))
            if within.get("reversed_narrowing_at"):
                lines.append(
                    "  Contradicts the narrowing confirmed at "
                    f"{within['reversed_narrowing_at']}."
                )
            else:
                lines.append("  The record had lost this carrier; this read has it again.")
        if within.get("confirmed_removal"):
            lines.append("")
            lines.append(
                "  This smaller shape has now been read twice at this version, so it is recorded:"
            )
            lines.append("  two agreeing reads are what a half-written file cannot produce.")
        if within.get("confirmed_narrowing"):
            lines.append("")
            lines.append(
                "  These narrower counts have now been read twice at this version, so they"
            )
            lines.append(
                "  are the record: an incrementally written file cannot produce them twice."
            )
        if within["verdict"] != "unchanged":
            lines.append("")
            lines.append(
                "  A version number is the vendor's claim that the shape did not move."
            )
            lines.append("  This section is the check on that claim.")
    lines.append("")
    lines.append(
        "LIMIT: names and types only. A field that keeps its name and type but changes"
    )
    lines.append(
        "meaning (a unit, a currency), or one that stays present and always 0, is invisible here."
    )
    lines.append("LIMIT: no values are stored - only paths, type names and presence counts.")
    lines.append(
        "LIMIT: the first read at a brand-new version has no same-version record to be"
    )
    lines.append(
        "checked against, so a partial read there becomes that version's baseline untested."
    )
    lines.append(
        "A later fuller read at that version is then reported as possible_short_baseline, not"
    )
    lines.append(
        "as a vendor addition - but if every read at that version is short the same way, the"
    )
    lines.append("record stays short and nothing here can tell.")
    lines.append(
        "LIMIT: a removal or a narrowing seen once across a version change is unconfirmed,"
    )
    lines.append(
        "never a verdict - both need the same shape read twice at that version. When the"
    )
    lines.append(
        "version does not change, a narrowing is confirmed on the counts instead (the path"
    )
    lines.append(
        "set does not move): moving counts are a fresh suspicion every time, not a verdict."
    )
    lines.append(
        "LIMIT: a list that rolls over (a window of days) can lose a carrier because an old"
    )
    lines.append(
        "member left the window, not because the vendor dropped the field, and the count"
    )
    lines.append("cannot tell those two apart. Two lists under different keys also fold into")
    lines.append("one count, so '2 of 8' can mean 1 of 3 plus 1 of 5.")
    lines.append(
        "LIMIT: a carrier that comes back is named only against this version's own record."
    )
    lines.append(
        "Across a version change it is reported as part of the ordinary difference, and a"
    )
    lines.append(
        "stale copy of the older bytes looks exactly like a return that happened just now."
    )
    return _receipt(lines)


# A receipt does not only describe the present. Read the same key twice and the
# second reading can carry a *smaller* number, because the vendor recomputed
# history. That is the one direction a monotone counter cannot legitimately take,
# so a decrease is the only change here that needs no further explanation - and
# it is a rewrite of the record, not less work having happened.
READINGS_SCHEMA = 1

# Bounded on purpose: two readings make a revision visible, five make a trend
# visible, and a year of readings of a 200-day receipt is somebody's whole
# history sitting in a cache file for no reason.
MAX_READINGS = 5

# A digest can say that something moved; only the per-file facts can say what.
# The manifest is therefore opt-in (`--manifest`) and capped: a receipt block
# that carries a million file names is not a receipt any more, and a capped
# manifest must refuse to name anything rather than name a subset and look
# complete.
MANIFEST_LIMIT = 2000
ATTRIBUTION_LIMIT = 10

READING_STORE_DEFAULT = Path.home() / ".cache" / "quotamirror" / "readings.json"

# How many stored `quiet --store` readings are kept per corpus. A short recent
# history is what a chain of comparisons needs; beyond that the store is a log.
STORE_MAX_READINGS = 5


def reading_of(receipt):
    """The token numbers a second reading must agree with, keyed by what they count.

    Two families, both non-decreasing by construction: a per-model lifetime total
    and one cell per (day, model). Message counts are deliberately left out - they
    are a different unit, and mixing units is what makes a delta unreadable.
    """
    values = {}
    models = receipt.get("modelUsage") or {}
    if isinstance(models, dict):
        for name, usage in models.items():
            if isinstance(usage, dict):
                values[f"model:{name}"] = _tokens_for(usage)
    days = receipt.get("dailyModelTokens") or []
    if isinstance(days, list):
        for entry in days:
            if not isinstance(entry, dict):
                continue
            day = entry.get("date")
            by_model = entry.get("tokensByModel") or {}
            if not isinstance(day, str) or not isinstance(by_model, dict):
                continue
            for name, tokens in by_model.items():
                if isinstance(tokens, (int, float)) and not isinstance(tokens, bool):
                    values[f"day:{day}:{name}"] = int(tokens)
    key, _ = _version_of(receipt)
    return {
        "values": values,
        "version_key": key,
        "last_computed": receipt.get("lastComputedDate"),
    }


def load_readings(store_path):
    try:
        with open(store_path, "r", encoding="utf-8") as handle:
            store = json.load(handle)
    except FileNotFoundError:
        return {"schema": READINGS_SCHEMA, "caches": {}}
    if not isinstance(store, dict) or not isinstance(store.get("caches"), dict):
        raise ValueError(f"{store_path} is not a quotamirror readings store")
    return store


def record_reading(store_path, cache_path, receipt, recorded_at=None):
    """Append this receipt's numbers under its path digest, keeping the newest few."""
    store_path = Path(store_path)
    if store_path.is_symlink():
        raise ValueError(f"refusing symlink readings store: {store_path}")
    store = load_readings(store_path)
    if store.get("schema") != READINGS_SCHEMA:
        store = {"schema": READINGS_SCHEMA, "caches": {}}
    reading = reading_of(receipt)
    reading["at"] = recorded_at or _utc_stamp()
    entry = store["caches"].setdefault(path_identity(cache_path), {})
    readings = entry.setdefault("readings", [])
    readings.append(reading)
    del readings[:-MAX_READINGS]
    store_path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{store_path.name}.", dir=store_path.parent)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(store, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        if store_path.is_symlink():
            raise ValueError(f"refusing symlink readings store: {store_path}")
        os.replace(temporary, store_path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return store, reading


def store_corpus_key(root):
    """A stable short name for one transcript corpus, so readings can find each other.

    The key is the resolved path, not the receipt: what a reading describes is
    the set of files it read. Resolved, because `~/x` and `/Users/.. /x` are the
    same corpus and must not fill two stores.
    """
    resolved = str(Path(root).resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]


_STORED_STEM = re.compile(r"^(?P<stamp>\d{8}T\d{6}Z)(?:-(?P<sequence>\d+))?$")


def _stored_order(name):
    """Where one stored reading sorts: its instant, then its place inside that second.

    A name sorts naively only while the stamps differ. Two readings in the same
    second are `...Z.json` and `...Z-1.json`, and `-` sorts before `.`, so the
    newer file landed first; `-10` sorts before `-2` once ten readings share a
    second. The sequence is therefore read as a number, not as text.
    """
    stem = Path(name).stem.split("-", 1)[-1]
    match = _STORED_STEM.match(stem)
    if not match:
        # A name this module did not write still needs a place: after every
        # stamped reading, by its own text, so it can never pass as the newest.
        return (1, "", stem, 0)
    return (0, match.group("stamp"), "", int(match.group("sequence") or 0))


def _stored_names(store_dir, corpus):
    """Every stored reading for this corpus, oldest first."""
    try:
        names = [
            entry
            for entry in Path(store_dir).iterdir()
            if entry.is_file() and entry.suffix == ".json" and entry.name.startswith(f"{corpus}-")
        ]
    except FileNotFoundError:
        return []
    return sorted(names, key=_stored_order)


def _taken_from_name(name):
    """The instant a stored reading was taken, read from its own name.

    The name is `<corpus>-<YYYYmmddTHHMMSSZ>.json`, or with a `-N` suffix when
    more than one reading landed in that second; the time travels with the file
    and no second field can disagree with it.
    """
    stem = Path(name).stem.split("-", 1)[-1]
    match = _STORED_STEM.match(stem)
    if not match:
        return None
    stamp = match.group("stamp")
    return (
        f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}"
        f"T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}Z"
    )


def _next_reading_name(store_dir, corpus, stamp):
    """The name this reading gets: its plain stamp, or one past the highest suffix.

    One past the highest, not the first free number: pruning removes the oldest
    files, so "first free" would hand a later reading a name a pruned one used
    to hold - and the store would then order a new reading before an old one.
    """
    taken = False
    highest = 0
    for entry in _stored_names(store_dir, corpus):
        match = _STORED_STEM.match(entry.stem.split("-", 1)[-1])
        if not match or match.group("stamp") != stamp:
            continue
        taken = True
        highest = max(highest, int(match.group("sequence") or 0))
    if not taken:
        return f"{corpus}-{stamp}.json"
    return f"{corpus}-{stamp}-{highest + 1}.json"


def load_stored_reading(store_dir, corpus):
    """The newest stored reading for this corpus, or a stated absence.

    Returns `(reading, name, taken_at, skipped)`. A file that cannot be read as
    a reading is skipped and counted - never treated as the newest reading and
    never allowed to stop the run, because a store is a convenience and an
    unreadable convenience is not a reason to refuse the measurement in hand.
    """
    skipped = 0
    for entry in reversed(_stored_names(store_dir, corpus)):
        try:
            reading = read_prior_reading(entry)
        except ValueError:
            skipped += 1
            continue
        return reading, entry.name, _taken_from_name(entry.name), skipped
    return None, None, None, skipped


def store_reading(store_dir, corpus, payload, taken_at=None):
    """Write this reading beside the earlier ones for the same corpus.

    One file per reading, `<corpus>-<stamp>.json`, mode 0600, written through a
    temporary file so a crash leaves the previous readings intact. Only the
    newest `STORE_MAX_READINGS` are kept per corpus: a store that grows without
    bound is a corpus of its own, and nothing here needs more than a short
    recent history.
    """
    store_dir = Path(store_dir)
    if store_dir.is_symlink():
        raise ValueError(f"refusing symlink reading store: {store_dir}")
    store_dir.mkdir(parents=True, exist_ok=True)
    stamp = (taken_at or _utc_stamp()).replace("-", "").replace(":", "")
    # Two readings in the same second are two readings, not one overwritten.
    name = _next_reading_name(store_dir, corpus, stamp)
    target = store_dir / name
    # What goes to disk is the reading, not the verdict it produced: a
    # comparison block carries the prior reading's whole manifest, so storing it
    # would double the file and make a reading a record of its own comparisons.
    document = {
        key: value
        for key, value in payload.items()
        if key not in ("reading_compare", "reading_chain", "reading_store")
    }
    handle, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=store_dir)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(document, out, indent=2, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    kept = _stored_names(store_dir, corpus)
    pruned = 0
    for old in kept[:-STORE_MAX_READINGS]:
        old.unlink()
        pruned += 1
    return {"name": name, "kept": len(kept) - pruned, "pruned": pruned}


# A comparable-bill total is a number on a screen; the rows under it are what
# makes the number auditable after the fact. Without them a second run prints a
# different total and nobody can say whether the corpus changed, the floor moved
# a day out, or the same days were counted differently - which is exactly the
# confusion this store exists to end.
DAY_STORE_SCHEMA = 1
DAY_TABLE_KIND = "day-table"

# Five tables make a week of runs comparable; a store that grows without bound
# is a corpus of its own, and the rows are cheap only while they stay few.
DAY_STORE_KEEP = 5

DAY_STORE_DEFAULT = Path.home() / ".cache" / "quotamirror" / "days"

_DAY_STEM = re.compile(
    r"^days-(?P<corpus>[0-9a-f]{12})-(?P<stamp>\d{8}T\d{6}Z)(?:-(?P<sequence>\d+))?$"
)


def day_table_of(payload):
    """The per-day rows under a nested run's comparable total, as one document.

    Only what a second run needs to reproduce the total and to explain a move:
    the comparable rows, the days one side held alone, the days under the floor,
    and the floor and tolerance that decided all three. The corpus path is left
    out on purpose - the table is a record of numbers, not of this machine.
    """
    arbitration = (payload.get("inflation") or {}).get("arbitration") or {}
    windows = payload.get("windows") or {}
    comparable = [
        {
            "date": row.get("date"),
            "cache": int(row.get("cache") or 0),
            "merged": int(row.get("merged") or 0),
            "naive": int(row.get("naive") or 0),
            "closer_to": row.get("closer_to"),
            "neither_shape": row.get("neither_shape"),
        }
        for row in (arbitration.get("days") or [])
        if row.get("date")
    ]
    return {
        "kind": DAY_TABLE_KIND,
        "schema": DAY_STORE_SCHEMA,
        "floor": int(arbitration.get("min_tokens") or 0),
        "tolerance": arbitration.get("tolerance"),
        "comparable": comparable,
        "below_floor": sorted(arbitration.get("below_floor_days") or []),
        "cache_only": sorted(windows.get("days_cache_only") or []),
        "transcript_only": sorted(windows.get("days_transcript_only") or []),
        "comparable_cache_tokens": sum(row["cache"] for row in comparable),
    }


def _day_names(store_dir, corpus):
    """Every stored day table for this corpus, oldest first."""
    try:
        entries = list(Path(store_dir).iterdir())
    except FileNotFoundError:
        return []
    names = []
    for entry in entries:
        if not entry.is_file() or entry.suffix != ".json":
            continue
        match = _DAY_STEM.match(entry.stem)
        if not match or match.group("corpus") != corpus:
            continue
        names.append((match.group("stamp"), int(match.group("sequence") or 0), entry.name))
    names.sort()
    return names


def _stamp_instant(stamp):
    return (
        f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}"
        f"T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}Z"
    )


def load_day_table(store_dir, corpus):
    """The newest stored day table for this corpus, or a stated absence.

    Returns `(table, name, taken_at, skipped)`. A file that cannot be read as a
    day table is skipped and counted, never treated as the newest table: the
    store is a convenience, and an unreadable convenience must not stop the
    measurement in hand.
    """
    skipped = 0
    for stamp, _sequence, name in reversed(_day_names(store_dir, corpus)):
        path = Path(store_dir) / name
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            skipped += 1
            continue
        if (
            not isinstance(document, dict)
            or document.get("kind") != DAY_TABLE_KIND
            or not isinstance(document.get("comparable"), list)
        ):
            skipped += 1
            continue
        return document, name, _stamp_instant(stamp), skipped
    return None, None, None, skipped


def store_day_table(store_dir, corpus, document, taken_at=None):
    """Write this run's day table beside the earlier ones for the same corpus.

    One file per run, `days-<corpus>-<stamp>.json`, mode 0600, written through a
    temporary file so a crash leaves the earlier tables intact. Only the newest
    `DAY_STORE_KEEP` are kept per corpus.
    """
    store_dir = Path(store_dir)
    if store_dir.is_symlink():
        raise ValueError(f"refusing symlink day store: {store_dir}")
    store_dir.mkdir(parents=True, exist_ok=True)
    stamp = (taken_at or _utc_stamp()).replace("-", "").replace(":", "")
    taken = [sequence for known, sequence, _name in _day_names(store_dir, corpus) if known == stamp]
    if taken:
        # Two runs in the same second are two tables, not one overwritten.
        name = f"days-{corpus}-{stamp}-{max(taken) + 1}.json"
    else:
        name = f"days-{corpus}-{stamp}.json"
    target = store_dir / name
    handle, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=store_dir)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(document, out, indent=2, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    kept = _day_names(store_dir, corpus)
    pruned = 0
    for _stamp, _sequence, old in kept[:-DAY_STORE_KEEP]:
        (store_dir / old).unlink()
        pruned += 1
    return {"name": name, "kept": len(kept) - pruned, "pruned": pruned}


def _now_state(date, table):
    """Why a day that used to be comparable is not any more, in the table's words."""
    if date in (table.get("below_floor") or []):
        return "below_floor"
    if date in (table.get("cache_only") or []):
        return "cache_only"
    if date in (table.get("transcript_only") or []):
        return "transcript_only"
    return None


def _rule_number(value, cast):
    """A stored rule as a number, or None when the table did not record one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def day_movement(prior, current):
    """What changed between two day tables, in the terms that add up.

    Three kinds of change exhaust a comparable-total move: a day entered the
    comparison, a day left it, or the same day was counted differently. The
    residual is returned rather than absorbed - if the three do not add up to
    the printed delta, that is the finding, not a rounding detail.
    """
    prior_rows = {row["date"]: row for row in prior.get("comparable") or [] if row.get("date")}
    current_rows = {row["date"]: row for row in current.get("comparable") or [] if row.get("date")}
    entered = []
    restated = []
    for day in sorted(current_rows):
        row = current_rows[day]
        before = prior_rows.get(day)
        if before is None:
            was = _now_state(day, prior) or "absent"
            entered.append({"date": day, "tokens": int(row["cache"]), "was": was})
        elif int(before["cache"]) != int(row["cache"]):
            restated.append(
                {
                    "date": day,
                    "before": int(before["cache"]),
                    "after": int(row["cache"]),
                    "delta": int(row["cache"]) - int(before["cache"]),
                }
            )
    left = []
    for day in sorted(prior_rows):
        if day in current_rows:
            continue
        now = _now_state(day, current) or "absent"
        left.append({"date": day, "tokens": int(prior_rows[day]["cache"]), "now": now})
    prior_total = int(prior.get("comparable_cache_tokens") or 0)
    current_total = int(current.get("comparable_cache_tokens") or 0)
    prior_rows_total = sum(row["cache"] for row in prior_rows.values())
    delta = current_total - prior_total
    named = (
        sum(row["tokens"] for row in entered)
        + sum(row["delta"] for row in restated)
        - sum(row["tokens"] for row in left)
    )
    # The two rules that decide what may enter the comparison. A day can arrive
    # or leave because one of them moved, and then the corpus says nothing; the
    # tables carry both, so the comparison has to read them rather than infer a
    # corpus change from a row count.
    floor_before = _rule_number(prior.get("floor"), int)
    floor_after = _rule_number(current.get("floor"), int)
    tolerance_before = _rule_number(prior.get("tolerance"), float)
    tolerance_after = _rule_number(current.get("tolerance"), float)
    floor_changed = (
        None
        if floor_before is None or floor_after is None
        else floor_before != floor_after
    )
    tolerance_changed = (
        None
        if tolerance_before is None or tolerance_after is None
        else tolerance_before != tolerance_after
    )
    # A move needs two comparisons to subtract. With zero rows on either side
    # the arithmetic still returns 0, but 0 there means "nothing was compared",
    # not "nothing changed" - the same zero the rest of the tool refuses to
    # print as a finding.
    if not current_rows:
        verdict = "no_rows_compared"
    elif not prior_rows:
        verdict = "no_prior_rows"
    elif entered or left or restated:
        verdict = "moved"
    else:
        verdict = "unchanged"
    return {
        "available": True,
        "verdict": verdict,
        "rows_before": len(prior_rows),
        "rows_after": len(current_rows),
        "prior_comparable_cache_tokens": prior_total,
        "current_comparable_cache_tokens": current_total,
        "delta_tokens": delta,
        "entered": entered,
        "left": left,
        "restated": restated,
        "unchanged": len(set(prior_rows) & set(current_rows)) - len(restated),
        "floor_before": floor_before,
        "floor_after": floor_after,
        "floor_changed": floor_changed,
        "tolerance_before": tolerance_before,
        "tolerance_after": tolerance_after,
        "tolerance_changed": tolerance_changed,
        "reconciled": named == delta,
        "residual_tokens": delta - named,
        "inconsistent_prior": prior_rows_total != prior_total,
        "prior_residual_tokens": prior_total - prior_rows_total,
    }


def _percent_text(value):
    """A tolerance as the percentage the rest of the tool prints, without noise."""
    if value is None:
        return "unknown"
    return f"{value * 100:g}%"


def _rule_change_lines(movement):
    """The floor and tolerance that decided what could be compared, when they moved.

    A day can leave or enter the comparison because the rule moved rather than
    because a token appeared or disappeared. The stored table carries both rules,
    so the comparison says so instead of leaving the reader to infer a corpus
    change from a row count.
    """
    lines = []
    floor_before = movement.get("floor_before")
    floor_after = movement.get("floor_after")
    if movement.get("floor_changed") is True:
        lines.extend(
            _wrap(
                "  token floor       : ",
                f"{floor_before:,} then vs {floor_after:,} now -- a day under either "
                "floor is left out, so a change here is a change of rule, not of the "
                "corpus",
            )
        )
    elif movement.get("floor_changed") is None and floor_after is not None:
        lines.extend(
            _wrap(
                "  token floor       : ",
                f"the earlier table records no token floor (this one {floor_after:,}), "
                "so whether the floor moved cannot be told",
            )
        )
    if movement.get("tolerance_changed") is True:
        lines.extend(
            _wrap(
                "  tolerance         : ",
                f"{_percent_text(movement.get('tolerance_before'))} then vs "
                f"{_percent_text(movement.get('tolerance_after'))} now -- a day inside "
                "the band is called matched, so a restatement can follow from the rule",
            )
        )
    return lines


def _day_store_lines(store):
    """The movement line, or the reason there is no move to print.

    A store that was just created has nothing to compare against, and saying
    "moved 0" there would dress up a first reading as a finding.
    """
    if not store:
        return []
    if not store.get("available"):
        reason = store.get("reason") or (
            "no earlier day table is stored for this corpus yet"
        )
        lines = _wrap("  earlier day table : ", f"{reason} - this run reports no move")
        stored = store.get("stored_as")
        if stored:
            rows = store.get("rows")
            counted = f"{rows} row(s) " if rows is not None else ""
            lines.extend(
                _wrap(
                    " " * 22,
                    f"; its {counted}were stored as {stored}, so the next run can say "
                    "what moved",
                )
            )
        return lines
    movement = store.get("movement") or {}
    if not movement:
        return []
    taken = store.get("taken_at") or "unknown"
    verdict = movement.get("verdict")
    if verdict == "no_rows_compared":
        lines = _wrap(
            "  earlier day table : ",
            f"taken {taken} -- this run compared no day at all, so there is no "
            "bill to move",
        )
        lines.extend(
            _wrap(
                " " * 22,
                f"the stored table holds {movement.get('rows_before', 0)} comparable "
                "day(s) and this run 0; a run with no day in the comparison is not "
                "evidence about any other run",
            )
        )
        return lines
    if verdict == "no_prior_rows":
        lines = _wrap(
            "  earlier day table : ",
            f"taken {taken} -- the earlier table compared no day at all, so nothing "
            "here can be called a change",
        )
        lines.extend(
            _wrap(
                " " * 22,
                f"this run compares {movement.get('rows_after', 0)} day(s) worth "
                f"{movement['current_comparable_cache_tokens']:,} tokens; a move "
                "needs two comparisons",
            )
        )
        return lines
    head = (
        f"taken {taken} -- comparable bill "
        f"{movement['current_comparable_cache_tokens']:,} vs "
        f"{movement['prior_comparable_cache_tokens']:,} then, "
        f"moved {movement['delta_tokens']:+,}"
    )
    lines = _wrap("  earlier day table : ", head)
    if movement.get("inconsistent_prior"):
        lines.extend(
            _wrap(
                "  stored rows       : ",
                "the table taken then declares "
                f"{movement['prior_comparable_cache_tokens']:,} but its rows add up to "
                f"{movement['prior_comparable_cache_tokens'] - movement['prior_residual_tokens']:,} "
                f"(residual {movement['prior_residual_tokens']:+,}); the stored table is "
                "reported as inconsistent, so the move above is against its stated total",
            )
        )
    rule_lines = _rule_change_lines(movement)
    lines.extend(rule_lines)
    if not (movement["entered"] or movement["left"] or movement["restated"]):
        if rule_lines:
            lines.extend(
                _wrap(
                    " " * 22,
                    "no day entered, left or changed, so both tables hold the same rows: "
                    "the rule named above is the only difference between them",
                )
            )
        else:
            lines.extend(
                _wrap(
                    " " * 22,
                    "no day entered, left or changed, so the two runs counted the same days the "
                    "same way",
                )
            )
        return lines
    parts = []
    if movement["left"]:
        reasons = {}
        for row in movement["left"]:
            reasons[row["now"]] = reasons.get(row["now"], 0) + 1
        reasons_text = ", ".join(f"{count} {_now_noun(now)}" for now, count in reasons.items())
        parts.append(
            f"{len(movement['left'])} day(s) left the comparison carrying "
            f"{sum(row['tokens'] for row in movement['left']):,} ({reasons_text})"
        )
    if movement["entered"]:
        parts.append(
            f"{len(movement['entered'])} entered carrying "
            f"{sum(row['tokens'] for row in movement['entered']):,}"
        )
    if movement["restated"]:
        parts.append(
            f"{len(movement['restated'])} restated by "
            f"{sum(row['delta'] for row in movement['restated']):+,}"
        )
    lines.extend(_wrap(" " * 22, ", ".join(parts)))
    if movement.get("floor_changed") or movement.get("tolerance_changed"):
        closing = (
            "the rule moved between the two tables, so a day can cross it without any "
            "token appearing or disappearing"
        )
    elif movement["left"] and not movement["restated"]:
        closing = (
            "the change is in what could be compared, not in how one set of days was counted"
        )
    else:
        closing = "the same corpus counted differently, day by day"
    lines.extend(_wrap(" " * 22, f" -- {closing}"))
    if not movement["reconciled"]:
        lines.extend(
            _wrap(
                " " * 22,
                f"the named days do not add up to the move: residual "
                f"{movement['residual_tokens']:+,} (reported, not absorbed)",
            )
        )
    return lines


def _now_noun(state):
    return {
        "below_floor": "below the token floor",
        "cache_only": "now in the cache table only",
        "transcript_only": "now in the transcripts only",
        "absent": "gone from both tables",
    }.get(state, state)


def revise_report(store, cache_path, receipt):
    """Compare this receipt's numbers with the most recent earlier reading."""
    current = reading_of(receipt)
    entry = (store.get("caches") or {}).get(path_identity(cache_path)) or {}
    readings = entry.get("readings") or []
    earlier = readings[-1] if readings else None
    payload = {
        "source": str(cache_path),
        "version_key": current["version_key"],
        "last_computed": current["last_computed"],
        "keys_now": len(current["values"]),
        "keys_earlier": len(earlier["values"]) if earlier else 0,
        "baseline_at": earlier.get("at") if earlier else None,
        "baseline_version_key": earlier.get("version_key") if earlier else None,
        "baseline_last_computed": earlier.get("last_computed") if earlier else None,
        "measurable": bool(earlier),
        "verdict": "no_baseline",
        "compared": 0,
        "down": 0,
        "up": 0,
        "flat": 0,
        "net_delta": 0,
        "closed_day_changes": 0,
        "appeared": [],
        "vanished": [],
        "rows": [],
    }
    if not earlier:
        return payload

    before = earlier.get("values") or {}
    now = current["values"]
    payload["appeared"] = sorted(set(now) - set(before))
    payload["vanished"] = sorted(set(before) - set(now))
    closed_before = earlier.get("last_computed")

    rows = []
    for key in sorted(set(before) & set(now)):
        delta = now[key] - before[key]
        if delta < 0:
            verdict = "revised_down"
        elif delta > 0:
            verdict = "increased"
        else:
            verdict = "unchanged"
        closed = False
        if key.startswith("day:") and isinstance(closed_before, str):
            # the earlier receipt already declared this day computed, so no new
            # work can be attributed to it; a change here is the entry itself
            closed = key.split(":", 2)[1] < closed_before
        rows.append(
            {
                "key": key,
                "earlier": before[key],
                "now": now[key],
                "delta": delta,
                "verdict": verdict,
                "closed": closed,
            }
        )

    payload["rows"] = rows
    payload["compared"] = len(rows)
    payload["down"] = sum(1 for row in rows if row["delta"] < 0)
    payload["up"] = sum(1 for row in rows if row["delta"] > 0)
    payload["flat"] = len(rows) - payload["down"] - payload["up"]
    payload["net_delta"] = sum(row["delta"] for row in rows)
    payload["closed_day_changes"] = sum(
        1 for row in rows if row["closed"] and row["delta"] != 0
    )
    if payload["down"]:
        payload["verdict"] = "history_revised"
    elif payload["up"]:
        payload["verdict"] = "growth_only"
    elif rows:
        payload["verdict"] = "unchanged"
    else:
        payload["verdict"] = "not_comparable"
    return payload


def _signed(value):
    return f"+{value:,}" if value > 0 else f"{value:,}"


def _date_reading(value):
    """A date that is absent from the receipt is named, not printed as None."""
    return value if value else "not recorded in this receipt"



def _revision_table(rows, width=80):
    """Columns sized from the rows, not from a guessed 44 + 3 x 14 (91 columns).

    The old table was 91 columns wide before any annotation, so on a real cache
    71 of 84 rows ran off the terminal -- and a table row cannot be word-wrapped
    to fix that, because wrapping collapses the column gaps and leaves prose
    where a table was. So the key column shrinks to what the terminal has room
    for, and a row whose key still does not fit is printed stacked under its key
    with every number labelled. Nothing is truncated; the numbers never move
    between readings.
    """
    if not rows:
        return []
    earlier_w = max([len("earlier")] + [len(f"{row['earlier']:,}") for row in rows])
    now_w = max([len("now")] + [len(f"{row['now']:,}") for row in rows])
    delta_w = max([len("delta")] + [len(_signed(row["delta"])) for row in rows])
    key_room = width - 2 - (earlier_w + now_w + delta_w + 3)
    key_w = max([len("key")] + [len(row["key"]) for row in rows])
    if key_w > key_room:
        key_w = max(key_room, len("key"))
    out = [
        (
            f"  {'key'.ljust(key_w)} {'earlier':>{earlier_w}} {'now':>{now_w}} "
            f"{'delta':>{delta_w}}"
        )
    ]
    for row in rows:
        mark = "" if row["verdict"] == "unchanged" else f"  {row['verdict']}"
        if row["closed"] and row["delta"] != 0:
            mark += " (closed day)"
        if len(row["key"]) > key_w:
            out.append(f"  {row['key']}")
            out.append(
                f"      earlier {row['earlier']:,}   now {row['now']:,}   "
                f"delta {_signed(row['delta'])}{mark}"
            )
        else:
            out.append(
                f"  {row['key'].ljust(key_w)} {row['earlier']:>{earlier_w},} "
                f"{row['now']:>{now_w},} {_signed(row['delta']):>{delta_w}}{mark}"
            )
    return out


def render_revise(payload, recorded=True):
    lines = ["RECEIPT REVISIONS (the same keys, read twice)"]
    lines.append(f"  source:   {payload['source']}")
    lines.append(
        f"  receipt:  version {payload['version_key']}, "
        f"lastComputedDate: {_date_reading(payload['last_computed'])}"
    )
    lines.append("")
    if not payload["measurable"]:
        lines.append("  this is the first reading of these keys: there is no earlier reading")
        lines.append("  in the store, so nothing can be compared yet.")
        lines.append(f"  recorded: {payload['keys_now']} keys.")
        if payload["keys_now"] == 0:
            lines.append("")
            lines.append(
                "  this receipt carries no monotone token counter, so there is no key a"
            )
            lines.append(
                "  second reading could revise: read again and it will still be 0 keys."
            )
        elif recorded:
            lines.append(
                "  run `quotamirror revise` again later - the second reading is what makes"
            )
            lines.append("  a revision visible; one reading can only show the present.")
        else:
            lines.append(
                "  --no-record: nothing was written, so the next run will also be a first reading."
            )
        return _receipt(lines)

    lines.append(
        f"  earlier:  {payload['baseline_at']}  version {payload['baseline_version_key']}, "
        f"lastComputedDate: {_date_reading(payload['baseline_last_computed'])}"
    )
    lines.append(
        f"  now:      version {payload['version_key']}, "
        f"lastComputedDate: {_date_reading(payload['last_computed'])}"
    )
    lines.append("")
    lines.extend(_revision_table(payload["rows"]))
    lines.append("")
    if payload["compared"] == 0:
        lines.append(
            f"  keys compared: 0 of {payload['keys_earlier']} earlier / "
            f"{payload['keys_now']} now; net: nothing to sum - no key is present in both readings."
        )
    else:
        lines.append(
            f"  keys compared: {payload['compared']} of {payload['keys_earlier']} earlier / "
            f"{payload['keys_now']} now; {payload['down']} down, {payload['up']} up, "
            f"{payload['flat']} unchanged; net {_signed(payload['net_delta'])} tokens."
        )
    if payload["appeared"]:
        lines.append(
            f"  appeared in this reading only ({len(payload['appeared'])}): "
            f"{_sample(payload['appeared'], 4)}"
        )
    if payload["vanished"]:
        lines.append(
            f"  present earlier, absent now ({len(payload['vanished'])}): "
            f"{_sample(payload['vanished'], 4)}"
        )
        lines.append(
            "  absent is not zero: a key that stopped being published was not revised"
            " downwards, and it is not counted above."
        )
    lines.append(f"  verdict: {payload['verdict']}")
    lines.append("")
    if payload["down"]:
        lines.append(
            "  A key that reads lower the second time was revised: the receipt's past was"
        )
        lines.append(
            "  rewritten. It is not less usage - the same key cannot un-spend tokens - and"
        )
        lines.append("  this command will not call it a drop in consumption.")
    elif payload["up"]:
        lines.append(
            "  Every change is upward, which is what new work looks like. Two readings"
        )
        lines.append(
            "  cannot separate new work from a late write onto an older day; only the"
        )
        lines.append("  downward direction is unambiguous.")
    elif payload["compared"]:
        lines.append("  Both readings carry the same numbers for every comparable key.")
    else:
        lines.append(
            "  No key is present in both readings, so no revision can be stated either way."
        )
    # A closed day is not only interesting when the number went down: the earlier
    # receipt had already declared it computed, so a change in either direction is
    # the entry being rewritten rather than work landing on it.
    if payload["closed_day_changes"]:
        count = payload["closed_day_changes"]
        if count == 1:
            lines.append(
                "  1 changed key sits on a day the earlier receipt had already declared"
            )
        else:
            lines.append(
                f"  {count} changed keys sit on days the earlier receipt had already declared"
            )
        lines.append(
            "  computed, where a change is the record being rewritten rather than work"
        )
        lines.append("  being added.")
    lines.append("  LIMIT: only downloaded receipts are read; a revision made before the")
    lines.append("  earlier reading, or after this one, is outside both snapshots.")
    return _receipt(lines)




# A rollout's own session_meta says whether it is a root thread or a delegated
# one, and whether it was forked from another thread. Those are the only fields
# in either harness that name a scope, so they are what the stamp is built from.
THREAD_KEYS = (
    "thread_source",
    "parent_thread_id",
    "agent_nickname",
    "forked_from_id",
    "subagent_history_start_ordinal",
)

# Word-aware scope tokens for scanning a receipt's field names. "longestSession"
# is not a scope; "sidechainTokens" is. A name proves a declaration, never a value.
SCOPE_WORDS = {
    "sidechain",
    "subagent",
    "subagents",
    "descendant",
    "descendants",
    "parent",
    "child",
    "children",
    "fork",
    "forked",
    "spawn",
    "spawned",
    "scope",
    "nested",
}

STAMP_SCOPES = ("root", "sidechain", "root+sidechain", "unknown")
WINDOW_BASES = ("record_timestamp", "declared_attribution", "none")

CODEX_MARKERS = (
    '"token_count"',
    '"token_usage_record"',
    '"session_meta"',
    '"turn_context"',
    '"function_call"',
    '"custom_tool_call"',
    '"message"',
)

# Verbs that only ask "is it done yet?" / "are you there?". A turn whose every
# call is one of these bought waiting, not work.
COORDINATION_TOOLS = ("wait", "wait_agent", "list_agents", "write_stdin", "sleep")


def _codex_usage_total(usage):
    """Tokens a single Codex usage object reports, or None when it reports none."""
    if not isinstance(usage, dict):
        return None
    if isinstance(usage.get("total_tokens"), (int, float)):
        return int(usage["total_tokens"])
    parts = [usage.get(k) for k in ("input_tokens", "output_tokens")]
    if any(isinstance(p, (int, float)) for p in parts):
        return sum(int(p or 0) for p in parts)
    return None


def read_codex_session(path):
    """One Codex CLI rollout file: its running-total column, its deltas, its second writer.

    Also reconstructs TURNS: a `token_count` event closes one, carrying that
    turn's own delta; its tool calls are every `function_call` /
    `custom_tool_call` response item seen since the previous `token_count`.
    Calls left over at end of file belong to no closed turn and are counted in
    `unattributed_calls` rather than being attached to the wrong one.

    Lines are pre-filtered on the markers this reader understands, because a
    rollout line can hold an entire file payload; only matching lines are parsed.
    A truncated line is counted (`skipped_lines`), never fatal.
    """
    events = []
    records = []
    turns = []
    pending_calls = []
    pending_boundary = False
    model = None
    session_id = None
    thread = {}
    skipped = 0
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not any(marker in line for marker in CODEX_MARKERS):
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if not isinstance(obj, dict):
                skipped += 1
                continue
            kind = obj.get("type")
            payload = obj.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            if kind == "session_meta":
                session_id = payload.get("session_id") or session_id
                model = payload.get("model") or model
                for key in THREAD_KEYS:
                    if payload.get(key) is not None:
                        thread[key] = payload[key]
            elif kind == "turn_context":
                model = payload.get("model") or model
            elif kind == "response_item" and payload.get("type") in ("function_call", "custom_tool_call"):
                name = payload.get("name")
                if isinstance(name, str) and name:
                    pending_calls.append(name)
            elif kind == "response_item" and payload.get("type") == "message":
                # A user message opens the coarser unit a human would call "a turn".
                # It is recorded as a boundary, never merged into a tool call.
                if payload.get("role") == "user":
                    pending_boundary = True
            elif kind == "event_msg" and payload.get("type") == "token_count":
                info = payload.get("info") or {}
                running = _codex_usage_total(info.get("total_token_usage"))
                if running is None:
                    continue
                delta = _codex_usage_total(info.get("last_token_usage"))
                events.append(
                    {
                        "timestamp": obj.get("timestamp"),
                        "running": running,
                        "delta": 0 if delta is None else delta,
                    }
                )
                turns.append(
                    {
                        "timestamp": obj.get("timestamp"),
                        "delta": 0 if delta is None else delta,
                        "calls": pending_calls,
                        "starts_user_turn": pending_boundary,
                    }
                )
                pending_calls = []
                pending_boundary = False
            elif kind == "token_usage_record":
                tokens = _codex_usage_total(payload.get("usage"))
                if tokens is not None:
                    records.append({"timestamp": obj.get("timestamp"), "tokens": tokens})
    return {
        "path": str(path),
        "session_id": session_id,
        "model": model or "unknown",
        "thread": thread,
        "events": events,
        "records": records,
        "turns": turns,
        "unattributed_calls": len(pending_calls),
        "skipped_lines": skipped,
    }


def _codex_day(timestamp):
    if not isinstance(timestamp, str) or len(timestamp) < 10:
        return None
    day = timestamp[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        return None
    return day


def _witnesses(delta_total, running_total, records_total):
    """Three numbers describe one quantity. Say which of them agree, and how far apart."""
    entry = {
        "delta_total": delta_total,
        "running_total": running_total,
        "records_total": records_total,
        "agreement": "none",
        "note": "",
    }
    if running_total is None:
        if records_total is None:
            entry["agreement"] = "no_witnesses"
            entry["note"] = "neither column is present"
        else:
            entry["agreement"] = "records_only"
            entry["note"] = "only the per-response records exist; no total is claimed"
        return entry

    delta_ok = delta_total == running_total
    records_ok = records_total is not None and records_total == running_total
    if records_total is None:
        entry["agreement"] = "delta+running" if delta_ok else "none"
        entry["note"] = (
            "per-response records are absent; two witnesses agree"
            if delta_ok
            else "per-response records are absent and the two witnesses differ"
        )
    elif delta_ok and records_ok:
        entry["agreement"] = "all_three"
        entry["note"] = "three independent numbers, one total"
    elif records_ok:
        entry["agreement"] = "running_total+records"
        diff = delta_total - running_total
        entry["note"] = (
            f"deltas overstate the running total by {diff:,}" if diff > 0
            else f"deltas are short of the running total by {-diff:,}"
        )
    elif delta_ok:
        entry["agreement"] = "delta+running"
        diff = records_total - running_total
        entry["note"] = (
            f"per-response records exceed the running total by {diff:,}" if diff > 0
            else f"per-response records are short by {-diff:,}"
        )
    elif records_total == delta_total:
        entry["agreement"] = "delta+records"
        entry["note"] = (
            f"the running total differs from both by {running_total - delta_total:,}"
        )
    else:
        entry["agreement"] = "none"
        entry["note"] = (
            f"three witnesses, three totals (delta {delta_total:,}, running "
            f"{running_total:,}, records {records_total:,}); no total is claimed"
        )
    return entry


def audit_codex_session(session):
    """Apply the cumulative rule to a harness that writes both columns.

    The delta column is the only thing summed. A running total that goes
    backwards is named as a reset and no total is inferred from it.
    """
    audit = {
        "path": session["path"],
        "session_id": session.get("session_id"),
        "model": session.get("model", "unknown"),
        "events": len(session["events"]),
        "skipped_lines": session["skipped_lines"],
        "verdict": "no_token_events",
        "delta_total": None,
        "running_total": None,
        "naive_sum": None,
        "naive_factor": None,
        "gap": None,
        "gap_note": "",
        "resets": [],
        "day_totals": {},
        "two_writers": {"verdict": "no_records", "gap": None},
        "witnesses": None,
        "thread": session.get("thread") or {},
        "first_running": None,
    }
    events = session["events"]
    records = session["records"]
    records_total = sum(r["tokens"] for r in records) if records else None

    if not events:
        audit["witnesses"] = _witnesses(None, None, records_total)
        if records:
            audit["two_writers"] = {
                "verdict": "records_only",
                "records_total": sum(r["tokens"] for r in records),
                "gap": None,
                "note": "per-response records exist but no running total does",
            }
        return audit

    running = [e["running"] for e in events]
    audit["first_running"] = running[0]

    day_totals = {}
    for event in events:
        day = _codex_day(event["timestamp"])
        if day is None:
            continue
        day_totals[day] = day_totals.get(day, 0) + event["delta"]
    audit["day_totals"] = day_totals

    delta_total = sum(e["delta"] for e in events)
    peak = max(running)
    audit["delta_total"] = delta_total
    audit["running_total"] = peak
    audit["naive_sum"] = sum(running)
    if peak > 0:
        audit["naive_factor"] = round(sum(running) / peak, 2)

    resets = [
        {"event_index": i, "previous": running[i - 1], "current": running[i]}
        for i in range(1, len(running))
        if running[i] < running[i - 1]
    ]
    audit["resets"] = resets

    if resets:
        audit["verdict"] = "counter_reset"
        audit["gap_note"] = (
            f"the running total went backwards {len(resets)} time(s); the delta column is "
            f"summed to {delta_total:,} and no lifetime total is claimed"
        )
    elif delta_total == peak:
        audit["verdict"] = "cumulative_confirmed"
        audit["gap_note"] = (
            f"the deltas sum to the last running total ({peak:,}); summing the running "
            f"column instead reports {sum(running):,}"
        )
    else:
        audit["verdict"] = "cumulative_mismatch"
        gap = peak - delta_total
        audit["gap"] = gap
        if gap > 0:
            audit["gap_note"] = (
                f"deltas are short by {gap:,} of the running total ({delta_total:,} vs {peak:,})"
            )
        else:
            audit["gap_note"] = (
                f"deltas exceed the running total by {-gap:,} ({delta_total:,} vs {peak:,})"
            )

    if records:
        gap = records_total - peak
        audit["two_writers"] = {
            "verdict": "two_writers_agree" if gap == 0 else "two_writers_disagree",
            "records_total": records_total,
            "gap": gap,
            "note": (
                "per-response records and the running total agree"
                if gap == 0
                else (
                    f"per-response records are short by {-gap:,}" if gap < 0
                    else f"per-response records exceed the running total by {gap:,}"
                )
            ),
        }
    audit["witnesses"] = _witnesses(delta_total, peak, records_total)
    return audit


def _scope_fields(receipt):
    """Named fields in a receipt whose words declare a scope. A name is a claim, not a value."""
    names = []
    for path in shape_of(receipt):
        leaf = path.rsplit(".", 1)[-1].replace("[]", "")
        if SCOPE_WORDS & set(_words(leaf)):
            names.append(path)
    return sorted(set(names))


def _observation(files, usage_records, unread=0):
    """Was anything read at all? A zero has to say which kind of zero it is.

    `store_empty` -- no transcript file was even there to read.
    `no_usage_records` -- files were read and none carried a usage block.
    `usage_observed` -- at least one usage record was read.

    `unread` is the count of enumerated files whose open() raised. They are
    inside `files` (the walk found them) but outside `files_read`: a file this
    run could not open contributes nothing to any total, so calling it read is
    the same defect as printing a bare zero.
    """
    count = len(files)
    unread = int(unread or 0)
    if count == 0:
        verdict = "store_empty"
    elif not usage_records:
        verdict = "no_usage_records"
    else:
        verdict = "usage_observed"
    return {
        "verdict": verdict,
        "files": count,
        "files_read": count - unread,
        "unread": unread,
        "usage_records": usage_records,
    }


def _observation_text(observation):
    """One line saying how much was read. Shared so every output face uses it."""
    unread = observation.get("unread") or 0
    if unread:
        # "1 of 2 file(s) read" and not "1 file(s) read of 2": the reader's first
        # question is how much of the corpus this total covers.
        read_text = f"{observation['files'] - unread} of {observation['files']} file(s) read"
    else:
        read_text = f"{observation['files']} file(s) read"
    return (
        f"{observation['verdict']} -- {read_text}, "
        f"{observation['usage_records']:,} usage record(s) read"
    )


NOT_READ = (
    "not_read -- --claude-transcripts was not passed, so no transcript file was read"
)


def _observation_line(observation, note_when_absent=NOT_READ):
    """The printed form of an observation, on every face that compares totals."""
    body = _observation_text(observation) if observation else note_when_absent
    return f"  observation   : {body}"


def _coverage_note(usage_records, untimed):
    """One sentence about what a printed window actually bounds.

    A scan that read nothing has no window at all, so the honest sentence is not
    "the window bounds every record" (vacuously true over zero records) but that
    nothing was measured.
    """
    if not usage_records:
        return (
            "no usage record was read, so no window was measured -- an empty scan is an "
            "absence of observation, not an observation of zero usage"
        )
    if untimed:
        return (
            f"{untimed} usage record(s) carry no timestamp, so the printed window does not bound "
            "their records; their tokens are still in the total"
        )
    return "every usage record carried a timestamp, so the printed window bounds all records read"


def _window(days, basis="none"):
    """Which days a total covers and how that coverage was learned.

    `record_timestamp` means the edges were measured from records this command
    read; `declared_attribution` means a file's own day table said so. The two
    can disagree on the same machine, so the basis travels with the range.
    """
    if basis not in WINDOW_BASES:
        raise ValueError(f"unknown window basis: {basis}")
    ordered = sorted(d for d in days if d)
    if not ordered:
        return {"first": None, "last": None, "days": 0, "basis": basis}
    return {
        "first": ordered[0],
        "last": ordered[-1],
        "days": len(ordered),
        "basis": basis,
    }


def _stamp(total_tokens, includes_descendants, accounting, window, basis, scope_source, **extra):
    """One total stamped with scope, accounting basis, and window.

    `includes_descendants` answers "does this number contain delegated work?";
    `accounting` answers "is this an increment or a running total?". A total
    missing either one cannot be checked by whoever reads it.
    """
    if includes_descendants not in STAMP_SCOPES:
        raise ValueError(f"unknown scope stamp: {includes_descendants}")
    if accounting not in ("delta", "cumulative"):
        raise ValueError(f"unknown accounting stamp: {accounting}")
    stamp = {
        "total_tokens": total_tokens,
        "includes_descendants": includes_descendants,
        "accounting": accounting,
        "window": window,
        "basis": basis,
        "scope_source": scope_source,
    }
    stamp.update(extra)
    return stamp


def _comparability(left, right):
    """Whether two totals cover the same days. Unknown windows are not comparable."""
    lw, rw = left["window"], right["window"]
    if lw["first"] is None or rw["first"] is None:
        return {
            "same_window": "unknown",
            "note": (
                "at least one total declares no dates, so the two cannot be placed on the "
                "same timeline; their difference has no interpretation"
            ),
        }
    if (lw["first"], lw["last"]) == (rw["first"], rw["last"]):
        return {"same_window": True, "note": f"both totals cover {lw['first']}..{lw['last']}"}
    return {
        "same_window": False,
        "note": (
            f"windows differ ({lw['first']}..{lw['last']} vs {rw['first']}..{rw['last']}); "
            "these totals describe different periods and must not be subtracted"
        ),
    }


def _gap_figure(value):
    """A signed token difference in words: the direction is carried, never a minus sign."""
    return f"{abs(int(value)):,} token(s) {'more' if value > 0 else 'less'}"


def _claude_window_pair(claude_days, cache_window, claude_transcripts):
    """Compare a cache-declared window with transcript-record timestamps.

    The cache's day table declares its own range; the transcripts carry record
    timestamps for a second measured range. The result names calendar and
    counting differences without assuming either total is authoritative.
    """
    unavailable = {
        "available": False,
        "reason": (
            "this command reads the cache's declared day table but not the transcripts behind it; "
            "pass --claude-transcripts <dir> to measure the other window here"
        ),
        "cache": cache_window,
        "transcript": None,
        "transcript_scan": None,
        "observation": None,
    }
    if claude_transcripts is None:
        return unavailable

    scan = transcript_window(claude_transcripts)
    observation = scan["observation"]
    if observation["verdict"] != "usage_observed":
        # Nothing was read, or nothing read carried usage: either way there is no
        # second window to place beside the cache's, and the zero must say which.
        detail = {
            "store_empty": "no transcript file was read under --claude-transcripts",
            "no_usage_records": (
                f"{observation['files_read']} transcript file(s) were read under --claude-transcripts and "
                "none carried a usage record"
            ),
        }[observation["verdict"]]
        return {
            "available": False,
            "reason": (
                f"{observation['verdict']} -- {detail}, so the second window was never measured "
                "(an empty scan is an absence of observation, not an observation of zero usage)"
            ),
            "cache": cache_window,
            "transcript": None,
            "transcript_scan": None,
            "observation": observation,
        }
    transcript_days = set(scan["day_totals"])
    cache_days = set(claude_days)
    table = _table_overlap(transcript_days, cache_days, "transcript", "cache table")
    only_transcript = table["days_left_only"]
    only_cache = table["days_right_only"]
    both = table["days_both"]
    tokens_only_transcript = sum(scan["day_totals"][day] for day in only_transcript)
    total = scan["tokens"]
    transcript_shared = sum(scan["day_totals"][day] for day in both)
    # The scan carries two totals for these days: one count per message (the day
    # table above) and every usage record. A residual that divides one of them
    # without naming it cannot be checked against the day cross-check, which
    # counts record-sum matches on the same screen.
    record_shared = sum(
        int((scan["days"].get(day) or {}).get("naive_tokens") or 0) for day in both
    )
    cache_shared = sum(claude_days[day] for day in both)
    gap = transcript_shared - cache_shared
    record_gap = record_shared - cache_shared
    duplicates_shared = record_shared - transcript_shared
    if not both:
        residual_note = (
            "no day is held by both counters, so nothing can be said about a counting difference"
        )
    elif gap == 0 and record_gap == 0:
        residual_note = (
            f"on the {len(both)} day(s) both counters hold, the two agree exactly -- so the calendar "
            "difference is the whole difference; no counting difference has to be posited"
        )
    else:
        if duplicates_shared == 0:
            # One figure: naming a second would print the same number twice.
            residual_note = (
                f"on the {len(both)} day(s) both counters hold, both of the scan's totals read "
                f"{_gap_figure(gap)} than the cache table, because no message on these days was "
                "written twice -- a counting difference, which aligning the calendar does not explain"
            )
        else:
            record_clause = (
                "its record sum agrees exactly with the cache table"
                if record_gap == 0
                else f"its record sum reads {_gap_figure(record_gap)}"
            )
            residual_note = (
                f"on the {len(both)} day(s) both counters hold, its deduped day total reads "
                f"{_gap_figure(gap)} than the cache table, while {record_clause} -- the two scan "
                f"figures sit {abs(duplicates_shared):,} token(s) apart, which is every repeated "
                "write -- a counting difference, which aligning the calendar does not explain"
            )
    return {
        "available": True,
        "reason": None,
        "cache": cache_window,
        "transcript": scan["window"],
        "transcript_scan": scan,
        "observation": scan["observation"],
        "days_transcript_only": only_transcript,
        "days_cache_only": only_cache,
        "days_both": both,
        "coverage": table["coverage"],
        "note": table["note"],
        "tokens_transcript_only": tokens_only_transcript,
        "pct_transcript_only": (
            round(100 * tokens_only_transcript / total, 1) if total else None
        ),
        "residual": {
            "shared_days": len(both),
            "transcript_tokens": transcript_shared,
            "record_sum_tokens": record_shared,
            "cache_tokens": cache_shared,
            "gap": gap,
            "record_sum_gap": record_gap,
            "duplicate_tokens_on_shared_days": duplicates_shared,
            "note": residual_note,
        },
    }


def _table_overlap(left_days, right_days, left_label, right_label):
    """Two day tables and the days they share -- plus why a zero is zero.

    A bare `in both: 0` reads as a measurement, but on a machine whose two
    windows are disjoint calendar ranges it is arithmetic: no shared day was
    ever possible. Name the case instead of printing the placeholder. The two
    callers (the two harnesses, and Claude's two counters) differ only in the
    labels, so they share one rule rather than two drifting copies of it.
    """
    left = sorted(set(left_days))
    right = sorted(set(right_days))
    both = sorted(set(left) & set(right))
    result = {
        "days_both": both,
        "days_left_only": sorted(set(left) - set(right)),
        "days_right_only": sorted(set(right) - set(left)),
        "coverage": "shared_days",
        "note": "",
    }
    if not left or not right:
        missing = left_label if not left else right_label
        result["coverage"] = "no_days"
        result["note"] = (
            f"{missing} produced no day at all, so there is no day table to overlap "
            f"(an empty table is not a count of zero shared days)"
        )
        return result
    if both:
        return result
    windows = f"({left_label} {left[0]}..{left[-1]}, {right_label} {right[0]}..{right[-1]})"
    if left[-1] < right[0] or right[-1] < left[0]:
        result["coverage"] = "disjoint_windows"
        result["note"] = f"no day can be in both: the two windows do not intersect {windows}"
        return result
    result["coverage"] = "no_shared_day"
    result["note"] = (
        f"the two windows intersect {windows} but no calendar day carries usage in both tables"
    )
    return result


def day_overlap(codex_days, claude_days, claude_label="claude"):
    """The two harnesses' day tables: shared days, one-sided days, and why.

    `claude_label` names which Claude table these days came from. When `compare`
    measures the transcript window as well, the note has to say *cache table* --
    otherwise "no day can be in both" reads as a statement about Claude as a
    whole while a measured Claude table with shared days is printed below it.
    """
    result = _table_overlap(codex_days, claude_days, "codex", claude_label)
    result["days_codex_only"] = result.pop("days_left_only")
    result["days_claude_only"] = result.pop("days_right_only")
    return result


def compare_harnesses(
    codex_root, claude_cache, max_sessions=None, claude_transcripts=None,
    min_tokens=None, tolerance=None,
):
    """Two harnesses on one machine: each total, its own verdicts, and the day overlap."""
    root = Path(codex_root)
    files = sorted(root.rglob("*.jsonl")) if root.is_dir() else []
    if max_sessions:
        files = files[-max_sessions:]
    sessions = [audit_codex_session(read_codex_session(f)) for f in files]

    codex_days = {}
    for session in sessions:
        for day, tokens in session["day_totals"].items():
            codex_days[day] = codex_days.get(day, 0) + tokens

    verdicts = {}
    for session in sessions:
        verdicts[session["verdict"]] = verdicts.get(session["verdict"], 0) + 1

    witness_totals = {
        "delta_total": sum(s["witnesses"]["delta_total"] or 0 for s in sessions if s["witnesses"]),
        "running_total": sum(s["witnesses"]["running_total"] or 0 for s in sessions if s["witnesses"]),
        "records_total": sum(s["witnesses"]["records_total"] or 0 for s in sessions if s["witnesses"]),
        "sessions_without_records": sum(
            1 for s in sessions if s["witnesses"] and s["witnesses"]["records_total"] is None
        ),
        "sessions_all_three_agree": sum(
            1 for s in sessions if s["witnesses"] and s["witnesses"]["agreement"] == "all_three"
        ),
    }

    _claude_by_model, claude_days = _daily_totals(claude_cache)
    claude_dollars = summarize(claude_cache)["dollars"]
    claude_lifetime = sum(
        _tokens_for(entry)
        for entry in (claude_cache.get("modelUsage") or {}).values()
        if isinstance(entry, dict)
    )
    claude_daily = sum(claude_days.values())
    if claude_lifetime == claude_daily:
        declared_vs_daily = {
            "gap": 0,
            "note": "the per-model total and the day table agree",
        }
    else:
        gap = claude_lifetime - claude_daily
        toward = "no day" if gap > 0 else "more day rows than the per-model total holds"
        declared_vs_daily = {
            "gap": gap,
            "note": (
                f"{abs(gap):,} token(s) are the difference: the per-model total and the day "
                f"table do not contain the same usage ({toward})"
            ),
        }
    subagent_threads = [
        s for s in sessions
        if s["thread"].get("thread_source") == "subagent" or s["thread"].get("parent_thread_id")
    ]
    forks = [s for s in sessions if s["thread"].get("forked_from_id")]
    inheriting = [
        s for s in sessions
        if s["thread"].get("parent_thread_id") or s["thread"].get("forked_from_id")
    ]
    inherited_prefix = sum(s["first_running"] or 0 for s in inheriting)
    codex_scope = "root+sidechain" if subagent_threads else ("root" if sessions else "unknown")
    codex_window = _window(codex_days, "record_timestamp")
    claude_window = _window(claude_days, "declared_attribution")
    claude_window_pair = _claude_window_pair(claude_days, claude_window, claude_transcripts)
    # `overlap` measures the Claude side the cache declares. When a transcript
    # scan ran, a second, measured Claude day table exists -- and it can land on
    # the other side of the Codex window. Measuring only the cache table there
    # would print "no day can be in both" while holding the shared days.
    overlap_transcript = None
    if claude_window_pair["available"]:
        overlap_transcript = day_overlap(
            codex_days,
            claude_window_pair["transcript_scan"]["day_totals"],
            claude_label="claude transcript",
        )
        overlap_transcript["basis"] = "transcript record timestamps"
    scope_fields = _scope_fields(claude_cache)
    claude_scope_reason = (
        "no field in the cache names a scope, so whether the total contains delegated "
        "work cannot be read off the file"
        if not scope_fields
        else (
            "the cache names scope field(s) "
            + ", ".join(scope_fields)
            + " but their values are not arithmetic this receipt can check, so the scope stays unknown"
        )
    )

    stamps = {
        "codex.delta": _stamp(
            sum(s["delta_total"] or 0 for s in sessions),
            codex_scope,
            "delta",
            codex_window,
            "rollout last_token_usage.total_tokens",
            "session_meta.thread_source / parent_thread_id",
            subagent_sessions=len(subagent_threads),
            fork_sessions=len(forks),
        ),
        "codex.running": _stamp(
            witness_totals["running_total"],
            codex_scope,
            "cumulative",
            codex_window,
            "max(total_token_usage.total_tokens) per session",
            "session_meta.thread_source / parent_thread_id",
            subagent_sessions=len(subagent_threads),
            fork_sessions=len(forks),
            inherited_threads=len(inheriting),
            inherited_prefix_tokens=inherited_prefix,
            witness_note=(
                f"{len(inheriting)} thread(s) carry parent_thread_id or forked_from_id and start "
                f"their counter at a non-zero inherited value ({inherited_prefix:,} tokens across their first "
                "events); summing this column over a thread family repeats that prefix"
                if inheriting
                else "no thread here inherits a counter, so each starts at zero"
            ),
        ),
        "codex.records": _stamp(
            witness_totals["records_total"],
            codex_scope,
            "delta",
            codex_window,
            "token_usage_record responses",
            "session_meta.thread_source / parent_thread_id",
            subagent_sessions=len(subagent_threads),
        ),
        "claude.daily": _stamp(
            claude_daily,
            "unknown",
            "delta",
            claude_window,
            "stats-cache dailyModelTokens",
            "none",
            scope_fields=scope_fields,
            scope_reason=claude_scope_reason,
        ),
        "claude.declared": _stamp(
            claude_lifetime,
            "unknown",
            "cumulative",
            {"first": None, "last": None, "days": 0, "basis": "none"},
            "stats-cache modelUsage",
            "none",
            scope_fields=scope_fields,
            scope_reason=claude_scope_reason,
            window_reason="the per-model total declares no dates, so it is not placed on the day timeline",
        ),
    }
    transcripts = claude_window_pair["transcript_scan"]
    if transcripts is not None:
        stamps["claude.transcripts"] = _stamp(
            transcripts["tokens"],
            "root+sidechain",
            "delta",
            transcripts["window"],
            "transcript record timestamps",
            "message.id merge (max per bucket), earliest day",
            records=transcripts["records"],
            messages=transcripts["messages"],
        )
    floor, tol = _floor(min_tokens, tolerance)
    read_nothing = (claude_window_pair.get("observation") or {}).get("verdict") in {
        "store_empty",
        "no_usage_records",
    }
    if transcripts is not None:
        crosscheck_scan = {"days": transcripts["days"]}
    elif read_nothing:
        # The flag was passed and the directory was read; it held no usage day.
        # Passing None here would make the crosscheck report a missing flag.
        crosscheck_scan = {"days": {}}
    else:
        crosscheck_scan = None
    crosscheck = crosscheck_days(
        claude_days,
        crosscheck_scan,
        min_tokens=floor,
        tolerance=tol,
    )

    comparability = _comparability(stamps["codex.delta"], stamps["claude.daily"])
    comparability["basis_note"] = (
        "these windows come from two different sources (measured record timestamps vs a declared "
        "day table); `quotamirror nested --cache` measures a second window for the claude quantity "
        "and prints the pair, so no total here is an unexplained one"
        if transcripts is None
        else (
            "the claude quantity is measured from both sides in this output (CLAUDE, TWO COUNTERS): "
            "the cache day table declares its range, the transcript scan measures one"
        )
    )
    return {
        "codex": {
            "root": str(root),
            "sessions": len(sessions),
            "files_unreadable": 0,
            "tokens": sum(s["delta_total"] or 0 for s in sessions),
            "day_totals": codex_days,
            "verdicts": verdicts,
            "witnesses": witness_totals,
            "details": [
                {
                    "file": Path(s["path"]).name,
                    "event_count": s["events"],
                    "verdict": s["verdict"],
                    "tokens": s["delta_total"],
                    "running_total": s["running_total"],
                    "naive_factor": s["naive_factor"],
                    "two_writers": s["two_writers"]["verdict"],
                    "witness_agreement": s["witnesses"]["agreement"] if s["witnesses"] else None,
                    "witness_note": s["witnesses"]["note"] if s["witnesses"] else "",
                    "skipped_lines": s["skipped_lines"],
                }
                for s in sessions
            ],
            "dollars": {
                "status": "unknown",
                "usd": None,
                "reason": "rollout files carry no price field; nothing here was priced",
            },
        },
        "claude": {
            "tokens": claude_daily,
            "lifetime_tokens": claude_lifetime,
            "day_totals": claude_days,
            "declared_vs_daily": declared_vs_daily,
            "dollars": claude_dollars,
        },
        "stamps": stamps,
        "claude_window": {k: v for k, v in claude_window_pair.items() if k != "transcript_scan"},
        "claude_day_crosscheck": crosscheck,
        "comparability": comparability,
        "overlap": day_overlap(
            codex_days,
            claude_days,
            claude_label="claude cache table" if overlap_transcript else "claude",
        ),
        "overlap_basis": "claude cache day table",
        "overlap_transcript": overlap_transcript,
        "unit_note": (
            "the two totals are not the same quantity: Codex counts total_tokens as "
            "input+output with cached input nested inside input, while the Claude cache "
            "sums four separate buckets. Compare coverage, never bills."
        ),
    }


def _stamp_text(stamp):
    """The two stamps and the window, on one line, verbatim -- never summarised away."""
    window = stamp["window"]
    span = (
        f"window={window['first']}..{window['last']}"
        if window["first"]
        else "window=undeclared"
    )
    return (
        f"includes_descendants={stamp['includes_descendants']} "
        f"accounting={stamp['accounting']} {span} basis={window.get('basis', 'none')}"
    )


def _codex_summary_line(payload):
    codex = payload["codex"]
    verdicts = codex["verdicts"]
    ordered = ", ".join(f"{name} {count}" for name, count in sorted(verdicts.items()))
    return f"{codex['sessions']} session(s), {codex['tokens']:,} tokens from the delta column" + (
        f" ({ordered})" if ordered else ""
    )


def _render_overlap_block(title, overlap, lines):
    lines.append(title)
    if overlap["coverage"] == "no_days":
        lines.append(f"  in both     : not measured -- {overlap['note']}")
    else:
        both_line = f"  in both     : {len(overlap['days_both'])}"
        if overlap["note"]:
            both_line += f" -- {overlap['note']}"
        lines.append(both_line)
    for label, key, side in (
        ("codex only ", "days_codex_only", "codex"),
        ("claude only", "days_claude_only", "claude"),
    ):
        days = overlap[key]
        surface = f"  {label} : {len(days)}"
        if days:
            surface += f" ({_sample(days, 6)})"
        elif overlap["coverage"] == "shared_days":
            # A zero here is a real measurement once both tables exist, but it
            # still has to say what it measured: every day on THIS side is
            # present on the other. (Naming the other side would invert it.)
            surface += f" -- every {side} day is in both tables"
        lines.append(surface)


def _render_day_overlap(payload, lines):
    """One Claude day table per block, each naming the table it measured.

    Without a transcript scan there is exactly one Claude table and the plain
    header stays plain. With one, the cache's declared days and the measured
    record days are two different ranges that can sit on opposite sides of the
    Codex window, so a single "claude" column would be answering a question the
    reader cannot see.
    """
    measured = payload.get("overlap_transcript")
    if measured is None:
        _render_overlap_block("DAY OVERLAP", payload["overlap"], lines)
        return
    _render_overlap_block("DAY OVERLAP (claude side: cache day table)", payload["overlap"], lines)
    lines.append("")
    _render_overlap_block(
        "DAY OVERLAP (claude side: transcript record dates)", measured, lines
    )


def render_compare(payload):
    payload = redact_home(payload)
    codex = payload["codex"]
    claude = payload["claude"]
    lines = []
    lines.append("CROSS-HARNESS COMPARE  (two meters, two shapes, no bill)")
    lines.append(f"  codex rollouts: {codex['root']}")
    stamps = payload["stamps"]
    lines.append(f"  {_codex_summary_line(payload)}")
    lines.append(f"    [{_stamp_text(stamps['codex.delta'])}]")
    lines.append(f"  claude cache  : {claude['tokens']:,} tokens over {len(claude['day_totals'])} day(s)"
                 f" (per-model total {claude['lifetime_tokens']:,})")
    lines.append(f"    day table   : [{_stamp_text(stamps['claude.daily'])}]")
    lines.append(f"    per-model   : [{_stamp_text(stamps['claude.declared'])}]")
    if not stamps["claude.declared"]["window"]["first"]:
        lines.append(f"      {stamps['claude.declared']['window_reason']}")
    if claude["declared_vs_daily"]["gap"]:
        lines.append(f"    {claude['declared_vs_daily']['note']}")
    lines.append("")
    lines.append("WITNESSES (one quantity, three numbers)")
    w = codex["witnesses"]
    lines.append(f"  delta column     : {w['delta_total']:,}   [{_stamp_text(stamps['codex.delta'])}]")
    lines.append(f"  running totals   : {w['running_total']:,}   [{_stamp_text(stamps['codex.running'])}]")
    lines.append(f"  per-response recs: {w['records_total']:,}   [{_stamp_text(stamps['codex.records'])}]"
                 + (f"  ({w['sessions_without_records']} session(s) have none)"
                    if w["sessions_without_records"] else ""))
    if stamps["codex.running"].get("inherited_threads"):
        lines.append(f"    {stamps['codex.running']['witness_note']}")
    lines.append(f"  sessions where all three agree: {w['sessions_all_three_agree']} of {codex['sessions']}")
    lines.append("")
    lines.append("VERDICTS (per session)")
    if not codex["details"]:
        lines.append("  no rollout files were found; nothing to audit")
    for detail in codex["details"]:
        extra = ""
        if detail["naive_factor"] and detail["naive_factor"] > 1.0 and detail["verdict"] == "cumulative_confirmed":
            extra = f", summing the running column would read {detail['naive_factor']}x"
        lines.append(
            f"  {detail['file']}: {detail['verdict']}  [{detail['tokens'] if detail['tokens'] is not None else 'unknown'}"
            f" tokens, {detail['event_count']} events{extra}]"
        )
        if detail["skipped_lines"]:
            lines.append(f"    {detail['skipped_lines']} unparseable line(s) counted, not fatal")
        if detail["witness_note"] and detail["witness_agreement"] != "all_three":
            lines.append(f"    {detail['witness_note']}")
        if detail["two_writers"] == "two_writers_disagree":
            lines.append("    the per-response records and the running total disagree")
    lines.append("")
    lines.append("COMPARABILITY")
    lines.append(f"  {payload['comparability']['note']}")
    lines.append(f"  {payload['comparability']['basis_note']}")
    lines.append("")
    _render_crosscheck(payload["claude_day_crosscheck"], lines)
    lines.append("")
    _render_day_overlap(payload, lines)
    lines.append("")
    lines.append("CLAUDE, TWO COUNTERS (one quantity, two windows)")
    pair = payload["claude_window"]
    if not pair["available"]:
        lines.append(f"  transcript   : not measured -- {pair['reason']}")
        lines.append(_observation_line(pair["observation"]))
        lines.append(f"  cache table  : {_window_text(pair['cache'])}")
    else:
        lines.append(f"  transcript   : {_window_text(pair['transcript'])}"
                     f"  [{_stamp_text(stamps['claude.transcripts'])}]")
        lines.append(_observation_line(pair["observation"]))
        lines.append(f"  cache table  : {_window_text(pair['cache'])}  [{_stamp_text(stamps['claude.daily'])}]")
        if pair["coverage"] == "no_days":
            lines.append(f"  days in both : not measured -- {pair['note']}")
        else:
            both_line = f"  days in both : {len(pair['days_both'])}"
            if pair["note"]:
                both_line += f" -- {pair['note']}"
            lines.append(both_line)
        lines.append(f"    transcript only: {len(pair['days_transcript_only'])}"
                     f" | cache only: {len(pair['days_cache_only'])}")
        if pair["days_transcript_only"]:
            only = pair["days_transcript_only"]
            shown = _sample(only, 6)
            pct = pair["pct_transcript_only"]
            lines.append(
                f"    in the transcript, not in the cache table: {shown} -- "
                f"{pair['tokens_transcript_only']:,} token(s)"
                + (f" = {pct}% of the transcript total" if pct is not None else "")
            )
        if pair["days_cache_only"]:
            only = pair["days_cache_only"]
            lines.append("    in the cache table, not in the transcript: "
                         + _sample(only, 6))
        lines.append(f"  {pair['residual']['note']}")
    lines.append("")
    lines.append("PRICE")
    lines.append(f"  codex  : {codex['dollars']['status']} -- {codex['dollars']['reason']}")
    lines.append(f"  claude : {claude['dollars']['status']} -- {claude['dollars'].get('reason', '')}")
    lines.append("")
    lines.append("UNIT NOTE")
    lines.append(f"  {payload['unit_note']}")
    return _receipt(lines)


def _count_share(turns):
    """One granularity's worth of counting. `turns` are {delta, calls} dicts."""
    counts = {
        "turns_total": 0,
        "turns_with_calls": 0,
        "coordination_turns": 0,
        "tokens_total": 0,
        "tokens_with_calls": 0,
        "coordination_tokens": 0,
    }
    for turn in turns:
        counts["turns_total"] += 1
        counts["tokens_total"] += turn["delta"]
        calls = turn["calls"]
        if not calls:
            continue
        counts["turns_with_calls"] += 1
        counts["tokens_with_calls"] += turn["delta"]
        if all(name in COORDINATION_TOOLS for name in calls):
            counts["coordination_turns"] += 1
            counts["coordination_tokens"] += turn["delta"]
    counts["share_pct"] = (
        round(100 * counts["coordination_tokens"] / counts["tokens_total"], 1)
        if counts["tokens_total"]
        else None
    )
    return counts


def _merge_user_turns(turns):
    """Fold request spans into the spans a human would call one turn.

    A request span starts a user turn when a user message preceded it. Calls are
    concatenated, so a request that only polled inside a user turn that also ran
    real work stops being coordination-only: that is the whole difference between
    the two denominators.
    """
    merged = []
    current = None
    for turn in turns:
        if current is None or turn.get("starts_user_turn"):
            current = {"delta": 0, "calls": []}
            merged.append(current)
        current["delta"] += turn["delta"]
        current["calls"].extend(turn["calls"])
    return merged


def poll_share(codex_root, max_sessions=None):
    """Share of a rollout corpus whose turns asked only "is it done yet?".

    Two granularities are counted from the same bytes, because they answer
    different questions and disagree: a REQUEST span (one `token_count` event)
    is what the model was billed for, while a USER TURN (spans between user
    messages) is what a person remembers doing. A poll that happens inside a
    user turn that also did work is coordination at one granularity and work at
    the other, so both are printed with their own denominator and neither is
    presented as the answer.
    """
    root = Path(codex_root)
    files = sorted(root.rglob("*.jsonl")) if root.is_dir() else []
    if max_sessions:
        files = files[-max_sessions:]
    request_turns = []
    user_turns = []
    coarse_with_boundary = 0
    coarse_without_boundary = 0
    unattributed_calls = 0
    skipped_lines = 0
    tool_calls = {}
    for path in files:
        session = read_codex_session(path)
        unattributed_calls += session["unattributed_calls"]
        skipped_lines += session["skipped_lines"]
        request_turns.extend(session["turns"])
        if any(turn.get("starts_user_turn") for turn in session["turns"]):
            coarse_with_boundary += 1
            user_turns.extend(_merge_user_turns(session["turns"]))
        else:
            coarse_without_boundary += 1
        for turn in session["turns"]:
            for name in turn["calls"]:
                tool_calls[name] = tool_calls.get(name, 0) + 1

    counts = _count_share(request_turns)
    coarse = _count_share(user_turns)
    coarse["available"] = coarse_with_boundary > 0
    coarse["sessions_without_user_boundary"] = coarse_without_boundary
    if not request_turns:
        verdict = "no_turns"
    elif not coarse["available"]:
        # No user message in the corpus marks a boundary, so the coarser unit
        # cannot be formed at all. Refusing to form it beats printing one
        # giant turn and calling the result a denominator.
        verdict = "coordination_found" if counts["coordination_turns"] else "no_coordination"
    elif counts["coordination_turns"] == 0 and coarse["coordination_turns"] == 0:
        verdict = "no_coordination"
    elif counts["coordination_turns"] != coarse["coordination_turns"]:
        verdict = "granularity_dependent"
    else:
        verdict = "coordination_found"
    payload = dict(counts)
    payload.update(
        {
            "root": str(root),
            "sessions": len(files),
            "unattributed_calls": unattributed_calls,
            "skipped_lines": skipped_lines,
            "tool_calls": tool_calls,
            "coordination_tools": list(COORDINATION_TOOLS),
            "by_user_turn": coarse,
            "verdict": verdict,
            "rule": (
                "a turn is coordination only when it called at least one tool and every "
                "call was one of " + ", ".join(COORDINATION_TOOLS) + "; a turn that also "
                "ran real work is not split, because its tokens cannot be divided "
                "honestly; text-only turns stay in the denominator"
            ),
            "granularity_note": (
                "by request: one token_count span, which is what the meter bills. "
                "by user turn: spans between user messages, which is what a person "
                "remembers doing. The same poll counts as coordination in the first "
                "and as work in the second when the turn also did real work."
            ),
        }
    )
    return payload


def _render_share_block(label, counts, noun):
    if counts.get("available") is False:
        return [
            f"  {label:<12}: no user message marks a turn boundary in "
            f"{counts['sessions_without_user_boundary']} session(s); the coarse "
            f"denominator cannot be formed, so no share is printed"
        ]
    if counts["turns_total"] == 0:
        return [f"  {label:<12}: no {noun} were read; a share needs a denominator, so none is printed"]
    return [
        f"  {label:<12}: {counts['share_pct']}% of {counts['tokens_total']:,} tokens over "
        f"{counts['turns_total']} {noun} "
        f"({counts['coordination_turns']} of {counts['turns_total']} were coordination-only)"
    ]


def render_poll_share(payload):
    lines = []
    lines.append("COORDINATION SPEND  (tokens that bought waiting)")
    lines.append(f"  sessions read : {payload['sessions']}")
    lines.extend(_render_share_block("by request", payload, "turns (request spans)"))
    lines.extend(
        _render_share_block("by user turn", payload["by_user_turn"], "turns (user turns)")
    )
    if payload["turns_total"]:
        lines.append(
            f"  request spans carrying tool calls: {payload['turns_with_calls']} of "
            f"{payload['turns_total']}"
        )
    if payload["tool_calls"]:
        top = sorted(payload["tool_calls"].items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        lines.append(
            "  tool calls    : " + ", ".join(f"{name} {count:,}" for name, count in top)
        )
    if payload["unattributed_calls"]:
        lines.append(
            f"  {payload['unattributed_calls']} call(s) arrived after the last token event: "
            f"no turn closed, so they are counted here and in no share"
        )
    if payload["skipped_lines"]:
        lines.append(f"  {payload['skipped_lines']} unparseable line(s) counted, not fatal")
    lines.append("RULE")
    lines.append(f"  {payload['rule']}")
    lines.append(f"  {payload['granularity_note']}")
    lines.append("  verdict: " + payload["verdict"])
    return _receipt(lines)


CLAUDE_TOKEN_BUCKETS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
NON_CACHE_BUCKETS = ("input_tokens", "output_tokens", "cache_creation_input_tokens")


def _usage_record(record):
    """One transcript record's own usage, or None when it carries none."""
    message = record.get("message")
    if not isinstance(message, dict):
        return None
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None
    tokens = {}
    for bucket in CLAUDE_TOKEN_BUCKETS:
        value = usage.get(bucket)
        tokens[bucket] = int(value) if isinstance(value, (int, float)) else 0
    if not any(tokens.values()):
        return None
    return message.get("id"), tokens


def _record_day(record):
    """The UTC day a transcript record was written, or None when it has no usable timestamp."""
    stamp = record.get("timestamp")
    if not isinstance(stamp, str) or len(stamp) < 10:
        return None
    day = stamp[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        return None
    return day


def _content_hash(path, chunk=1 << 20):
    """sha256[:16] of one transcript's bytes, read in bounded chunks.

    The inventory digest is over (name, size, mtime) because that is what a
    directory walk already knows. Size and mtime cannot see an edit that keeps
    both - a rewrite that changes digits, or a tool that restores the mtime -
    and they move when a file is merely touched. A digest over the bytes has
    neither problem, at the cost of reading each file once more.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()[:16]


HEAD_PREFIX_BYTES = 4096


def _head_hash(path, limit=HEAD_PREFIX_BYTES):
    """sha256[:16] of a file's first `limit` bytes - the part an append leaves alone.

    A whole-file hash cannot tell a rename from a rename plus an append, and a
    rename that also writes bytes is the common case for a transcript that is
    still being written. The prefix survives an append (and a truncation keeps
    it too), so two names that share it are one file even when sizes differ.
    A file shorter than `limit` has head == whole-file hash, so an edit to it
    stays indistinguishable from a delete beside a create - a limit, stated on
    screen, not papered over with a heuristic.
    """
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read(int(limit))).hexdigest()[:16]


def _tool_use_count(record):
    """How many tool_use blocks one assistant record carries.

    Only the block type is read: the arguments are the user's work, and this
    count exists to be an integer both stores write, not to describe the work.
    """
    message = record.get("message")
    if not isinstance(message, dict):
        return 0
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(
        1
        for block in content
        if isinstance(block, dict) and block.get("type") == "tool_use"
    )


def scan_usage(root, max_files=None, manifest=False):
    """Read the Claude transcript corpus once: one merge rule, one set of counts.

    `nested` and `compare --claude-transcripts` used to carry a copy of this loop
    each; a copy is a place for the two commands to start disagreeing about the
    same corpus. The rule kept here is the one both already printed: one
    `message.id` counts once, the larger value per bucket wins (a streaming
    partial write repeats the usage), and a message whose records land on two
    days is attributed to the earlier one so the day table sums to the total.

    Per-record facts that the callers disagree about (whether a record came from
    a subagent) are carried on the entry instead of being decided here.
    """
    root_path = Path(root)
    census = {}
    files = (
        _transcript_files(root_path, max_files=max_files, census=census)
        if root_path.exists()
        else []
    )
    files_skipped = 0
    files_read = 0
    bytes_read = 0
    inventory_parts = []
    content_parts = []
    file_facts = []
    day_files = {}
    day_tools = {}
    day_raw_tokens = {}
    skipped_lines = 0
    records = 0
    naive_tokens = 0
    timed = 0
    untimed = 0
    order = []
    entries = {}

    for file_index, path in enumerate(files):
        try:
            file_stat = path.stat()
            content_hash = _content_hash(path)
            handle = open(path, "r", encoding="utf-8", errors="replace")
        except OSError:
            files_skipped += 1
            continue
        files_read += 1
        bytes_read += file_stat.st_size
        try:
            label = str(path.relative_to(root_path))
        except ValueError:
            label = str(path)
        inventory_parts.append(f"{label}|{file_stat.st_size}|{file_stat.st_mtime_ns}")
        content_parts.append(f"{label}|{content_hash}")
        if manifest:
            file_facts.append(
                (
                    label,
                    file_stat.st_size,
                    file_stat.st_mtime_ns,
                    content_hash,
                    _head_hash(path),
                )
            )
        with handle:
            for line in handle:
                has_usage = '"usage"' in line
                if not has_usage and '"tool_use"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    if has_usage:
                        skipped_lines += 1
                    continue
                if not isinstance(record, dict):
                    if has_usage:
                        skipped_lines += 1
                    continue
                day = _record_day(record)
                tool_uses = _tool_use_count(record)
                if tool_uses and day:
                    # Counted as written, not deduped: the receipt's own
                    # `toolCallCount` counts every record it was handed, and
                    # deduping here would make a day the two stores agree on
                    # read as a day the corpus only half-holds.
                    day_tools[day] = day_tools.get(day, 0) + tool_uses
                parsed = _usage_record(record)
                if parsed is None:
                    continue
                message_id, tokens = parsed
                message = record.get("message")
                model = message.get("model") if isinstance(message, dict) else None
                model = model if isinstance(model, str) and model else "unknown"
                records += 1
                naive_tokens += sum(tokens.values())
                if day:
                    timed += 1
                    day_files.setdefault(day, set()).add(str(path))
                    # Every usage record under its own timestamp's day, so the
                    # day table's unit is a record sum and not the earliest-day
                    # merge used for the message counts below.
                    day_raw_tokens[day] = day_raw_tokens.get(day, 0) + sum(tokens.values())
                else:
                    untimed += 1
                key = f"id:{message_id}" if message_id else f"uuid:{record.get('uuid') or len(order)}"
                entry = entries.get(key)
                if entry is None:
                    entry = {
                        "tokens": tokens,
                        "days": set(),
                        "scopes": set(),
                        "models": set(),
                        "records": 0,
                        "naive_tokens": 0,
                        "naive_by_model": {},
                        "day_tokens": {},
                        "file_ids": set(),
                    }
                    entries[key] = entry
                    order.append(key)
                else:
                    entry["tokens"] = {
                        bucket: max(entry["tokens"][bucket], tokens[bucket])
                        for bucket in CLAUDE_TOKEN_BUCKETS
                    }
                entry["file_ids"].add(file_index)
                entry["records"] += 1
                entry["naive_tokens"] += sum(tokens.values())
                naive_for_model = entry["naive_by_model"]
                naive_for_model[model] = naive_for_model.get(model, 0) + sum(tokens.values())
                entry["models"].add(model)
                if day:
                    entry["days"].add(day)
                    entry["day_tokens"][day] = (
                        entry["day_tokens"].get(day, 0) + sum(tokens.values())
                    )
                entry["scopes"].add("sidechain" if record.get("isSidechain") else "root")

    tokens = {bucket: 0 for bucket in CLAUDE_TOKEN_BUCKETS}
    days = {}
    unattributed_tokens = 0
    for key in order:
        entry = entries[key]
        for bucket in CLAUDE_TOKEN_BUCKETS:
            tokens[bucket] += entry["tokens"][bucket]
        if not entry["days"]:
            unattributed_tokens += sum(entry["tokens"].values())
            continue
        day = min(entry["days"])
        entry_total = sum(entry["tokens"].values())
        record_day = days.setdefault(
            day,
            {
                "total_tokens": 0,
                "records": 0,
                "messages": 0,
                "naive_tokens": 0,
                "by_bucket": {bucket: 0 for bucket in CLAUDE_TOKEN_BUCKETS},
                "by_model": {},
            },
        )
        record_day["total_tokens"] += entry_total
        record_day["records"] += entry["records"]
        # One message id booked once, on the day its earliest record carries:
        # the denominator a per-message rate needs, which `records` (every
        # streamed write) would inflate.
        record_day["messages"] += 1
        record_day["naive_tokens"] += entry["naive_tokens"]
        for bucket in CLAUDE_TOKEN_BUCKETS:
            record_day["by_bucket"][bucket] += entry["tokens"][bucket]
        # One message id carries one model in practice; when a duplicate disagrees
        # the tokens are not split between them, because splitting would invent a
        # number nobody wrote.
        model_key = next(iter(entry["models"])) if len(entry["models"]) == 1 else "|".join(
            sorted(entry["models"])
        )
        per_model = record_day["by_model"].setdefault(
            model_key,
            {"total_tokens": 0, "by_bucket": {bucket: 0 for bucket in CLAUDE_TOKEN_BUCKETS}},
        )
        per_model["total_tokens"] += entry_total
        for bucket in CLAUDE_TOKEN_BUCKETS:
            per_model["by_bucket"][bucket] += entry["tokens"][bucket]
        record_cells = record_day.setdefault("model_record_tokens", {})
        for name, amount in entry["naive_by_model"].items():
            record_cells[name] = record_cells.get(name, 0) + amount

    for record_day in days.values():
        record_day["duplicate_tokens"] = record_day["naive_tokens"] - record_day["total_tokens"]

    result = {
        "root": str(root_path),
        "files": files,
        "files_available": census.get("available", len(files)),
        "files_capped": max_files,
        "files_skipped": files_skipped,
        "files_read": files_read,
        "bytes_read": bytes_read,
        "reading_digest": hashlib.sha256("\n".join(sorted(inventory_parts)).encode("utf-8")).hexdigest()[:12],
        "digest_basis": "path+size+mtime_ns",
        "content_digest": hashlib.sha256("\n".join(sorted(content_parts)).encode("utf-8")).hexdigest()[:12],
        "content_basis": "file bytes",
        "day_files": {day: len(paths) for day, paths in day_files.items()},
        "tools_by_day": day_tools,
        "raw_tokens_by_day": day_raw_tokens,
        "skipped_lines": skipped_lines,
        "records": records,
        "messages": len(order),
        "naive_tokens": naive_tokens,
        "tokens": tokens,
        "days": days,
        "unattributed_tokens": unattributed_tokens,
        "entries": entries,
        "order": order,
        "records_timed": timed,
        "records_without_timestamp": untimed,
        "dedupe": "message_id_max",
        "day_attribution": "earliest_recorded_day",
    }
    if manifest:
        facts = sorted(file_facts)
        result["file_facts"] = facts[:MANIFEST_LIMIT]
        result["manifest_total"] = len(facts)
        result["manifest_truncated"] = len(facts) > MANIFEST_LIMIT
    return result


def _day_moves(scan, days=None):
    """What the day table's earliest-day rule can move, measured on the scan.

    `scan_usage` books every message id once, on the earliest day any of its
    records carries (`day_attribution: earliest_recorded_day`). A screen that
    then calls a day short has never said whether the tokens it cannot find were
    booked on a neighbouring day instead, so this counts exactly that: ids whose
    records touch more than one day inside `days`, and the record tokens those
    records carry on the days after the earliest one.

    File repeats are counted separately and are not a claim about days: the same
    id written into two files on one day moves no token between days.
    """
    entries = (scan or {}).get("entries") or {}
    # Days reach this from both sides: scan days are ISO strings, the receipt's
    # day table is keyed by date objects. One scope, compared as strings.
    scope = {str(day) for day in days} if days is not None else None
    moves = {
        "available": bool(entries),
        "rule": "earliest_recorded_day",
        "ids": len(entries),
        "multi_day_ids": 0,
        "later_day_tokens": 0,
        "multi_file_ids": 0,
        "multi_file_tokens": 0,
    }
    for entry in entries.values():
        touched = sorted(
            str(day)
            for day in entry.get("days") or ()
            if scope is None or str(day) in scope
        )
        if len(touched) > 1:
            moves["multi_day_ids"] += 1
            by_day = entry.get("day_tokens") or {}
            moves["later_day_tokens"] += sum(by_day.get(day, 0) for day in touched[1:])
        if len(entry.get("file_ids") or ()) > 1:
            moves["multi_file_ids"] += 1
            moves["multi_file_tokens"] += sum(entry["tokens"].values())
    return moves


def _attribution_block(scan, deciding, evidence, transcript_days=None, billed_days=None):
    """The day table's own attribution rule, beside the gap it might explain.

    `hidden_days` is the sharp end of the rule: a day the receipt bills whose
    only transcript records are ids booked on an earlier day has no merged
    total at all, so no comparison reaches it. Counted here so a day cannot
    leave the comparison without a line saying it did.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "rule": None,
        "ids": 0,
        "days_compared": len(deciding or ()),
        "multi_day_ids": 0,
        "later_day_tokens": 0,
        "multi_file_ids": 0,
        "multi_file_tokens": 0,
        "short_gap": 0,
        "later_day_share": None,
        "hidden_days": 0,
        "hidden_tokens": 0,
    }
    moves = _day_moves(scan, days=set(deciding or ()))
    if not moves["available"]:
        return block
    for key in (
        "rule",
        "ids",
        "multi_day_ids",
        "later_day_tokens",
        "multi_file_ids",
        "multi_file_tokens",
    ):
        block[key] = moves[key]
    block["available"] = True
    block["short_gap"] = int((evidence or {}).get("short_gap") or 0)
    if block["short_gap"]:
        block["later_day_share"] = round(
            block["later_day_tokens"] / block["short_gap"], 6
        )
    known = {str(day) for day in (transcript_days or {})}
    raw = (scan or {}).get("raw_tokens_by_day") or {}
    for day, billed in (billed_days or {}).items():
        key = str(day)
        if key in known or not raw.get(key):
            continue
        block["hidden_days"] += 1
        block["hidden_tokens"] += int(billed or 0)
    whole = _day_moves(scan)
    block["corpus_multi_day_ids"] = whole["multi_day_ids"]
    block["corpus_later_day_tokens"] = whole["later_day_tokens"]
    block["corpus_multi_file_ids"] = whole["multi_file_ids"]
    block["verdict"] = "no_multi_day_id" if not block["multi_day_ids"] else "moves_measured"
    return block


def _attribution_lines(block):
    """The attribution rule on the screen, with the numbers it can move.

    A share is printed only beside a gap that can be its denominator, the same
    rule the receipt's own percentages follow.
    """
    block = block or {}
    if not block.get("available"):
        return []
    head = "    attribution  "
    pad = " " * len(head)
    ids = block.get("multi_day_ids") or 0
    rule = block.get("rule") or "unknown"
    hidden = block.get("hidden_days") or 0
    hidden_note = ""
    if hidden:
        hidden_note = (
            f"; {_fmt(hidden)} billed day(s) hold records the table booked on an "
            f"earlier day, so no transcript total exists for them "
            f"({_fmt(block.get('hidden_tokens') or 0)} token(s) billed there)"
        )
    if not ids:
        whole_ids = block.get("corpus_multi_day_ids") or 0
        if whole_ids:
            # The rule does move something, just not anywhere this comparison
            # reaches - the corpus number is printed so the zero is a scope,
            # not an absence.
            body = (
                f"no message id is recorded on more than one day inside the compared "
                f"days; {_fmt(whole_ids)} across the whole corpus carry "
                f"{_fmt(block.get('corpus_later_day_tokens') or 0)} token(s) on a later "
                f"day, none of them in this window"
            )
        else:
            body = (
                "no message id is recorded on more than one day inside the compared "
                f"days, so the day table's {rule} rule moves nothing between them"
            )
        body += hidden_note
        return textwrap.wrap(
            body, width=80 - len(head), initial_indent=head, subsequent_indent=pad
        )
    later = block.get("later_day_tokens") or 0
    gap = block.get("short_gap") or 0
    word = "id" if ids == 1 else "ids"
    body = (
        f"{_fmt(ids)} message {word} recorded on more than one day; their later-day "
        f"records carry {_fmt(later)} token(s)"
    )
    if gap:
        body += f" = {block['later_day_share'] * 100:.4f}% of the {_fmt(gap)} short-day gap"
    else:
        body += (
            ", and no short-day gap was measured here, so there is no denominator "
            "for a share"
        )
    body += hidden_note
    return textwrap.wrap(
        body, width=80 - len(head), initial_indent=head, subsequent_indent=pad
    )


def _within(value, target, tolerance):
    """Is `value` within `tolerance` (a fraction) of `target`? Zero is its own question."""
    if target == 0:
        return value == 0
    return abs(value - target) / abs(target) <= tolerance


def _pct(fraction):
    """A measured fraction as the percentage a screen shows, trailing zeros kept as one."""
    return f"{round(fraction * 100, 1):g}%"


def _band_miss(multiple):
    """A distance measured in tolerance widths: 5.0 reads as 5.0, not 5."""
    text = f"{multiple:,.2f}".rstrip("0")
    return text + "0" if text.endswith(".") else text


def _neither_shape(cache_value, merged, naive):
    """Which side of the two transcript totals a non-matching count fell on.

    `merged` is never above `naive` (one message counted once is at most every
    record counted), so three cases exhaust the space: above every record on
    disk, between the deduped and the raw total, below even the deduped total.
    """
    if cache_value > naive:
        return "above_record_sum"
    if cache_value < merged:
        return "below_merged"
    return "between_totals"


def _bucket_split_phrase(result, first, second):
    """The four buckets with their sum, for a run where a day matched both.

    Every comparable day lands in exactly one of record sum only / merged only /
    both / neither. The both bucket used to be counted in no column, so the
    printed counts fell short of the days compared and a verdict could say
    "none match the merged total" on a run where a day did.
    """
    record = result.get("days_matching_record_sum") or 0
    merged = result.get("days_matching_merged") or 0
    both = result.get("days_matching_both") or 0
    neither = result.get("days_matching_neither") or 0
    compared = result.get("days_compared") or 0
    return (
        f"{record} of {compared} comparable day(s) match the {first} alone, "
        f"{both} match both totals, {merged} match the {second} alone and "
        f"{neither} match neither ({record + both + merged + neither} = {compared})"
    )


def _neither_direction_clause(result):
    """Which side of the two transcript totals each non-matching day fell on.

    A bare count of days that match neither reads as an unexplained residue; the
    direction says whether the cache bills records this machine does not hold
    (above every record) or the cache itself is short. Empty when no day matched
    neither, so the clause cannot print a zero.
    """
    count = result.get("days_matching_neither") or 0
    if not count:
        return ""
    above = result.get("neither_above_record_sum") or 0
    between = result.get("neither_between_totals") or 0
    below = result.get("neither_below_merged") or 0
    if above == count:
        tokens = result.get("neither_above_tokens") or 0
        share = ""
        if result.get("cache_tokens"):
            share = f", {_pct(tokens / result['cache_tokens'])} of the compared bill"
        return (
            f"; the {count} day(s) matching neither all bill more than every surviving record "
            f"({tokens:,} token(s){share}), so the difference there is records this machine does "
            "not hold, not repeated writes"
        )
    parts = []
    if above:
        parts.append(f"{above} bill more than every surviving record")
    if between:
        parts.append(f"{between} sit between the two totals")
    if below:
        parts.append(f"{below} bill below the deduped total")
    joined = ", ".join(parts[:-1]) + (f" and {parts[-1]}" if len(parts) > 1 else parts[0])
    return f"; of the {count} day(s) matching neither, {joined}"


def _all_both_phrase(result):
    """Every comparable day sat inside both bands: no figure is ahead.

    A receipt with no repeated writes has merged == record sum == cache on every
    day, so the two transcript figures are the same number and no day can prefer
    one. Saying "no comparable day matched either total" there is false; this
    sentence states the agreement and the measured reason it cannot be split.
    """
    days = result["days_compared"]
    band = round((result.get("tolerance") or 0) * 100)
    reason = (
        f"every one of {days} comparable day(s) matches both the record sum and the "
        f"merged total within {band}%"
    )
    share = result.get("duplicate_share_max")
    if share is not None:
        reason += (
            f", and the largest duplicate share on a comparable day is {_pct(share)} -- the "
            f"two transcript figures are that close to the same number, so this corpus gives "
            f"the day table no way to be told apart as either shape"
        )
    else:
        reason += ", so this corpus gives the day table no way to be told apart as either shape"
    return reason


def crosscheck_days(cache_days, scan, min_tokens=1_000_000, tolerance=0.02):
    """Compare each cache day with merged-message and raw-record totals.

    Repeated streamed writes can make a day match the sum of transcript records
    rather than the sum of distinct messages. This check states which total the
    cache agrees with and keeps small days from deciding the verdict.

    Only days at or above `min_tokens` may decide the verdict: a hundred tiny
    days that happen to match must not outvote the one day that carries the
    bill. Those days are counted, not hidden. A day the cache and the transcript
    both know but which is too small to decide is reported as below the floor;
    a day only one side knows is counted as one-sided, never as agreement.
    """
    min_tokens = int(min_tokens)
    transcript_days = (scan or {}).get("days") or {}
    empty = {
        "available": scan is not None,
        "verdict": "unavailable",
        "coverage": "not_read",
        "days": [],
        "days_compared": 0,
        "days_below_floor": 0,
        "days_cache_only": 0,
        "days_transcript_only": 0,
        "cache_tokens": 0,
        "merged_tokens": 0,
        "naive_tokens": 0,
        "worst_day": None,
        "days_matching_neither": 0,
        "days_matching_both": 0,
        "neither_above_record_sum": 0,
        "neither_between_totals": 0,
        "neither_below_merged": 0,
        "neither_above_tokens": 0,
        "tolerance": tolerance,
        "min_tokens": min_tokens,
    }
    if scan is None:
        empty["reason"] = (
            "no transcript scan was given (--claude-transcripts DIR), so the cache's day table "
            "has nothing on this machine to be checked against"
        )
        return empty

    shared = _table_overlap(cache_days, transcript_days, "cache table", "transcript")
    rows = []
    below_floor = 0
    below_floor_days = []
    for date in shared["days_both"]:
        entry = transcript_days[date] or {}
        merged = int(entry.get("total_tokens") or 0)
        naive = int(entry.get("naive_tokens") or 0)
        cache_value = int(cache_days.get(date) or 0)
        if max(cache_value, merged, naive) < min_tokens:
            below_floor += 1
            below_floor_days.append(date)
            continue
        near_merged = _within(cache_value, merged, tolerance)
        near_naive = _within(cache_value, naive, tolerance)
        if near_merged and near_naive:
            closer = "both"
        elif near_naive:
            closer = "record_sum"
        elif near_merged:
            closer = "merged"
        else:
            closer = "neither"
        # How far outside the band the merged total sat, in multiples of that band.
        # None when merged is 0: a distance from nothing is not a distance.
        if merged > 0 and tolerance > 0:
            band_miss = round(abs(cache_value - merged) / merged / tolerance, 2)
        else:
            band_miss = None
        rows.append(
            {
                "date": date,
                "cache": cache_value,
                "merged": merged,
                "naive": naive,
                "duplicate_tokens": naive - merged,
                "duplicate_share": (round((naive - merged) / naive, 4) if naive else None),
                "closer_to": closer,
                "neither_shape": (_neither_shape(cache_value, merged, naive) if closer == "neither" else None),
                "cache_over_merged": (round(cache_value / merged, 4) if merged else None),
                "merged_band_miss": band_miss,
            }
        )

    result = dict(empty)
    result["available"] = True
    result["reason"] = None
    result["days"] = rows
    result["days_compared"] = len(rows)
    result["days_below_floor"] = below_floor
    result["below_floor_days"] = below_floor_days
    result["days_cache_only"] = len(shared["days_left_only"])
    result["days_transcript_only"] = len(shared["days_right_only"])
    result["cache_tokens"] = sum(row["cache"] for row in rows)
    result["merged_tokens"] = sum(row["merged"] for row in rows)
    result["naive_tokens"] = sum(row["naive"] for row in rows)
    result["worst_day"] = (
        max(rows, key=lambda row: row["duplicate_tokens"]) if rows else None
    )

    record_sum_days = sum(1 for row in rows if row["closer_to"] == "record_sum")
    merged_days = sum(1 for row in rows if row["closer_to"] == "merged")
    neither_days = sum(1 for row in rows if row["closer_to"] == "neither")
    both_days = sum(1 for row in rows if row["closer_to"] == "both")
    result["days_matching_record_sum"] = record_sum_days
    result["days_matching_merged"] = merged_days
    result["days_matching_neither"] = neither_days
    result["days_matching_both"] = both_days
    shapes = [row["neither_shape"] for row in rows if row["neither_shape"]]
    result["neither_above_record_sum"] = shapes.count("above_record_sum")
    result["neither_between_totals"] = shapes.count("between_totals")
    result["neither_below_merged"] = shapes.count("below_merged")
    result["neither_above_tokens"] = sum(
        row["cache"] for row in rows if row["neither_shape"] == "above_record_sum"
    )
    misses = [row for row in rows if row["merged_band_miss"] is not None]
    result["merged_band_miss_min"] = (
        min(row["merged_band_miss"] for row in misses) if misses else None
    )
    result["merged_band_miss_day"] = (
        min(misses, key=lambda row: row["merged_band_miss"])["date"] if misses else None
    )
    shares = [row["duplicate_share"] for row in rows if row["duplicate_share"] is not None]
    result["duplicate_share_min"] = min(shares) if shares else None
    result["duplicate_share_max"] = max(shares) if shares else None
    if not rows:
        result["verdict"] = "no_overlap"
        if shared["coverage"] == "shared_days":
            result["coverage"] = "all_below_floor"
            result["reason"] = (
                f"{below_floor} shared day(s) exist, but every one is under the "
                f"{min_tokens:,}-token floor, so none of them may decide the verdict "
                "(the floor is this check's rule, not a fact about the cache)"
            )
        else:
            result["coverage"] = shared["coverage"]
            result["reason"] = shared["note"]
    elif record_sum_days > merged_days:
        result["coverage"] = "shared_days"
        result["verdict"] = "record_sum_confirmed"
        if both_days:
            # A day inside both bands is a vote for neither shape on its own,
            # but it must still be counted: without it the columns do not add up
            # and "none match the merged total" can be printed while one does.
            reason = (
                _bucket_split_phrase(result, "record sum", "merged total")
                + ": this cache counts repeated writes of the same message, so its day "
                "table is a record sum and not a bill"
            )
        else:
            reason = (
                f"{record_sum_days} of {len(rows)} comparable day(s) match the record sum and "
                f"{merged_days if merged_days else 'none'} match the merged total: this cache counts "
                f"repeated writes of the same "
                "message, so its day table is a record sum and not a bill"
            )
        if merged_days == 0 and not both_days and result["merged_band_miss_min"] is not None:
            # A bare "none" reads as a broken rule. Name the distance instead.
            span = ""
            if result["duplicate_share_min"] is not None:
                span = (
                    f"every comparable day carries {_pct(result['duplicate_share_min'])} to "
                    f"{_pct(result['duplicate_share_max'])} duplicate tokens and "
                )
            reason += (
                f" ({span}the closest any comparable day came to the merged total was "
                f"{_band_miss(result['merged_band_miss_min'])} times the "
                f"{round(tolerance * 100)}% band, so no comparable day put it inside)"
            )
        reason += _neither_direction_clause(result)
        result["reason"] = reason
    elif merged_days > record_sum_days:
        result["coverage"] = "shared_days"
        result["verdict"] = "merged_confirmed"
        if both_days:
            head = (
                _bucket_split_phrase(result, "merged total", "record sum")
                + ": on this corpus the cache's day table is one count per message"
            )
        else:
            head = (
                f"{merged_days} of {len(rows)} comparable day(s) match the merged total and "
                f"{record_sum_days if record_sum_days else 'none'} match the record sum: on this corpus "
                f"the cache's day table is "
                "one count per message"
            )
        result["reason"] = head + _neither_direction_clause(result)
    else:
        result["coverage"] = "shared_days"
        if record_sum_days:
            result["verdict"] = "mixed"
            if both_days:
                result["reason"] = (
                    _bucket_split_phrase(result, "record sum", "merged total")
                    + ", so neither shape describes the table"
                )
            else:
                result["reason"] = (
                    f"the comparable days split evenly ({record_sum_days} record sum, {merged_days} "
                    f"merged, {neither_days} matching neither), so neither shape describes the table"
                )
        else:
            # Both sides matched nothing. Calling that a split would invent a tie
            # between two shapes when neither shape was supported by a single day.
            # A day inside BOTH bands is not nothing, though: it matched both
            # totals at once, and on a corpus with no repeated writes that is
            # every day.
            if both_days and not neither_days:
                result["verdict"] = "both_totals_confirmed"
                result["reason"] = _all_both_phrase(result)
            elif both_days:
                result["verdict"] = "no_single_total"
                result["reason"] = (
                    _bucket_split_phrase(result, "record sum", "merged total")
                    + ", so no day puts one total ahead of the other"
                )
            else:
                result["verdict"] = "no_match"
                result["reason"] = (
                    f"no comparable day matched either total ({neither_days} matching neither out of "
                    f"{len(rows)} compared), so neither shape is supported by a day"
                )
        result["reason"] += _neither_direction_clause(result)
    return result


def _render_crosscheck(result, lines):
    lines.append("DAY CROSS-CHECK (is the cache's day table a bill or a record sum?)")
    if not result["available"]:
        lines.append(f"  not measured -- {result['reason']}")
        return
    if result.get("coverage") == "no_days":
        # One side produced no day at all: printing the other side's count beside
        # it would read as a one-sided comparison, which is not what happened.
        lines.append(f"  not measured -- {result['reason']}")
        return
    lines.append(
        f"  compared {result['days_compared']} day(s) of at least {result['min_tokens']:,} tokens "
        f"(within {int(result['tolerance'] * 100)}% counts as a match); "
        f"{result['days_below_floor']} shared day(s) below that floor excluded, "
        f"{result['days_cache_only']} cache-only, {result['days_transcript_only']} transcript-only"
    )
    if not result["days"]:
        lines.append(f"  verdict: {result['verdict']} -- {result['reason']}")
        return
    lines.append(
        f"  cache {result['cache_tokens']:,} | merged {result['merged_tokens']:,} | "
        f"record sum {result['naive_tokens']:,}"
    )
    worst = result["worst_day"]
    if worst:
        lines.append(
            f"  worst day {worst['date']}: cache {worst['cache']:,}, record sum {worst['naive']:,}, "
            f"merged {worst['merged']:,} ({worst['duplicate_tokens']:,} repeated)"
        )
    if result["merged_tokens"]:
        ratio = result["cache_tokens"] / result["merged_tokens"]
        lines.append(
            f"  cache / merged = {ratio:.3f}x over the same {result['days_compared']} day(s) "
            f"({result['cache_tokens']:,} vs {result['merged_tokens']:,})"
        )
    lines.append(
        f"  verdict: {result['verdict']} -- {result['reason']}"
    )


def transcript_window(root, max_files=None):
    """The Claude window measured from records, for the command that could only point at it.

    `nested` measures this window and `compare` printed the cache's *declared* day
    table; until now the only way to see both in one place was to run one command
    and then the other. The merge rule is `nested`'s (one `message.id` counted
    once, larger value per bucket), so the two commands cannot disagree about the
    same corpus -- there is a test for exactly that.

    A message whose records fall on two days is attributed to the earlier one, so
    the day table always sums to the stamped total instead of being a second,
    slightly different quantity.
    """
    scan = scan_usage(root, max_files=max_files)
    day_totals = {day: table["total_tokens"] for day, table in scan["days"].items()}
    untimed = scan["records_without_timestamp"]

    return {
        "root": scan["root"],
        "files": len(scan["files"]),
        "files_skipped": scan["files_skipped"],
        "skipped_lines": scan["skipped_lines"],
        "records": scan["records"],
        "messages": scan["messages"],
        "naive_tokens": scan["naive_tokens"],
        "tokens": sum(scan["tokens"].values()),
        "unattributed_tokens": scan["unattributed_tokens"],
        "dedupe": scan["dedupe"],
        "day_attribution": scan["day_attribution"],
        "window": _window(set(day_totals), "record_timestamp"),
        "day_totals": day_totals,
        "days": scan["days"],
        "observation": _observation(
            scan["files"], scan["records"], unread=scan["files_skipped"]
        ),
        "coverage": {
            "records_timed": scan["records_timed"],
            "records_without_timestamp": untimed,
            "note": _coverage_note(scan["records"], untimed),
        },
    }


def beyond_receipt(receipt, window):
    """The part of the transcript store that falls after the receipt's last day.

    A receipt is a snapshot, and `scan` calls its totals lifetime because that is
    what the file declares. On this machine the file stopped being written on
    2026-10-25 while the transcripts run on to 2026-12-07: 35 days and 17.2B
    token(s) that no figure on that screen includes, and the reader only learns it
    by running `quiet` and reading its tail line.

    The horizon is the receipt's own far end, the same one `quiet` takes: the
    newest day its day tables reach, or lastComputedDate when that is newer. A
    cache can carry a day row past the day it says it was computed on, and a
    block that read only lastComputedDate would count that day as beyond while
    `quiet`'s tail excluded it - two tails for one corpus. A test pins the two
    commands to the same numbers.

    The two sides are different measures - the receipt declares an attribution
    total, the transcripts count usage records - so this block names the days and
    their tokens and refuses to add them into one "real" lifetime figure. A day
    that the receipt already covers is not listed, whatever the transcript holds
    for it: `quiet` is the command that compares those days.
    """
    horizons = []
    coverage = receipt.get("coverage") or {}
    for value in (
        receipt.get("as_of"),
        coverage.get("tokens_last"),
        coverage.get("activity_last"),
    ):
        parsed = _day_of(value) if value else None
        if parsed is not None:
            horizons.append(parsed)
    if not horizons:
        return {
            "measured": False,
            "reason": (
                "the receipt carries no lastComputedDate and no day row, so there "
                "is no day to place a transcript day after"
            ),
        }

    horizon = max(horizons)
    after = {
        day: tokens
        for day, tokens in (window.get("day_totals") or {}).items()
        if _day_of(day) is not None and _day_of(day) > horizon
    }
    ordered = sorted(after)
    return {
        "measured": True,
        "receipt_last_day": horizon.isoformat(),
        "days": len(ordered),
        "first": ordered[0] if ordered else None,
        "last": ordered[-1] if ordered else None,
        "tokens": sum(int(after[day] or 0) for day in ordered),
        "files": int(window.get("files") or 0),
        "records": int(window.get("records") or 0),
        # Named in the payload so a consumer of the JSON cannot add the two.
        "same_measure": False,
    }


def _day_of(value):
    """A YYYY-MM-DD prefix as a date, or None - never a guess from a partial stamp."""
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _receipt_day_table(cache):
    """The receipt's own per-day message counts, keyed by date.

    A row is a positive statement ("this day was computed"); its message count
    may still be zero. The row set is what the span is read from, so a day the
    table computed and found empty is not confused with a day outside the table.
    """
    table = {}
    for row in cache.get("dailyActivity") or []:
        if not isinstance(row, dict):
            continue
        day = _day_of(row.get("date"))
        if day is None:
            continue
        try:
            table[day] = int(row.get("messageCount") or 0)
        except (TypeError, ValueError):
            continue
    return table


def _receipt_tool_table(cache):
    """The receipt's own per-day tool-call counts, keyed by date.

    A day whose row carries no integer `toolCallCount` is left out rather than
    read as zero: "the receipt did not count calls" and "the receipt counted no
    calls" are different statements, and only the second one can be compared
    with a corpus that holds none.
    """
    table = {}
    for row in cache.get("dailyActivity") or []:
        if not isinstance(row, dict):
            continue
        day = _day_of(row.get("date"))
        if day is None:
            continue
        value = row.get("toolCallCount")
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        table[day] = value
    return table


def _receipt_token_table(cache):
    """The receipt's own per-day token totals, keyed by date.

    `dailyActivity` counts messages and says nothing about tokens; this is the
    receipt's *second* day table, and on this machine it is the only place the
    receipt states a token number per day. A row with a positive total is the
    receipt speaking for that day. A row that sums to zero states nothing, so it
    is left out: a zero must never upgrade a day into a measured one.
    """
    table = {}
    for row in cache.get("dailyModelTokens") or []:
        if not isinstance(row, dict):
            continue
        day = _day_of(row.get("date"))
        if day is None:
            continue
        by_model = row.get("tokensByModel")
        if not isinstance(by_model, dict):
            continue
        total = 0
        usable = True
        for value in by_model.values():
            try:
                total += int(value or 0)
            except (TypeError, ValueError):
                usable = False
                break
        if usable and total > 0:
            table[day] = total
    return table


def _receipt_model_table(cache):
    """The receipt's per-day token totals split by model, keyed by date.

    `_receipt_token_table` collapses the same rows to one number per day. This
    keeps the names, because the meter check's other two axes sum every model
    together and cannot say whether a gap lives in one model or in all of them.
    A row that names no model, or a value that is not a number, is dropped
    rather than coerced - an invented zero would read as a measured one.
    """
    table = {}
    for row in cache.get("dailyModelTokens") or []:
        if not isinstance(row, dict):
            continue
        day = _day_of(row.get("date"))
        if day is None:
            continue
        by_model = row.get("tokensByModel")
        if not isinstance(by_model, dict):
            continue
        split = {}
        for name, value in by_model.items():
            if not isinstance(name, str) or not name:
                continue
            try:
                tokens = int(value or 0)
            except (TypeError, ValueError):
                continue
            if tokens:
                split[name] = tokens
        if split:
            table[day] = split
    return table


def _model_axis(billed_by_model, transcript_by_model, deciding, tol):
    """Split the meter check's deciding days by model name.

    The returned keys are prefixed `by_model_` on purpose: this dict is merged
    into the meter check block, whose own `verdict` must not be overwritten by
    a per-model one.

    A model is compared only when both sides name it over the deciding days. A
    model only one side names is listed, never counted as agreeing and never
    dropped: a name mismatch and a model the other store does not meter leave
    the same gap, and the two are indistinguishable from the numbers alone.
    `largest_gap_share` is that model's share of the total positive excess, so
    a gap spread across every model is distinguished from one that sits in a
    single model.
    """
    fragment = {
        "by_model_verdict": "not_measured",
        "by_model_basis": None,
        "by_model_rows": [],
        "models_compared": 0,
        "models_agreeing": 0,
        "models_receipt_heavy": 0,
        "models_transcript_heavy": 0,
        "largest_gap_model": None,
        "largest_gap_share": None,
        "models_receipt_only": [],
        "models_transcript_only": [],
        "model_ratio_min": None,
        "model_ratio_max": None,
    }
    if not billed_by_model and not transcript_by_model:
        return fragment
    receipt = {}
    transcript = {}
    for day in deciding:
        for name, tokens in (billed_by_model.get(day) or {}).items():
            receipt[name] = receipt.get(name, 0) + tokens
        for name, tokens in (transcript_by_model.get(day) or {}).items():
            transcript[name] = transcript.get(name, 0) + tokens
    if not receipt and not transcript:
        return fragment
    shared = sorted(
        set(receipt) & set(transcript), key=lambda name: -receipt.get(name, 0)
    )
    for name in sorted(set(receipt) - set(transcript)):
        fragment["models_receipt_only"].append(name)
    for name in sorted(set(transcript) - set(receipt)):
        fragment["models_transcript_only"].append(name)
    rows = []
    for name in shared:
        billed = receipt[name]
        written = transcript[name]
        ratio = round(billed / written, 4) if written else None
        if ratio is None:
            verdict = "no_transcript_record"
        elif abs(ratio - 1) <= tol:
            verdict = "agree"
        elif ratio > 1:
            verdict = "receipt_heavy"
        else:
            verdict = "transcript_heavy"
        rows.append(
            {
                "model": name,
                "receipt_tokens": billed,
                "transcript_tokens": written,
                "ratio": ratio,
                "verdict": verdict,
            }
        )
    fragment["by_model_rows"] = rows
    # The per-model transcript total is the deduped one (the scan's `by_model`
    # carries one message with its largest bucket value), while the block above
    # prints the record sum as well. The row names its divisor for the same
    # reason the per-day row does.
    fragment["by_model_basis"] = "deduped" if rows else None
    fragment["models_compared"] = len(rows)
    fragment["models_agreeing"] = sum(1 for row in rows if row["verdict"] == "agree")
    fragment["models_receipt_heavy"] = sum(
        1 for row in rows if row["verdict"] == "receipt_heavy"
    )
    fragment["models_transcript_heavy"] = sum(
        1 for row in rows if row["verdict"] == "transcript_heavy"
    )
    ratios = [row["ratio"] for row in rows if row["ratio"] is not None]
    if ratios:
        fragment["model_ratio_min"] = min(ratios)
        fragment["model_ratio_max"] = max(ratios)
    excess = [
        (row["receipt_tokens"] - row["transcript_tokens"], row["model"])
        for row in rows
        if row["receipt_tokens"] > row["transcript_tokens"]
    ]
    if excess:
        total = sum(amount for amount, _ in excess)
        amount, name = max(excess)
        fragment["largest_gap_model"] = name
        fragment["largest_gap_share"] = round(amount / total, 4) if total else None
    if not rows:
        fragment["by_model_verdict"] = "no_shared_model"
    elif fragment["models_agreeing"] == len(rows):
        fragment["by_model_verdict"] = "every_model_agrees"
    elif fragment["models_receipt_heavy"] == len(rows):
        fragment["by_model_verdict"] = "every_model_receipt_heavy"
    else:
        fragment["by_model_verdict"] = "mixed"
    return fragment


CELL_BUCKETS = ("matched", "short", "over", "no_day", "no_model")


CAPTURE_STATES = ("complete", "partial", "absent", "over", "no_count")


def capture_settlement(billed_days, receipt_tools, receipt_days, scan_tools,
                       scan_raw_tokens, floor, tol):
    """Did the corpus hold every record the day table is a sum of?

    Every other axis divides the bill by what survives and argues about the
    quotient. One counter both stores write as an integer needs no denominator:
    the receipt states `toolCallCount` per day, and the corpus holds the
    tool_use blocks it was written from. On this machine the two agree to the
    call on whole days, so a day can be called captured rather than close.

    That makes the shortfall falsifiable. If a day holds every tool call the
    receipt counted and its bill still differs from the record sum, then the day
    table is not a count of written records and nothing built on that assumption
    survives. This axis states that case by name instead of assuming it away.

    A day the corpus holds nothing of is `absent`, never `complete`: 0 == 0 is
    the arithmetic identity that would read as a perfect match. A day the
    receipt did not count is `no_count`, and a corpus holding MORE calls than
    the receipt counted is `over` - both are counted and neither votes.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "tolerance": tol,
        "min_tokens": floor,
        "days": [],
        "counts": {state: 0 for state in CAPTURE_STATES},
        "totals": {
            state: {"days": 0, "billed": 0, "record": 0, "gap": 0}
            for state in CAPTURE_STATES
        },
        "settled_days": 0,
        "contradicted": [],
        "days_below_floor": 0,
        "receipt_tokens": 0,
        "corpus_tokens": 0,
        "gap": 0,
        "gap_above_floor": 0,
        "biggest_gap": None,
        "reason": None,
    }
    if not billed_days:
        block["reason"] = (
            "this receipt carries no per-day token table, so there is no day a capture count "
            "could settle"
        )
        return block
    if not receipt_days:
        block["reason"] = (
            "this receipt carries no dailyActivity row, so it counts no tool calls for any day"
        )
        return block
    if not (scan_tools or scan_raw_tokens):
        block["reason"] = (
            "no transcript on this machine holds a usage record, so no day can be checked for "
            "the tool calls the receipt counted"
        )
        return block
    block["available"] = True

    # The receipt's tables are keyed by date and the scan's by the string the
    # transcript wrote. Normalising both here means a key mismatch can never
    # read as a day the corpus holds nothing of.
    scan_tokens_by_day = {}
    for key, value in (scan_raw_tokens or {}).items():
        normal = _day_of(key)
        if normal is not None:
            scan_tokens_by_day[normal] = int(value or 0)
    scan_calls_by_day = {}
    for key, value in (scan_tools or {}).items():
        normal = _day_of(key)
        if normal is not None:
            scan_calls_by_day[normal] = int(value or 0)
    receipt_calls_by_day = {}
    for key, value in (receipt_tools or {}).items():
        normal = _day_of(key)
        if normal is not None:
            receipt_calls_by_day[normal] = int(value)

    complete_rows, partial_rows = [], []
    biggest = None
    for day in sorted(billed_days):
        billed = int(billed_days.get(day) or 0)
        if not billed:
            # A day the token table states as zero makes no claim about spend.
            continue
        record = scan_tokens_by_day.get(day, 0)
        corpus_calls = scan_calls_by_day.get(day, 0)
        receipt_calls = receipt_calls_by_day.get(day)
        gap = billed - record
        if receipt_calls is None or receipt_calls <= 0:
            # The receipt states nothing about this day's calls (missing row or
            # a zero count), so the day has no counter on the other side.
            state, share = "no_count", None
        elif corpus_calls == 0:
            state, share = "absent", 0.0
        elif corpus_calls > receipt_calls:
            state, share = "over", round(corpus_calls / receipt_calls, 3)
        elif corpus_calls == receipt_calls:
            state, share = "complete", 1.0
        else:
            state, share = "partial", round(corpus_calls / receipt_calls, 3)
        above_floor = billed >= floor
        settled = state == "complete" and above_floor and _within(billed, record, tol)
        row = {
            "day": str(day),
            "state": state,
            "share": share,
            "receipt_tool_calls": receipt_calls,
            "corpus_tool_calls": corpus_calls,
            "billed": billed,
            "record": record,
            "gap": gap,
            "above_floor": above_floor,
            "settled": settled,
        }
        block["days"].append(row)
        block["counts"][state] += 1
        group = block["totals"][state]
        group["days"] += 1
        group["billed"] += billed
        group["record"] += record
        group["gap"] += gap
        block["receipt_tokens"] += billed
        block["corpus_tokens"] += record
        block["gap"] += gap
        if above_floor:
            block["gap_above_floor"] += gap
        else:
            block["days_below_floor"] += 1
        if state == "complete":
            if above_floor:
                complete_rows.append(row)
            if settled:
                block["settled_days"] += 1
            elif above_floor:
                block["contradicted"].append(
                    {"day": str(day), "billed": billed, "record": record, "gap": gap}
                )
        if state == "partial" and above_floor:
            partial_rows.append(row)
        if biggest is None or gap > biggest["gap"]:
            biggest = {
                "day": str(day),
                "state": state,
                "billed": billed,
                "record": record,
                "gap": gap,
            }
    block["biggest_gap"] = biggest

    if block["contradicted"]:
        block["verdict"] = "capture_contradicted"
        block["reason"] = (
            f"{len(block['contradicted'])} captured day(s) hold every tool call the receipt "
            "counted and still differ from their records, so the day table is not a count of "
            "written records"
        )
    elif not complete_rows:
        block["verdict"] = "no_complete_day"
        # The floor is only mentioned when a day actually sits below it: a
        # sentence about a threshold nothing failed says nothing.
        where = "above the floor " if block["days_below_floor"] else ""
        block["reason"] = (
            f"no day {where}holds every tool call the receipt counted, so no day is "
            "captured and no day can settle this question"
        )
    elif block["gap_above_floor"] == 0:
        block["verdict"] = "no_gap"
        block["reason"] = (
            "every captured day matches its records and no day"
            + (" above the floor" if block["days_below_floor"] else "")
            + " is missing any tokens, so there is no spend to place"
        )
    else:
        block["verdict"] = "capture_settles_gap"
        block["reason"] = (
            "every captured day matches its records to the token, and the whole remaining gap "
            "sits on days the corpus holds only part of, or none of"
        )
        if partial_rows and block["counts"]["absent"] == 0:
            block["reason"] = (
                "every captured day matches its records to the token, and the whole remaining "
                "gap sits on days the corpus holds only part of"
            )
    return block


def cell_axis(billed_by_model, record_cells, deduped_cells, floor, tol):
    """Partition the receipt's whole bill into (day, model) cells.

    Every axis above takes a sum across models, across days, or across both, so
    none of them accounts for the whole bill: a day can agree while one of its
    models is far short, a model can agree while one of its days holds nothing.
    The receipt itself states a token number per day per model, so that cell is
    the finest unit it can be held to.

    Each cell is placed in exactly one bucket - matched, short, over, no_day,
    no_model - against the transcripts' RECORD sum, which is the figure this
    receipt's day table was measured to be (one usage write counts once). The
    deduped figure is counted beside it, because the per-model row above divides
    by that one and the two rows have to be readable together.

    Buckets are over every cell, floor or not, so they sum to the day table's
    total exactly. A cell below the floor is counted in the partition and does
    not vote on the verdict - a hundred tiny matching cells must not outvote the
    one cell that carries the bill.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "reason": None,
        "basis": "record_sum",
        "deduped_basis": "deduped",
        "cells": 0,
        "floor": floor,
        "tolerance": tol,
        "receipt_tokens": 0,
        "counts": {name: 0 for name in CELL_BUCKETS},
        "tokens": {name: 0 for name in CELL_BUCKETS},
        "shares": {name: 0.0 for name in CELL_BUCKETS},
        "matched_deduped": 0,
        "below_floor_cells": 0,
        "below_floor_tokens": 0,
        "largest_short": [],
    }
    if not billed_by_model:
        block["reason"] = (
            "this receipt carries no per-day per-model token table, so it states no cell a "
            "transcript number could be checked against"
        )
        return block
    rows = []
    for day in sorted(billed_by_model):
        for name, tokens in (billed_by_model.get(day) or {}).items():
            billed = int(tokens or 0)
            if billed <= 0:
                continue
            written = int(((record_cells or {}).get(day) or {}).get(name, 0) or 0)
            deduped = int(((deduped_cells or {}).get(day) or {}).get(name, 0) or 0)
            if not written:
                # Two different absences: a day the corpus reaches and holds
                # nothing for, versus a day whose records never name this model.
                held = bool((record_cells or {}).get(day))
                bucket = "no_model" if held else "no_day"
            else:
                ratio = billed / written
                if abs(ratio - 1) <= tol:
                    bucket = "matched"
                elif ratio > 1:
                    bucket = "short"
                else:
                    bucket = "over"
            rows.append(
                {
                    "day": day,
                    "model": name,
                    "receipt_tokens": billed,
                    "record_tokens": written,
                    "deduped_tokens": deduped,
                    "bucket": bucket,
                }
            )
    if not rows:
        block["reason"] = (
            "every cell in this receipt's per-day per-model table states zero tokens, so none "
            "of them is a number to check"
        )
        return block
    total = sum(row["receipt_tokens"] for row in rows)
    block["available"] = True
    block["cells"] = len(rows)
    block["receipt_tokens"] = total
    for row in rows:
        block["counts"][row["bucket"]] += 1
        block["tokens"][row["bucket"]] += row["receipt_tokens"]
        if row["deduped_tokens"] and abs(row["receipt_tokens"] / row["deduped_tokens"] - 1) <= tol:
            block["matched_deduped"] += 1
        if row["receipt_tokens"] < floor:
            block["below_floor_cells"] += 1
            block["below_floor_tokens"] += row["receipt_tokens"]
    if total:
        block["shares"] = {
            name: round(block["tokens"][name] / total, 4) for name in CELL_BUCKETS
        }
    short = [row for row in rows if row["bucket"] == "short"]
    short.sort(key=lambda row: -row["receipt_tokens"])
    block["largest_short"] = [
        {
            "day": str(row["day"]),
            "model": row["model"],
            "receipt_tokens": row["receipt_tokens"],
            "record_tokens": row["record_tokens"],
        }
        for row in short[:3]
    ]
    block["no_model_proximity"] = _no_model_proximity(rows, record_cells, floor, tol)
    deciding = [row for row in rows if row["receipt_tokens"] >= floor]
    if not deciding:
        block["verdict"] = "no_cell_above_floor"
        block["reason"] = (
            f"all {len(rows)} cell(s) are below {floor:,} token(s), so no cell is large enough "
            "to decide anything"
        )
        return block
    deciding_tokens = sum(row["receipt_tokens"] for row in deciding)
    matched = sum(
        row["receipt_tokens"] for row in deciding if row["bucket"] == "matched"
    )
    block["matched_share"] = round(matched / deciding_tokens, 4) if deciding_tokens else None
    if not block["tokens"]["matched"] and not block["tokens"]["over"]:
        block["verdict"] = "no_record_anywhere"
        block["reason"] = (
            "no cell holds a transcript record for the same day and model, so nothing in this "
            "receipt's bill is witnessed on this machine"
        )
    elif matched == 0:
        block["verdict"] = "no_cell_matches"
        block["reason"] = (
            "not one cell at or above the floor matches the transcript record sum, so the "
            "agreement found on whole days does not survive being split by model"
        )
    elif matched / deciding_tokens >= 0.5:
        block["verdict"] = "record_sum_confirmed"
        block["reason"] = (
            f"{_fmt(matched)} of {_fmt(deciding_tokens)} deciding token(s) sit in cell(s) that "
            "match the transcript record sum to the token"
        )
    else:
        block["verdict"] = "partial_record_sum"
        block["reason"] = (
            "some cells match the record sum to the token and some do not, so the bill is "
            "partly a write sum and partly a shortfall this corpus cannot fill"
        )
    return block


NO_MODEL_VERDICTS = (
    "family_candidate",
    "family_ambiguous",
    "quantity_only",
    "no_candidate",
    "all_below_floor",
)


def _no_model_proximity(rows, record_cells, floor, tol):
    """Test, for every cell no record names, whether its own day holds the quantity.

    The `no_model` bucket reads like an accusation and answers nothing. The
    records reach that day and not one of them names this model, which happens
    for two very different reasons: the spend was written under another name
    that day (a rename, a relabelled model), or it was never written to this
    corpus and no name on that day holds anything like its size.

    The only evidence this corpus can offer between them is the one the name
    axis already uses, applied to one day instead of the whole window: another
    model on the SAME day holding a quantity inside the same tolerance band. A
    quantity alone is a coincidence - any pair of numbers can be close - so the
    block also says how many of those hits carry a name in the same family, and
    `family_candidate` is claimed only when exactly one same-family name holds
    the quantity on a cell at or above the floor.

    Cells below the floor are counted and never speak: a 674,000-token cell can
    match by accident, exactly as the bucket partition already refuses to let
    one vote on the bill.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "reason": None,
        "tolerance": tol,
        "floor": floor,
        "cells": 0,
        "tokens": 0,
        "voting_cells": 0,
        "voting_tokens": 0,
        "below_floor_cells": 0,
        "below_floor_tokens": 0,
        "with_candidate": 0,
        "with_family": 0,
        "single_family": 0,
        "closest": None,
        "rows": [],
    }
    targets = [row for row in rows if row["bucket"] == "no_model"]
    if not targets:
        block["reason"] = (
            "no cell of this receipt sits in the no_model bucket, so no cell needs a "
            "same-day test"
        )
        return block
    block["available"] = True
    block["cells"] = len(targets)
    block["tokens"] = sum(row["receipt_tokens"] for row in targets)
    closer = []
    plotted = []
    for row in targets:
        day, name = row["day"], row["model"]
        billed = row["receipt_tokens"]
        others = {
            other: int(value or 0)
            for other, value in ((record_cells or {}).get(day) or {}).items()
            if int(value or 0) > 0 and other != name
        }
        scored = []
        for other, written in others.items():
            scored.append((abs(billed / written - 1), other, written))
        scored.sort()
        inside = [
            (gap, other, written)
            for gap, other, written in scored
            if gap <= tol
        ]
        candidates = [other for _, other, _ in inside]
        family = [other for other in candidates if _same_family(name, other)]
        voting = billed >= floor
        if voting:
            block["voting_cells"] += 1
            block["voting_tokens"] += billed
            if candidates:
                block["with_candidate"] += 1
            if family:
                block["with_family"] += 1
            if len(family) == 1:
                block["single_family"] += 1
        else:
            block["below_floor_cells"] += 1
            block["below_floor_tokens"] += billed
        nearest = None
        nearest_ratio = None
        if scored:
            gap, other, written = scored[0]
            nearest = other
            nearest_ratio = round(billed / written, 4)
            if voting:
                closer.append((gap, day, name, other, nearest_ratio))
        plotted.append(
            {
                "day": str(day),
                "model": name,
                "receipt_tokens": billed,
                "voting": voting,
                "candidates": candidates,
                "family_candidates": family,
                "nearest": nearest,
                "nearest_ratio": nearest_ratio,
            }
        )
    plotted.sort(key=lambda row: -row["receipt_tokens"])
    block["rows"] = plotted[:3]
    if closer:
        closer.sort()
        gap, day, name, other, ratio = closer[0]
        block["closest"] = {
            "day": str(day),
            "model": name,
            "other": other,
            "ratio": ratio,
        }
    if not block["voting_cells"]:
        block["verdict"] = "all_below_floor"
        block["reason"] = (
            f"all {block['cells']} no-model cell(s) are below {floor:,} token(s), so none of "
            "them is large enough to carry a same-day claim"
        )
        return block
    if not block["with_candidate"]:
        block["verdict"] = "no_candidate"
        block["reason"] = (
            "no model named on those days holds a quantity inside the tolerance band, so the "
            "missing records are not the same spend under another name on the same day"
        )
    elif not block["with_family"]:
        block["verdict"] = "quantity_only"
        block["reason"] = (
            "a quantity inside the band exists on those days, but no name in the same family "
            "holds it - a coincidence of size, not a rename"
        )
    elif block["single_family"] == block["with_family"]:
        block["verdict"] = "family_candidate"
        block["reason"] = (
            "exactly one same-family name holds the quantity on each of those days - a "
            "hypothesis the two tables cannot confirm, since neither states which spend it is"
        )
    else:
        block["verdict"] = "family_ambiguous"
        block["reason"] = (
            "more than one same-family name sits inside the band on the same day, so no "
            "single pairing is named"
        )
    return block


NAME_BANDS = ("paired", "apart", "ambiguous", "no_sibling")


def _name_parts(name):
    return [part for part in str(name or "").split("-") if part]


def _same_family(first, second):
    """Say whether two model names are versions of one model, not two models.

    The cell axis can only bucket a cell the receipt named, so a name one table
    carries and the other never mentions has no row anywhere. Two names are one
    family when they differ only in their last hyphen segment
    (claude-fable-5-1 / claude-fable-5-2, claude-opus-4-7 / claude-opus-4-8),
    or when one is a prefix of the other at a segment boundary with at least
    three segments shared (claude-sonnet-5 inside claude-sonnet-5-5). A vendor
    prefix alone (claude-haiku-*) is not a family: that would make every model
    of one vendor a candidate for every other.
    """
    left, right = _name_parts(first), _name_parts(second)
    if not left or not right or left == right:
        return False
    if left[:-1] == right[:-1] and len(left) > 1:
        return True
    short, long = (left, right) if len(left) <= len(right) else (right, left)
    return len(short) >= 3 and long[: len(short)] == short


def name_axis(billed_by_model, record_cells, tol):
    """Compare the model NAMES the two tables carry, not just their sums.

    Every axis above is a sum over names: the cell axis can only bucket a cell
    the receipt stated, so a name that one table carries and the other never
    mentions leaves no row, and the question "is this spend missing, or is it
    the same spend under a different name" cannot be asked of any existing
    line. It can be asked here, because both tables name models and both carry
    a quantity per name.

    A one-sided name is reported with the nearest name from the other table
    when one belongs to the same family, together with both quantities and
    their factor. `paired` means the two quantities agree inside the same
    tolerance this screen judges every other pair by - it is evidence that a
    name changed, not proof that the spend is the same, so the two figures are
    always printed beside each other. `apart` means the family name is there
    and the quantities disagree. `no_sibling` means no name on the other table
    belongs to the family at all.

    `paired` is only drawn when exactly one same-family name holds the
    quantity. When two or more do, the band is `ambiguous` and no pairing is
    named: two generations of one model can both sit inside the band, and
    picking the larger would invent an identity neither table states.

    The basis is the transcript record sum, the same figure this receipt's day
    table was measured to be.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "reason": None,
        "basis": "record_sum",
        "tolerance": tol,
        "receipt_names": 0,
        "record_names": 0,
        "shared_names": 0,
        "rows": [],
        "one_sided": [],
        "one_sided_receipt_tokens": 0,
        "one_sided_record_tokens": 0,
    }
    receipt = {}
    for models in (billed_by_model or {}).values():
        for name, tokens in (models or {}).items():
            value = int(tokens or 0)
            if value:
                receipt[name] = receipt.get(name, 0) + value
    records = {}
    for models in (record_cells or {}).values():
        for name, tokens in (models or {}).items():
            value = int(tokens or 0)
            if value:
                records[name] = records.get(name, 0) + value
    if not receipt:
        block["reason"] = (
            "this receipt's per-day per-model table names no model with tokens, so no name "
            "of the bill can be looked for in the corpus"
        )
        return block
    if not records:
        block["reason"] = (
            "the transcripts name no model with tokens, so there is no name to compare the "
            "receipt's names against"
        )
        return block
    block["receipt_names"] = len(receipt)
    block["record_names"] = len(records)
    rows = []
    for name in sorted(set(receipt) | set(records)):
        billed = receipt.get(name, 0)
        written = records.get(name, 0)
        if billed and written:
            sides = "both"
        elif billed:
            sides = "receipt_only"
        else:
            sides = "records_only"
        row = {
            "name": name,
            "sides": sides,
            "receipt_tokens": billed,
            "record_tokens": written,
            "sibling": None,
            "sibling_tokens": 0,
            "sibling_candidates": [],
            "sibling_count": 0,
            "nearest": None,
            "nearest_ratio": None,
            "ratio": None,
            "band": None,
        }
        if sides != "both":
            other = receipt if sides == "records_only" else records
            own = written if sides == "records_only" else billed
            candidates = [name_ for name_ in other if _same_family(name, name_)]
            candidates.sort(
                key=lambda name_: (
                    -len(
                        [
                            part
                            for part, other_part in zip(_name_parts(name_), _name_parts(name))
                            if part == other_part
                        ]
                    ),
                    -other[name_],
                )
            )
            row["sibling_candidates"] = candidates
            row["sibling_count"] = len(candidates)
            if candidates:
                # A pairing is drawn only when exactly one same-family name
                # holds this quantity. Two families of one generation can both
                # sit inside the band (opus-4-7 and opus-4-8 against a billed
                # opus-4-6), and picking the larger by default would name one of
                # two equally good candidates - an identity nobody wrote.
                inside = [
                    name_
                    for name_ in candidates
                    if other[name_] and abs(own / other[name_] - 1) <= tol
                ]
                if len(inside) == 1:
                    sibling = inside[0]
                    sibling_tokens = other[sibling]
                    ratio = own / sibling_tokens
                    row["sibling"] = sibling
                    row["sibling_tokens"] = sibling_tokens
                    row["ratio"] = round(ratio, 4)
                    row["band"] = "paired"
                elif len(inside) > 1:
                    row["band"] = "ambiguous"
                elif len(candidates) == 1:
                    sibling = candidates[0]
                    sibling_tokens = other[sibling]
                    ratio = own / sibling_tokens if sibling_tokens else None
                    row["sibling"] = sibling
                    row["sibling_tokens"] = sibling_tokens
                    row["ratio"] = round(ratio, 4) if ratio is not None else None
                    row["band"] = "apart"
                else:
                    # Several names fit the family and none fits the quantity.
                    # The nearest factor is kept so the screen can say how far
                    # off it is, but no name is printed as the pairing.
                    nearest = min(
                        candidates,
                        key=lambda name_: abs(own / other[name_] - 1) if other[name_] else 9e9,
                    )
                    row["nearest"] = nearest
                    row["nearest_ratio"] = (
                        round(own / other[nearest], 4) if other[nearest] else None
                    )
                    row["band"] = "apart"
            else:
                row["band"] = "no_sibling"
        rows.append(row)
    block["rows"] = rows
    block["shared_names"] = sum(1 for row in rows if row["sides"] == "both")
    one_sided = [row for row in rows if row["sides"] != "both"]
    block["one_sided"] = one_sided
    # The two sides are different tables: a receipt-only figure and a
    # records-only figure are two quantities, and one sum over both would be a
    # number that names neither.
    block["one_sided_receipt_tokens"] = sum(
        row["receipt_tokens"] for row in one_sided if row["sides"] == "receipt_only"
    )
    block["one_sided_record_tokens"] = sum(
        row["record_tokens"] for row in one_sided if row["sides"] == "records_only"
    )
    block["available"] = True
    paired = [row for row in one_sided if row["band"] == "paired"]
    ambiguous = [row for row in one_sided if row["band"] == "ambiguous"]
    if not one_sided:
        block["verdict"] = "names_agree"
        block["reason"] = (
            f"all {block['shared_names']} model name(s) in the receipt's table also appear "
            "in the corpus"
        )
    elif ambiguous:
        block["verdict"] = "name_pair_ambiguous"
        block["reason"] = (
            f"{len(one_sided)} name(s) sit on one table only; {len(ambiguous)} of them sit "
            "against more than one same-family name holding their quantity to within the "
            "tolerance, so no single pairing is named for those -- more than one name fits the "
            "number, and which one the vendor billed is not shown by either table"
            + (
                f"; {len(paired)} other name(s) hold a quantity exactly one same-family name "
                "holds"
                if paired
                else ""
            )
        )
    elif paired:
        block["verdict"] = "name_pairs_found"
        block["reason"] = (
            f"{len(one_sided)} name(s) sit on one table only, and {len(paired)} of them carry a "
            "quantity that exactly one same-family name on the other table holds to within the "
            "tolerance -- evidence of one spend under two names, not proof, which is why both "
            "figures are printed"
        )
    else:
        block["verdict"] = "one_sided_names"
        block["reason"] = (
            f"{len(one_sided)} name(s) sit on one table only and none of them has a "
            "same-family name holding the same quantity on the other table"
        )
    return block


def _witness_rows(billed_days, record_sum, floor, tol, unmeasured=()):
    """Classify each billed day that reaches the floor. Returns (rows, receipt_total).

    Split out so the replay axis can read the same day verdicts instead of
    re-deciding them with a second copy of the tolerance rule.
    """
    days = [
        day
        for day, tokens in (billed_days or {}).items()
        if tokens and int(tokens) >= floor
    ]
    rows = []
    receipt_total = 0
    unknown = set(unmeasured or ())
    for day in sorted(days):
        billed = int(billed_days.get(day) or 0)
        written = int((record_sum or {}).get(day, 0) or 0)
        receipt_total += billed
        if day in unknown:
            # The scan holds the day but states no record sum for it, so an
            # unbalanced day here would be a missing measurement rather than
            # missing evidence.
            state = "unmeasured"
        elif written == 0:
            state = "absent"
        elif abs(billed / written - 1) <= tol:
            state = "exact"
        elif billed > written:
            state = "remnant"
        else:
            state = "over"
        rows.append({"day": day, "receipt": billed, "record_sum": written, "state": state})
    return rows, receipt_total


def _replay_axis(rows, deduped_by_day):
    """Of the tokens written on a witnessed day, how many are repeat writes?

    The witness axis certifies which billed days have a complete record set.
    Only on those days may the record sum be compared with the deduped total:
    the difference is then the same message written more than once (a streamed
    response lands in the corpus repeatedly), not records that went missing.

    The share is deliberately refused when no day is witnessed - a dedupe over
    incomplete records measures the loss, not the repeats - and short or absent
    days are counted as excluded rather than pooled into the denominator.

    Refusing the share is not the same as having nothing to say about those
    days. A short day still holds records, and those records still dedupe, so
    the repeat rate among the records that survived is measurable - as a rate
    over the records present, never as a share of the tokens the day bills. It
    is kept in its own `short_days` block for that reason: pooling it into
    `replay_share` would make one denominator stand for two different questions.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "days": 0,
        "days_excluded": 0,
        "written_tokens": 0,
        "deduped_tokens": 0,
        "replay_tokens": 0,
        "replay_share": None,
        "short_days": {
            "days": 0,
            "available": False,
            "written_tokens": 0,
            "deduped_tokens": 0,
            "replay_tokens": 0,
            "billed_tokens": 0,
            "share": None,
            "scope": "records_present",
            "absent_days": 0,
            "verdict": "no_short_day",
            "reason": None,
        },
        "reason": None,
    }
    short = block["short_days"]
    short["absent_days"] = sum(1 for row in rows if row["state"] == "absent")
    remnant = [row for row in rows if row["state"] == "remnant"]
    if remnant:
        written = sum(int(row["record_sum"]) for row in remnant)
        deduped = sum(int((deduped_by_day or {}).get(row["day"], 0) or 0) for row in remnant)
        short.update(
            days=len(remnant),
            available=True,
            written_tokens=written,
            deduped_tokens=deduped,
            billed_tokens=sum(int(row["receipt"]) for row in remnant),
        )
        if deduped > written:
            # A dedupe cannot add tokens; if it does, the two sides are not
            # counting the same records and no rate may be printed from them.
            short["verdict"] = "not_comparable"
            short["reason"] = (
                "the deduped total on these days exceeds the records they hold, so the two "
                "sides do not count the same records"
            )
        else:
            short["replay_tokens"] = written - deduped
            short["share"] = round(short["replay_tokens"] / written, 4) if written else None
            short["verdict"] = "repeat_measured" if short["replay_tokens"] else "no_repeat_observed"
    exact = [row for row in rows if row["state"] == "exact"]
    block["days_excluded"] = len(rows) - len(exact)
    if not exact:
        block["verdict"] = "no_exact_day"
        block["reason"] = (
            "no billed day carries a complete record set, and a dedupe over incomplete "
            "records is a floor on the repeat count rather than a share of it"
        )
        return block
    block["days"] = len(exact)
    for row in exact:
        block["written_tokens"] += row["record_sum"]
        block["deduped_tokens"] += int((deduped_by_day or {}).get(row["day"], 0) or 0)
    block["replay_tokens"] = block["written_tokens"] - block["deduped_tokens"]
    block["available"] = True
    if block["written_tokens"]:
        block["replay_share"] = round(block["replay_tokens"] / block["written_tokens"], 4)
    block["verdict"] = "repeat_measured" if block["replay_tokens"] else "no_repeat_observed"
    return block


def _file_repeat_axis(scan):
    """Where the repeated bytes sit: one file, or more than one.

    `_replay_axis` measures the repeat rate on witnessed days and refuses it
    elsewhere, because a dedupe over incomplete records is a floor and not a
    share. This axis answers a different question that needs no witnessed day:
    the corpus dedupes by `message.id` across every file it read, so a message
    written into two files is already booked once - and nothing on the screen
    said how much of that dedupe was a second file's copy rather than a streamed
    write landing twice in one file.

    The numerator is the repeat tokens of ids whose records touch more than one
    file; the denominator is every repeat token in the corpus read. It is a
    partition of the repeats, never a share of the bill: the dedupe has already
    been subtracted from every total the other lines print, so this number moves
    no figure.
    """
    entries = (scan or {}).get("entries") or {}
    block = {
        "available": bool(entries),
        "verdict": "not_measured",
        "scope": "corpus_read",
        "ids": len(entries),
        "multi_file_ids": 0,
        "repeat_tokens": 0,
        "multi_file_repeat_tokens": 0,
        "multi_file_share": None,
        "reason": None,
    }
    if not entries:
        block["reason"] = (
            "no transcript scan was given, so there is no corpus in which a "
            "message could be written twice"
        )
        return block
    for entry in entries.values():
        # The same difference `_replay_axis` uses: every write summed, minus the
        # one-per-id merge. Dedupe keeps the larger bucket, so this cannot be
        # negative; a negative would mean the merge added tokens and no share
        # may be printed from it.
        repeat = int(entry.get("naive_tokens") or 0) - sum(entry["tokens"].values())
        block["repeat_tokens"] += repeat
        if len(entry.get("file_ids") or ()) > 1:
            block["multi_file_ids"] += 1
            block["multi_file_repeat_tokens"] += repeat
    if block["repeat_tokens"] > 0:
        block["multi_file_share"] = round(
            block["multi_file_repeat_tokens"] / block["repeat_tokens"], 4
        )
        block["verdict"] = (
            "repeat_measured" if block["multi_file_repeat_tokens"] else "no_multi_file_repeat"
        )
    else:
        # No repeat at all is a measured zero, not a share: a percentage here
        # would divide by nothing, so the key stays absent.
        block["multi_file_share"] = None
        block["verdict"] = "no_repeat_observed"
    return block


def _file_repeat_lines(block):
    """The cross-file partition of the repeats, in its own row.

    It sits beside the two `repeat` rows and divides by the same kind of thing -
    repeats over repeats - but over the whole corpus read rather than the days
    that survived. That is why it is a separate line and not a third cell on
    them: one denominator never stands for two questions.
    """
    block = block or {}
    if not block.get("available"):
        return []
    head = "    repeat/files "
    pad = " " * len(head)
    verdict = block.get("verdict")
    if verdict == "repeat_measured":
        body = (
            f"{_fmt(block['multi_file_repeat_tokens'])} of the "
            f"{_fmt(block['repeat_tokens'])} repeated token(s) in the whole corpus read are "
            f"a message written into more than one transcript file "
            f"({block['multi_file_share']:.1%}); the dedupe counts each once, so no number "
            "above moves"
        )
    elif verdict == "no_multi_file_repeat":
        body = (
            f"none of the {_fmt(block['repeat_tokens'])} repeated token(s) in the whole "
            "corpus read is a message written into more than one transcript file; every "
            "repeat is inside a single file"
        )
    else:
        body = (
            "no token is written twice in the corpus read, so no repeat can be a second "
            "file's copy"
        )
    return textwrap.wrap(
        body, width=80 - len(head), initial_indent=head, subsequent_indent=pad
    )


def _reading_axis(inventory, rows):
    """Which corpus did the verdict just read?

    A witness verdict is a statement about a *reading*: the files this run
    opened, the records it parsed, the bytes on disk at that moment. Without
    that inventory, two runs that print different day splits cannot be told
    apart - "the corpus changed" and "the tool read a different corpus" look
    identical. An earlier build caught exactly that: one billed day's record sum
    fell by most of its value between two runs of the same code, and neither
    payload said which files or how many records the reading covered.

    So this block states the reading itself. `digest` is a sha256[:12] over
    (name relative to the root, size, mtime_ns) for every file read, and
    `content_digest` is a sha256[:12] over (name, sha256 of the file's bytes).
    The two answer different questions and both travel, because neither alone
    can support the sentence "the same corpus was read": an equal `digest` does
    NOT mean the same bytes (an edit that keeps size and mtime, or a rewrite
    with the mtime restored, leaves it equal), and an unequal `digest` does not
    mean different bytes (a touch moves it on its own). `content_digest` is the
    axis that can carry that claim; `digest` is kept because it is cheap and
    because a moved one is still a reason to look. Both identify a reading, not
    a corpus across machines - file names are local facts.

    `per_day` ties each witness day to the files and records standing behind
    it, so a day whose split moved can be read as "3 files held it last time,
    1 file now" instead of a bare number. Two record counts are kept apart on
    purpose: `records_parsed` is every usage record read, while
    `per_day[...]['records']` is the records the day table attributes to that
    day (a message whose records land on two days is counted on the earlier
    one), so it sums with the untimed records to `records_parsed` rather than
    being a second count. `per_day[...]['files']` counts the files holding a
    raw record stamped that day, so a message streamed across midnight puts a
    file under a day whose attributed record count can be zero.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "files_read": 0,
        "files_skipped": 0,
        "skipped_lines": 0,
        "records_parsed": 0,
        "messages_parsed": 0,
        "bytes": 0,
        "digest": None,
        "digest_basis": None,
        "content_digest": None,
        "content_basis": None,
        "manifest": None,
        "manifest_total": 0,
        "manifest_truncated": False,
        "files_kept": None,
        "files_available": None,
        "files_capped": None,
        "per_day": {},
        "reason": None,
    }
    if not inventory:
        block["verdict"] = "no_reading"
        block["reason"] = (
            "no transcript scan is in hand, so this verdict names no corpus it read"
        )
        return block
    block.update(
        available=True,
        verdict="reading_identified",
        files_read=int(inventory.get("files_read") or 0),
        files_skipped=int(inventory.get("files_skipped") or 0),
        skipped_lines=int(inventory.get("skipped_lines") or 0),
        records_parsed=int(inventory.get("records") or 0),
        messages_parsed=int(inventory.get("messages") or 0),
        bytes=int(inventory.get("bytes_read") or 0),
        digest=inventory.get("reading_digest"),
        digest_basis=inventory.get("digest_basis"),
        content_digest=inventory.get("content_digest"),
        content_basis=inventory.get("content_basis"),
        manifest=inventory.get("file_facts") or None,
        manifest_total=int(inventory.get("manifest_total") or 0),
        manifest_truncated=bool(inventory.get("manifest_truncated")),
        # The cap is a property of the inventory this reading came from; the
        # reader of the verdict needs it beside the corpus, not only in the
        # payload of the command that collected it.
        files_kept=(
            inventory.get("files_kept")
            if inventory.get("files_kept") is not None
            else int(inventory.get("files_read") or 0)
        ),
        files_available=inventory.get("files_available"),
        files_capped=inventory.get("files_capped"),
    )
    day_files = inventory.get("day_files") or {}
    day_records = inventory.get("day_records") or {}
    for row in rows:
        day = row["day"]
        key = day if isinstance(day, str) else day.isoformat()
        block["per_day"][key] = {
            "files": int(day_files.get(day, day_files.get(key, 0)) or 0),
            "records": int(day_records.get(day, day_records.get(key, 0)) or 0),
        }
    return block


_PRIOR_KEYS = {
    # A reading reaches this tool in one of two shapes: the `_reading_axis`
    # block (files_read / bytes / records_parsed / digest) or the scan-shaped
    # dict quiet_days builds (files_read / bytes_read / records /
    # reading_digest). Both are accepted, and the pair of names is the only
    # place the two vocabularies meet.
    "files": ("files_read", "files"),
    "bytes": ("bytes", "bytes_read"),
    "records": ("records_parsed", "records"),
    "digest": ("digest", "reading_digest"),
    "content_digest": ("content_digest",),
}


def _prior_reading(doc):
    """Normalise a supplied reading, or refuse a document that is not one."""
    if not isinstance(doc, dict):
        raise ValueError(
            f"--compare-reading holds a JSON {type(doc).__name__}, not an object"
        )
    inner = doc.get("arbitration")
    if isinstance(inner, dict) and isinstance(inner.get("reading"), dict):
        doc = inner["reading"]
    block = {
        "files": None,
        "bytes": None,
        "records": None,
        "digest": None,
        "content_digest": None,
        "digest_basis": None,
        "content_basis": None,
    }
    found = False
    for name, keys in _PRIOR_KEYS.items():
        for key in keys:
            if key not in doc:
                continue
            found = True
            raw = doc[key]
            if name in {"files", "bytes", "records"}:
                try:
                    block[name] = int(raw)
                except (TypeError, ValueError):
                    block[name] = None
            else:
                block[name] = raw if isinstance(raw, str) and raw else None
            break
    if not found:
        raise ValueError(
            "--compare-reading holds JSON but no reading: expected a `quiet --json` "
            "payload or a reading block with a `content_digest`"
        )
    block["digest_basis"] = doc.get("digest_basis")
    block["content_basis"] = doc.get("content_basis")
    block["manifest"], block["manifest_total"], block["manifest_truncated"] = _prior_manifest(doc)
    return block


def _prior_manifest(doc):
    """Normalise a supplied file manifest, or refuse one that is not a manifest.

    A manifest is the only part of a reading that is not a fixed-size digest,
    so it is also the only part that can arrive malformed. Entries are
    `[name, size, mtime_ns, content_hash]` - the exact tuple the scan built -
    and a wrong shape is refused here rather than skipped at comparison time,
    because a silently dropped entry would make a changed file invisible. A
    fifth element (the head hash, added in 0.65.0) is optional: a reading taken
    by an older version simply carries no head, and pairing falls back to the
    whole-file rule rather than calling the manifest malformed.
    """
    raw = doc.get("manifest")
    total = doc.get("manifest_total")
    truncated = doc.get("manifest_truncated")
    try:
        total = int(total) if total is not None else None
    except (TypeError, ValueError):
        total = None
    if raw is None:
        return None, total or 0, bool(truncated)
    if not isinstance(raw, list):
        raise ValueError("--compare-reading holds a manifest that is not a list of files")
    entries = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) not in (4, 5):
            raise ValueError(
                "--compare-reading holds a manifest entry that is not "
                "[name, size, mtime_ns, content_hash]"
            )
        name, size, mtime_ns, digest = item[:4]
        if not isinstance(name, str) or not name:
            raise ValueError("--compare-reading holds a manifest entry without a name")
        try:
            row = (name, int(size), int(mtime_ns), str(digest))
        except (TypeError, ValueError):
            raise ValueError(
                f"--compare-reading holds a manifest entry with a non-numeric size or mtime: {name}"
            ) from None
        if len(item) == 5:
            head = item[4]
            if head is not None and not isinstance(head, str):
                raise ValueError(
                    f"--compare-reading holds a manifest entry whose head hash is not text: {name}"
                )
            row = (*row, head)
        entries.append(row)
    return entries, total, bool(truncated)


def read_prior_reading(path):
    """Read a saved reading from disk, refusing anything that is not one."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read --compare-reading {path}: {exc.strerror or exc}")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--compare-reading is not JSON: {exc}")
    return _prior_reading(doc)


def _manifest_index(entries):
    """Index a manifest by name, tolerating an entry that carries no head hash."""
    index = {}
    for entry in entries:
        name, size, mtime_ns, digest = entry[:4]
        head = entry[4] if len(entry) > 4 else None
        if isinstance(head, str):
            head = head.strip() or None
        index[name] = {"size": size, "mtime": mtime_ns, "digest": digest, "head": head}
    return index


def _rename_shape(size_from, size):
    """Which way a head-paired rename moved, read off the two sizes.

    The shared first 4 KiB proves the two names are one file. It says nothing
    about the direction of the change, and `grown` was set for every pair this
    pass made - so the screens called a same-size rewrite an append
    (`47,821 -> 47,821 bytes`) and a truncation an append too
    (`194,403 -> 186,403 bytes`). Both sizes sit in the row, so the word is read
    from them instead of asserted.
    """
    if size > size_from:
        return "appended"
    if size < size_from:
        return "shortened"
    return "rewritten"


def _pair_moves(added, removed, now_index, prior_index):
    """Pair a vanished name with a new one that is the same file.

    A rename arrives as one `added` plus one `removed` - the same shape an add
    beside a delete takes. Size and content hash are already in the manifest,
    so the pair can be named as a move, but only when the pairing is forced:
    two files with identical content on either side make every pairing a guess,
    and a guessed subject is worse than a counted one.

    A rename that also wrote bytes matches neither size nor whole-file hash.
    The manifest's head hash (first 4 KiB) is the axis that survives an append,
    so a second pass pairs what the first left over when exactly one name on
    each side carries the same head. Those rows carry `shape` (appended /
    shortened / rewritten) and both sizes, with `grown` true only when the size
    actually rose; a file shorter than the prefix has head == its whole-file
    hash and is therefore not paired this way - a limit, not a silent success.
    """

    def content_of(name, index):
        row = index[name]
        return (row["size"], row["digest"])

    by_added = {}
    for name in added:
        by_added.setdefault(content_of(name, now_index), []).append(name)
    by_removed = {}
    for name in removed:
        by_removed.setdefault(content_of(name, prior_index), []).append(name)

    moved = []
    paired_added = set()
    paired_removed = set()
    ambiguous_names = set()
    for content, new_names in by_added.items():
        old_names = by_removed.get(content) or []
        if not old_names:
            continue
        if len(new_names) == 1 and len(old_names) == 1:
            moved.append(
                {
                    "from": old_names[0],
                    "to": new_names[0],
                    "size": content[0],
                    "size_from": content[0],
                    "grown": False,
                }
            )
            paired_added.add(new_names[0])
            paired_removed.add(old_names[0])
        else:
            ambiguous_names.update(new_names)

    grown = 0
    left_added = [name for name in added if name not in paired_added]
    left_removed = [name for name in removed if name not in paired_removed]
    by_head_added = {}
    for name in left_added:
        head = now_index[name].get("head")
        if head:
            by_head_added.setdefault(head, []).append(name)
    by_head_removed = {}
    for name in left_removed:
        head = prior_index[name].get("head")
        if head:
            by_head_removed.setdefault(head, []).append(name)
    for head, new_names in by_head_added.items():
        old_names = by_head_removed.get(head) or []
        if not old_names:
            continue
        if len(new_names) == 1 and len(old_names) == 1:
            pairs = (new_names[0], old_names[0])
            size_from = prior_index[pairs[1]]["size"]
            size_now = now_index[pairs[0]]["size"]
            shape = _rename_shape(size_from, size_now)
            moved.append(
                {
                    "from": pairs[1],
                    "to": pairs[0],
                    "size": size_now,
                    "size_from": size_from,
                    "grown": shape == "appended",
                    "shape": shape,
                }
            )
            paired_added.add(pairs[0])
            paired_removed.add(pairs[1])
            if shape == "appended":
                grown += 1
        else:
            # A name already counted as ambiguous by the exact pass is not
            # counted again here: one file that cannot be paired is unpaired
            # once, whichever axis failed to match it.
            ambiguous_names.update(new_names)

    moved.sort(key=lambda row: row["from"])
    left_added = [name for name in added if name not in paired_added]
    left_removed = [name for name in removed if name not in paired_removed]
    return moved, left_added, left_removed, len(ambiguous_names), grown


def _unpaired_notes(gone, came, prior_index, now_index):
    """Say why a leave beside an enter was not paired, instead of one sentence.

    Two different blind spots used to be described together: a rename that
    rewrote bytes inside the first 4 KiB, and a file under that prefix whose
    whole content changed. They are not the same evidence - in the second one
    the head hash *is* the whole file, so a disagreement is a total change, not
    a narrow gap - and a reader looking at one unpaired row needs to know which
    one they are in.

    The counts are always available and are per name, not per pair: when two
    names leave and two enter, nothing here can say which left with which, so
    they are counted by side and never paired into a guess. A single name on
    each side is still only a *candidate* pair - the note says why no axis
    matched, never that the two are one file.
    """
    counts = {
        "left": len(gone),
        "entered": len(came),
        "left_below_prefix": 0,
        "left_at_or_above": 0,
        "entered_below_prefix": 0,
        "entered_at_or_above": 0,
        "without_prefix_hash": 0,
        "steps": 0,
    }
    for side, names, index in (
        ("left", gone, prior_index),
        ("entered", came, now_index),
    ):
        for name in names:
            row = index.get(name) or {}
            if not row.get("head"):
                counts["without_prefix_hash"] += 1
            elif (row.get("size") or 0) < HEAD_PREFIX_BYTES:
                counts[f"{side}_below_prefix"] += 1
            else:
                counts[f"{side}_at_or_above"] += 1
    pairs = []
    if len(gone) == 1 and len(came) == 1:
        old, new = gone[0], came[0]
        size_from = prior_index[old].get("size") or 0
        size_now = now_index[new].get("size") or 0
        head_from = prior_index[old].get("head")
        head_now = now_index[new].get("head")
        if not head_from or not head_now:
            reason, short_side = "no_prefix", None
        elif size_from < HEAD_PREFIX_BYTES or size_now < HEAD_PREFIX_BYTES:
            reason = "below_prefix"
            short_side = "from" if size_from <= size_now else "to"
        else:
            reason, short_side = "prefix_differs", None
        pairs.append(
            {
                "from": old,
                "to": new,
                "reason": reason,
                "short_side": short_side,
                "size_from": size_from,
                "size": size_now,
            }
        )
    return counts, pairs


def _name_changes(current, prior):
    """Name the files behind a moved digest, or say exactly why naming stopped.

    A verdict says a corpus changed; it never says which file did. Two digests
    are one-way, so the subject can only come from a manifest both readings
    carry. Every refusal below is a case where a name could be missing and a
    partial list would read as a complete one.
    """
    attribution = {
        "available": False,
        "reason": None,
        "capped_at": ATTRIBUTION_LIMIT,
        "mtime_only": [],
        "mtime_only_total": 0,
        "content_changed": [],
        "content_changed_total": 0,
        "added": [],
        "added_total": 0,
        "removed": [],
        "removed_total": 0,
        "moved": [],
        "moved_total": 0,
        "moved_grown_total": 0,
        "moved_shortened_total": 0,
        "moved_rewritten_total": 0,
        "moved_ambiguous_total": 0,
    }
    now_manifest = (current or {}).get("manifest")
    prior_manifest = (prior or {}).get("manifest") if isinstance(prior, dict) else None
    if not now_manifest and not prior_manifest:
        attribution["reason"] = (
            "neither reading carries a file manifest, so a changed file is counted but "
            "not named; re-run both with --manifest to name it"
        )
        return attribution
    if not now_manifest:
        attribution["reason"] = (
            "this run carries no file manifest, so the supplied one has nothing to be "
            "matched against; re-run with --manifest to name the files"
        )
        return attribution
    if not prior_manifest:
        attribution["reason"] = (
            "the supplied reading carries no file manifest (it was taken without "
            "--manifest), so a changed file can be counted but not named"
        )
        return attribution
    if (current or {}).get("manifest_truncated") or (prior or {}).get("manifest_truncated"):
        attribution["reason"] = (
            f"one of the manifests hit the {MANIFEST_LIMIT}-file cap, so a name can be "
            "missing; refusing to name part of a corpus"
        )
        return attribution
    for label, side in (("this run", current), ("the supplied reading", prior)):
        entries = side.get("manifest") or []
        total = side.get("manifest_total")
        if total is None:
            attribution["reason"] = (
                f"{label} does not say how many files it read (no file total), so its "
                "manifest cannot be shown to be the whole corpus; re-take it with a "
                "version that records the total"
            )
            return attribution
        if total != len(entries):
            attribution["reason"] = (
                f"{label} holds {len(entries)} of {total} file(s) in its manifest, so a "
                "name could be missing"
            )
            return attribution
        files = _as_int(side.get("files"))
        if files is not None and files != len(entries):
            attribution["reason"] = (
                f"{label} names {len(entries)} file(s) but reports {files} file(s) read, "
                "so a name could be missing"
            )
            return attribution
    now_index = _manifest_index(current["manifest"])
    prior_index = _manifest_index(prior["manifest"])
    mtime_only = []
    content_changed = []
    for name in sorted(set(now_index) & set(prior_index)):
        now_row, prior_row = now_index[name], prior_index[name]
        if now_row["digest"] != prior_row["digest"]:
            content_changed.append(name)
        elif (now_row["size"], now_row["mtime"]) != (prior_row["size"], prior_row["mtime"]):
            mtime_only.append(name)
    added = sorted(set(now_index) - set(prior_index))
    removed = sorted(set(prior_index) - set(now_index))
    if current.get("content_equal") and content_changed:
        # The byte digest says every file is identical; the manifest says one
        # of them is not. One of the two readings was taken under another rule.
        attribution["reason"] = (
            "the content digests agree while the manifest names a changed file "
            f"({content_changed[0]}), so the two readings were not produced under one rule"
        )
        return attribution
    attribution["available"] = True
    moved, added, removed, ambiguous, grown = _pair_moves(
        added, removed, now_index, prior_index
    )
    attribution["moved"] = moved[:ATTRIBUTION_LIMIT]
    attribution["moved_total"] = len(moved)
    attribution["moved_grown_total"] = grown
    attribution["moved_shortened_total"] = sum(
        1 for row in moved if row.get("shape") == "shortened"
    )
    attribution["moved_rewritten_total"] = sum(
        1 for row in moved if row.get("shape") == "rewritten"
    )
    attribution["moved_ambiguous_total"] = ambiguous
    attribution["mtime_only"] = mtime_only[:ATTRIBUTION_LIMIT]
    attribution["mtime_only_total"] = len(mtime_only)
    attribution["content_changed"] = content_changed[:ATTRIBUTION_LIMIT]
    attribution["content_changed_total"] = len(content_changed)
    attribution["added"] = added[:ATTRIBUTION_LIMIT]
    attribution["added_total"] = len(added)
    attribution["removed"] = removed[:ATTRIBUTION_LIMIT]
    attribution["removed_total"] = len(removed)
    return attribution


def compare_readings(current, prior):
    """Compare two readings, then name the files behind the difference.

    The verdict is decided by `_compare_readings`; the naming is added here for
    the same reason `quiet_days` wraps its own body - every early return carries
    the naming block, so a refusal path cannot silently drop the sentence that
    says why no file was named.
    """
    block = _compare_readings(current, prior)
    now_side = {
        "manifest": (current or {}).get("manifest"),
        "manifest_total": (current or {}).get("manifest_total"),
        "manifest_truncated": (current or {}).get("manifest_truncated"),
        "files": (block.get("current") or {}).get("files"),
        "content_equal": block.get("content_equal"),
    }
    block["attribution"] = _name_changes(now_side, prior)
    return block


def _compare_readings(current, prior):
    """Say which of five differences the gap between two readings is.

    One digest cannot answer this on its own, and two digests only can when
    both readings are in hand - which is why `quiet` takes a prior reading from
    the caller instead of writing one (it stays read-only). The classes are
    decided by the pair, never by one side:

    * `same_reading` - both digests equal: same names, same bytes, same mtime.
    * `metadata_only` - the content digest is equal and the path digest is not:
      no byte in the corpus moved, so the corpus was not edited; what moved is
      (name, size, mtime). This is the verdict the r312 debt named.
    * `bytes_differ` - same file count and same total bytes, different content
      digest: an edit that kept the size, a rename, or a swap between files.
    * `size_differs` - same file count, different total bytes.
    * `file_set_differs` - a different number of files.

    Refusals are verdicts, not silence: no supplied reading (`no_prior`), a run
    with no reading of its own (`no_current_reading`), a supplied block from a
    version with no byte axis or two blocks that contradict each other
    (`not_comparable`). A contradiction is checked rather than classified: two
    readings produced under the same rule cannot hold the same content digest
    and a different file or record count, so such a pair is one of them being
    edited or taken under another rule.
    """
    now = {
        "files": _as_int((current or {}).get("files_read")),
        "bytes": _as_int((current or {}).get("bytes")),
        "records": _as_int((current or {}).get("records_parsed")),
        "digest": (current or {}).get("digest"),
        "content_digest": (current or {}).get("content_digest"),
    }
    block = {
        "available": False,
        "verdict": None,
        "reason": None,
        "content_equal": None,
        "path_equal": None,
        "files_delta": None,
        "bytes_delta": None,
        "records_delta": None,
        "current": now,
        "prior": None,
    }
    if prior is None:
        block["verdict"] = "no_prior"
        block["reason"] = (
            "--compare-reading was not given, so this reading is compared with no "
            "other and whether the bytes moved is not measured"
        )
        return block
    block["prior"] = dict(prior)
    if not (current or {}).get("available"):
        block["verdict"] = "no_current_reading"
        block["reason"] = (
            "this run holds no reading, so the supplied one has nothing to be compared with"
        )
        return block
    if not prior.get("content_digest"):
        block["verdict"] = "not_comparable"
        block["reason"] = (
            "the supplied reading carries no content_digest, so it has no byte axis: it "
            "was taken before 0.48.0 or was not a reading at all"
        )
        return block
    for name, field in (("files", "files_delta"), ("bytes", "bytes_delta"), ("records", "records_delta")):
        if now[name] is not None and prior.get(name) is not None:
            block[field] = now[name] - prior[name]
    content_equal = prior["content_digest"] == now["content_digest"]
    path_equal = None
    if prior.get("digest"):
        path_equal = prior["digest"] == now["digest"]
    block["content_equal"] = content_equal
    block["path_equal"] = path_equal
    if content_equal:
        contradictions = []
        if block["files_delta"] not in (None, 0):
            contradictions.append(f"{prior['files']} vs {now['files']} file(s)")
        if block["records_delta"] not in (None, 0):
            contradictions.append(f"{prior['records']} vs {now['records']} record(s)")
        if contradictions:
            block["verdict"] = "not_comparable"
            block["reason"] = (
                "the two blocks state the same content digest but a different count ("
                + ", ".join(contradictions)
                + "), so one of them was not produced under this rule"
            )
            block["available"] = False
            return block
        block["available"] = True
        if path_equal is False:
            block["verdict"] = "metadata_only"
        else:
            block["verdict"] = "same_reading"
            if path_equal is None:
                block["reason"] = (
                    "the supplied reading carries no path digest, so only the byte axis "
                    "was compared"
                )
        return block
    block["available"] = True
    if block["files_delta"] not in (None, 0):
        block["verdict"] = "file_set_differs"
    elif block["bytes_delta"] not in (None, 0):
        block["verdict"] = "size_differs"
    else:
        block["verdict"] = "bytes_differ"
    return block


_CHAIN_ORDER_NOTE = (
    "no reading stamps when it was taken, so the order below is the order handed in "
    "(oldest first) and is the caller's claim, not a measured sequence"
)


def _chain_side(row, index, label, current=False):
    """One reading as the chain sees it: counts, digests, and whether it exists.

    Two vocabularies meet here for the same reason `_PRIOR_KEYS` exists: a saved
    reading says `files`/`records`, while the block this run builds says
    `files_read`/`records_parsed`. Reading only the saved names would leave every
    delta against the current run unmeasured - the pair a reader trusts most.
    """
    row = row or {}

    def first(*keys):
        for key in keys:
            if row.get(key) is not None:
                return row[key]
        return None

    return {
        "index": index,
        "label": label,
        "current": current,
        "present": bool(row),
        "files": first("files_read", "files"),
        "bytes": first("bytes", "bytes_read"),
        "records": first("records_parsed", "records"),
        "digest": first("digest", "reading_digest"),
        "content_digest": row.get("content_digest"),
        "manifest": row.get("manifest"),
        "manifest_total": row.get("manifest_total"),
        "manifest_truncated": bool(row.get("manifest_truncated")),
    }


_CHAIN_NAME_ROWS = 4
_CHAIN_NAME_ROOM = 54


def _display_width(text):
    """Columns a terminal gives this text: wide/fullwidth 2, everything else 1.

    A transcript name is a path, and a path can hold East Asian characters that
    take two columns each. Counting characters would call a 41-character name
    short while it occupies 81 columns and pushes the row past the 80 the rest
    of the screen keeps. Combining marks are counted 1, not 0 - that can only
    shorten a name a little earlier, never let a line overflow.
    """
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))


def _columns_kept(text, room, from_end=False):
    """The longest end or start of `text` that fits in `room` columns."""
    kept = []
    used = 0
    for ch in reversed(text) if from_end else text:
        width = _display_width(ch)
        if used + width > room:
            break
        kept.append(ch)
        used += width
    if from_end:
        kept.reverse()
    return "".join(kept)


def _fit_name(name, room=_CHAIN_NAME_ROOM):
    """Shorten one name for the screen, keeping both ends of it.

    A transcript path can be longer than a line, and the wrap helper cannot
    break a token without spaces. The end of a manifest name is the file name
    and the start is the directory, so the middle is what a reader can lose -
    and losing it is stated on a line of its own rather than left to look like
    the whole name. `room` is a count of display columns, so a name of wide
    characters is shortened when its columns - not its characters - overflow.
    """
    name = str(name)
    if _display_width(name) <= room:
        return name
    head = _columns_kept(name, max(8, room // 2 - 1))
    tail = _columns_kept(name, max(8, room - _display_width(head) - 1), from_end=True)
    return head + "\u2026" + tail

_CHAIN_NAMES_LIMIT = (
    "names are relative to the transcript root; content is compared under a name that stayed "
    "(the manifest's 16-hex sha256) and between a name that left and one that entered when their "
    "bytes are identical and the match is one-to-one, or when their first 4 KiB match (a rename "
    "that appended, one that shortened, or one rewritten past the prefix - the direction is read "
    "off the two sizes in the row); a leave beside an enter that no axis pairs is reported with "
    "its own reason: "
    "a rewrite inside the first 4 KiB, or a side under the 4 KiB prefix, where the head hash is "
    "the whole file so any change to it is total"
)


def _chain_renames(named, contents):
    """Pair a name that vanished with one that appeared carrying the same bytes.

    A rename arrives in a chain as one name leaving and another entering on the
    same step, which is exactly the shape a delete beside a create takes. The
    manifest already carries size and a content hash per name, so the pair can
    be forced when the bytes are identical and unique on both sides - the rule
    `_pair_moves` uses for a single pair of readings. Two names that share bytes
    are not paired (a guessed subject is worse than a counted one) and are
    counted as ambiguous instead.

    Only neighbouring readings are compared. A name that skipped a reading may
    have been renamed in the gap, and nothing here can see that step.
    """
    by_index = {side["index"]: side for side in named}
    order = sorted(by_index)
    renames = []
    ambiguous = 0
    unpaired = {
        "counts": {
            "left": 0,
            "entered": 0,
            "left_below_prefix": 0,
            "left_at_or_above": 0,
            "entered_below_prefix": 0,
            "entered_at_or_above": 0,
            "without_prefix_hash": 0,
            "steps": 0,
        },
        "pairs": [],
        "unnamed_counts": {
            "left": 0,
            "entered": 0,
            "left_below_prefix": 0,
            "left_at_or_above": 0,
            "entered_below_prefix": 0,
            "entered_at_or_above": 0,
            "without_prefix_hash": 0,
            "steps": 0,
        },
    }
    for position in range(len(order) - 1):
        before, later = order[position], order[position + 1]
        if later != before + 1:
            continue
        prior_names = {item[0] for item in (by_index[before]["manifest"] or []) if item}
        now_names = {item[0] for item in (by_index[later]["manifest"] or []) if item}
        # A name with no content hash cannot be matched, and dropping it here
        # keeps an unhashed file from blocking the pairs that are provable.
        gone = [name for name in sorted(prior_names - now_names)
                if contents[name][before][1] is not None]
        came = [name for name in sorted(now_names - prior_names)
                if contents[name][later][1] is not None]
        if not gone or not came:
            continue
        prior_index = {
            name: {
                "size": contents[name][before][0],
                "mtime": 0,
                "digest": contents[name][before][1],
                "head": contents[name][before][2],
            }
            for name in gone
        }
        now_index = {
            name: {
                "size": contents[name][later][0],
                "mtime": 0,
                "digest": contents[name][later][1],
                "head": contents[name][later][2],
            }
            for name in came
        }
        moved, left_added, left_removed, here, _grown = _pair_moves(
            came, gone, now_index, prior_index
        )
        ambiguous += here
        if left_added or left_removed:
            step_counts, step_pairs = _unpaired_notes(
                left_removed, left_added, prior_index, now_index
            )
            unpaired["counts"]["steps"] += 1
            for key, value in step_counts.items():
                if key == "steps":
                    continue
                unpaired["counts"][key] += value
            if step_pairs:
                for pair in step_pairs:
                    pair["step"] = later
                    unpaired["pairs"].append(pair)
            else:
                # Nothing here can say which name left with which, so these are
                # counted by side and printed as counts - never paired. The step
                # is counted too: a zero beside two departures contradicts itself.
                unpaired["unnamed_counts"]["steps"] += 1
                for key, value in step_counts.items():
                    if key == "steps":
                        continue
                    unpaired["unnamed_counts"][key] += value
        for pair in moved:
            row = {
                "from": pair["from"],
                "to": pair["to"],
                "step": later,
                "size": pair["size"],
                "size_before": pair["size_from"],
                "grown": bool(pair.get("grown")),
            }
            # An identical rename has no direction to name: only a pair the
            # head pass made carries a shape, and a row without one says so by
            # holding no key rather than by holding a zero.
            if pair.get("shape"):
                row["shape"] = pair["shape"]
            renames.append(row)
    return renames, ambiguous, unpaired


def _unpaired_text(pair):
    """One sentence for a leave beside an enter that no axis paired.

    The reason is the whole point of the row: a reader with an unexplained
    departure needs to know whether the axis was too narrow (a rewrite inside
    the prefix) or had nothing left to read (a file under it), because only the
    first case leaves room for the two names to have been one file.
    """
    gone = str(pair["from"])
    came = str(pair["to"])
    reason = pair.get("reason")
    if reason == "below_prefix":
        size_from = pair.get("size_from") or 0
        size_now = pair.get("size") or 0
        if size_from < HEAD_PREFIX_BYTES and size_now < HEAD_PREFIX_BYTES:
            # Naming one short side would imply the other still had an axis to
            # compare. When both are under the prefix, both heads are complete
            # files and the two readings are total on either end.
            return (
                f"both sides were under the 4 KiB prefix ({size_from:,} -> {size_now:,} bytes)"
                " -- each head hash is that file's whole content, so both were read in full "
                "and any difference is a total one; the two names are still not tied to one "
                "file, because a rewrite under a new name and a delete beside a create read "
                "the same"
            )
        if pair.get("short_side") == "to":
            line = (
                f"{came} entered at {pair['size']:,} bytes, under the 4 KiB prefix "
                f"({gone} was {pair['size_from']:,})"
            )
        else:
            line = (
                f"{gone} left at {pair['size_from']:,} bytes, under the 4 KiB prefix "
                f"({came} entered at {pair['size']:,})"
            )
        return (
            line + " -- its head hash is its whole content, so no byte of it survived "
            "to name this pair; a total rewrite and a delete beside a create read the same"
        )
    if reason == "prefix_differs":
        return (
            f"both sides are at least 4 KiB ({pair['size_from']:,} -> {pair['size']:,}) and "
            "their first 4 KiB differ -- a rename that rewrote the prefix, or a delete beside "
            "a create; nothing on these readings can tell which"
        )
    return (
        "one side carries no 4 KiB hash (a manifest taken before that axis existed), so this "
        "pairing was never tested"
    )


def _chain_names(sides):
    """Follow each file name across the readings, or refuse to name any.

    The pair rows answer "did the bytes move between 2 and 3". They cannot
    answer "which file", because a 2000-entry manifest has no place on one
    line. This walks the same readings by name and reports the step a name
    first and last appears on - the only part of a chain that a digest cannot
    carry.

    It refuses in four cases, each with its own sentence: a reading without a
    manifest (nothing to follow), a truncated manifest (a name could be missing
    from it and would then look like it left), a manifest whose length
    contradicts its own file count (a partial list dressed as a whole one), and
    fewer than two readings carrying names.

    The manifest also carries a content hash per file, so where a name stayed it
    can be compared with itself across readings without inventing an identity:
    the name is the identity. `edited_at` lists the step at which that file's
    bytes changed. A name whose hash is missing on either side of a step is
    counted in `content_unmeasured` and never called edited - an absent hash is
    not a hash that matched.

    Two names can also be one file: a name that vanishes on a step while another
    appears with the *same* bytes is a rename, and counting it as one departure
    plus one arrival reports one event twice. The pairing rule is the one the
    pair row already uses (`_pair_moves`): size and content hash must match and
    the match must be forced one-to-one. A guessed rename is worse than a
    counted one, so an ambiguous match is counted and named as ambiguous, and a
    pairing is only attempted between neighbouring readings that both carry a
    manifest - a name that skipped a reading could have moved anywhere in the
    gap.
    """
    block = {
        "available": False,
        "verdict": "not_named",
        "reason": None,
        "basis": "file name, relative to the transcript root",
        "limit": _CHAIN_NAMES_LIMIT,
        "files": [],
        "throughout": 0,
        "entered": 0,
        "left": 0,
        "blink": 0,
        "visit": 0,
        "changed": 0,
        "edited": 0,
        "content_unmeasured": 0,
        "renamed_total": 0,
        "renamed_grown_total": 0,
        "renamed_shortened_total": 0,
        "renamed_rewritten_total": 0,
        "renamed_ambiguous_total": 0,
        "unpaired_pairs": [],
        "unpaired_counts": {
            "left": 0,
            "entered": 0,
            "left_below_prefix": 0,
            "left_at_or_above": 0,
            "entered_below_prefix": 0,
            "entered_at_or_above": 0,
            "without_prefix_hash": 0,
            "steps": 0,
        },
        "renames": [],
        "readings_named": 0,
    }
    present = [side for side in sides if side["present"]]
    named = [side for side in present if side.get("manifest") is not None]
    block["readings_named"] = len(named)
    if len(present) < 2:
        block["reason"] = "fewer than two readings carry a reading, so no name can be followed"
        return block
    unnamed = [side["index"] for side in present if side.get("manifest") is None]
    if unnamed:
        block["reason"] = (
            f"reading(s) {', '.join(str(index) for index in unnamed)} carry no file manifest, "
            "so no name can be followed across this chain (pass --manifest when the reading "
            "is taken)"
        )
        return block
    truncated = [side["index"] for side in named if side.get("manifest_truncated")]
    if truncated:
        block["reason"] = (
            f"reading(s) {', '.join(str(index) for index in truncated)} hold a truncated "
            "manifest, so a name missing from it would look like it left"
        )
        return block
    for side in named:
        held = len(side["manifest"] or [])
        total = side.get("manifest_total")
        if total is None:
            block["reason"] = (
                f"reading {side['index']} does not say how many files it read (no file "
                "total), so its manifest cannot be shown to be the whole reading"
            )
            return block
        if total != held:
            block["reason"] = (
                f"reading {side['index']} says it read {total} file(s) but its manifest "
                f"holds {held}, so the list is not the whole reading"
            )
            return block
        if side.get("files") is not None and side["files"] != held:
            block["reason"] = (
                f"reading {side['index']} counts {side['files']} file(s) but its manifest "
                f"holds {held}, so the list is not the whole reading"
            )
            return block

    indices = [side["index"] for side in present]
    first_index, last_index = indices[0], indices[-1]
    seen = {}
    hashes = {}
    contents = {}
    for side in named:
        for item in side["manifest"] or []:
            if not item:
                continue
            name = item[0]
            seen.setdefault(name, set()).add(side["index"])
            digest = item[3] if len(item) > 3 else None
            digest = digest.strip() if isinstance(digest, str) and digest.strip() else None
            head = item[4] if len(item) > 4 else None
            head = head.strip() if isinstance(head, str) and head.strip() else None
            hashes.setdefault(name, {})[side["index"]] = digest
            contents.setdefault(name, {})[side["index"]] = (item[1], digest, head)

    rows = []
    for name, steps in sorted(seen.items()):
        ordered = sorted(steps)
        span = [index for index in indices if ordered[0] <= index <= ordered[-1]]
        gap = len(ordered) != len(span)
        after = [index for index in indices if index > ordered[0]]
        left_at = next((index for index in after if index not in steps), None)
        if gap:
            state = "blink"
        elif ordered[0] == first_index and ordered[-1] == last_index:
            state = "throughout"
        elif ordered[-1] == last_index:
            state = "entered"
        elif ordered[0] == first_index:
            state = "left"
        else:
            # Absent before its first sighting and after its last: seen only
            # inside the chain. `blink` means gone *and back*, so a name that
            # never came back is a different claim and counted apart.
            state = "visit"
        by_step = hashes.get(name) or {}
        edited_at = []
        unmeasured = False
        for position in range(len(ordered) - 1):
            before, later = ordered[position], ordered[position + 1]
            # Only neighbouring readings compare content: a name that was absent
            # in between is a return, and its bytes on either side of the gap say
            # nothing about the step it came back on.
            if later != before + 1:
                continue
            was, now = by_step.get(before), by_step.get(later)
            if not was or not now:
                unmeasured = True
            elif was != now:
                edited_at.append(later)
        rows.append(
            {
                "name": name,
                "state": state,
                "steps": ordered,
                "absent": [index for index in indices if index not in steps],
                "entered_at": ordered[0] if ordered[0] != first_index else None,
                "left_at": left_at if state in {"left", "blink", "visit"} else None,
                "edited_at": edited_at,
                "content_unmeasured": unmeasured,
                "renamed_to": None,
                "renamed_from": None,
            }
        )
    block["available"] = True
    block["files"] = rows
    block["throughout"] = sum(1 for row in rows if row["state"] == "throughout")
    block["entered"] = sum(1 for row in rows if row["state"] == "entered")
    block["left"] = sum(1 for row in rows if row["state"] == "left")
    block["blink"] = sum(1 for row in rows if row["state"] == "blink")
    block["visit"] = sum(1 for row in rows if row["state"] == "visit")
    block["changed"] = (
        block["entered"] + block["left"] + block["blink"] + block["visit"]
    )
    block["edited"] = sum(1 for row in rows if row["edited_at"])
    block["content_unmeasured"] = sum(1 for row in rows if row["content_unmeasured"])
    renames, ambiguous_renames, unpaired = _chain_renames(named, contents)
    by_name = {row["name"]: row for row in rows}
    for pair in renames:
        if pair["from"] in by_name:
            by_name[pair["from"]]["renamed_to"] = pair["to"]
        if pair["to"] in by_name:
            by_name[pair["to"]]["renamed_from"] = pair["from"]
    block["renames"] = renames
    block["renamed_total"] = len(renames)
    block["renamed_grown_total"] = sum(1 for pair in renames if pair.get("grown"))
    block["renamed_shortened_total"] = sum(
        1 for pair in renames if pair.get("shape") == "shortened"
    )
    block["renamed_rewritten_total"] = sum(
        1 for pair in renames if pair.get("shape") == "rewritten"
    )
    block["renamed_ambiguous_total"] = ambiguous_renames
    block["unpaired_pairs"] = unpaired["pairs"]
    block["unpaired_counts"] = unpaired["counts"]
    block["unpaired_unnamed"] = unpaired["unnamed_counts"]
    if block["changed"]:
        block["verdict"] = "names_changed"
    elif block["edited"]:
        # The name set held, but bytes under it did not: calling that
        # `names_stable` would print an all-clear beside a pair that says
        # otherwise on the same screen.
        block["verdict"] = "names_held_content_moved"
    else:
        block["verdict"] = "names_stable"
    return block


def _chain_pair(now, prior):
    """Classify two neighbouring readings with the same rule a single pair gets.

    A pair needs a byte axis on *both* sides. `_compare_readings` refuses a prior
    without one, but a new reading with no content digest would otherwise fall
    through to a size comparison and read as a change; in a chain that would be
    a step invented at the position that has the least to say.
    """
    for side, name in ((now, "the later reading"), (prior, "the earlier reading")):
        if not side.get("content_digest"):
            return {
                "available": False,
                "verdict": "not_comparable",
                "content_equal": None,
                "files_delta": None,
                "bytes_delta": None,
                "records_delta": None,
                "reason": (
                    f"{name} of the pair carries no content_digest, so there is no byte axis "
                    "on that side"
                ),
            }
    return _compare_readings(
        {
            "available": True,
            "files_read": now["files"],
            "bytes": now["bytes"],
            "records_parsed": now["records"],
            "digest": now["digest"],
            "content_digest": now["content_digest"],
        },
        prior,
    )


def reading_chain(priors, current):
    """Walk a sequence of readings, classifying each neighbouring pair.

    A pair verdict says what changed between two readings. It cannot say *which*
    of a sequence of readings is the one that moved, and it silently drops a
    reading in the middle that carries no byte axis. This block answers both by
    walking the supplied readings in the order handed in:

    * one row per neighbouring pair, classified by `_compare_readings`, so the
      words are the ones the single-pair comparison already prints;
    * `verdict` in one word: `no_byte_moved` (every pair's content digest
      matched), `bytes_moved` (at least one did not), or `hole` (some reading
      could not be compared, so the chain is not a chain across it). A hole is
      named by position rather than skipped, because a three-reading chain that
      quietly compares as two is a wrong statement about which step moved;
    * `repeated_pairs` - positions whose content digests are equal while a pair
      between them differs. That is either a change that was undone or two
      trees that happen to hold the same bytes; the readings cannot separate
      those, so the count carries no cause. A pair whose counts contradict its
      equal digest is *not* counted as a return - it goes to `contradictions`.

    Nothing about the ordering is measured: a reading holds no timestamp, so the
    sequence is the caller's claim and `order_note` says so in every payload.
    """
    priors = list(priors or [])
    block = {
        "available": False,
        "verdict": "not_a_chain",
        "reason": None,
        "order": "as_given",
        "order_note": _CHAIN_ORDER_NOTE,
        "readings": [],
        "pairs": [],
        "changed_pairs": 0,
        "hole_pairs": 0,
        "repeated_pairs": [],
        "repeated_total": 0,
        "contradiction_total": 0,
    }
    sides = [_chain_side(row, index + 1, str(index + 1)) for index, row in enumerate(priors)]
    sides.append(
        _chain_side(current, len(priors) + 1, str(len(priors) + 1), current=True)
    )
    block["readings"] = sides
    block["names"] = _chain_names(sides)
    if len(priors) < 2:
        block["reason"] = (
            "fewer than two prior readings were handed in, so there is no chain to walk: "
            "one prior reading is the pair comparison above"
        )
        return block
    block["available"] = True
    missing = [side["index"] for side in sides if not side["present"]]
    blind = [
        side["index"]
        for side in sides
        if side["present"] and not side.get("content_digest")
    ]
    for position in range(len(sides) - 1):
        left, right = sides[position], sides[position + 1]
        if not left["present"] or not right["present"]:
            block["pairs"].append(
                {
                    "from": left["index"],
                    "to": right["index"],
                    "verdict": "not_comparable",
                    "available": False,
                    "same_bytes": None,
                    "files_delta": None,
                    "bytes_delta": None,
                    "records_delta": None,
                    "reason": "this position holds no reading",
                }
            )
            continue
        pair = _chain_pair(right, left)
        block["pairs"].append(
            {
                "from": left["index"],
                "to": right["index"],
                "verdict": pair["verdict"],
                "available": bool(pair.get("available")),
                "same_bytes": pair.get("content_equal"),
                "files_delta": pair.get("files_delta"),
                "bytes_delta": pair.get("bytes_delta"),
                "records_delta": pair.get("records_delta"),
                "reason": pair.get("reason"),
            }
        )
    block["changed_pairs"] = sum(1 for pair in block["pairs"] if pair["same_bytes"] is False)
    block["hole_pairs"] = sum(1 for pair in block["pairs"] if not pair["available"])
    for i, left in enumerate(sides):
        for right in sides[i + 2 :]:
            if not left["present"] or not right["present"]:
                continue
            if not left.get("content_digest") or not right.get("content_digest"):
                continue
            if left["content_digest"] != right["content_digest"]:
                continue
            counts_differ = any(
                left.get(name) is not None
                and right.get(name) is not None
                and left[name] != right[name]
                for name in ("files", "records")
            )
            if counts_differ:
                block["contradiction_total"] += 1
                continue
            block["repeated_pairs"].append([left["index"], right["index"]])
    block["repeated_total"] = len(block["repeated_pairs"])
    if missing:
        block["verdict"] = "hole"
        block["reason"] = (
            f"position {', '.join(str(index) for index in missing)} of the sequence holds no "
            "reading, so the pairs on either side of it were not compared"
        )
    elif blind:
        block["verdict"] = "hole"
        block["reason"] = (
            f"position {', '.join(str(index) for index in blind)} carries no content_digest, "
            "so the pairs on both sides of it have no byte axis to compare"
        )
    elif block["changed_pairs"]:
        block["verdict"] = "bytes_moved"
    else:
        block["verdict"] = "no_byte_moved"
    return block


_CHAIN_VERDICT_TEXT = {
    "no_byte_moved": "every neighbouring pair holds the same bytes -- no edit along the chain",
    "bytes_moved": "at least one neighbouring pair holds different bytes",
    "hole": "the chain is not connected across every position, so it says nothing about a step",
    "not_a_chain": "fewer than two prior readings, so nothing was walked",
}


def _chain_lines(chain, width=80):
    """Render the chain, or a sentence saying why there is none."""
    if not chain:
        return []
    lines = []

    def wrap(head, text):
        if len(head + text) <= width:
            lines.append(head + text)
            return
        current = head
        pad = " " * len(head)
        for word in text.split():
            if current.strip() and len(current) + 1 + len(word) > width:
                lines.append(current.rstrip())
                current = pad + word
            else:
                current += (" " if current.strip() else "") + word
        lines.append(current.rstrip())

    if not chain.get("available"):
        wrap("    chain        ", "not measured -- " + (chain.get("reason") or "no chain"))
        return lines
    current_index = next(
        (side["index"] for side in chain["readings"] if side.get("current")), None
    )
    header = (
        f"{len(chain['readings'])} reading(s) walked oldest first, "
        f"{len(chain['pairs'])} neighbouring pair(s)"
    )
    if current_index is not None:
        header += f" -- reading {current_index} is this run"
    wrap("    chain        ", header)
    wrap("    order        ", chain["order_note"])
    for pair in chain["pairs"]:
        left = chain["readings"][pair["from"] - 1]["label"]
        right = chain["readings"][pair["to"] - 1]["label"]
        if pair["available"]:
            deltas = ", ".join(
                f"{name} {'n/a' if pair[key] is None else f'{pair[key]:+d}'}"
                for name, key in (
                    ("files", "files_delta"),
                    ("bytes", "bytes_delta"),
                    ("records", "records_delta"),
                )
            )
            text = f"{pair['verdict']} ({deltas})"
        else:
            text = f"not compared -- {pair.get('reason') or 'no byte axis'}"
        wrap(f"    {left} -> {right}", "  " + text)
    verdict = chain["verdict"]
    summary = (
        f"{verdict} -- {_CHAIN_VERDICT_TEXT.get(verdict, '')}; "
        f"{chain['changed_pairs']} of {len(chain['pairs'])} pair(s) moved bytes"
    )
    if chain["hole_pairs"]:
        summary += f", {chain['hole_pairs']} not compared"
    if chain["reason"]:
        summary += f" -- {chain['reason']}"
    wrap("    chain verdict", " " + summary)
    if chain["repeated_total"]:
        spots = ", ".join(f"{left} and {right}" for left, right in chain["repeated_pairs"])
        wrap(
            "    returned     ",
            f"reading(s) {spots} hold bytes already seen, with a different pair in between "
            "-- an edit that was undone or another tree with the same bytes; the readings "
            "cannot say which",
        )
    if chain["contradiction_total"]:
        wrap(
            "    unpaired     ",
            f"{chain['contradiction_total']} pair(s) of readings hold the same content digest "
            "but a different count, so they are not counted as a return",
        )
    names = chain.get("names") or {}
    if names.get("available"):
        summary = (
            f"{len(names['files'])} file name(s) across {names['readings_named']} reading(s): "
            f"{names['throughout']} in every reading, {names['entered']} entered, "
            f"{names['left']} left, {names['blink']} blinked"
        )
        if names.get("visit"):
            summary += f", {names['visit']} seen only inside the chain"
        if names.get("edited"):
            summary += f", {names['edited']} edited in place"
        if names.get("content_unmeasured"):
            summary += f", {names['content_unmeasured']} with no content hash"
        wrap("    names        ", summary)
        if names.get("renamed_total"):
            for pair in names["renames"][: _CHAIN_NAME_ROWS]:
                shape = pair.get("shape")
                if shape == "appended":
                    detail = (
                        f"same first 4 KiB, bytes grew {pair['size_before']:,} -> "
                        f"{pair['size']:,} -- one file renamed and appended to"
                    )
                elif shape == "shortened":
                    detail = (
                        f"same first 4 KiB, bytes fell {pair['size_before']:,} -> "
                        f"{pair['size']:,} -- one file renamed and shortened"
                    )
                elif shape == "rewritten":
                    detail = (
                        f"same first 4 KiB, {pair['size']:,} bytes on both sides and "
                        "different content -- one file renamed and rewritten past "
                        "the prefix"
                    )
                else:
                    detail = "same size and content hash -- the name that left and the one that entered are this one file"
                wrap(
                    "    renamed      ",
                    f" {_fit_name(pair['from'], 24)} -> {_fit_name(pair['to'], 24)} on reading "
                    f"{pair['step']}, {detail}",
                )
        if names.get("renamed_ambiguous_total"):
            wrap(
                "    renamed      ",
                f"{names['renamed_ambiguous_total']} name(s) left while another entered with the "
                "same bytes on one step, but the match is not one-to-one, so no rename is named",
            )
        for pair in (names.get("unpaired_pairs") or [])[: _CHAIN_NAME_ROWS]:
            wrap(
                "    unpaired     ",
                f" {_fit_name(pair['from'], 24)} -> {_fit_name(pair['to'], 24)} on reading "
                f"{pair['step']}, {_unpaired_text(pair)}",
            )
        unnamed = names.get("unpaired_unnamed") or {}
        if unnamed.get("left") or unnamed.get("entered"):
            wrap(
                "    unpaired     ",
                f"{unnamed['left']} name(s) left and {unnamed['entered']} entered on "
                f"{unnamed['steps']} step(s) without a one-to-one candidate: "
                f"{unnamed['left_below_prefix']} of the leaving and "
                f"{unnamed['entered_below_prefix']} of the entering were under the 4 KiB prefix, "
                f"{unnamed['left_at_or_above']} and {unnamed['entered_at_or_above']} at or above "
                f"it, {unnamed['without_prefix_hash']} had no prefix hash to test",
            )
        changed = [
            item
            for item in names["files"]
            if item["state"] != "throughout" or item.get("edited_at")
        ]
        shortened = 0
        for item in changed[: _CHAIN_NAME_ROWS]:
            shown = _fit_name(item["name"])
            if shown != item["name"]:
                shortened += 1
            edits = item.get("edited_at") or []
            tail = ""
            if edits:
                where = (
                    f"reading {edits[0]}"
                    if len(edits) == 1
                    else "readings " + ", ".join(str(i) for i in edits)
                )
                tail = f", bytes changed on {where}"
            label = item["state"]
            if item["state"] == "entered":
                if item["entered_at"] == item["steps"][-1]:
                    text = f"{shown} -- entered on reading {item['entered_at']}, the last reading"
                else:
                    text = (
                        f"{shown} -- entered on reading {item['entered_at']}, "
                        f"held to reading {item['steps'][-1]}"
                    )
                if item.get("renamed_from"):
                    # Without this the row reads as an arrival beside the
                    # `left` row's departure, which is the one reading the
                    # renamed line above already refused.
                    text += f", renamed from {_fit_name(item['renamed_from'])}"
            elif item["state"] == "left":
                text = (
                    f"{shown} -- last on reading {item['steps'][-1]}, "
                    f"absent on reading {item['left_at']}"
                )
                if item.get("renamed_to"):
                    text += f", so this file is now named {_fit_name(item['renamed_to'])}"
            elif item["state"] in {"blink", "visit"}:
                # Name every position the name was missing from, not only the
                # holes between its first and last sighting: a name absent at
                # the ends was printing `absent on ` with nothing after it.
                absent = item.get("absent") or []
                seen = ", ".join(str(i) for i in item["steps"])
                if absents_text := ", ".join(str(i) for i in absent):
                    lead = "on" if item["state"] == "blink" else "only on"
                    text = (
                        f"{shown} -- {lead} reading(s) {seen}, "
                        f"absent on {absents_text}"
                    )
                else:
                    text = f"{shown} -- on reading(s) {seen}"
            else:
                # The name held and only its bytes moved, so the step is the
                # whole statement: saying "in every reading" alone would be an
                # all-clear beside a pair that found different bytes.
                label = "edited"
                text = (
                    f"{shown} -- same name on reading(s) "
                    f"{', '.join(str(i) for i in item['steps'])}"
                )
            wrap(f"    {label:<13}", " " + text + tail)
        hidden = len(changed) - _CHAIN_NAME_ROWS
        if hidden > 0:
            wrap("    ", f" +{hidden} more name(s) changed; the full list is in --json")
        if shortened:
            wrap(
                "    names full   ",
                f"{shortened} name(s) shortened to fit; the full name is in --json",
            )
        wrap("    names limit  ", names["limit"])
    elif names:
        wrap("    names        ", "not named -- " + (names.get("reason") or "no name to follow"))
    return lines


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_COMPARE_TEXT = {
    "same_reading": "same names, same bytes, same mtime -- nothing moved",
    "metadata_only": "no byte moved; only (name, size, mtime) did -- a touch, not an edit",
    "bytes_differ": "same file count and same byte total, different bytes",
    "size_differs": "same file count, a different byte total",
    "file_set_differs": "a different number of files",
}


def _compare_lines(block, width=80):
    """Render the comparison, or a sentence saying it did not happen."""
    if not block:
        return []
    lines = []

    def emit(label, text):
        head = " " * 17 + f"{label:<8}"
        # The screen contract is 80 columns, and a name can hold wide
        # characters that take two each, so the fit test and the wrap below
        # measure columns rather than characters.
        if _display_width(head + text) <= width:
            lines.append(head + text)
            return
        current = head
        for word in text.split():
            if current.strip() and _display_width(current) + 1 + _display_width(word) > width:
                lines.append(current.rstrip())
                current = " " * 26 + word
            else:
                current += (" " if current.strip() else "") + word
        lines.append(current.rstrip())

    if not block.get("available"):
        emit("compare", "not measured -- " + block["reason"])
        return lines
    prior = block["prior"]
    size = prior.get("bytes")
    size_text = ""
    if isinstance(size, int):
        if size >= 1024 ** 3:
            size_text = f", {size / (1024 ** 3):.2f} GiB"
        else:
            size_text = f", {size / (1024 ** 2):.1f} MiB"
    emit(
        "prior",
        f"{prior.get('files')} file(s), {prior.get('records')} record(s)" + size_text,
    )
    change = []
    for label, key in (("files", "files_delta"), ("bytes", "bytes_delta"), ("records", "records_delta")):
        value = block.get(key)
        change.append(f"{label} {'n/a' if value is None else f'{value:+d}'}")
    emit("change", ", ".join(change) + " (this run minus the supplied one)")
    verdict = block["verdict"]
    emit("verdict", f"{verdict} -- {_COMPARE_TEXT.get(verdict, '')}")
    if block.get("reason"):
        emit("", block["reason"])
    attribution = block.get("attribution") or {}
    if not attribution.get("available"):
        emit("named", "not measured -- " + (attribution.get("reason") or "no manifest"))
        return lines
    parts = []
    # The chain block has shortened a name that cannot fit since 0.53; this
    # row printed them whole, so the same reader got one 105-column line on
    # an 80-column screen. One helper serves both screens and a `names full`
    # row states the cut, exactly as the chain does.
    shortened = 0

    def fit(name, room=_CHAIN_NAME_ROOM):
        nonlocal shortened
        shown = _fit_name(name, room)
        if shown != str(name):
            shortened += 1
        return shown

    if attribution.get("moved_total"):
        rows = attribution.get("moved") or []
        total = attribution["moved_total"]

        def _move(row):
            shape = row.get("shape")
            pair = f"{fit(row['from'], 24)} -> {fit(row['to'], 24)}"
            if shape == "appended":
                return f"{pair} (appended, {row['size_from']:,} -> {row['size']:,} bytes)"
            if shape == "shortened":
                return f"{pair} (shortened, {row['size_from']:,} -> {row['size']:,} bytes)"
            if shape == "rewritten":
                return (
                    f"{pair} (rewritten past the 4 KiB "
                    f"prefix, {row['size']:,} bytes on both sides)"
                )
            return pair

        shown = ", ".join(_move(row) for row in rows)
        more = f" (+{total - len(rows)} more)" if total > len(rows) else ""
        parts.append(f"moved {total}: {shown}{more}")
    for key, label in (
        ("mtime_only", "touched"),
        ("content_changed", "edited"),
        ("added", "added"),
        ("removed", "removed"),
    ):
        total = attribution.get(f"{key}_total") or 0
        if not total:
            continue
        names = attribution.get(key) or []
        shown = ", ".join(fit(name) for name in names)
        more = f" (+{total - len(names)} more)" if total > len(names) else ""
        parts.append(f"{label} {total}: {shown}{more}")
    emit("named", "; ".join(parts) if parts else "no file in the shared manifest moved")
    if shortened:
        emit("names full", f"{shortened} name(s) shortened to fit; the full name is in --json")

    ambiguous = attribution.get("moved_ambiguous_total") or 0
    if ambiguous:
        emit(
            "unpaired",
            f"{ambiguous} file(s) share content with a missing name but cannot be paired "
            "one-to-one, so they stay counted as added and removed",
        )
    return lines


def _witness_axis(billed_days, record_sum, floor, tol, unmeasured=()):
    """Does the corpus still hold the records the receipt summed?

    The aggregate ratio in `_quiet_meter_check` divides the receipt's day table
    by whatever records survive in the transcripts. That division is only a
    meter disagreement when both sides read the same records. This axis states,
    per billed day, which of the three cases the corpus is in:

    * `exact` - the receipt's day total equals the sum of the usage records the
      corpus holds for that day, so the evidence for that day is present and
      the two stores agree on it;
    * `remnant` - the corpus holds some records and less than the receipt, so
      the day's evidence is incomplete and the difference cannot be read as a
      meter factor;
    * `absent` - the corpus holds no record for the day at all: the receipt
      states a number and nothing on this machine can check it.

    A fourth state, `over`, covers the opposite direction - the corpus holds
    more than the receipt - which is a genuine disagreement and is never folded
    into the evidence holes. `checked_share` is the share of the receipt's
    tokens that sits on exact days, so a total ratio can be read against how
    much of the bill was checkable in the first place.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "days": {
            "exact": 0,
            "remnant": 0,
            "absent": 0,
            "over": 0,
            "unmeasured": 0,
        },
        "tokens": {"exact": 0, "remnant": 0, "absent": 0, "over": 0},
        # Days the floor keeps out of this axis. They are not evidence holes -
        # they are simply too small to weigh - but leaving them uncounted made
        # `receipt_total` a different number from the bill printed above it.
        "min_tokens": floor,
        "days_below_floor": 0,
        "tokens_below_floor": 0,
        "receipt_total": 0,
        "record_sum_total": 0,
        "residual_tokens": 0,
        "unwitnessed_tokens": 0,
        "checked_share": None,
        "worst_day": None,
        "worst_day_ratio": None,
        "reason": None,
    }
    # Deliberately not limited to the window where both stores reach: a day the
    # receipt bills and the corpus never reaches is the absent case, and the
    # intersection would drop exactly those days.
    rows, receipt_total = _witness_rows(
        billed_days, record_sum, floor, tol, unmeasured
    )
    below = [
        int(tokens)
        for tokens in (billed_days or {}).values()
        if tokens and int(tokens) < floor
    ]
    block["days_below_floor"] = len(below)
    block["tokens_below_floor"] = sum(below)
    if not rows:
        block["reason"] = (
            f"no billed day reaches the {floor:,}-token floor, so no day's evidence can be "
            "weighed"
        )
        return block
    block["receipt_total"] = receipt_total
    for row in rows:
        state = row["state"]
        billed = row["receipt"]
        block["days"][state] += 1
        if state in block["tokens"]:
            block["tokens"][state] += billed
        block["record_sum_total"] += row["record_sum"]
    block["available"] = True

    remnant = [row for row in rows if row["state"] == "remnant"]
    block["residual_tokens"] = sum(row["receipt"] - row["record_sum"] for row in remnant)
    block["unwitnessed_tokens"] = block["tokens"]["remnant"] + block["tokens"]["absent"]
    if block["receipt_total"]:
        block["checked_share"] = round(block["tokens"]["exact"] / block["receipt_total"], 4)
    if remnant:
        worst = max(remnant, key=lambda row: row["receipt"])
        # Billed days arrive keyed by `date` from the receipt's own table; a date
        # object reached the JSON writer once already, so the label is stringified
        # here and nowhere else.
        day = worst["day"]
        block["worst_day"] = day if isinstance(day, str) else day.isoformat()
        block["worst_day_ratio"] = round(worst["receipt"] / worst["record_sum"], 4)
    if block["days"]["over"]:
        block["verdict"] = "corpus_heavier_on_a_witnessed_day"
    elif block["days"]["exact"] == len(rows):
        block["verdict"] = "every_day_exact"
    elif block["days"]["exact"] and not block["days"]["unmeasured"]:
        block["verdict"] = "exact_where_evidence_survives"
    else:
        block["verdict"] = "no_exact_day"
    return block


def _median(values):
    """Middle value of a non-empty list of numbers (callers here never pass none)."""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _record_presence_axis(witness_rows, billed_messages, records_by_day, tol):
    """Is a short day short of records, or short of tokens inside its records?

    The witness axis says how much of a day's bill its records hold. It cannot
    say which of two very different things produced the difference:

    * the corpus holds the day's records and each covers fewer tokens than the
      bill - a counting difference between the two stores;
    * the corpus holds only some of the day's records, each an ordinary one -
      whole records are absent.

    The receipt states its own message count per day, so both sides give a rate:
    usage records held per billed message. Days whose token totals agree exactly
    are the calibration - there the two stores are reading the same records, so
    whatever rate they produce is the rate this corpus and this message table
    produce for the same work. A short day below every rate an exact day
    produces is missing records; one inside that range is not.

    Message counts are not API calls (the receipt counts more than one message
    per record), so the absolute rate is not 1 and is never read as a share. A
    day with no message count is counted, never divided by zero.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "exact_days": 0,
        "short_days": 0,
        "absent_days": 0,
        "exact_rate": None,
        "exact_low": None,
        "exact_high": None,
        "short_rate": None,
        "short_low": None,
        "short_high": None,
        "days_without_message_count": 0,
        "tolerance": tol,
        "reason": None,
    }
    messages = billed_messages or {}
    records = records_by_day or {}
    exact, short, absent, unrated = [], [], 0, []
    for row in witness_rows or []:
        state = row.get("state")
        if state == "absent":
            absent += 1
            continue
        if state not in ("exact", "remnant"):
            continue
        day = row.get("day")
        count = messages.get(day)
        if not count:
            # A day with no message count has no denominator. Treating the
            # missing count as zero would print a rate of zero records per
            # message, which is a claim where there is no measurement.
            unrated.append(day)
            continue
        present = int(records.get(day, 0) or 0)
        rate = present / int(count)
        (exact if state == "exact" else short).append(rate)
    block["absent_days"] = absent
    block["days_without_message_count"] = len(unrated)
    block["exact_days"] = len(exact)
    block["short_days"] = len(short)
    if not exact:
        block["reason"] = (
            "no billed day both holds records and states a message count, so the rate the "
            "corpus produces for an agreeing day is not measured"
        )
        return block
    block["exact_rate"] = round(_median(exact), 4)
    block["exact_low"] = round(min(exact), 4)
    block["exact_high"] = round(max(exact), 4)
    if not short:
        if unrated:
            block["reason"] = (
                f"{len(unrated)} day(s) hold records while the receipt bills more than they "
                "hold, and state no message count, so no short day can be rated"
            )
            return block
        block["available"] = True
        block["verdict"] = "no_short_day"
        block["reason"] = (
            "every billed day that holds records agrees with the receipt, so no short day's "
            "record count is left to weigh"
        )
        return block
    block["short_rate"] = round(_median(short), 4)
    block["short_low"] = round(min(short), 4)
    block["short_high"] = round(max(short), 4)
    block["available"] = True
    if block["short_rate"] < block["exact_low"]:
        block["verdict"] = "records_absent"
    elif block["short_rate"] >= block["exact_low"]:
        block["verdict"] = "records_present"
    else:
        block["verdict"] = "not_measured"
    return block


def _evidence_block():
    """Defaults for the meter check's evidence split (see `_evidence_split`)."""
    return {
        "available": False,
        "verdict": "not_measured",
        "days_compared": 0,
        "exact_days": 0,
        "exact_receipt": 0,
        "exact_written": 0,
        "exact_ratio": None,
        "short_days": 0,
        "short_receipt": 0,
        "short_written": 0,
        "short_gap": 0,
        "over_days": 0,
        "unmeasured_days": 0,
        "gap_is_the_witness_residual": False,
    }


def _evidence_split(rows, deciding, billed_days, written, witness):
    """How much of the aggregate ratio is measured against complete records?

    `receipt / as written` divides the whole bill by the records that survive,
    so on a corpus with holes it is the bill over evidence rather than a factor
    between two meters. The witness axis already decides, day by day, whether a
    billed day holds the records the receipt summed; this reuses those verdicts
    instead of re-deciding them with a second copy of the tolerance rule, and
    keeps the complete days' ratio apart from the gap the short days carry.

    The gap a short day carries is the same quantity the witness axis counts as
    missing - but only when the two read the same days: the witness rows are
    deliberately not window-limited and this split is, so the day sets are
    compared rather than the totals alone.
    """
    block = _evidence_block()
    state = {row["day"]: row["state"] for row in rows}
    short_days = set()
    for day in deciding:
        verdict = state.get(day, "unmeasured")
        billed = int(billed_days.get(day) or 0)
        held = int((written or {}).get(day, 0) or 0)
        if verdict == "exact":
            block["exact_days"] += 1
            block["exact_receipt"] += billed
            block["exact_written"] += held
        elif verdict == "remnant":
            block["short_days"] += 1
            block["short_receipt"] += billed
            block["short_written"] += held
            short_days.add(day)
        elif verdict == "over":
            block["over_days"] += 1
        else:
            block["unmeasured_days"] += 1
    block["available"] = True
    block["days_compared"] = len(deciding)
    block["short_gap"] = block["short_receipt"] - block["short_written"]
    if block["exact_written"]:
        block["exact_ratio"] = round(block["exact_receipt"] / block["exact_written"], 4)
    witness_days = {
        row["day"] for row in rows if row.get("state") == "remnant"
    }
    witness = witness or {}
    block["gap_is_the_witness_residual"] = bool(
        witness.get("available")
        and witness_days == short_days
        and witness.get("residual_tokens") == block["short_gap"]
    )
    if not block["short_days"]:
        block["verdict"] = "no_short_day"
    elif block["exact_days"]:
        block["verdict"] = "mixed"
    else:
        block["verdict"] = "no_exact_day"
    return block


_BASIS_WORD = {
    "record_sum": "the record sum",
    "deduped": "the deduped figure",
    "both_figures": "both transcript figures",
}


def _basis_phrase(block, key):
    """The divisor a row uses, named, or an empty string when the payload omits it.

    The meter block prints two transcript figures. A row that divides by one of
    them says which, because on a real receipt a per-day agreement count and a
    per-day "exact" count taken against different figures sit on adjacent lines
    and read as a contradiction until each names its own divisor.
    """
    word = _BASIS_WORD.get((block or {}).get(key) or "")
    return f"against {word}: " if word else ""


def _evidence_line(block):
    """The meter check's evidence split as one line, or None when it says nothing.

    Silent when no deciding day is short: then the aggregate divides by a
    complete record set and there is nothing between it and the two meters. The
    short-day gap is printed once on the screen - the witness line three lines
    below already carries it - so this line points at that figure instead of
    repeating it, and prints its own number only when the day sets differ.
    """
    evidence = (block or {}).get("evidence") or {}
    if not evidence.get("available") or not evidence.get("short_days"):
        return None
    total = evidence["days_compared"]
    if evidence["exact_days"]:
        head = (
            f"    evidence     {evidence['exact_days']} of {total} day(s) match the record sum "
            f"exactly, and on those the ratio is {evidence['exact_ratio']:.2f}x | the "
            f"{evidence['short_days']} short day(s) carry the gap"
        )
    else:
        head = (
            f"    evidence     no day among the {total} holds the records the receipt bills, so "
            f"the ratio above divides the whole bill by an incomplete corpus | the "
            f"{evidence['short_days']} short day(s) carry the gap"
        )
    witness_available = bool((block.get("witness") or {}).get("available"))
    if evidence.get("gap_is_the_witness_residual"):
        tail = "; the amount they are short by is the missing amount the witness line counts"
    elif witness_available:
        tail = (
            f"; they are short by {_fmt(evidence['short_gap'])} token(s), which is not the "
            "amount the witness line counts"
        )
    else:
        tail = f"; they are short by {_fmt(evidence['short_gap'])} token(s)"
    return head + tail


def _per_message_axis(days, billed_days, billed_messages, transcript_days, scan, tol):
    """Which side of the meter check's factor is a count and which is a size?

    The meter check prints receipt / deduped. Two totals that differ by a factor
    can differ because one store counts more messages, because each message
    carries more tokens, or both - and the factor alone cannot say which. Both
    stores state a message count, so each side's tokens are divided by its own
    count and the two rates are printed beside the factors they multiply out to.

    A day only votes when the receipt states a positive message count for it AND
    the scan can count its distinct messages. A day missing either denominator is
    left out of both sides and counted, because dividing the whole bill by the
    counted days' messages would invent a rate nobody wrote.
    """
    by_day = (scan or {}).get("days") or {}
    block = {
        "available": False,
        "verdict": "not_measured",
        "days_decomposed": 0,
        "days_deciding": len(days),
        "days_without_message_count": 0,
        "days_uncounted_by_transcripts": 0,
        "receipt_tokens": 0,
        "transcript_tokens": 0,
        "receipt_messages": 0,
        "transcript_messages": 0,
        "ratio_messages": None,
        "ratio_tokens": None,
        "ratio_together": None,
        "ratio_tokens_per_message": None,
        "receipt_tokens_per_message": None,
        "transcript_tokens_per_message": None,
        "tolerance": tol,
        "reason": None,
    }
    for day in days:
        count = int((billed_messages or {}).get(day) or 0)
        if count <= 0:
            # "no count stated" and "counted none" both arrive as 0 here; either
            # way the day cannot supply a denominator.
            block["days_without_message_count"] += 1
            continue
        entry = by_day.get(day)
        if not isinstance(entry, dict):
            entry = by_day.get(str(day))
        corpus_messages = entry.get("messages") if isinstance(entry, dict) else None
        if (
            isinstance(corpus_messages, bool)
            or not isinstance(corpus_messages, int)
            or corpus_messages <= 0
        ):
            block["days_uncounted_by_transcripts"] += 1
            continue
        block["days_decomposed"] += 1
        block["receipt_tokens"] += int((billed_days or {}).get(day) or 0)
        block["transcript_tokens"] += int((transcript_days or {}).get(day) or 0)
        block["receipt_messages"] += count
        block["transcript_messages"] += corpus_messages
    if not block["days_decomposed"]:
        block["reason"] = (
            "no day both states a positive message count and holds a countable message "
            "in the transcripts, so the factor cannot be split"
        )
        return block
    if not block["receipt_tokens"] or not block["transcript_tokens"]:
        block["reason"] = "one side of the division is zero, so no rate is printed"
        return block
    block["available"] = True
    block["receipt_tokens_per_message"] = round(
        block["receipt_tokens"] / block["receipt_messages"], 1
    )
    block["transcript_tokens_per_message"] = round(
        block["transcript_tokens"] / block["transcript_messages"], 1
    )
    block["ratio_messages"] = round(
        block["receipt_messages"] / block["transcript_messages"], 4
    )
    block["ratio_tokens"] = round(
        block["receipt_tokens"] / block["transcript_tokens"], 4
    )
    block["ratio_tokens_per_message"] = round(
        (block["receipt_tokens"] / block["receipt_messages"])
        / (block["transcript_tokens"] / block["transcript_messages"]),
        4,
    )
    # The product of the two factors IS the token factor on these days; printed
    # from the unrounded value so the three figures on the row multiply out.
    block["ratio_together"] = round(block["ratio_tokens"], 2)
    counts_differ = abs(block["ratio_messages"] - 1) > tol
    sizes_differ = abs(block["ratio_tokens_per_message"] - 1) > tol
    if counts_differ and not sizes_differ:
        block["verdict"] = "message_count"
    elif sizes_differ and not counts_differ:
        block["verdict"] = "message_size"
    elif counts_differ and sizes_differ:
        block["verdict"] = "both"
    else:
        block["verdict"] = "both_match"
    return block


def _per_message_line(block):
    """One screen row for the per-message split, or nothing when unmeasured."""
    if not block or not block.get("available"):
        return None
    verdict = {
        "message_count": "the gap is in how many messages each side counts",
        "message_size": "the gap is in how many token(s) each message carries",
        "both": "the gap is in both, and neither factor alone accounts for it",
        "both_match": "the counts and the sizes agree, so the totals agree too",
    }.get(block["verdict"], "the two factors leave part of the gap unexplained")
    head = (
        f"    per message  {block['receipt_messages']:,} receipt vs "
        f"{block['transcript_messages']:,} transcript message(s) | "
        f"{block['receipt_tokens_per_message']:,.1f} vs "
        f"{block['transcript_tokens_per_message']:,.1f} token(s) each | "
        f"{block['ratio_messages']:.3f}x more messages, "
        f"{block['ratio_tokens_per_message']:.3f}x tokens each, "
        f"together {block['ratio_together']:.2f}x -- {verdict}"
    )
    parts = [head]
    leftovers = []
    if block["days_without_message_count"]:
        leftovers.append(
            f"{block['days_without_message_count']} day(s) state no message count"
        )
    if block["days_uncounted_by_transcripts"]:
        leftovers.append(
            f"{block['days_uncounted_by_transcripts']} day(s) hold no countable message"
        )
    if leftovers:
        parts.append(
            f"    left out of both sides: {'; '.join(leftovers)} "
            f"({block['days_decomposed']} of {block['days_deciding']} deciding day(s) divide; "
            "the factor above covers all of them)"
        )
    return parts


def _quiet_meter_check(
    billed_days,
    transcript_days,
    transcript_written,
    window,
    floor,
    tol,
    written_unknown=(),
    billed_by_model=None,
    transcript_by_model=None,
    reading=None,
    billed_messages=None,
    records_by_day=None,
    record_cells=None,
    receipt_tools=None,
    tools_by_day=None,
    raw_tokens_by_day=None,
    scan=None,
    declared_window=None,
):
    """Do the two token meters count the same thing, or only the same days?

    `quiet` prints the receipt's in-window total beside the transcripts' total.
    A reader will subtract them, so the difference has to be measured rather
    than named. Both stores can differ in one mechanical way this machine can
    see: a streamed response writes its usage record more than once, so the
    transcripts hold a record sum (every write) and a deduped total (one
    message, largest value per bucket).

    The receipt's day table is compared against BOTH figures over the days both
    meters state a number for. Three outcomes are allowed: the receipt matches
    the record sum, it matches the deduped total, or it matches neither - and
    in the last case no cause is claimed, because the numbers do not support
    one. A day below the token floor is counted and does not vote.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "days_compared": 0,
        "days_below_floor": 0,
        "min_tokens": floor,
        "tolerance": tol,
        "receipt_tokens": None,
        "transcript_deduped": None,
        "transcript_record_sum": None,
        "ratio_deduped": None,
        "ratio_record_sum": None,
        "per_message": {
            "available": False,
            "verdict": "not_measured",
            "reason": "the meter check did not reach a day both meters state",
        },
        "per_day_verdict": "not_measured",
        "per_day_basis": None,
        "days_matching_individually": None,
        "days_receipt_heavy": None,
        "days_transcript_heavy": None,
        "max_day_ratio": None,
        "min_day_ratio": None,
        "reason": None,
    }
    # A declared window is the window every axis below is measured on. The
    # blocks are built from day-keyed tables, so the clamp happens once here,
    # on the tables themselves, rather than being re-stated by each axis: a
    # per-axis rule is a per-axis chance to forget the window, which is how the
    # witness came to print 36 day(s) under a 26-day window line.
    block["axis_window"] = None
    block["axis_window_basis"] = None
    if declared_window:
        low, high = str(declared_window[0]), str(declared_window[1])
        billed_days = _clip_to_window(billed_days, low, high)
        billed_by_model = _clip_to_window(billed_by_model, low, high)
        billed_messages = _clip_to_window(billed_messages, low, high)
        record_cells = _clip_to_window(record_cells, low, high)
        receipt_tools = _clip_to_window(receipt_tools, low, high)
        tools_by_day = _clip_to_window(tools_by_day, low, high)
        raw_tokens_by_day = _clip_to_window(raw_tokens_by_day, low, high)
        records_by_day = _clip_to_window(records_by_day, low, high)
        transcript_days = _clip_to_window(transcript_days, low, high)
        transcript_written = _clip_to_window(transcript_written, low, high)
        transcript_by_model = _clip_to_window(transcript_by_model, low, high)
        written_unknown = {
            day for day in written_unknown if low <= str(day) <= high
        }
        block["axis_window"] = [low, high]
        block["axis_window_basis"] = "declared"
    block["evidence"] = _evidence_block()
    block["attribution"] = _attribution_block(None, [], None)
    block.update(_model_axis({}, {}, [], tol))
    block["witness"] = _witness_axis(
        billed_days, transcript_written, floor, tol, written_unknown
    )
    witness_rows, _ = _witness_rows(
        billed_days, transcript_written, floor, tol, written_unknown
    )
    block["replay"] = _replay_axis(witness_rows, transcript_days)
    # Where the repeated bytes sit, which needs no witnessed day: the dedupe
    # runs across files, so a resume copy and a streamed rewrite look the same
    # in every total above and only this partition tells them apart.
    block["file_repeat"] = _file_repeat_axis(scan)
    block["record_presence"] = _record_presence_axis(
        witness_rows, billed_messages, records_by_day, tol
    )
    block["reading"] = _reading_axis(reading, witness_rows)
    block["cells"] = cell_axis(
        billed_by_model or {}, record_cells or {}, transcript_by_model or {}, floor, tol
    )
    block["names"] = name_axis(billed_by_model or {}, record_cells or {}, tol)
    block["settlement"] = capture_settlement(
        billed_days or {},
        receipt_tools or {},
        billed_messages or {},
        tools_by_day or {},
        raw_tokens_by_day or {},
        floor,
        tol,
    )
    if not billed_days:
        block["verdict"] = "no_token_meter"
        block["reason"] = (
            "this receipt carries no per-day token table, so it states no number a transcript "
            "total could be checked against"
        )
        return block

    start = end = None
    if window:
        start, end = window
    shared = [
        day
        for day, billed in billed_days.items()
        if billed and transcript_days.get(day)
        and (start is None or start <= day <= end)
    ]
    if not shared:
        block["verdict"] = "no_shared_token_days"
        block["reason"] = (
            "no day is stated by both token meters inside the window, so the two totals cover "
            "different days and cannot be compared"
        )
        return block

    unknown = [day for day in shared if day in set(written_unknown)]
    if unknown:
        block["verdict"] = "no_record_sum"
        block["reason"] = (
            f"{len(unknown)} day(s) hold no record sum in the scan, so the receipt cannot be "
            "checked against both transcript figures; the deduped total is not substituted for it"
        )
        return block

    deciding = sorted(day for day in shared if billed_days[day] >= floor)
    block["days_below_floor"] = len(shared) - len(deciding)
    if not deciding:
        block["verdict"] = "no_day_above_floor"
        block["reason"] = (
            f"{len(shared)} day(s) are stated by both token meters and every one is below "
            f"{floor:,} token(s), so no day is large enough to decide anything"
        )
        return block

    receipt = sum(billed_days[day] for day in deciding)
    deduped = sum(transcript_days[day] for day in deciding)
    written = sum((transcript_written or {}).get(day, 0) for day in deciding)
    block["available"] = True
    block["days_compared"] = len(deciding)
    block["receipt_tokens"] = receipt
    block["transcript_deduped"] = deduped
    block["transcript_record_sum"] = written
    if deduped:
        block["ratio_deduped"] = round(receipt / deduped, 4)
    if written:
        block["ratio_record_sum"] = round(receipt / written, 4)
    block["per_message"] = _per_message_axis(
        deciding, billed_days, billed_messages or {}, transcript_days, scan, tol
    )
    block["evidence"] = _evidence_split(
        witness_rows, deciding, billed_days, transcript_written, block["witness"]
    )
    block["attribution"] = _attribution_block(
        scan, deciding, block["evidence"], transcript_days, billed_days
    )

    def _matches(ratio):
        return ratio is not None and abs(ratio - 1) <= tol

    deduped_hit = _matches(block["ratio_deduped"])
    written_hit = _matches(block["ratio_record_sum"])
    if deduped_hit and written_hit:
        block["verdict"] = "both_match"
        block["reason"] = (
            "both transcript figures are within tolerance of the receipt, so on these days the "
            "corpus holds no repeated write and the two stores agree on the amount"
        )
    elif written_hit:
        block["verdict"] = "record_sum_matches"
        block["reason"] = (
            "the receipt's day table is the transcript record sum: the two sides count writes and "
            "unique messages, so the gap is a repeated-write artifact and neither number is a "
            "meter error"
        )
    elif deduped_hit:
        block["verdict"] = "deduped_matches"
        block["reason"] = (
            "the receipt's day table matches the deduped transcript total, so the receipt counts "
            "each message once and the repeated writes in the transcript corpus are not in it"
        )
    else:
        block["verdict"] = "neither"
        presence = block.get("record_presence") or {}
        if presence.get("verdict") == "records_absent":
            # The record rate row already located the remainder on records the
            # corpus does not hold, so this sentence may not say the remainder is
            # unexplained. What it may - and must - say is that the cause is not
            # answered here, because it is not.
            block["reason"] = (
                "neither transcript figure is within tolerance of the receipt, so repeated writes "
                "do not account for the gap on their own: the record rate row locates the remainder "
                "on records the corpus does not hold, and why those records are absent is not "
                "answered here"
            )
        else:
            block["reason"] = (
                "neither transcript figure is within tolerance of the receipt, so repeated writes "
                "do not account for the gap on their own and the remainder is not explained here"
            )

    # The two sums above are taken over the same days, which is weaker than it
    # looks: a receipt-heavy day and a transcript-heavy day can cancel exactly,
    # leaving the ratio at 1.00 while no day agrees. So each deciding day is
    # also compared with its own pair, and a cancelled-out aggregate is not
    # upgraded to agreement.
    matched_axes = []
    if written_hit:
        matched_axes.append(transcript_written)
    if deduped_hit:
        matched_axes.append(transcript_days)
    axes = matched_axes or [transcript_days]
    # The two transcript figures are different divisors and the block prints
    # both, so the per-day row has to name the one it divided by: on a real
    # receipt "N day(s) exact, and on those the ratio is 1.00x" sits directly
    # above "0 of M day(s) agree with their own pair" about the same days.
    if len(axes) == 2:
        block["per_day_basis"] = "both_figures"
    elif axes[0] is transcript_written:
        block["per_day_basis"] = "record_sum"
    else:
        block["per_day_basis"] = "deduped"
    per_day_tolerance = tol
    agreeing = 0
    for day in deciding:
        if all(
            abs((billed_days[day] or 0) / axis[day] - 1) <= per_day_tolerance
            for axis in axes
            if axis.get(day)
        ):
            agreeing += 1
    heavy = sum(
        1 for day in deciding if billed_days[day] > transcript_days[day] * (1 + tol)
    )
    light = sum(
        1 for day in deciding if billed_days[day] < transcript_days[day] * (1 - tol)
    )
    day_ratios = [(billed_days[day] / transcript_days[day], day) for day in deciding]
    block["days_matching_individually"] = agreeing
    block["days_receipt_heavy"] = heavy
    block["days_transcript_heavy"] = light
    block.update(_model_axis(billed_by_model or {}, transcript_by_model or {}, deciding, tol))
    block["max_day_ratio"] = round(max(day_ratios)[0], 4)
    block["min_day_ratio"] = round(min(day_ratios)[0], 4)
    block["max_day"] = max(day_ratios)[1].isoformat()
    block["min_day"] = min(day_ratios)[1].isoformat()
    if agreeing == len(deciding):
        block["per_day_verdict"] = "every_day_agrees"
    elif written_hit or deduped_hit:
        block["per_day_verdict"] = "aggregate_only"
        block["reason"] += (
            f"; day by day only {agreeing} of {len(deciding)} pair(s) agree "
            f"({heavy} receipt-heavy, {light} transcript-heavy), so the matching total is an "
            "aggregate result and not evidence that both meters count the same thing daily"
        )
    else:
        block["per_day_verdict"] = "no_agreement"
    return block


def _declared_start(since):
    """The window start the caller declared, or None.

    A declared start is a question about a slice, so it is parsed once here and
    carried into the payload under its own key: a clamped window has to say so,
    because the same dates computed from the two spans mean something else.
    """
    if since is None:
        return None
    try:
        return date.fromisoformat(str(since))
    except ValueError:
        raise ValueError(f"--since must be YYYY-MM-DD, got {since!r}") from None


def _clip_to_window(table, low, high):
    """The rows of a day-keyed table that sit inside [low, high].

    Keys are left as they arrived (the receipt keys by `date`, the scan by the
    string it wrote), so every axis downstream sees exactly the rows it would
    have seen whole - only fewer of them.
    """
    kept = {}
    for day, value in (table or {}).items():
        key = day if isinstance(day, str) else str(day)
        if low <= key <= high:
            kept[day] = value
    return kept


def quiet_days(cache, scan, min_tokens=None, tolerance=None, prior=None, priors=None, since=None):
    """Name the days each of two stores is silent on, and compare readings.

    `_quiet_days` decides the days; this wrapper adds the comparison of the
    reading it made against one the caller supplies (`--compare-reading`). The
    comparison is computed here rather than at each of the five exit paths, so
    a path that stops early still states what it compared - the same rule the
    reading block itself follows.

    `priors` is the whole sequence the caller handed in, oldest first. With two
    or more the wrapper also walks them as a chain, which is the only way a
    third reading gets a verdict: `reading_compare` still compares this run with
    the nearest one, and the chain says which neighbouring pair moved. One prior
    adds no chain key at all, so a payload from a single comparison does not
    change shape.
    """
    payload = _quiet_days(cache, scan, min_tokens=min_tokens, tolerance=tolerance, since=since)
    reading = (payload.get("arbitration") or {}).get("reading") or {}
    payload["reading_compare"] = compare_readings(reading, prior)
    if priors and len(priors) >= 2:
        payload["reading_chain"] = reading_chain(priors, reading)
    return payload


def _billed_reason(days, tokens, inside, span):
    """What a billed day the transcripts miss can honestly be said to be.

    `inside` is how many of those `days` fall between the first and the last
    day the transcripts reach. The window this command judges is the
    intersection of the two spans, so on this code path that count is all of
    them; the split is still computed and named, because a sentence about the
    edge of a corpus has to be paid for by the corpus, not assumed.
    """
    head = (
        f"{days} day(s) carry {tokens:,} token(s) in the receipt's own day table while the "
        "transcripts hold no token record for them"
    )
    tail = "the transcript total inside the window is a floor, not a measurement of it"
    if inside == days:
        return (
            f"{head}: all {days} lie inside the transcript span {span[0]}..{span[1]}, so the "
            "corpus reaches those dates and holds nothing for them - a hole inside the span, "
            f"not the edge of it; {tail}"
        )
    return (
        f"{head}: {inside} of {days} lie inside the transcript span {span[0]}..{span[1]} and "
        f"{days - inside} fall outside it; {tail}"
    )


def _quiet_days(cache, scan, min_tokens=None, tolerance=None, since=None):
    """Name the days each of two independent stores is silent on.

    `recent --by-day` can already say a day carries no token record. It cannot
    say why, and inside one store it never will: a holiday and an unmetered day
    leave the same shape. The receipt and the transcripts are separate stores,
    and each carries a positive claim of its own - the receipt counts messages
    and, in its `dailyModelTokens` table, states a token total per day; the
    transcripts count tokens.

    So this command never answers "this day was quiet". It answers which side
    holds a record and which does not:

    * both sides count something -> the day is measured;
    * the receipt's token table bills the day while the transcripts hold no
      token record -> the receipt states the number and the transcripts hold
      nothing for that day. The window is the two spans' intersection, so such
      a day lies *inside* the corpus and the gap is a hole in its records, not
      the edge of it, and the verdict says which of the two it is. Those tokens
      are counted separately and never added to the transcript side, and the
      day's own number is printed;
    * the receipt counts messages but neither token table states a number for
      the day -> the day is *not* quiet, but no store can say what it cost;
    * the transcripts hold tokens while the receipt has no activity row -> the
      receipt's message table does not cover that day;
    * no side holds a record -> silent, printed as an absence and never as a
      zero.

    The window is the intersection of the two spans, because a day only one
    store reaches cannot be called silent on both. A day the receipt's token
    table states is part of the receipt's span, even when it has no activity
    row. Days outside the window are counted, not dropped, in
    `days_outside_window`.
    """
    declared = _declared_start(since)
    activity = _receipt_day_table(cache)
    billed_days = _receipt_token_table(cache)
    billed_by_model = _receipt_model_table(cache)
    receipt_tools = _receipt_tool_table(cache)
    scan_tools = (scan or {}).get("tools_by_day") or {}
    scan_raw_tokens = (scan or {}).get("raw_tokens_by_day") or {}
    floor, tol = _floor(min_tokens, tolerance)
    transcript_days = {}
    transcript_written = {}
    transcript_by_model = {}
    transcript_cells = {}
    written_unknown = set()
    day_records = {}
    for key, entry in ((scan or {}).get("days") or {}).items():
        day = _day_of(key)
        if day is None or not isinstance(entry, dict):
            continue
        if "records" in entry:
            day_records[day] = int(entry.get("records") or 0)
        cells = entry.get("model_record_tokens")
        if isinstance(cells, dict):
            cleaned = {}
            for name, value in cells.items():
                try:
                    tokens_written = int(value or 0)
                except (TypeError, ValueError):
                    continue
                if tokens_written:
                    cleaned[name] = tokens_written
            if cleaned:
                transcript_cells[day] = cleaned
        tokens = int(entry.get("total_tokens") or 0)
        split = {}
        for name, model_entry in (entry.get("by_model") or {}).items():
            if not isinstance(model_entry, dict):
                continue
            try:
                model_tokens = int(model_entry.get("total_tokens") or 0)
            except (TypeError, ValueError):
                continue
            if model_tokens:
                split[name] = model_tokens
        if split:
            transcript_by_model[day] = split
        if "naive_tokens" in entry:
            transcript_written[day] = int(entry.get("naive_tokens") or 0)
        else:
            # Substituting the deduped total here would make both candidates
            # the same number and turn a missing measurement into agreement.
            written_unknown.add(day)
        if tokens:
            transcript_days[day] = tokens

    # The witness/replay verdicts are statements about this reading, so the
    # reading travels with them: what was opened, what was parsed, and a digest
    # that lets a later run say whether it read the same bytes.
    reading = None
    if scan:
        reading = {
            "files_read": scan.get("files_read"),
            "files_kept": len(scan.get("files") or []),
            "files_available": scan.get("files_available"),
            "files_capped": scan.get("files_capped"),
            "files_skipped": scan.get("files_skipped"),
            "skipped_lines": scan.get("skipped_lines"),
            "records": scan.get("records"),
            "messages": scan.get("messages"),
            "bytes_read": scan.get("bytes_read"),
            "reading_digest": scan.get("reading_digest"),
            "digest_basis": scan.get("digest_basis"),
            "content_digest": scan.get("content_digest"),
            "content_basis": scan.get("content_basis"),
            "manifest_total": scan.get("manifest_total") or 0,
            "manifest_truncated": bool(scan.get("manifest_truncated")),
            "file_facts": scan.get("file_facts"),
            "day_files": scan.get("day_files") or {},
            "day_records": day_records,
        }

    payload = {
        "available": False,
        "verdict": "unavailable",
        "reason": None,
        "receipt_span": None,
        "last_computed": None,
        "receipt_token_days": len(billed_days),
        "transcript_span": None,
        "window": None,
        "window_basis": None,
        "declared_start": None,
        "shared_span_start": None,
        "days_in_window": 0,
        "days_measured": 0,
        "days_receipt_billed": 0,
        "days_activity_only": 0,
        "days_tokens_only": 0,
        "days_silent": 0,
        "days_outside_window": 0,
        "days_after_receipt": 0,
        "transcript_tail": None,
        "transcript_tail_tokens": 0,
        "measured_messages": 0,
        "measured_tokens": 0,
        "receipt_tokens_billed": 0,
        "receipt_tokens_in_window": 0,
        # The row that prints a sum beside a day count has to print the count
        # that sum divides by: the table's day count spans the whole receipt,
        # and the sum is over the window, so the two differ whenever the window
        # leaves a billed day out.
        "receipt_token_days_in_window": 0,
        "transcript_tokens_in_window": 0,
        "arbitration": _quiet_meter_check(
            billed_days,
            transcript_days,
            transcript_written,
            None,
            floor,
            tol,
            written_unknown,
            billed_by_model,
            transcript_by_model,
            reading=reading,
            billed_messages=activity,
            records_by_day=day_records,
            record_cells=transcript_cells,
            receipt_tools=receipt_tools,
            tools_by_day=scan_tools,
            raw_tokens_by_day=scan_raw_tokens,
            scan=scan,
        ),
        "rows": [],
    }

    if not activity:
        payload["verdict"] = "no_day_table"
        if billed_days:
            payload["reason"] = (
                f"the receipt carries {len(billed_days)} day(s) of per-day token totals but no "
                "dailyActivity rows, so there is no message count to compare with the "
                "transcripts"
            )
            payload["receipt_span"] = [str(min(billed_days)), str(max(billed_days))]
        else:
            payload["reason"] = (
                "the receipt carries no dailyActivity rows, so it makes no statement about any "
                "day and cannot be compared with the transcripts"
            )
        if transcript_days:
            payload["available"] = True
            payload["transcript_span"] = [
                str(min(transcript_days)),
                str(max(transcript_days)),
            ]
        return payload

    receipt_start, receipt_last = min(activity), max(activity)
    if billed_days:
        # A per-day token row is the receipt speaking for that day; leaving it
        # outside the span would drop a number the receipt in hand carries.
        receipt_start = min(receipt_start, min(billed_days))
        receipt_last = max(receipt_last, max(billed_days))
    computed = _day_of(cache.get("lastComputedDate"))
    receipt_end = max(receipt_last, computed) if computed else receipt_last
    payload["receipt_span"] = [str(receipt_start), str(receipt_end)]
    payload["last_computed"] = str(computed) if computed else None

    if not transcript_days:
        payload["verdict"] = "no_transcripts"
        payload["available"] = True
        payload["reason"] = (
            "no transcript on this machine carries a token record, so the receipt's days have "
            "nothing on this side to be checked against"
        )
        return payload

    payload["available"] = True
    transcript_start, transcript_end = min(transcript_days), max(transcript_days)
    payload["transcript_span"] = [str(transcript_start), str(transcript_end)]

    # The window is the intersection, so any day the transcripts record after
    # the receipt's last stated day falls off its end and is judged by nothing.
    # Counted and named here rather than folded into the window: the receipt
    # makes no claim about those days, and a window that silently stopped a
    # month before the corpus did is how a stale cache reads as a healthy one.
    tail_days = sorted(day for day in transcript_days if day > receipt_end)
    if tail_days:
        payload["days_after_receipt"] = len(tail_days)
        payload["transcript_tail"] = [str(tail_days[0]), str(tail_days[-1])]
        payload["transcript_tail_tokens"] = sum(transcript_days[day] for day in tail_days)

    start = max(receipt_start, transcript_start)
    end = min(receipt_end, transcript_end)
    if start > end:
        payload["verdict"] = "no_overlap"
        payload["reason"] = (
            "the receipt's span and the transcript span do not meet, so no day is witnessed "
            "by both stores and none may be called silent"
        )
        return payload

    # A declared start asks about a slice of the shared span, so it can only
    # narrow what the two stores already agree to judge - it can never extend a
    # window past a day one side does not reach. What it narrows away is counted
    # as outside the window (below), and when it narrows the window to nothing,
    # that is a refusal and not a window of zero measured days: zero would read
    # as agreement.
    if declared is not None:
        payload["window_basis"] = "declared"
        payload["declared_start"] = declared.isoformat()
        payload["shared_span_start"] = start.isoformat()
        start = max(start, declared)
        if start > end:
            payload["verdict"] = "empty_declared_window"
            payload["reason"] = (
                f"--since {declared.isoformat()} leaves no day both stores reach: the window "
                f"ends {end.isoformat()}, so no day can be judged; drop or widen --since"
            )
            return payload
    else:
        payload["window_basis"] = "shared_span"

    payload["window"] = [str(start), str(end)]
    payload["arbitration"] = _quiet_meter_check(
        billed_days,
        transcript_days,
        transcript_written,
        (start, end),
        floor,
        tol,
        written_unknown,
        billed_by_model,
        transcript_by_model,
        reading=reading,
        billed_messages=activity,
        records_by_day=day_records,
        record_cells=transcript_cells,
        receipt_tools=receipt_tools,
        tools_by_day=scan_tools,
        raw_tokens_by_day=scan_raw_tokens,
        scan=scan,
        declared_window=(start, end) if declared is not None else None,
    )
    rows = []
    day = start
    while day <= end:
        messages = activity.get(day, 0)
        tokens = transcript_days.get(day)
        billed = billed_days.get(day)
        payload["receipt_tokens_in_window"] += billed or 0
        if billed is not None:
            payload["receipt_token_days_in_window"] += 1
        if messages > 0 and tokens is not None:
            payload["days_measured"] += 1
            payload["measured_messages"] += messages
            payload["measured_tokens"] += tokens
            day += timedelta(days=1)
            continue
        if tokens is not None:
            payload["days_tokens_only"] += 1
            rows.append(
                {
                    "date": str(day),
                    "kind": "tokens_only",
                    "messages": None,
                    "tokens": tokens,
                    "receipt_tokens": billed,
                }
            )
        elif billed:
            # The receipt states a token number for this day; only the
            # transcripts are silent. Calling this "no token record" would hide
            # a number the receipt in hand carries.
            payload["days_receipt_billed"] += 1
            payload["receipt_tokens_billed"] += billed
            rows.append(
                {
                    "date": str(day),
                    "kind": "receipt_billed",
                    "messages": messages if messages > 0 else None,
                    "tokens": None,
                    "receipt_tokens": billed,
                }
            )
        elif messages > 0:
            payload["days_activity_only"] += 1
            rows.append(
                {
                    "date": str(day),
                    "kind": "activity_only",
                    "messages": messages,
                    "tokens": None,
                    "receipt_tokens": None,
                }
            )
        else:
            payload["days_silent"] += 1
            rows.append(
                {
                    "date": str(day),
                    "kind": "silent",
                    "messages": None,
                    "tokens": None,
                    "receipt_tokens": None,
                }
            )
        day += timedelta(days=1)

    payload["rows"] = rows
    payload["days_in_window"] = (end - start).days + 1
    payload["transcript_tokens_in_window"] = sum(
        tokens for day, tokens in transcript_days.items() if start <= day <= end
    )
    payload["days_outside_window"] = len(
        [d for d in activity if not start <= d <= end]
    ) + len([d for d in transcript_days if not start <= d <= end]) + len(
        [d for d in billed_days if not start <= d <= end]
    )

    if payload["days_receipt_billed"]:
        # Every day in this window lies between the first and the last day the
        # transcripts reach, because the window is their intersection. So the
        # count below is the evidence for the sentence: if all of the billed
        # days fall inside the span, the corpus reaches their dates and holds
        # nothing for them, which is a hole inside the span and not its edge.
        inside = sum(
            1
            for row in rows
            if row["kind"] == "receipt_billed"
            and transcript_start <= _day_of(row["date"]) <= transcript_end
        )
        payload["verdict"] = "billed_without_transcripts"
        payload["receipt_billed_days_inside_span"] = inside
        payload["reason"] = _billed_reason(
            payload["days_receipt_billed"],
            payload["receipt_tokens_billed"],
            inside,
            (transcript_start, transcript_end),
        )
    elif payload["days_activity_only"]:
        payload["verdict"] = "activity_without_tokens"
        payload["reason"] = (
            f"{payload['days_activity_only']} day(s) carry message counts in the receipt while "
            "the transcripts hold no token record: those days are not quiet, whatever the "
            "cause of the missing record"
        )
    elif payload["days_tokens_only"]:
        payload["verdict"] = "tokens_without_activity"
        payload["reason"] = (
            f"{payload['days_tokens_only']} day(s) carry tokens in the transcripts while the "
            "receipt's day table holds no activity row: the table does not cover them"
        )
    elif payload["days_silent"]:
        payload["verdict"] = "silent_days"
        payload["reason"] = (
            f"{payload['days_silent']} of {payload['days_in_window']} day(s) hold a record on "
            "neither side; they are printed as absences, which is not the same as zero usage"
        )
    else:
        payload["verdict"] = "all_measured"
        payload["reason"] = (
            "every day in the shared window carries a record on both sides, so no silent day "
            "is left to explain"
        )
    return payload


def _record_presence_line(block):
    """The row that says whether a short day is missing records or missing tokens."""
    if not block:
        return None
    if not block.get("available") or block.get("short_rate") is None:
        reason = block.get("reason") or "no rate to weigh"
        return f"    record rate  not measured -- {reason}"
    line = (
        f"    record rate  {block['exact_rate']:.2f} record(s) per billed message on the "
        f"{block['exact_days']} exact day(s) ({block['exact_low']:.2f}.."
        f"{block['exact_high']:.2f}) against {block['short_rate']:.2f} "
        f"({block['short_low']:.2f}..{block['short_high']:.2f}) on the "
        f"{block['short_days']} short day(s)"
    )
    if block.get("absent_days"):
        line += f" | {block['absent_days']} day(s) bill with no record at all and enter no rate"
    if block.get("days_without_message_count"):
        line += (
            f" | {block['days_without_message_count']} day(s) state no message count "
            "and enter no rate"
        )
    if block["verdict"] == "records_absent":
        line += (
            " -- below every rate an exact day produces, so whole records are absent and "
            "the missing tokens sit on records this corpus does not hold"
        )
    elif block["verdict"] == "records_present":
        line += (
            " -- inside the exact days' own range, so the short days hold the records their "
            "bills imply and the difference is in what those records carry"
        )
    line += f" -- {block['verdict']}"
    return line


def _carries_figure(token):
    """True when a token carries a digit, so it keeps its neighbour on the line."""
    return any(ch.isdigit() for ch in token)


def _label_prefix(line, max_words=3):
    """Everything before the first value, by this screen's own convention.

    A label word is followed by one space and the value starts after a gap of
    two or more, so `    reading      937 ...` puts its value in column 17 while
    `  meter check  27 ...` puts it in column 15. A token that carries a figure
    always starts the value, so a number is never absorbed into the label.
    """
    words = [(match.start(), match.group()) for match in re.finditer(r"\S+", line)]
    if not words:
        return ""
    end = words[0][0] + len(words[0][1])
    taken = 1
    for start, token in words[1:]:
        gap = start - end
        if taken >= max_words or gap >= 2 or _carries_figure(token):
            break
        end = start + len(token)
        taken += 1
    rest = line[end:]
    gap = len(rest) - len(rest.lstrip())
    return line[: end + max(gap, 1)]


def _repair_cut(current, word, head, width):
    """Move a mid-clause break back to the clause boundary beside it.

    Greedy filling already breaks at a pipe when the pipe is where the line
    runs out, so a row built from `term | term | term` needs nothing here. The
    damage is a break in the middle of a sentence: `... are not the` /
    `same measure` separates two words that belong together, and the row it
    came from was two clauses with a `--` between them. So when the natural
    break lands mid-clause, the last pipe or dash that still fills at least
    half the screen becomes the break instead. Nothing is moved when there is
    no such separator, since a greedy break is then the only one there is.
    """
    if word in {"|", "--"} or current[-1] == "|":
        return None
    floor = width // 2
    best = None
    for index, token in enumerate(current):
        cut = index + 1 if token == "|" else index if token == "--" else None
        if cut is None or cut < 1 or cut > len(current):
            continue
        if len(head + " ".join(current[:cut])) < floor:
            continue
        best = cut
    return best


def _fold_lines(lines, width=80):
    """Fold any line wider than `width`, keeping the label column.

    The chain wraps its own rows under a label; every other line of the same
    screen was assembled as one f-string and nothing measured it, so on a real
    corpus 22 of the 45 lines `quiet` prints were wider than a terminal (the
    widest 254). A number printed off the right edge is a number the reader
    cannot check, which is why the chain had a width guard and this screen did
    not.

    The label keeps its column and the continuation is indented to where the
    first value started, so a folded row still reads as one row. A break is not
    placed between a token that carries a figure and its neighbour: `silent 138`
    and `2.44 GiB` travel together, because a figure separated from its label or
    its unit is the reading this tool refuses elsewhere.

    Only whitespace moves. The words are the same words in the same order, so
    folding loses nothing; a token longer than the whole screen is printed as it
    is, since truncating it would hide the figure instead.
    """
    folded = []
    for line in lines:
        if _display_width(line) <= width or not line.strip():
            folded.append(line)
            continue
        prefix = _label_prefix(line)
        words = line[len(prefix) :].split()
        if not prefix or not words:
            folded.append(line)
            continue
        pad = " " * len(prefix)
        out = []
        current = [words[0]]
        for word in words[1:]:
            head = prefix if not out else pad
            if _display_width(head + " ".join([*current, word])) <= width:
                current.append(word)
                continue
            cut = _repair_cut(current, word, head, width)
            if cut:
                out.append(head + " ".join(current[:cut]))
                current = [*current[cut:], word]
                continue
            if len(current) >= 2 and (
                _carries_figure(current[-1]) or _carries_figure(word)
            ):
                moved = current.pop()
                out.append(head + " ".join(current))
                head = prefix if not out else pad
                current = [moved]
                if _display_width(head + " ".join([*current, word])) <= width:
                    current.append(word)
                    continue
            out.append(head + " ".join(current))
            current = [word]
        out.append((prefix if not out else pad) + " ".join(current))
        folded.extend(out)
    return folded


def _short_path(text, width=80, indent=29):
    """A path that fits a continuation line, shortened from the left with a mark.

    A path has no spaces to fold on, so it is the one token that cannot be
    wrapped: shortening it is preferable to a line that runs off the screen,
    and the mark says a prefix was dropped. The whole string stays in --json.
    """
    limit = width - indent
    if _display_width(text) <= limit:
        return text
    return "..." + _columns_kept(text, max(4, limit - 3), from_end=True)


def _store_lines(block, width=80):
    """Render where this reading was kept, and which stored one it compared with.

    Three statements, never one: where *this* run went, what it was written as,
    and - when the store supplied the prior - which file that prior came from. A
    row that named only the directory would leave the reader unable to tell a
    first reading from a comparison with something months old, and the prior's
    own file name is what a later `--compare-reading` would need.
    """
    if not block:
        return []
    lines = []

    def emit(label, text):
        head = " " * 17 + f"{label:<8}"
        # Columns, not characters: a store path is a user's home directory and
        # can hold East Asian characters that take two columns each (r420 taught
        # _fit_name this; the rows that lay out a path never learned it).
        if _display_width(head + text) <= width:
            lines.append(head + text)
            return
        current = head
        for word in text.split():
            if current.strip() and _display_width(current) + 1 + _display_width(word) > width:
                lines.append(current.rstrip())
                current = " " * 26 + word
            else:
                current += (" " if current.strip() else "") + word
        lines.append(current.rstrip())

    directory = _short_path(block["dir"], width)
    held = f"{block['kept']} reading(s) held for this corpus in {directory}"
    if directory != block["dir"]:
        held += " (full path in --json)"
    emit("store", held)
    emit("saved", f"this one written as {block['name']}")
    if block.get("pruned"):
        emit("", f"{block['pruned']} older reading(s) pruned, {STORE_MAX_READINGS} kept")
    if block.get("skipped"):
        emit("", f"{block['skipped']} stored file(s) could not be read and were skipped")
    prior = block.get("prior") or {}
    if prior:
        emit(
            "stored",
            f"the prior above is {prior['name']}"
            + (f", taken {prior['taken_at']}" if prior.get("taken_at") else ""),
        )
    return lines


def _factor(ratio):
    """Render a factor so a tiny one is not printed as zero.

    `0.000x` is the shape this screen refuses elsewhere (a share below 0.01%
    prints `<0.01%`): the digits stop before the number does, and a reader
    cannot see whether the smaller side holds hundreds of tokens or none.
    """
    if ratio is None:
        return "no factor"
    if ratio < 0.01:
        return "<0.01x"
    return f"{ratio:.3f}x"


def _name_row(row, tol):
    """One printed row for a model name that sits on one table only.

    Both quantities are printed whenever a same-family name exists: the factor
    is the claim, and a reader cannot check it against a single number. When
    more than one name fits the family the row says how many rather than
    printing a pairing: choosing one would name an identity neither table
    states.
    """
    side = "records only" if row["sides"] == "records_only" else "receipt only"
    other = "receipt" if row["sides"] == "records_only" else "records"
    own = row["record_tokens"] if row["sides"] == "records_only" else row["receipt_tokens"]
    if row["band"] == "no_sibling":
        return (
            f"      {side} {row['name']} {_fmt(own)} -- no name on the {other} side "
            "belongs to its family"
        )
    if row["band"] == "ambiguous":
        names = row["sibling_candidates"]
        shown = ", ".join(names[:3]) + (f" +{len(names) - 3} more" if len(names) > 3 else "")
        return (
            f"      {side} {row['name']} {_fmt(own)} -- {len(names)} same-family name(s) on "
            f"the {other} ({shown}) each hold its quantity within the band, so no single "
            "pairing is named"
        )
    if row["band"] == "apart" and row["sibling"] is None:
        count = row["sibling_count"]
        nearest = row["nearest"]
        factor = (
            f", nearest {nearest} at {_factor(row['nearest_ratio'])}"
            if nearest and row["nearest_ratio"] is not None
            else ""
        )
        return (
            f"      {side} {row['name']} {_fmt(own)} -- {count} same-family name(s) on the "
            f"{other} and none holds its quantity{factor}"
        )
    word = "inside" if row["band"] == "paired" else "outside"
    extra = (row.get("sibling_count") or 1) - 1
    note = ""
    if extra:
        note = (
            f"; {extra} other same-family name{'s' if extra != 1 else ''} on the {other} "
            f"do{'es' if extra == 1 else ''} not hold it"
        )
    return (
        f"      {side} {row['name']} {_fmt(own)} vs {row['sibling']} "
        f"{_fmt(row['sibling_tokens'])} on the {other} ({_factor(row['ratio'])}, {word} the "
        f"{tol:.1%} band){note}"
    )


def _no_model_line(block):
    """One row for the cells no record names, and the same-day test that was run.

    The bucket line above counts those cells and says nothing about why they
    hold nothing, which is the difference between "the spend is under another
    name" and "the spend was never written here". Every verdict prints the
    denominator it was taken over, so a zero rate cannot be read as a share.
    """
    head = "    no model     "
    cells = block["cells"]
    voting = block["voting_cells"]
    below = block["below_floor_cells"]
    tail = ""
    if below:
        tail = f" ({below} of {cells} below the floor, counted and not voting)"
    band = f"{block['tolerance'] * 100:.1f}%"
    if block["verdict"] == "all_below_floor":
        return (
            head
            + f"all {cells} cell(s) sit below the floor, so the same-day test speaks on "
            "none of them" + tail
        )
    if block["verdict"] == "no_candidate":
        row = (block.get("closest") or {})
        nearest = "no other model on that day"
        if row.get("other"):
            nearest = (
                f"{row['other']} at {_factor(row['ratio'])} on {row['day']}"
            )
        return (
            head
            + f"0 of {voting} voting cell(s) have another model on the same day inside the "
            f"{band} band; the closest any name came that day is {nearest}"
            " -- on those days this spend has no near quantity under any name"
            + tail
        )
    if block["verdict"] == "quantity_only":
        return (
            head
            + f"{block['with_candidate']} of {voting} voting cell(s) hold a quantity inside "
            f"the {band} band under another name, and 0 hold one under a same-family name"
            " -- another family's size, not a rename"
            + tail
        )
    if block["verdict"] == "family_ambiguous":
        return (
            head
            + f"{block['with_family']} of {voting} voting cell(s) have a same-family name in "
            f"the {band} band, and {block['with_family'] - block['single_family']} hold more "
            "than one, so no pairing is named" + tail
        )
    return (
        head
        + f"{block['single_family']} of {voting} voting cell(s) have exactly one same-family "
        "name holding its quantity on the same day -- a hypothesis for the two tables, not a "
        "pairing" + tail
    )


def render_quiet(payload):
    lines = ["SILENT DAYS (which days are quiet, and which only look quiet)", ""]
    lines.append(f"  receipt     {_range(*payload['receipt_span']) if payload['receipt_span'] else 'none'}")
    if payload["last_computed"]:
        lines.append(f"  computed    through {payload['last_computed']}")
    if payload["receipt_token_days"]:
        days = payload["receipt_token_days"]
        inside = payload.get("receipt_token_days_in_window") or 0
        span = (
            _range(*payload["receipt_span"]) if payload["receipt_span"] else "no stated span"
        )
        if inside == days:
            # One span, so the count and the sum may share a line: X divided by
            # this count is this sum's daily rate.
            lines.append(
                f"  token meter {days} day(s) with a per-day total; "
                f"{_fmt(payload['receipt_tokens_in_window'])} in the window"
            )
        elif not inside:
            # A sum of nothing beside a count of everything is not a rate, and
            # a printed zero under a whole-file count would be read as one.
            lines.append(f"  token meter {days} day(s) with a per-day total over {span};")
            lines.append(
                "              none of them lie in the window, so it holds no receipt total"
            )
        else:
            # Two spans, so each number carries its own: the table's count over
            # the receipt's span, the sum over the window's count. Printing the
            # table count beside the window sum invited a division that was
            # wrong by however many billed days the window left out.
            lines.append(f"  token meter {days} day(s) with a per-day total over {span}")
            lines.append(
                f"              ({inside} of them in the window); "
                f"{_fmt(payload['receipt_tokens_in_window'])} over those {inside}"
            )
    else:
        lines.append("  token meter absent -- the receipt states no per-day token total")
    lines.append(
        f"  transcripts {_range(*payload['transcript_span']) if payload['transcript_span'] else 'none'}"
    )
    if payload["window"]:
        window_line = (
            f"  window      {payload['window'][0]} .. {payload['window'][1]} "
            f"({payload['days_in_window']} day(s))"
        )
        if payload.get("window_basis") == "declared":
            window_line += (
                f", start declared from --since (the shared span reaches "
                f"{payload.get('shared_span_start')}); the days before it are counted outside"
            )
        lines.append(window_line)
    else:
        lines.append("  window      none -- the two stores share no day")
    if payload.get("days_after_receipt"):
        span = _range(*payload["transcript_tail"])
        lines.append(
            f"  tail        {payload['days_after_receipt']} day(s) after the receipt's "
            f"last day ({span},"
        )
        lines.append(
            f"              {_fmt(payload['transcript_tail_tokens'])} token(s)), "
            "not judged: the window ends there"
        )
    lines.append("")
    # Printed on every path, including the ones that stop before any day is
    # judged: a verdict's claim about a corpus is only readable if the corpus
    # it read is stated, and "no scan in hand" is itself a statement.
    reading = (payload.get("arbitration") or {}).get("reading") or {}
    if reading.get("available"):
        size = reading["bytes"]
        if size >= 1024 ** 3:
            size_text = f"{size / (1024 ** 3):.2f} GiB"
        else:
            size_text = f"{size / (1024 ** 2):.1f} MiB"
        read_of = f"{reading['files_read']} file(s) read"
        if reading["files_skipped"]:
            read_of += f", {reading['files_skipped']} unreadable"
        lines.append(
            f"    reading      {read_of}, {reading['records_parsed']:,} usage record(s), "
            f"{size_text} -- the corpus this verdict read"
        )
        cap = _cap_text(
            {
                "files": reading.get("files_kept"),
                "files_available": reading.get("files_available"),
                "files_capped": reading.get("files_capped"),
            }
        )
        if cap:
            lines.append(cap)
        # Two digests, because one of them cannot carry the claim alone: an
        # equal (name, size, mtime) digest is not a statement about the bytes.
        lines.append(
            f"                 digest {reading['digest']} ({reading['digest_basis']})"
        )
        lines.append(
            f"                 content {reading['content_digest']} ({reading['content_basis']})"
        )
        lines.extend(_compare_lines(payload.get("reading_compare")))
        lines.extend(_chain_lines(payload.get("reading_chain")))
    elif reading:
        lines.append(f"    reading      reading not identified -- {reading['reason']}")
    lines.extend(_store_lines(payload.get("reading_store")))
    if not payload["available"] or payload["verdict"] in {
        "no_day_table",
        "no_transcripts",
        "no_overlap",
    }:
        lines.append(f"  not measured -- {payload['reason']}")
        lines.append(f"VERDICT: {payload['verdict']}")
        return _receipt(_fold_lines(lines))

    parts = [
        f"measured {payload['days_measured']}",
        f"activity without tokens {payload['days_activity_only']}",
        f"tokens without activity {payload['days_tokens_only']}",
        f"silent {payload['days_silent']}",
    ]
    if payload["days_receipt_billed"]:
        # A fifth term, so the four printed states still add up to the window.
        parts.insert(1, f"receipt bills, transcripts silent {payload['days_receipt_billed']}")
    lines.append("  DAYS: " + " | ".join(parts))
    lines.append(
        f"  totals      receipt {_fmt(payload['receipt_tokens_in_window'])} | "
        f"transcripts {_fmt(payload['transcript_tokens_in_window'])} "
        "-- the two sides are not the same measure"
    )
    block = payload.get("arbitration") or {}
    if block.get("available"):
        # The pair of totals above invites a subtraction, so the difference is
        # measured here instead of being left to the reader.
        head = (
            f"  meter check  {block['days_compared']} day(s) stated by both token meters "
            f"(>= {block['min_tokens']:,}, tolerance {block['tolerance']:.0%})"
        )
        if block["days_below_floor"]:
            head += f" | {block['days_below_floor']} day(s) below the floor do not vote"
        lines.append(head)
        lines.append(f"    receipt                 {_fmt(block['receipt_tokens'])}")
        lines.append(
            f"    transcripts as written  {_fmt(block['transcript_record_sum'])}  "
            "(every usage record)"
        )
        lines.append(
            f"    transcripts deduped     {_fmt(block['transcript_deduped'])}  "
            "(one message counted once)"
        )
        ratios = []
        if block.get("ratio_record_sum") is not None:
            ratios.append(f"receipt / as written {block['ratio_record_sum']:.2f}x")
        if block.get("ratio_deduped") is not None:
            ratios.append(f"receipt / deduped {block['ratio_deduped']:.2f}x")
        if ratios:
            lines.append("    " + " | ".join(ratios))
        # A factor between two totals does not say whether one side counts more
        # messages or larger ones; the split is printed under the factor it
        # multiplies out to.
        lines.extend(_per_message_line(block.get("per_message")) or [])
        evidence_line = _evidence_line(block)
        if evidence_line:
            # The ratio above divides the whole bill by the records that
            # survive. Until its composition is stated, it reads as a constant
            # factor between two meters - and the gap it names is printed a
            # second time, unlinked, as the witness line's missing amount.
            lines.append(evidence_line)
        lines.extend(_attribution_lines(block.get("attribution")))
        if block.get("days_matching_individually") is not None:
            # The aggregate can match while no single day does, so the pairs are
            # printed beside it rather than implied by it.
            lines.append(
                f"    per day      {_basis_phrase(block, 'per_day_basis')}"
                f"{block['days_matching_individually']} of "
                f"{block['days_compared']} day(s) agree with their own pair "
                f"(tolerance {block['tolerance']:.0%}) | "
                f"{block['days_receipt_heavy']} receipt-heavy, "
                f"{block['days_transcript_heavy']} transcript-heavy | "
                f"widest {block['max_day_ratio']:.2f}x ({block['max_day']}), narrowest "
                f"{block['min_day_ratio']:.2f}x ({block['min_day']}) -- {block['per_day_verdict']}"
            )
        if block.get("by_model_rows"):
            # Both axes above sum every model together, so a gap in one model
            # and an opposite gap in another cancel there. This line splits the
            # same days by name and says how much of the excess sits in one.
            axis = (
                f"    by model     {_basis_phrase(block, 'by_model_basis')}"
                f"{block['models_agreeing']} of {block['models_compared']} "
                f"model(s) agree | {block['models_receipt_heavy']} receipt-heavy, "
                f"{block['models_transcript_heavy']} transcript-heavy"
            )
            if block.get("model_ratio_min") is not None:
                # One constant factor and a range of factors are different
                # findings; the counts alone cannot tell them apart.
                axis += (
                    f" | ratio {block['model_ratio_min']:.2f}x..{block['model_ratio_max']:.2f}x"
                )
            if block.get("largest_gap_model"):
                axis += (
                    f" | largest gap {block['largest_gap_model']} "
                    f"({block['largest_gap_share']:.0%} of the excess)"
                )
            axis += f" -- {block['by_model_verdict']}"
            lines.append(axis)
        if block.get("models_receipt_only") or block.get("models_transcript_only"):
            sides = []
            if block.get("models_receipt_only"):
                sides.append(
                    "receipt only: " + ", ".join(block["models_receipt_only"][:4])
                )
            if block.get("models_transcript_only"):
                sides.append(
                    "transcripts only: " + ", ".join(block["models_transcript_only"][:4])
                )
            lines.append(
                "    one side only " + " | ".join(sides)
                + " -- named by one store, counted by neither"
            )
        cells = block.get("cells") or {}
        if cells.get("available"):
            # The three rows above divide by something; none of them accounts
            # for the whole bill. This one puts every (day, model) cell the
            # receipt states into one bucket, so the buckets add up to the day
            # table's own total and the two figures are stated side by side.
            counts, tokens, shares = cells["counts"], cells["tokens"], cells["shares"]
            parts = [
                (
                    f"    by cell      {counts['matched']} of {cells['cells']} cell(s) match the "
                    f"record sum: {shares['matched']:.1%} of the bill "
                    f"({_fmt(tokens['matched'])} of {_fmt(cells['receipt_tokens'])})"
                )
            ]
            named = []
            for name, word in (("short", "short"), ("no_day", "no day"), ("no_model", "no model"),
                               ("over", "over")):
                if counts[name]:
                    named.append(
                        f"{counts[name]} {word} ({_fmt(tokens[name])}, {shares[name]:.1%})"
                    )
            if named:
                parts.append(" | " + ", ".join(named))
            parts.append(f" | {cells['matched_deduped']} match the deduped figure")
            if cells.get("below_floor_cells"):
                parts.append(
                    f" | {cells['below_floor_cells']} cell(s) below the floor "
                    "do not vote"
                )
            lines.append("".join(parts))
            if cells.get("largest_short"):
                row = cells["largest_short"][0]
                lines.append(
                    f"    largest short {row['day']} {row['model']} "
                    f"{_fmt(row['receipt_tokens'])} billed vs {_fmt(row['record_tokens'])} "
                    "written"
                )
            lines.append(f"    cells verdict {cells['verdict']} -- {cells['reason']}")
            prox = cells.get("no_model_proximity") or {}
            if prox.get("available"):
                # The bucket above says "no model" and stops there; the two
                # reasons behind it are answered here or not at all.
                lines.append(_no_model_line(prox))
        names = block.get("names") or {}
        if names.get("available"):
            one = names.get("one_sided") or []
            if not one:
                lines.append(
                    f"    by name      all {names['shared_names']} model name(s) sit on both tables"
                )
            else:
                lines.append(
                    f"    by name      {len(one)} of {len(names['rows'])} name(s) sit on one "
                    f"table only: {_fmt(names['one_sided_record_tokens'])} token(s) on the "
                    f"records side, {_fmt(names['one_sided_receipt_tokens'])} on the receipt"
                )
                for row in one[:3]:
                    lines.append(_name_row(row, names.get("tolerance") or 0.02))
                if len(one) > 3:
                    lines.append(f"      +{len(one) - 3} more name(s)")
            lines.append(f"    names verdict {names['verdict']} -- {names['reason']}")
        witness = block.get("witness") or {}
        if witness.get("available"):
            # The ratios above divide by the records that survive, not by the
            # records the meter read. Until that difference is stated, a total
            # ratio reads as a meter factor.
            day_parts = [f"{witness['days']['exact']} day(s) exact"]
            if witness["days"]["remnant"]:
                day_parts.append(
                    f"{witness['days']['remnant']} short ({_fmt(witness['tokens']['remnant'])} "
                    f"billed, {_fmt(witness['residual_tokens'])} missing)"
                )
            if witness["days"]["absent"]:
                day_parts.append(
                    f"{witness['days']['absent']} absent "
                    f"({_fmt(witness['tokens']['absent'])} billed, no record)"
                )
            if witness["days"]["over"]:
                day_parts.append(
                    f"{witness['days']['over']} heavier in the corpus "
                    f"({_fmt(witness['tokens']['over'])} billed)"
                )
            if witness["days"]["unmeasured"]:
                day_parts.append(f"{witness['days']['unmeasured']} with no record sum")
            line = (
                f"    witness      {' | '.join(day_parts)} -- checked "
                f"{witness['checked_share']:.1%} of {_fmt(witness['receipt_total'])} billed "
                "tokens"
                + (
                    f" above the {witness['min_tokens']:,}-token floor "
                    f"({witness['days_below_floor']} day(s) holding "
                    f"{_fmt(witness['tokens_below_floor'])} token(s) are below it)"
                    if witness.get("days_below_floor")
                    else ""
                )
                + f"; {witness['verdict'].replace('_', ' ')}"
            )
            if witness.get("worst_day"):
                line += (
                    f"; widest short day {witness['worst_day']} "
                    f"{witness['worst_day_ratio']:.2f}x"
                )
            lines.append(line)
            replay = block.get("replay") or {}
            if replay.get("available"):
                # Only witnessed days enter this share: on a day with missing
                # records a dedupe measures the loss, not the repeats.
                lines.append(
                    f"    repeat       {_fmt(replay['replay_tokens'])} of "
                    f"{_fmt(replay['written_tokens'])} token(s) written on "
                    f"{replay['days']} day(s) are the same message written again "
                    f"({replay['replay_share']:.1%}); deduped {_fmt(replay['deduped_tokens'])}, "
                    f"{replay['days_excluded']} day(s) kept out of this share"
                )
            elif replay:
                lines.append(f"    repeat       repeat share not measured -- {replay['reason']}")
            # A short day's own records still dedupe. That rate answers a
            # different question than the share above - it divides by the
            # records present, not by the bill - so it gets its own line and
            # never enters the number above.
            short = (replay or {}).get("short_days") or {}
            if short.get("days"):
                if short.get("share") is None:
                    lines.append(
                        f"    repeat/short not measured on {short['days']} short day(s) -- "
                        f"{short.get('reason')}"
                    )
                else:
                    lines.append(
                        f"    repeat/short {_fmt(short['replay_tokens'])} of the "
                        f"{_fmt(short['written_tokens'])} token(s) {short['days']} short day(s) "
                        f"hold dedupe away ({short['share']:.1%}) -- a rate over the records "
                        f"present, not a share of the {_fmt(short['billed_tokens'])} they bill"
                    )
            presence_line = _record_presence_line(block.get("record_presence"))
            if presence_line:
                # The witness line says how much a short day's records hold. This
                # one says whether the day is missing records or missing tokens
                # inside the records it holds - two findings that read the same
                # amount on the screen above.
                lines.append(presence_line)
            lines.extend(_capture_line(block.get("capture")))
            lines.extend(_settlement_lines(block.get("settlement")))
        # Outside the witness branch on purpose: this partition of the repeats
        # needs no witnessed day, and a corpus with no exact day is exactly
        # where a reader has only this line to tell a resumed copy from a
        # streamed rewrite.
        lines.extend(_file_repeat_lines(block.get("file_repeat")))

    lines.append(f"  meter check: {block.get('verdict')} -- {block.get('reason')}")
    outside_row = (
        f"  outside     {payload['days_outside_window']} day(s) are reached by only one store "
        "- not judged here"
    )
    if payload.get("days_after_receipt"):
        # The union above already holds the tail days. Two overlapping counts
        # on one screen invite an addition, so the union says what it includes.
        outside_row += (
            f", including the {payload['days_after_receipt']} tail day(s) named above"
        )
    lines.append(outside_row)
    gaps = [row for row in payload["rows"] if row["kind"] != "silent"]
    if gaps:
        lines.append("")
        lines.append("  one side holds a record, the other does not:")
        for row in gaps:
            if row["kind"] == "receipt_billed":
                head = (
                    f"{_fmt(row['messages'])} message(s)"
                    if row["messages"] is not None
                    else "no activity row"
                )
                # Saying this in one line is the point, not a style choice: a
                # row that only fits by breaking after "token(s)" leaves the
                # date on one line and the absence on the next, and the reader
                # has to pair them up. "billed" carries the receipt side, so the
                # verb does the work the dropped words used to do.
                lines.append(
                    f"    {row['date']}  {head}  {_fmt(row['receipt_tokens'])} "
                    "token(s) billed, no transcript"
                )
            elif row["kind"] == "activity_only":
                lines.append(
                    f"    {row['date']}  {_fmt(row['messages'])} message(s)  no token record"
                )
            else:
                lines.append(
                    f"    {row['date']}  no activity row  {_fmt(row['tokens'])} token(s)"
                )
    silents = [row["date"] for row in payload["rows"] if row["kind"] == "silent"]
    if silents:
        lines.append("")
        runs = _date_runs(silents)
        if len(runs) == 1:
            lines.append(
                f"  silent {len(silents)} day(s): {_range(silents[0], silents[-1])} "
                "-- no record on either side, printed as an absence and not as zero"
            )
        else:
            # The range is not the set: name the runs and the record days they
            # enclose, so the count and the two dates cannot be read as one
            # block of silence.
            held = _span_days(silents[0], silents[-1]) - len(silents)
            lines.append(
                f"  silent {len(silents)} day(s) in {len(runs)} run(s), "
                f"{_range(silents[0], silents[-1])} -- {held} day(s) holding a "
                "record inside that span, so those two dates do not bound the "
                "set; no record on either side, printed as an absence and not "
                "as zero"
            )
    lines.append("")
    lines.append(f"VERDICT: {payload['verdict']}")
    lines.append(f"  {payload['reason']}")
    return _receipt(_fold_lines(lines))


RECENT_DAYS_DEFAULT = 7


def recent_window(root, days=RECENT_DAYS_DEFAULT, until=None, max_files=None):
    """Tokens inside a declared trailing window, placed by a recorded day.

    Every other command measures the whole store (`nested`), the whole receipt
    (`scan`) or a pair of windows (`compare`). The question a quota asks is
    narrower - "the last N days" - and it has three ways to be answered wrongly:

    * a window placed by the clock. If the newest record is three weeks old, a
      "last 7 days" window computed from today is empty, and an empty window
      reads as zero usage. Here the anchor is the newest *recorded* day unless
      `--until` supplies one, and the payload says which it was.
    * a total that hides the days it does not cover. A day inside the window
      with no record makes the sum a floor; the count of those days is printed
      with the total, not left to be inferred from a coverage line elsewhere.
    * records with no timestamp. They belong to no window, so they are counted
      as tokens *outside* it instead of being dropped from a total the reader
      is told is complete.

    The merge rule is `scan_usage`'s, so this window and `nested`'s lifetime
    total cannot disagree about the same corpus. Nothing is written.
    """
    if days is None or int(days) < 1:
        raise ValueError("--days must be at least 1")
    days = int(days)
    given_anchor = date.fromisoformat(until) if until is not None else None

    scan = scan_usage(root, max_files=max_files)
    observation = _observation(scan["files"], scan["records"], unread=scan["files_skipped"])
    payload = {
        "root": scan["root"],
        "files": len(scan["files"]),
        "files_available": scan.get("files_available", len(scan["files"])),
        "files_capped": max_files,
        "files_skipped": scan["files_skipped"],
        "skipped_lines": scan["skipped_lines"],
        "records": scan["records"],
        "messages": scan["messages"],
        "observation": observation,
        "days_requested": days,
        "dedupe": scan["dedupe"],
        "day_attribution": scan["day_attribution"],
    }

    if observation["verdict"] != "usage_observed":
        # Zero files read, or files that carried no usage: no day can place a
        # window, and a total here would be a claim about nothing read.
        payload.update(
            {
                "verdict": "unobserved",
                "reason": observation["verdict"],
                "window": None,
                "anchor": None,
                "total_tokens": None,
                "tokens": None,
                "rows": [],
                "by_day": [],
                "share_basis": None,
                "raw_record_sum": None,
                "days_with_records": None,
                "missing_days": [],
                "missing_count": None,
                "floor": None,
                "outside_window": None,
            }
        )
        return payload

    day_tables = scan["days"]
    if given_anchor is not None:
        last = given_anchor
        source = "given"
    else:
        last = max(date.fromisoformat(day) for day in day_tables)
        source = "record"
    first = last - timedelta(days=days - 1)

    tokens = {bucket: 0 for bucket in CLAUDE_TOKEN_BUCKETS}
    by_model = {}
    non_cache_by_model = {}
    raw_record_sum = 0
    days_with_records = 0
    missing = []
    by_day = []
    for offset in range(days):
        day = (first + timedelta(days=offset)).isoformat()
        table = day_tables.get(day)
        if table is None:
            missing.append(day)
            # No record is not a zero: the row says the day is uncovered, and
            # carries no number a reader could mistake for a measurement.
            by_day.append({"day": day, "recorded": False, "tokens": None})
            continue
        days_with_records += 1
        by_day.append({"day": day, "recorded": True, "tokens": table["total_tokens"]})
        raw_record_sum += table["naive_tokens"]
        for bucket in CLAUDE_TOKEN_BUCKETS:
            tokens[bucket] += table["by_bucket"][bucket]
        for model, per_model in table["by_model"].items():
            by_model[model] = by_model.get(model, 0) + per_model["total_tokens"]
            # the share is taken over non-cache-read tokens, so the numerator must
            # use the same basis as the denominator or the percentages do not sum
            non_cache_by_model[model] = non_cache_by_model.get(model, 0) + sum(
                per_model["by_bucket"][bucket] for bucket in NON_CACHE_BUCKETS
            )

    tokens_before = 0
    days_before = 0
    tokens_after = 0
    days_after = 0
    for day, table in day_tables.items():
        if day < first.isoformat():
            days_before += 1
            tokens_before += table["total_tokens"]
        elif day > last.isoformat():
            # `--until` can put real days on the far side of the window; they are
            # outside it exactly like the days before, and must be counted there
            days_after += 1
            tokens_after += table["total_tokens"]

    # A window no recorded day falls into has no total: printing 0 there would be
    # the exact reading this command exists to prevent (absence read as zero).
    measured = bool(days_with_records)
    total = sum(tokens.values()) if measured else None
    share_total = sum(tokens[bucket] for bucket in NON_CACHE_BUCKETS) if measured else 0
    rows = []
    for model, model_tokens in sorted(by_model.items(), key=lambda item: (-item[1], item[0])):
        rows.append(
            {
                "model": model,
                "total_tokens": model_tokens,
                "share_tokens": non_cache_by_model.get(model, 0),
                "share_pct": round(non_cache_by_model.get(model, 0) * 100.0 / share_total, 1)
                if share_total
                else None,
                "of_tokens": share_total,
            }
        )

    from_outside = scan["unattributed_tokens"]
    payload.update(
        {
            "verdict": "window_measured" if days_with_records else "no_records_in_window",
            "reason": None,
            "anchor": {"day": last.isoformat(), "source": source},
            "window": {
                "first": first.isoformat(),
                "last": last.isoformat(),
                "days": days,
                "basis": "record_timestamp",
            },
            "total_tokens": total,
            "tokens": tokens if measured else None,
            "rows": rows,
            "by_day": by_day,
            "share_basis": {"name": "non_cache_read_tokens", "tokens": share_total}
            if measured
            else None,
            "raw_record_sum": raw_record_sum if measured else None,
            "days_with_records": days_with_records,
            "missing_days": missing,
            "missing_count": len(missing),
            "floor": bool(missing) and bool(days_with_records),
            "outside_window": {
                "records_without_timestamp": scan["records_without_timestamp"],
                "tokens_without_timestamp": from_outside,
                "days_before_window": days_before,
                "tokens_before_window": tokens_before,
                "days_after_window": days_after,
                "tokens_after_window": tokens_after,
                "tokens": from_outside + tokens_before + tokens_after,
            },
        }
    )
    return payload


def _bucket_text(tokens):
    labels = {
        "input_tokens": "input",
        "output_tokens": "output",
        "cache_creation_input_tokens": "cache_creation",
        "cache_read_input_tokens": "cache_read",
    }
    return ", ".join(f"{labels[bucket]} {tokens[bucket]:,}" for bucket in CLAUDE_TOKEN_BUCKETS)


def _recent_token_lines(payload):
    """The model table, buckets and the repeated-write note for a measured window."""
    out = ["TOKENS IN THE WINDOW (deduped by message id, larger value per bucket)"]
    if payload["rows"]:
        width = max([len(row["model"]) for row in payload["rows"]] + [len("TOTAL")])
        for row in payload["rows"]:
            share = (
                f"{row['share_pct']:5.1f}% of {row['of_tokens']:,} non_cache_read_tokens"
                if row["share_pct"] is not None
                else "share not measured -- the share basis is zero"
            )
            out.append(f"  {row['model']:<{width}}  {row['total_tokens']:>16,}  {share}")
        out.append(f"  {'TOTAL':<{width}}  {payload['total_tokens']:>16,}")
    else:
        out.append(f"  {'TOTAL':<8}  {payload['total_tokens']:>16,}")
    out.append(f"  buckets: {_bucket_text(payload['tokens'])}")
    if payload["tokens"]["cache_read_input_tokens"] and payload["share_basis"]["tokens"]:
        read_share = payload["tokens"]["cache_read_input_tokens"] * 100.0 / (
            payload["share_basis"]["tokens"] + payload["tokens"]["cache_read_input_tokens"]
        )
        out.append(
            f"  cache_read is outside the share basis: {payload['tokens']['cache_read_input_tokens']:,} "
            f"= {read_share:.1f}% of this window's tokens and would drown every other bucket"
        )
    if payload["raw_record_sum"] and payload["raw_record_sum"] != payload["total_tokens"]:
        extra = payload["raw_record_sum"] - payload["total_tokens"]
        pct = extra * 100.0 / payload["total_tokens"] if payload["total_tokens"] else None
        line = f"  raw record sum: {payload['raw_record_sum']:,} ({extra:,} above the deduped total"
        line += f" = {pct:.1f}%" if pct is not None else ""
        out.append(
            line + "; repeated writes of one message, so neither is interchangeable with the other)"
        )
    return out


def _recent_by_day_lines(payload):
    """One row per day in the window, so the floor is auditable instead of described.

    A day no record fell on prints `no record`. It never prints 0: this is the
    same rule the empty-store path follows, applied per day. The rows are the
    window's own day tables, so their sum is the printed total by construction.
    """
    out = [""]
    out.append("BY DAY (one row per day in the window; a blank day is an absence, never a zero)")
    recorded = [row for row in payload["by_day"] if row["recorded"]]
    for row in payload["by_day"]:
        if row["recorded"]:
            out.append(f"  {row['day']}  {row['tokens']:>16,}")
        else:
            out.append(f"  {row['day']}  {'no record':>16}")
    if payload["total_tokens"] is None:
        out.append("  no row carries a number, so there is no sum to take")
    else:
        row_sum = sum(row["tokens"] for row in recorded)
        out.append(
            f"  rows sum to {row_sum:,} = TOTAL ({len(payload['by_day'])} day(s), "
            f"{payload['missing_count']} without a record)"
        )
        out.append(
            "  A blank row is an absence of records, not a measured quiet day: this store only holds "
            "what it wrote,"
        )
        out.append("  so a day it did not write and a day nothing happened look the same in it.")
    return out


def render_recent_window(payload, by_day=False):
    """The printed form: what was read, where the window sits, and what it excludes."""
    out = ["RECENT WINDOW  (tokens inside a declared trailing window)"]
    out.append(f"  source        : {payload.get('source') or payload.get('root')}")
    dedupe = ""
    if payload["messages"] is not None:
        dedupe = f" -> {payload['messages']:,} after dedupe by message id"
    records = payload["records"] if payload["records"] is not None else 0
    out.append(f"  transcripts   : {payload['files']} file(s), {records:,} usage record(s){dedupe}")
    out.append(_observation_line(payload["observation"]))
    cap = _cap_text(payload)
    if cap:
        out.append(cap)

    if payload["window"] is None:
        out.append(
            f"  window        : not measured ({payload['reason']} -- no usage record was read, "
            "so no day can place a window)"
        )
        out.append("")
        out.append(f"VERDICT: {payload['verdict']}")
        out.append(
            "  An empty store is an absence of observation, not an observation of zero usage:"
        )
        out.append("  nothing here says what was used in the last few days, and no total is printed.")
        return _receipt(out)

    window = payload["window"]
    anchor = payload["anchor"]
    out.append(f"  window        : {window['first']}..{window['last']} ({window['days']} day(s), basis={window['basis']})")
    if anchor["source"] == "given":
        out.append(
            f"  anchor        : {anchor['day']} (given, not measured -- no record has to exist on this day)"
        )
    else:
        out.append(
            f"  anchor        : last recorded day {anchor['day']} (measured from the records this run read)"
        )
    out.append("")
    if payload["total_tokens"] is None:
        out.append(
            "  total         : not measured -- no day in the window carries a record, so there is no sum"
        )
    else:
        out.extend(_recent_token_lines(payload))
    if by_day:
        out.extend(_recent_by_day_lines(payload))

    out.append("")
    out.append("COVERAGE")
    if payload["floor"]:
        out.append(
            f"  {payload['days_with_records']} of {payload['days_requested']} day(s) in the window carry a "
            f"record; the total is a floor for those {payload['days_requested']} days, not a full-window measurement"
        )
        shown = payload["missing_days"][:8]
        more = payload["missing_count"] - len(shown)
        line = f"  no record: {', '.join(shown)}"
        line += f" +{more} more" if more > 0 else ""
        out.append(line)
    elif payload["verdict"] == "no_records_in_window":
        out.append(
            "  no record falls inside the window, so nothing here is a measurement of it -- not even a zero"
        )
    else:
        out.append(
            f"  every one of {payload['days_requested']} day(s) in the window carries a record, so the total "
            "covers the window without a gap"
        )
    outside = payload["outside_window"]
    out.append(
        f"  {outside['tokens']:,} token(s) are outside the window: {outside['tokens_without_timestamp']:,} in "
        f"{outside['records_without_timestamp']} record(s) with no timestamp, {outside['tokens_before_window']:,} "
        f"on {outside['days_before_window']} day(s) before it, {outside['tokens_after_window']:,} on "
        f"{outside['days_after_window']} day(s) after it"
    )
    out.append("")
    verdict = payload["verdict"] + (" (floor)" if payload["floor"] else "")
    out.append(f"VERDICT: {verdict}")
    if payload["floor"]:
        out.append(
            "  Days with no record are counted, not assumed quiet: the meter may not have written them, "
            "and this command cannot tell a quiet day from a missing one."
        )
    elif payload["verdict"] == "no_records_in_window":
        out.append(
            "  No day in the window carries a record, so no total is printed: an absence of records is "
            "not an observation of zero usage."
        )
    else:
        out.append("  Every day in the window carries a recorded total; nothing here is interpolated.")
    out.append("")
    out.append(
        "LIMIT: the window is placed by the newest recorded day, not by the clock, so a store whose newest"
    )
    out.append(
        "record is three weeks old reports three weeks ago instead of an empty last week."
    )
    out.append(
        "LIMIT: no price and no quota ceiling is assumed -- this is a token count inside a named window,"
    )
    out.append("not a fraction of a plan allowance.")
    return _receipt(out)


DEFAULT_MIN_TOKENS = 1_000_000
DEFAULT_TOLERANCE = 0.02


def _floor(min_tokens, tolerance):
    """The two arguments that decide a day's verdict, with the defaults made explicit.

    They are printed beside every verdict, so they must also be settable: a floor
    a reader cannot change is a verdict a reader cannot re-run.
    """
    floor = DEFAULT_MIN_TOKENS if min_tokens is None else int(min_tokens)
    tol = DEFAULT_TOLERANCE if tolerance is None else float(tolerance)
    if floor < 0:
        raise ValueError("min_tokens cannot be negative")
    if not 0 <= tol <= 1:
        raise ValueError("tolerance is a fraction of the target, so it must be in [0, 1]")
    return floor, tol


def _undecided_arbitration(floor, tol, reason):
    return {
        "available": False,
        "verdict": "undecided",
        "coverage": "not_read",
        "reason": reason,
        "days": [],
        "days_compared": 0,
        "days_below_floor": 0,
        "days_cache_only": 0,
        "days_transcript_only": 0,
        "days_matching_record_sum": 0,
        "days_matching_merged": 0,
        "days_matching_neither": 0,
        "days_matching_both": 0,
        "cache_tokens": 0,
        "merged_tokens": 0,
        "naive_tokens": 0,
        "worst_day": None,
        "min_tokens": floor,
        "tolerance": tol,
    }


def _tilde(path):
    """Help text is copied into issues and screenshots; keep the home directory out of it."""
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if home and text.startswith(home) else text


def _add_path_arg(parser, default, what):
    """`--path` says which file it opens, and which one it opens when omitted.

    The default is not the same for every command - the stats cache for the
    receipt commands, the projects directory for the transcript commands - so a
    bare `--path PATH` left the reader guessing which of the two they were about
    to hand to the tool.
    """
    parser.add_argument("--path", default=str(default), help=f"{what} (default {_tilde(default)})")


def _add_floor_args(parser):
    """The two numbers that decide a day's verdict, exposed so a reader can re-run it."""
    parser.add_argument(
        "--min-tokens",
        type=int,
        default=None,
        help=(
            "only days at or above this token count may decide the day cross-check "
            f"(default {DEFAULT_MIN_TOKENS:,})"
        ),
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help=(
            "a day counts as a match when the two numbers are within this fraction of each other "
            # argparse formats help with `%` substitution, so a literal percent is `%%`;
            # writing `2%` here crashed `--help` on the two commands that take this floor.
            f"(default {DEFAULT_TOLERANCE} = {round(DEFAULT_TOLERANCE * 100)}%%)"
        ),
    )


def nested_audit(root, max_files=None, cache=None, min_tokens=None, tolerance=None):
    """Totals split by scope, each one stamped, over Claude Code transcripts.

    Every total declares whether it includes descendant sessions and whether
    it is a delta or a cumulative counter.

    Repeated writes of one `message.id` can change the answer, so records are
    merged by id while the raw sum is printed beside the merged total.

    A message seen in both scopes counts as root (a copy in a subagent file is
    not evidence that the work happened there) and the disagreement is counted
    rather than silently resolved.
    """
    scan = scan_usage(root, max_files=max_files)
    files = scan["files"]
    raw_records = scan["records"]
    raw_tokens = scan["naive_tokens"]
    timed = scan["records_timed"]
    untimed = scan["records_without_timestamp"]
    order = scan["order"]
    merged = scan["entries"]
    conflicted = {key for key in order if len(merged[key]["scopes"]) > 1}

    scopes = {
        "all": "root+sidechain",
        "root": "root",
        "sidechain": "sidechain",
    }
    totals = {}
    for scope, includes in scopes.items():
        tokens = {bucket: 0 for bucket in CLAUDE_TOKEN_BUCKETS}
        messages = 0
        days = set()
        for key in order:
            entry = merged[key]
            is_sidechain = entry["scopes"] == {"sidechain"}
            if scope == "root" and is_sidechain:
                continue
            if scope == "sidechain" and not is_sidechain:
                continue
            messages += 1
            days |= entry["days"]
            for bucket in CLAUDE_TOKEN_BUCKETS:
                tokens[bucket] += entry["tokens"][bucket]
        totals[scope] = {
            "includes_descendants": includes,
            "accounting": "delta",
            "dedupe": "message_id_max",
            "messages": messages,
            "tokens": tokens,
            "total_tokens": sum(tokens.values()),
            "window": _window(days, "record_timestamp"),
        }
        if scope == "all":
            transcript_days = days

    deduped_tokens = totals["all"]["total_tokens"]
    observation = _observation(files, raw_records, unread=scan["files_skipped"])
    sidechain_messages = totals["sidechain"]["messages"]
    share_denominator = sum(totals["all"]["tokens"][b] for b in NON_CACHE_BUCKETS)
    share_numerator = sum(totals["sidechain"]["tokens"][b] for b in NON_CACHE_BUCKETS)
    messages = totals["all"]["messages"]

    if deduped_tokens == 0:
        share = {
            "available": False,
            "reason": "no usage-bearing message was read, so no denominator exists",
            "basis": "non_cache_read_tokens",
            "numerator": 0,
            "denominator": 0,
            "pct": None,
            "sidechain_messages": 0,
            "messages": 0,
            "messages_pct": None,
        }
        verdict = "unobserved" if observation["verdict"] == "store_empty" else "no_usage"
    else:
        share = {
            "available": True,
            "reason": None,
            "basis": "non_cache_read_tokens",
            "numerator": share_numerator,
            "denominator": share_denominator,
            "pct": round(100 * share_numerator / share_denominator, 1) if share_denominator else None,
            "sidechain_messages": sidechain_messages,
            "messages": messages,
            "messages_pct": round(100 * sidechain_messages / messages, 1) if messages else None,
        }
        verdict = "nested_confirmed" if sidechain_messages else "no_sidechain"

    cache_tokens = totals["all"]["tokens"]["cache_read_input_tokens"]
    inflation_pct = (
        round(100 * (raw_tokens - deduped_tokens) / deduped_tokens, 1) if deduped_tokens else None
    )
    notes = [
        "cache_read_input_tokens is excluded from the share basis: it is "
        f"{round(100 * cache_tokens / deduped_tokens, 1) if deduped_tokens else 0}% of the deduped total "
        "and would drown every other bucket",
        "records are merged by message id keeping the larger value per bucket "
        "(streaming partial writes repeat a usage); the raw record sum is printed "
        "beside the deduped total rather than discarded",
    ]
    if conflicted:
        notes.append(
            f"{len(conflicted)} message id(s) appear in both scopes; each is counted once, as root, "
            "and the disagreement is printed instead of being resolved silently"
        )

    coverage = {
        "records_timed": timed,
        "records_without_timestamp": untimed,
        "note": _coverage_note(raw_records, untimed),
    }
    cache_days = set()
    cache_day_totals = {}
    cache_window = None
    if cache is not None:
        _cache_by_model, cache_day_totals = _daily_totals(cache)
        cache_days = set(cache_day_totals)
        cache_window = _window(cache_days, "declared_attribution")
    if cache_window is None:
        comparability = {
            "same_window": "unknown",
            "note": (
                "the cache's day table was not read, so only one of the two windows on this machine "
                "is known; pass --cache to place them side by side"
            ),
        }
        days_cache_only = []
    else:
        comparability = _comparability({"window": totals["all"]["window"]}, {"window": cache_window})
        days_cache_only = sorted(cache_days - transcript_days)

    floor, tol = _floor(min_tokens, tolerance)
    if cache is None:
        arbitration = _undecided_arbitration(
            floor,
            tol,
            "no cache day table was read, so nothing on this machine says which of the two totals "
            "is the bill; pass --cache PATH and the verdict is computed instead of assumed",
        )
    else:
        arbitration = crosscheck_days(
            cache_day_totals, {"days": scan["days"]}, min_tokens=floor, tolerance=tol
        )

    windows = {
        "transcript": _window(transcript_days, "record_timestamp"),
        "cache": cache_window,
        "comparability": comparability,
        "days_transcript_only": sorted(transcript_days - cache_days),
        "days_cache_only": days_cache_only,
    }

    return {
        "files": len(files),
        "files_available": scan.get("files_available", len(files)),
        "files_capped": max_files,
        "records_raw": raw_records,
        "observation": observation,
        "coverage": coverage,
        "windows": windows,
        "records_deduped": len(order),
        "dedupe": "message_id_max",
        "accounting": "delta",
        "scope_conflict": len(conflicted),
        "inflation": {
            "raw_tokens": raw_tokens,
            "deduped_tokens": deduped_tokens,
            "duplicate_tokens": raw_tokens - deduped_tokens,
            "pct": inflation_pct,
            "days_with_duplicates": sum(
                1 for day in scan["days"].values() if day["duplicate_tokens"] > 0
            ),
            "worst_day": _worst_duplicate_day(scan["days"]),
            "arbitration": arbitration,
        },
        "totals": totals,
        "share": share,
        "cache_read": {
            "tokens": cache_tokens,
            "share_of_total_pct": (
                round(100 * cache_tokens / deduped_tokens, 1) if deduped_tokens else None
            ),
        },
        "verdict": verdict,
        "notes": notes,
        "files_skipped": scan["files_skipped"],
        "skipped_lines": scan["skipped_lines"],
        "rule": (
            "a total must declare includes_descendants (root / sidechain / root+sidechain), "
            "accounting (delta / cumulative) and a window with its basis (record_timestamp / "
            "declared_attribution); a share must print the count it was taken over"
        ),
    }


def _worst_duplicate_day(days):
    """The day where summing records would have overstated the bill most.

    A corpus-wide percentage says the repeats exist; naming the day is what lets
    someone open the file and check.
    """
    if not days:
        return None
    day = max(days, key=lambda name: days[name]["duplicate_tokens"])
    table = days[day]
    if table["duplicate_tokens"] <= 0:
        return None
    return {
        "day": day,
        "naive_tokens": table["naive_tokens"],
        "merged_tokens": table["total_tokens"],
        "duplicate_tokens": table["duplicate_tokens"],
        "records": table["records"],
    }


def _messages(count):
    return f"{count:,} message" if count == 1 else f"{count:,} messages"


def _cap_text(payload, label="capped"):
    """The one line a `--max-files` inventory owes the reader, or None.

    `--max-files` truncates the inventory before anything is read, so every count
    and total a command prints is over the newest N files only. A screen that
    prints that count and stops is a total that omitted its scope - the defect
    this tool exists to name - so the line states both numbers and which one was
    read. Nothing is printed when the cap did not bite, so an uncapped run is
    byte-identical to before.
    """
    kept = payload.get("files")
    available = payload.get("files_available")
    capped = payload.get("files_capped")
    if not capped or available is None or available <= kept:
        return None
    left = available - kept
    return (
        f"  {label:<13} : {kept:,} of {available:,} file(s) -- newest {capped:,} read, "
        f"other {left:,} never read"
    )


def _window_text(window):
    """A window on one line, basis included: a range without its provenance is half a fact."""
    span = f"{window['first']}..{window['last']}" if window["first"] else "undeclared"
    return f"{span} ({window['days']} day(s), basis={window['basis']})"


def render_nested(payload):
    lines = []
    lines.append("NESTED SPEND  (a total states what it includes and how it was counted)")
    skipped = payload.get("files_skipped") or 0
    if skipped:
        # the record sum beside this count only came from the files that opened,
        # so the count has to name its basis the way the observation line does
        corpus_text = f"{payload['files'] - skipped} of {payload['files']} file(s) read"
    else:
        corpus_text = f"{payload['files']} file(s)"
    lines.append(
        f"  transcripts   : {corpus_text}, {payload['records_raw']:,} usage record(s) "
        f"-> {payload['records_deduped']:,} after dedupe by message id"
    )
    observation = payload["observation"]
    lines.append(_observation_line(observation, NOT_READ))
    cap = _cap_text(payload)
    if cap:
        lines.append(cap)
    lines.append("  totals")
    for scope in ("all", "root", "sidechain"):
        total = payload["totals"][scope]
        lines.append(
            f"    {total['includes_descendants']:<15}: {total['total_tokens']:,} tokens over "
            f"{_messages(total['messages'])}   [{_stamp_text(total)}]"
        )
    share = payload["share"]
    if share["available"] is False:
        lines.append(f"  sidechain share: not printed - {share['reason']}")
    else:
        lines.append(
            f"  sidechain share: {share['pct']}% of {share['denominator']:,} "
            f"{share['basis']} over {_messages(share['messages'])} "
            f"({share['sidechain_messages']:,} of {share['messages']:,} are sidechain messages, "
            f"{share['messages_pct']}%)"
        )
    inflation = payload["inflation"]
    if inflation["pct"]:
        lines.append(
            f"  raw record sum: {inflation['raw_tokens']:,} tokens, "
            f"{inflation['pct']}% above the deduped total = "
            f"{round(1 + inflation['pct'] / 100, 2)}x it; the two numbers differ only by repeated "
            "writes of one message, so neither is interchangeable with the other"
        )
    arbitration = inflation.get("arbitration") or {}
    if arbitration:
        if arbitration.get("verdict") == "undecided":
            lines.append(f"  which total is the bill: unsettled -- {arbitration['reason']}")
        else:
            lines.append(
                f"  which total is the bill: {arbitration['verdict']} over "
                f"{arbitration['days_compared']} comparable day(s) of at least "
                f"{arbitration['min_tokens']:,} tokens (within "
                f"{round(arbitration['tolerance'] * 100)}% counts as a match) -- "
                f"{arbitration['reason']}"
            )
    worst = inflation.get("worst_day")
    if worst:
        lines.append(
            f"  most duplicate records on one day: {worst['day']} - "
            f"{worst['duplicate_tokens']:,} tokens of a {worst['naive_tokens']:,} record sum "
            f"({worst['merged_tokens']:,} merged)"
        )
    lines.extend(_day_store_lines(payload.get("day_store")))
    lines.append(
        f"  cache_read    : {payload['cache_read']['tokens']:,} tokens = "
        f"{payload['cache_read']['share_of_total_pct']}% of the deduped total, outside the share basis"
    )
    if payload.get("files_skipped"):
        lines.append(
            f"  {payload['files_skipped']} file(s) could not be read (counted, not fatal)"
        )
    if payload["skipped_lines"]:
        lines.append(f"  {payload['skipped_lines']} unparseable line(s) counted, not fatal")
    windows = payload["windows"]
    lines.append("")
    lines.append("WINDOWS  (one quantity, two windows on this machine)")
    lines.append(f"  nested  (measured from record timestamps): {_window_text(windows['transcript'])}")
    if windows["cache"] is None:
        lines.append("  compare (declared by the cache's day table): not read -- pass --cache PATH to place both on one line")
        lines.append(f"  -> {windows['comparability']['note']}")
    else:
        lines.append(f"  compare (declared by the cache's day table): {_window_text(windows['cache'])}")
        lines.append(f"  -> {windows['comparability']['note']}")
        if windows["days_transcript_only"]:
            lines.append(
                f"     {len(windows['days_transcript_only'])} day(s) carry transcript usage the cache's day "
                f"table does not list: {_sample(windows['days_transcript_only'], 8)}"
            )
        if windows["days_cache_only"]:
            lines.append(
                f"     {len(windows['days_cache_only'])} day(s) are listed by the cache with no transcript here: "
                f"{_sample(windows['days_cache_only'], 8)}"
            )
        lines.append(
            "     `quotamirror compare` prints the second of these two windows; this command measures the "
            "first, so neither is an unexplained \"claude total\""
        )
    lines.append("")
    lines.append("COVERAGE")
    lines.append(f"  {payload['coverage']['note']}")
    lines.append("")
    lines.append("")
    lines.append("RULE")
    lines.append(f"  {payload['rule']}")
    for note in payload["notes"]:
        lines.append(f"  {note}")
    lines.append(f"  verdict: {payload['verdict']}")
    return _receipt(lines)


CAPTURE_TS = re.compile(r'"timestamp"\s*:\s*"(\d{4}-\d{2}-\d{2})')


def project_dir_name(project):
    """The directory name Claude Code builds from a working directory.

    Transcripts are stored under `~/.claude/projects/<encoded cwd>`, so the
    prompt history's `project` field can be matched to a directory on disk only
    by applying the same encoding: every character outside `[A-Za-z0-9_]`
    becomes a hyphen. Getting this wrong would silently drop every directory
    and report a clean census over an empty join, so it is a function with a
    test rather than an inline expression.
    """
    return "".join(ch if (ch.isalnum() or ch == "_") else "-" for ch in str(project))


def epoch_millis(day):
    """Noon local time on `day`, in epoch milliseconds (history.jsonl's stamp)."""
    stamp = datetime.combine(date.fromisoformat(day), datetime.min.time())
    stamp = stamp.replace(hour=12)
    return int(stamp.timestamp() * 1000)


def _day_of_stamp(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and len(value) >= 10:
        try:
            date.fromisoformat(value[:10])
        except ValueError:
            return None
        return value[:10]
    return None


def _history_prompts(path):
    """project -> {day: prompts}, plus the entry count and the unreadable lines."""
    prompts = {}
    total = 0
    unreadable = 0
    with Path(path).open(errors="ignore") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                unreadable += 1
                continue
            if not isinstance(row, dict):
                unreadable += 1
                continue
            day = _day_of_stamp(row.get("timestamp"))
            project = row.get("project")
            if not day or not project:
                unreadable += 1
                continue
            prompts.setdefault(project, {}).setdefault(day, 0)
            prompts[project][day] += 1
            total += 1
    return prompts, total, unreadable


def _corpus_days(root):
    """directory name -> {day: records}, plus the record count.

    Only the timestamp is parsed: this census asks which days a directory's
    transcripts cover, not what the records cost, and a full JSON decode of a
    2 GB corpus for a day inventory is work the question does not need.
    """
    days = {}
    total = 0
    root_path = Path(root)
    if not root_path.exists():
        return days, total
    for path in root_path.rglob("*.jsonl"):
        if not path.is_file():
            continue
        bucket = days.setdefault(path.parent.name, {})
        with path.open(errors="ignore") as handle:
            for line in handle:
                match = CAPTURE_TS.search(line)
                if not match:
                    continue
                day = match.group(1)
                bucket[day] = bucket.get(day, 0) + 1
                total += 1
    return days, total


def _corpus_cwds(root):
    """working directory -> {directory name: files that carry it}, plus scope.

    A project whose directory name is absent from the store has two possible
    causes and the census is not allowed to merge them: the records may live
    under another directory name (a renamed or moved project - the join can be
    repaired by naming it), or no transcript may carry that working directory at
    all (the store never held the project, so a rename explains nothing).

    Every transcript record carries its own `cwd`, and all the records of one
    file share it, so the first `cwd` in a file is the file's own answer. Files
    that carry none are counted rather than assumed.
    """
    mapping = {}
    scanned = 0
    without = 0
    root_path = Path(root)
    if not root_path.exists():
        return mapping, scanned, without
    needle = '"cwd"'
    for path in root_path.rglob("*.jsonl"):
        if not path.is_file():
            continue
        scanned += 1
        found = None
        try:
            with path.open(errors="ignore") as handle:
                for line in handle:
                    if needle not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    cwd = record.get("cwd")
                    if isinstance(cwd, str) and cwd:
                        found = cwd
                        break
        except OSError:
            without += 1
            continue
        if found is None:
            without += 1
            continue
        mapping.setdefault(found, {}).setdefault(path.parent.name, 0)
        mapping[found][path.parent.name] += 1
    return mapping, scanned, without


def _dirs_on_disk(root):
    """The directory names that exist under the projects root.

    A transcript bucket only exists for a directory that holds `*.jsonl`, so
    `name in corpus` cannot tell an emptied directory from a directory that
    never existed. Those are two different findings: the first is removal, the
    second is a join that failed, and only the second is allowed to say nothing.
    """
    root_path = Path(root)
    if not root_path.exists():
        return set()
    return {path.name for path in root_path.iterdir() if path.is_dir()}


def capture_census(cache, projects_root, history_path, window=None):
    """Was a day with no transcript ever captured, or was it never written?

    The record-rate axis locates a token gap on records the corpus does not
    hold. That is where the evidence on this machine stops - unless a second
    local store survives the same cleanup. The prompt history
    (`~/.claude/history.jsonl`) records the prompts a person typed, with the
    project they were typed in, and it is not the transcript store. So for each
    project directory with prompts, the census compares the days it has prompts
    for against the days its transcripts cover:

    * `hole` - prompts on days the directory's transcripts do not cover, while
      the same directory does hold transcripts on other days. The join is
      calibrated inside that directory, so this is removal, not idleness;
    * `no_records` - prompts and no transcript at all. Work happened, nothing
      survives, and no within-directory calibration exists to say how much;
    * `covered` - every prompt day holds a transcript.

    Two empty joins are not the same finding, and the row no longer prints one
    number for both. A directory that exists on disk with no transcript is a
    removal; a directory name with no directory on disk is a join that failed
    (a renamed or moved project), where a missing transcript says nothing about
    removal. Those prompts are counted apart and never claimed as evidence.

    `window` is the span the surrounding reading judges. The census still reads
    the whole corpus - clipping it would answer a different question than "was
    this ever written" - so the row names the span it counted and how much of
    that count falls inside the window.

    A directory name that matches no directory on disk is still reported: the
    join failing is a finding, and dropping it would make the census look clean.
    """
    block = {
        "available": False,
        "verdict": "not_measured",
        "prompts": 0,
        "prompt_days": 0,
        "unreadable_entries": 0,
        "dirs": [],
        "matched_projects": 0,
        "unmatched_projects": 0,
        "billed_days": 0,
        "billed_days_without_records": 0,
        "no_record_billed_days": [],
        "prompt_dates": [],
        "record_dates": [],
        "history_window": None,
        "of_which_prompted": 0,
        "of_which_unwitnessed": 0,
        "prompts_without_records": 0,
        "prompt_days_without_records": 0,
        "unbacked_window": None,
        "prompts_without_directory": 0,
        "dirs_missing": 0,
        "absent_dirs": {
            "available": False,
            "basis": "first cwd in each transcript file",
            "files_scanned": 0,
            "files_without_cwd": 0,
            "rows": [],
            "counts": {"records_elsewhere": 0, "no_record_anywhere": 0},
            "reason": None,
        },
        "window": [str(window[0]), str(window[1])] if window else None,
        "prompts_without_records_in_window": None,
        "prompt_days_without_records_in_window": None,
        "records": 0,
        "history": str(history_path),
        "projects": str(projects_root),
        "reason": None,
    }
    if not Path(history_path).exists():
        block["reason"] = (
            f"{history_path} is absent, so the only local witness of a typed prompt "
            "is missing and a day with no transcript cannot be told apart from a "
            "day with no work"
        )
        return block
    prompts, total, unreadable = _history_prompts(history_path)
    block["prompts"] = total
    block["unreadable_entries"] = unreadable
    if not prompts:
        block["reason"] = (
            f"{history_path} holds no readable prompt, so there is no witness to "
            "compare a transcript day against"
        )
        return block
    corpus, records = _corpus_days(projects_root)
    block["records"] = records
    on_disk = _dirs_on_disk(projects_root)
    all_prompt_days = set()
    unbacked_by_day = {}
    missing_prompts = 0
    missing_dirs = set()
    rows = []
    for project, days in prompts.items():
        name = project_dir_name(project)
        bucket = corpus.get(name) or {}
        prompt_days = set(days)
        all_prompt_days |= prompt_days
        covered = prompt_days.intersection(bucket)
        holes = prompt_days - covered
        exists = name in on_disk
        if exists:
            # A directory that is there and holds nothing is removal evidence.
            for day in holes:
                unbacked_by_day[day] = unbacked_by_day.get(day, 0) + days[day]
        else:
            # No directory to join to: a failed join, never a removal claim.
            missing_dirs.add(name)
            missing_prompts += sum(days[day] for day in holes)
        row = {
            "project": project,
            "dir": name,
            "dir_exists": exists,
            "matched": name in corpus,
            "prompt_days": len(prompt_days),
            "prompts": sum(days.values()),
            "record_days": len(bucket),
            "records": sum(bucket.values()),
            "covered_days": len(covered),
            "hole_days": len(holes),
            "prompts_on_hole_days": sum(days[day] for day in holes),
            "first_prompt": min(prompt_days) if prompt_days else None,
            "last_prompt": max(prompt_days) if prompt_days else None,
            "first_record": min(bucket) if bucket else None,
            "last_record": max(bucket) if bucket else None,
        }
        if not bucket:
            row["verdict"] = "no_records"
        elif holes:
            row["verdict"] = "hole"
        else:
            row["verdict"] = "covered"
        rows.append(row)
    rows.sort(key=lambda row: (-row["prompts_on_hole_days"], row["project"]))
    block["dirs"] = rows
    block["prompt_days"] = len(all_prompt_days)
    block["matched_projects"] = len([row for row in rows if row["matched"]])
    block["unmatched_projects"] = len([row for row in rows if not row["matched"]])
    billed = {
        row.get("date")
        for row in cache.get("dailyModelTokens") or []
        if isinstance(row, dict) and row.get("date")
    }
    block["billed_days"] = len(billed)
    # The days themselves travel with the counts so a later axis can join one
    # day at a time. A count alone would force every reader to re-read the
    # history to ask which days it meant.
    block["prompt_dates"] = sorted(all_prompt_days)
    # Same reason as prompt_dates: the join weighs one day against the other
    # store's day, so the days themselves travel rather than a bare count.
    block["record_dates"] = sorted(
        {day for bucket in corpus.values() for day in bucket}
    )
    block["history_window"] = (
        [min(all_prompt_days), max(all_prompt_days)] if all_prompt_days else None
    )
    empty = sorted(day for day in billed if not any(day in bucket for bucket in corpus.values()))
    block["no_record_billed_days"] = empty
    block["billed_days_without_records"] = len(empty)
    block["of_which_prompted"] = len([day for day in empty if day in all_prompt_days])
    block["of_which_unwitnessed"] = len([day for day in empty if day not in all_prompt_days])
    block["prompts_without_records"] = sum(unbacked_by_day.values())
    block["prompt_days_without_records"] = len(unbacked_by_day)
    block["unbacked_window"] = (
        [min(unbacked_by_day), max(unbacked_by_day)] if unbacked_by_day else None
    )
    block["prompts_without_directory"] = missing_prompts
    block["dirs_missing"] = len(missing_dirs)
    if missing_dirs:
        # A name with no directory behind it is a failed join. Which join, and
        # whether a rename could repair it, is a question the store can answer:
        # every record carries the working directory it was written in.
        cwds, scanned, without = _corpus_cwds(projects_root)
        absent = block["absent_dirs"]
        absent["files_scanned"] = scanned
        absent["files_without_cwd"] = without
        if not scanned:
            absent["reason"] = (
                "no transcript file in the store could be opened, so no working "
                "directory could be read and an absent name has no cause here"
            )
        elif scanned == without:
            absent["reason"] = (
                f"none of the {_fmt(scanned)} transcript file(s) in the store "
                "carries a working directory, so an absent directory name cannot "
                "be told apart from a renamed one"
            )
        else:
            absent["available"] = True
            absent_rows = []
            for row in rows:
                if row["dir_exists"]:
                    continue
                holders = cwds.get(row["project"]) or {}
                absent_rows.append(
                    {
                        "project": row["project"],
                        "dir": row["dir"],
                        "prompts": row["prompts"],
                        "prompt_days": row["prompt_days"],
                        "cause": (
                            "records_elsewhere" if holders else "no_record_anywhere"
                        ),
                        "holders": [
                            {
                                "dir": name,
                                "records": sum((corpus.get(name) or {}).values()),
                                "days": len(corpus.get(name) or {}),
                            }
                            for name in sorted(holders)
                        ],
                    }
                )
            absent["rows"] = absent_rows
            absent["counts"]["records_elsewhere"] = len(
                [row for row in absent_rows if row["cause"] == "records_elsewhere"]
            )
            absent["counts"]["no_record_anywhere"] = len(
                [row for row in absent_rows if row["cause"] == "no_record_anywhere"]
            )
    if block["window"]:
        low, high = block["window"]
        inside = [day for day in unbacked_by_day if low <= day <= high]
        block["prompts_without_records_in_window"] = sum(
            unbacked_by_day[day] for day in inside
        )
        block["prompt_days_without_records_in_window"] = len(inside)
    calibrated = [row for row in rows if row["verdict"] == "hole"]
    unbacked = [row for row in rows if row["verdict"] == "no_records"]
    # Only a directory that is there and holds nothing speaks about removal.
    removal = [row for row in unbacked if row["dir_exists"]]
    block["available"] = True
    if calibrated:
        block["verdict"] = "capture_holes"
        deepest = calibrated[0]
        block["reason"] = (
            f"{_fmt(deepest['prompts_on_hole_days'])} prompt(s) on "
            f"{deepest['hole_days']} of {deepest['prompt_days']} prompt day(s) in "
            f"{deepest['project']} hold no transcript while "
            f"{deepest['record_days']} day(s) of that directory's transcripts "
            "survive, so those days were captured and then removed rather than "
            "never written"
        )
    elif removal:
        block["verdict"] = "prompt_unbacked"
        block["reason"] = (
            f"{len(removal)} project director{'y' if len(removal) == 1 else 'ies'} "
            "hold prompts and no transcript at all, so work is evidenced while no "
            "transcript survives to say how much of it was written"
        )
        if missing_dirs:
            block["reason"] += (
                f"; {_fmt(missing_prompts)} prompt(s) in {len(missing_dirs)} "
                "directory name(s) with no directory on disk are counted apart - "
                "a failed join, not a removal"
            )
    elif unbacked:
        # Every empty join is a name with no directory behind it, so nothing
        # here can tell removal from a project that moved.
        block["verdict"] = "prompt_join_failed"
        block["reason"] = (
            f"none of the {len(unbacked)} project directory name(s) holding "
            "prompts exists on disk, so their missing transcripts are failed "
            "joins and removal is not claimed"
            + _absent_cause_clause(block["absent_dirs"])
        )
    else:
        block["verdict"] = "no_hole"
        block["reason"] = (
            "every project directory with prompts holds a transcript on each of "
            "its prompt days"
        )
    return block


ABSENT_PROMPT_STATES = ("prompted", "unprompted", "uncovered")


def absent_prompts(settlement, capture):
    """Join the settlement's absent days to the days the prompt history covers.

    `settlement` places the bill on days the corpus holds nothing of, and that
    group is the largest block of spend no other axis divides by anything. The
    capture census reads a second local store, so each absent day can be asked
    one question: was a prompt typed that day?

    Three answers, and a fourth non-answer:

    * `prompted` - the history holds a prompt on that day, so work was asked for
      and no usage record of it survives;
    * `unprompted` - the day sits inside the span the history covers and holds
      no prompt, so nothing local shows work on it;
    * `uncovered` - the day sits outside that span, where a missing prompt is
      not evidence of anything.

    `uncovered` exists so a history that starts after the receipt cannot be read
    as an idle person. Nothing here reads a prompt's text or its project path.
    """
    block = {
        "available": False,
        "reason": None,
        "days": [],
        "counts": {name: 0 for name in ABSENT_PROMPT_STATES},
        "tokens": {name: 0 for name in ABSENT_PROMPT_STATES},
        "history_window": None,
        "record_days": 0,
        "record_days_without_prompts": 0,
        "base_span": None,
        "record_days_in_span": 0,
        "record_days_without_prompts_in_span": 0,
    }
    if not settlement or not settlement.get("available"):
        block["reason"] = (
            "the settlement was not measured on this receipt, so no absent day is named "
            "to join a prompt against"
        )
        return block
    rows = [
        row
        for row in settlement.get("days") or []
        if row.get("state") == "absent" and int(row.get("billed") or 0) > 0
    ]
    if not rows:
        block["reason"] = (
            "no day in this receipt bills without a record, so there is no absent day a "
            "prompt could be joined to"
        )
        return block
    if not capture or not capture.get("available"):
        block["reason"] = (
            (capture or {}).get("reason")
            or "the prompt history was not read, so whether work happened on an absent "
            "day is not answered here"
        )
        return block
    dates = sorted({str(day) for day in capture.get("prompt_dates") or []})
    if not dates:
        block["reason"] = (
            "the prompt history was read without recording which days it covers, so a "
            "missing prompt cannot be told apart from an uncovered day"
        )
        return block
    window = capture.get("history_window") or [dates[0], dates[-1]]
    first, last = str(window[0]), str(window[1])
    block["available"] = True
    block["history_window"] = [first, last]
    known = set(dates)
    record_days = {str(day) for day in capture.get("record_dates") or []}
    block["record_days"] = len(record_days)
    block["record_days_without_prompts"] = len(record_days - known)
    # The base rate is answered inside the span the absent days live in: the
    # receipt's own day table. The wider history is kept beside it, labelled.
    span_days = sorted(
        {str(row.get("day")) for row in settlement.get("days") or [] if row.get("day")}
    )
    if span_days:
        block["base_span"] = [span_days[0], span_days[-1]]
        in_span = {day for day in record_days if span_days[0] <= day <= span_days[-1]}
        block["record_days_in_span"] = len(in_span)
        block["record_days_without_prompts_in_span"] = len(in_span - known)
    for row in rows:
        day = str(row.get("day"))
        billed = int(row.get("billed") or 0)
        if day in known:
            state = "prompted"
        elif day < first or day > last:
            state = "uncovered"
        else:
            state = "unprompted"
        block["days"].append({"day": day, "billed": billed, "prompt": state})
        block["counts"][state] += 1
        block["tokens"][state] += billed
    return block


def _absent_prompt_line(join):
    """One sentence over the join, saying which side of the history each day is on."""
    if not join or not join.get("available"):
        return ""
    counts = join["counts"]
    total = sum(counts.values())
    if not total:
        return ""
    parts = []
    if counts["prompted"]:
        parts.append(
            f"{counts['prompted']} hold a prompt typed that day, so work was asked for "
            "and no usage record of it survives"
        )
    if counts["unprompted"]:
        stem = f"{counts['unprompted']} hold none on a day the history covers"
        span = join.get("base_span")
        in_span = join.get("record_days_in_span") or 0
        whole = join.get("record_days") or 0
        hist_first, hist_last = join["history_window"]
        if span and in_span:
            # The neighbouring count, on the corpus the question is asked of:
            # absence of a prompt is not absence of work, and here is how often
            # the two parted. The figure names its own denominator span.
            stem += (
                ", which is not a day without work here: "
                f"{join['record_days_without_prompts_in_span']} of the {in_span} "
                f"day(s) holding a record in {span[0]}..{span[1]} hold no prompt"
            )
            if whole > in_span:
                stem += (
                    f", and {join['record_days_without_prompts']} of the {whole} "
                    f"over the history's span {hist_first}..{hist_last}"
                )
        elif span and whole:
            # The receipt's table holds no record day, so no in-span rate can be
            # counted; say that, then give the wider one with its own span.
            stem += (
                f", and no day inside the receipt's span {span[0]}..{span[1]} holds "
                "a record, so the only base rate here is "
                f"{join['record_days_without_prompts']} of the {whole} day(s) holding "
                f"a record across the history's span {hist_first}..{hist_last} hold "
                "no prompt"
            )
        elif whole:
            stem += (
                ", which is not a day without work here: "
                f"{join['record_days_without_prompts']} of the {whole} day(s) holding "
                f"a record over the history's span {hist_first}..{hist_last} hold no "
                "prompt"
            )
        else:
            stem += (
                ", and how often a day without a prompt still holds a record is "
                "not measured here"
            )
        parts.append(stem)
    if counts["uncovered"]:
        first, last = join["history_window"]
        parts.append(
            f"{counts['uncovered']} sit outside the history's span {first}..{last}, "
            "where a missing prompt is not evidence"
        )
    return f"of the {total} absent day(s), " + "; ".join(parts)


def _wrap(prefix, text, width=80):
    """One hanging-indent paragraph: `prefix` on the first line, aligned after."""
    words = str(text).split()
    lines = []
    current = prefix
    for word in words:
        if not current.strip():
            candidate = f"{current}{word}"
        else:
            candidate = f"{current} {word}"
        if _display_width(candidate) > width and current.strip() != prefix.strip():
            lines.append(current)
            current = " " * len(prefix) + word
        else:
            current = candidate
    lines.append(current)
    return lines


def _fit(lines, width=80):
    """Reflow any line wider than `width`, hanging under its own label.

    A receipt is read in a terminal, so a 230-column row is a row nobody reads:
    the number carrying the claim is the one scrolled off. This is a reflow, not
    an edit -- the same words in the same order, regrouped, so the facts do not
    change with the wrap point. A labelled row (`  share: ...`) keeps its value
    column as the hanging indent; an unlabelled paragraph keeps its own indent.
    """
    out = []
    for line in lines:
        # Columns, not characters: a model name or a path can be wide. Every
        # command's screen leaves through _receipt -> _fit, so this is the one
        # place the 80-column promise is kept for all of them.
        if _display_width(line) <= width:
            out.append(line)
            continue
        labelled = re.match(r"^(\s*)([^\s][^:]{0,38}:\s+)(\S.*)$", line)
        if labelled and len(labelled.group(1)) + len(labelled.group(2)) <= width - 24:
            # `_wrap` puts its own separator between prefix and first word, so a
            # prefix holding the label's trailing space prints a double space
            # after the colon. Build the value column exactly: label, one space,
            # and every continuation indented to the column the value starts in.
            label = labelled.group(1) + labelled.group(2).rstrip()
            indent = " " * (len(label) + 1)
            words = labelled.group(3).split()
            if len(indent) + _display_width(words[0]) > width:
                # A path or an identifier is one word: splitting it would print
                # something that is not the value. Give the label its own line so
                # the only over-wide line is the token itself, never a sentence.
                # A token that alone fills the screen hangs under nothing: an
                # indent would be the only thing pushing it past the width.
                hang = indent if _display_width(words[0]) <= width - len(indent) else ""
                out.append(label)
                out.extend(_wrap(hang, " ".join(words), width))
                continue
            current = f"{label} {words[0]}"
            rows = []
            for word in words[1:]:
                candidate = f"{current} {word}"
                if _display_width(candidate) > width:
                    rows.append(current)
                    current = indent + word
                else:
                    current = candidate
            rows.append(current)
            out.extend(rows)
        else:
            indent = " " * (len(line) - len(line.lstrip()))
            out.extend(_wrap(indent, line.strip(), width))
    return out


def _receipt(lines, width=80):
    """Every receipt leaves print() through here.

    `nested` got the 80-column contract first and every other command was left
    unmeasured; on a real cache and a real corpus seven of ten printed rows up
    to 218 columns wide, so the row carrying the verdict was the row that
    scrolled off. A chokepoint is cheaper than remembering: a new command that
    builds its lines gets the same contract for free, and no command can drift
    back to assuming a 230-column terminal.
    """
    return "\n".join(_fit(lines, width)) + "\n"


def _refuse(message, width=80, prefix=True):
    """A refusal leaves through here for the same reason a receipt does.

    Every screen is folded to 80 columns, but the refusals were not: a store
    path holding East Asian characters, or a sentence hand-wrapped to the wrong
    width, printed a line the reader had to scroll sideways to finish -- and a
    refusal nobody finishes reading is a refusal nobody follows. The text is
    refolded, never reworded: the same words in the same order, so a message
    that already fits prints byte-identically to before.

    `prefix=False` is for text that already carries its own first word
    (argparse's `usage:` block and its `quotamirror: error:` sentence): each
    line keeps its own indentation and gains nothing. That is the whole reason
    this function can also serve the parser -- one exit for stderr, or a
    second writer quietly escapes the contract.
    """
    rows = []
    for line in str(message).splitlines() or [""]:
        words = line.split()
        if not words:
            rows.append(("", 0))
            continue
        if prefix:
            lead = "quotamirror: "
        else:
            lead = line[: len(line) - len(line.lstrip())]
        hanging = " " * len(lead)
        current = lead + words[0]
        rows.append((current, len(hanging)))
        for word in words[1:]:
            candidate = f"{current} {word}"
            if _display_width(candidate) <= width:
                current = candidate
                rows[-1] = (current, len(hanging))
            else:
                current = hanging + word
                rows.append((current, len(hanging)))
    for row, hang in rows:
        # A path is one word: splitting it would print something that is not the
        # path. When the token alone fills the screen the indent hangs under
        # nothing, so the only over-wide line is the token itself.
        if _display_width(row) > width and _display_width(row.strip()) > width - hang:
            row = row.strip()
        print(row, file=sys.stderr)


class _HelpFormatter(argparse.HelpFormatter):
    """Help that never splits a word at a hyphen.

    argparse wraps with `break_on_hyphens=True`, so once a long option name widened
    the flag column `scan --help` printed `(default ~/.claude/stats-` / `cache.json)`
    -- a default the reader cannot copy, from the command they run first. A token
    too long for its column now overflows it, where the whole value is visible.

    The wrap happens in `textwrap.wrap` inside `_split_lines`, not through this
    formatter's own instance attributes, so the flag has to be set on that call.
    """

    def _split_lines(self, text, width):
        text = self._whitespace_matcher.sub(" ", text).strip()
        import textwrap

        return textwrap.wrap(text, width, break_on_hyphens=False)


class _RefusalParser(argparse.ArgumentParser):
    """The parser's refusals leave through _refuse like every other one.

    The parser was the one writer of refusals this tool did not own: a mistyped
    command printed a 170-column `invalid choice` line and an 85-column usage
    line, on the same terminal where a hand-written refusal printed one folded
    sentence. `error()` is the only stderr path argparse has for a bad command
    line, so folding the two pieces it prints -- the usage block, then the
    sentence -- keeps a single writer for stderr. Help is untouched: it goes to
    stdout, still formatted by argparse.
    """

    def error(self, message):
        usage = self.format_usage().rstrip("\n")
        if usage:
            _refuse(usage, prefix=False)
        _refuse(f"{self.prog}: error: {message}", prefix=False)
        raise SystemExit(2)

    def __init__(self, *args, **kwargs):
        # Every subparser is built from this class too, so the formatter that
        # refuses to split a word at a hyphen is the one the whole CLI uses.
        kwargs.setdefault("formatter_class", _HelpFormatter)
        super().__init__(*args, **kwargs)


def render_capture(payload):
    lines = ["CAPTURE - was a day with no transcript captured or never written?", ""]
    if not payload.get("available"):
        lines.extend(_wrap("  not measured -- ", payload.get("reason") or ""))
        return _receipt(lines)
    lines.extend(
        _wrap(
            "  prompts   ",
            f"{_fmt(payload['prompts'])} prompt(s) over {payload['prompt_days']} "
            "day(s) in the prompt history",
        )
    )
    lines.extend(
        _wrap(
            "  dirs      ",
            f"{payload['matched_projects']} with a surviving transcript, "
            f"{payload['unmatched_projects']} with none"
            + (
                f" ({payload['dirs_missing']} of those names with no directory "
                "on disk)"
                if payload.get("dirs_missing")
                else ""
            ),
        )
    )
    lines.append("")
    for row in payload["dirs"]:
        lines.extend(_wrap("  ", row["project"]))
        if row["verdict"] == "no_records":
            lines.extend(
                _wrap(
                    "    ",
                    f"{row['prompt_days']} prompt day(s), no transcript - "
                    f"{_fmt(row['prompts'])} prompt(s) unanswered by any record"
                    + (
                        " - no directory on disk, so nothing could be joined"
                        if not row.get("dir_exists")
                        else ""
                    ),
                )
            )
        else:
            lines.extend(
                _wrap(
                    "    ",
                    f"{row['hole_days']} of {row['prompt_days']} prompt day(s) hold "
                    f"no transcript ({_fmt(row['prompts_on_hole_days'])} prompt(s)) "
                    f"-- {row['verdict']}",
                )
            )
            lines.extend(
                _wrap(
                    "    ",
                    f"records {row['first_record']}..{row['last_record']} against "
                    f"prompts {row['first_prompt']}..{row['last_prompt']}",
                )
            )
    lines.append("")
    absent = payload.get("absent_dirs") or {}
    if absent.get("rows"):
        # A name with no directory behind it is a failed join. The records may
        # still be there under another name, and this is where that is said.
        for row in absent["rows"]:
            if row["cause"] == "records_elsewhere":
                holder = row["holders"][0]
                detail = (
                    f"stored under {holder['dir']} ({_fmt(holder['records'])} "
                    "record(s)) - the name moved and the records did not"
                )
            else:
                detail = (
                    "no directory under its own name and no transcript anywhere "
                    "in the store names this path as its working directory"
                )
            lines.extend(_wrap("  absent    ", f"{row['project']}: {detail}"))
        if absent.get("files_without_cwd"):
            lines.extend(
                _wrap(
                    "  scope     ",
                    f"{_fmt(absent['files_scanned'])} file(s) read for a working "
                    f"directory, {_fmt(absent['files_without_cwd'])} with none",
                )
            )
        lines.append("")
    lines.extend(
        _wrap(
            "  billed    ",
            f"{payload['billed_days_without_records']} day(s) bill and hold no "
            f"record: {payload['of_which_prompted']} carry prompts typed that day, "
            f"{payload['of_which_unwitnessed']} carry none",
        )
    )
    lines.extend(_wrap("  verdict   ", f"{payload['verdict']} -- {payload['reason']}"))
    lines.append("")
    if payload.get("verdict") == "prompt_join_failed":
        # The row above just said the lookup failed; the footer may not then
        # read the same empty join as a lost day.
        lines.extend(
            _wrap(
                "  read:     ",
                "the directory these prompts name is not on disk, so the empty "
                "join names a failed lookup and not a lost day; what removed it "
                "is not answered here",
            )
        )
    else:
        lines.extend(
            _wrap(
                "  read:     ",
                "a prompt day with no transcript is a day the store lost, not a day "
                "without work; what removed it is not answered here",
            )
        )
    return _receipt(lines)


def _absent_cause_clause(absent):
    """What the store says about the names the join could not find.

    Two causes, two sentences: records that sit under another directory name
    (the join can be repaired by naming it), and paths no transcript ever
    carried (a rename explains nothing). Nothing prints unless the axis was
    measured, so an unreadable store reads exactly as it did before.
    """
    if not absent or not absent.get("available"):
        return ""
    elsewhere = [
        row for row in absent.get("rows") or [] if row["cause"] == "records_elsewhere"
    ]
    nowhere = [
        row for row in absent.get("rows") or [] if row["cause"] == "no_record_anywhere"
    ]
    text = ""
    if elsewhere:
        holder = elsewhere[0]["holders"][0]
        text += (
            f"; {len(elsewhere)} of them are stored under "
            f"{_fit_name(holder['dir'], 40)} "
            f"({_fmt(holder['records'])} record(s)), so the name moved and the "
            "records did not"
        )
    if nowhere:
        which = "the other " if elsewhere else ""
        text += (
            f"; no transcript in the store carries {which}{len(nowhere)} path(s) as "
            "its own working directory, so a renamed directory does not explain them"
        )
    return text


def _capture_line(block):
    """The quiet row: which side of the capture question this corpus is on."""
    if not block or not block.get("available"):
        return []
    if block.get("verdict") == "capture_holes":
        deepest = next(
            row for row in block["dirs"] if row["verdict"] == "hole"
        )
        return _wrap(
            "  capture    ",
            f"{deepest['hole_days']} of {deepest['prompt_days']} prompt day(s) in "
            f"{deepest['project']} hold no transcript while "
            f"{deepest['record_days']} do, so those days were captured and removed",
        )
    if block.get("verdict") == "prompt_unbacked":
        first, last = block["unbacked_window"]
        sentence = (
            f"{_fmt(block['prompts_without_records'])} prompt(s) over "
            f"{block['prompt_days_without_records']} day(s) ({first}..{last}) have "
            "no transcript at all"
        )
        # The census reads the whole history, so inside a narrowed reading the
        # row says which slice of its own count the window holds.
        window = block.get("window")
        if window:
            inside_days = block.get("prompt_days_without_records_in_window") or 0
            inside = block.get("prompts_without_records_in_window") or 0
            if inside_days:
                sentence += (
                    f"; {_fmt(inside)} of them on {inside_days} day(s) inside "
                    f"{window[0]}..{window[1]}"
                )
            else:
                sentence += f"; none of them falls inside {window[0]}..{window[1]}"
        if block.get("dirs_missing"):
            sentence += (
                f"; {_fmt(block['prompts_without_directory'])} prompt(s) in "
                f"{block['dirs_missing']} directory name(s) with no directory on "
                "disk were not counted, a failed join and not a removal"
            )
            sentence += _absent_cause_clause(block.get("absent_dirs"))
        return _wrap("  capture    ", f"{sentence} -- prompt_unbacked")
    if block.get("verdict") == "prompt_join_failed":
        return _wrap(
            "  capture    ",
            f"none of the {block['dirs_missing']} project directory name(s) holding "
            "prompts exists on disk, so their missing transcripts are failed joins "
            "and removal is not claimed"
            + _absent_cause_clause(block.get("absent_dirs"))
            + " -- prompt_join_failed",
        )
    return ["  capture    every prompt day holds a transcript -- no_hole"]


def _partial_share_line(block):
    """Both losses of a partial capture, as shares, in one sentence.

    The group row above prints how many tokens a partial day billed and how many
    the corpus recorded. It does not say that the calls are missing in a
    different proportion than the tokens, so a reader can easily carry one share
    over to the other. This line prints both against their own denominator.
    """
    rows = [row for row in block.get("days") or [] if row.get("state") == "partial"]
    receipt_calls = sum(int(row.get("receipt_tool_calls") or 0) for row in rows)
    corpus_calls = sum(int(row.get("corpus_tool_calls") or 0) for row in rows)
    billed = (block.get("totals") or {}).get("partial", {}).get("billed") or 0
    record = (block.get("totals") or {}).get("partial", {}).get("record") or 0
    if not rows or not receipt_calls or not billed:
        # No denominator on one side means no share to state, and a "0.0%"
        # invented here would read as a measured zero.
        return None
    return (
        f"the {len(rows)} partial day(s) hold {corpus_calls / receipt_calls:.1%} of the calls "
        f"the receipt counted and {record / billed:.1%} of their bill"
    )


def _settlement_lines(block):
    """The one row on this screen with no denominator in it.

    Every other axis divides the bill by the records that survive and argues
    about the quotient. This one counts tool calls on both sides - the receipt
    states `toolCallCount` per day, the corpus holds the tool_use blocks - so a
    whole day either holds every call or does not, and the groups can be added
    back to the receipt's own day table.

    The groups are printed in full because their sum is the claim: if the
    captured days' gaps are zero and the whole bill still exceeds the record
    sum, the excess sits only on days the corpus holds part of or none of, and
    the reader can check that by adding the group lines.
    """
    if not block or not block.get("available"):
        return []
    totals = block["totals"]
    total_days = len(block["days"])
    prefix = "  settlement   "
    lines = _wrap(
        prefix,
        f"{block['settled_days']} of {total_days} day(s) settled: every tool call the "
        "receipt counted is in the corpus and the bill matches",
    )
    for state, word in (
        ("complete", "complete"),
        ("partial", "partial"),
        ("absent", "absent"),
        ("over", "over"),
        ("no_count", "no count"),
    ):
        group = totals[state]
        if not group["days"]:
            continue
        if state == "absent":
            held = "no record at all"
        elif state == "no_count":
            held = "the receipt counts no tool call"
        else:
            held = f"{_fmt(group['record'])} recorded"
        lines.extend(
            _wrap(
                prefix,
                f"{word} {group['days']} day(s): {_fmt(group['billed'])} billed, "
                f"{held}",
            )
        )
        if state == "absent" and block.get("absent_prompts"):
            # "no record at all" is a fact about this corpus, not about the day:
            # the history can say whether anything was asked for that day.
            join_line = _absent_prompt_line(block["absent_prompts"])
            if join_line:
                lines.extend(_wrap(prefix, join_line))
        if state == "partial":
            # A partial day is short of records AND short of tokens, and the two
            # shortfalls are not the same number. Printing only the amounts lets
            # a reader carry the call share into the bill.
            share_line = _partial_share_line(block)
            if share_line:
                lines.extend(_wrap(prefix, share_line))
    if block["contradicted"]:
        # A day can hold every call and still miss its own record sum. That is
        # the case this axis exists to expose, so it is never left to the
        # verdict line alone.
        worst = block["contradicted"][0]
        lines.extend(
            _wrap(
                prefix,
                f"{len(block['contradicted'])} complete day(s) still differ from their "
                f"records, widest {worst['day']} {_fmt(worst['gap'])} token(s)",
            )
        )
    under = totals["complete"]["days"] - block["settled_days"] - len(block["contradicted"])
    if under > 0:
        # The two rows above say "N settled" and "complete M+1"; without this
        # one they disagree one line apart over a day that is simply too small.
        lines.extend(
            _wrap(
                prefix,
                f"{under} complete day{'s' if under > 1 else ''} below the floor cannot "
                "settle anything",
            )
        )
    lines.extend(_wrap(prefix, f"{block['verdict']}: {block['reason']}"))
    return lines


def _capture_clause(block):
    """The half-sentence a closing verdict may append about removed days.

    The census answers a question the two token meters cannot: whether a billed
    day with no record was ever written. When it locates the missing days inside
    one directory, the meter check's closing words - that the remainder is not
    explained - stop being true on the same screen, so this clause is what the
    sentence reads instead. A census that measured nothing, or one that found
    every prompt day covered, contributes no clause at all: an absence must not
    be dressed as an answer.
    """
    if not block or not block.get("available"):
        return ""
    if block.get("verdict") != "capture_holes":
        return ""
    deepest = next(
        (row for row in block.get("dirs") or [] if row.get("verdict") == "hole"), None
    )
    if not deepest:
        return ""
    return (
        f"the capture row names {deepest['hole_days']} of {deepest['prompt_days']} "
        f"prompt day(s) in {deepest['project']} whose transcripts were captured and "
        "then removed"
    )


# The two closing tails `_quiet_meter_check` writes when it cannot name a cause.
# They are matched whole, so a cause the block DID name is never rewritten.
_CAPTURE_TAILS = (
    "and why those records are absent is not answered here",
    "and the remainder is not explained here",
)


def close_capture_gap(arbitration, capture):
    """Let a measured capture census finish a sentence the meter check could not.

    `_quiet_meter_check` runs before the census, because the census needs the
    receipt, the projects root and the prompt history. Its `neither` branch can
    therefore only say that the remainder is not explained there. When the
    census then names the days, keeping that tail would make the screen
    contradict the row printed under it - the same self-contradiction the record
    rate row already had to fix. Only the two tails above are rewritten, and only
    under verdict `neither`; every other verdict keeps its own words.
    """
    if not isinstance(arbitration, dict) or arbitration.get("verdict") != "neither":
        return arbitration
    clause = _capture_clause(capture)
    if not clause:
        return arbitration
    reason = arbitration.get("reason") or ""
    for tail in _CAPTURE_TAILS:
        if reason.endswith(tail):
            arbitration["reason"] = reason[: -len(tail)] + "and " + clause
            arbitration["answered_by"] = "capture"
            break
    return arbitration


def load_cache(path):
    with open(path, "rb") as handle:
        raw = handle.read()
    if not raw.strip():
        raise ValueError(
            f"{path} is empty ({len(raw)} bytes) - a receipt that was never written, "
            "or one that is being rewritten right now"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{path} is not UTF-8 text (byte 0x{raw[exc.start]:02x} at offset {exc.start}, "
            f"{len(raw)} bytes read)"
        ) from None
    try:
        cache = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{path} is not valid JSON ({exc.msg} at line {exc.lineno} column {exc.colno}, "
            f"{len(raw)} bytes read) - a receipt caught mid-write looks like this, and "
            "nothing is claimed about the tokens it would have held"
        ) from None
    if not isinstance(cache, dict) or not any(k in cache for k in KNOWN_KEYS):
        raise ValueError(f"{path} does not look like a usage cache (no {', '.join(KNOWN_KEYS)})")
    models = cache.get("modelUsage")
    if models is not None:
        if not isinstance(models, dict):
            raise ValueError(f"{path}: modelUsage is not an object")
        for name, entry in models.items():
            if not isinstance(entry, dict):
                raise ValueError(f"{path}: modelUsage[{name!r}] is not an object")
    return cache


DEFAULT_CACHE = Path.home() / ".claude" / "stats-cache.json"


def start_report(path):
    """What this machine has, before any command is chosen.

    A bare invocation used to be a parser error: seven command names and no
    statement about the receipt sitting at the default path. This reads that
    path once and reports only what the file itself says - an absent file is
    "nothing", never a zero.
    """
    path = Path(path)
    payload = {
        "receipt": str(path),
        "readable": False,
        "models": None,
        "days": None,
        "as_of": None,
        "reason": None,
    }
    try:
        cache = load_cache(str(path))
    except OSError as exc:
        payload["reason"] = exc.strerror or str(exc)
        return payload
    except (json.JSONDecodeError, ValueError) as exc:
        reason = str(exc)
        for prefix in (f"{path}: ", f"{path} "):
            if reason.startswith(prefix):
                reason = reason[len(prefix):]
                break
        payload["reason"] = reason
        return payload
    payload["readable"] = True
    models = cache.get("modelUsage")
    payload["models"] = len(models) if isinstance(models, dict) else 0
    days = cache.get("dailyActivity")
    payload["days"] = len(days) if isinstance(days, list) else None
    payload["as_of"] = cache.get("lastComputedDate") or None
    return payload


START_COMMANDS = (
    ("scan", "lifetime tokens per model, and every place a dollar figure is a placeholder"),
    ("units", "fields that are zero on every model while tokens are not"),
    ("recent", "tokens in the last N days, with the days that carry no record named"),
    ("quiet", "which days are silent on both sides, and which only look silent"),
    ("nested", "the same totals split by scope (reads ~/.claude/projects)"),
    ("compare", "two counters side by side (also needs Codex rollouts)"),
)


def render_start(payload):
    lines = [
        "quotamirror - what is on this machine",
        f"  receipt : {_tilde(payload['receipt'])}",
    ]
    if not payload["readable"]:
        lines.append(f"  found   : nothing - {payload['reason']}")
        lines.append(
            "  scope   : this is the only path a bare invocation opens; every command "
            "takes --path FILE"
        )
        return _receipt(lines)
    if not payload["models"]:
        lines.append(
            "  found   : readable, but this receipt carries no modelUsage entries - "
            "no model count to report"
        )
    else:
        parts = [f"{payload['models']} model(s)"]
        if payload["days"] is not None:
            parts.append(f"{payload['days']} day(s) of dailyActivity")
        if payload["as_of"]:
            parts.append(f"as of {payload['as_of']}")
        lines.append(f"  found   : {', '.join(parts)}")
    lines.append(
        "  scope   : the receipt commands open this one path; a transcript command "
        "reads ~/.claude/projects instead"
    )
    lines.append("")
    lines.append("START WITH")
    width = max(len(name) for name, _ in START_COMMANDS)
    for name, blurb in START_COMMANDS:
        lines.append(f"  {name.ljust(width)}  {blurb}")
    lines.append(f"  {'--help'.ljust(width)}  every command, every flag")
    return _receipt(lines)


def main(argv=None):
    parser = _RefusalParser(prog="quotamirror")
    sub = parser.add_subparsers(dest="command")
    scan = sub.add_parser("scan", help="read a usage cache and print a receipt")
    _add_path_arg(
        scan,
        Path.home() / ".claude" / "stats-cache.json",
        "the usage cache to read",
    )
    scan.add_argument("--json", action="store_true", help="machine-readable payload")
    scan.add_argument("--today", default=None, help="YYYY-MM-DD; enables staleness measurement")
    scan.add_argument(
        "--claude-transcripts",
        default=None,
        help=(
            "a Claude transcript directory (~/.claude/projects); adds the days after "
            "the receipt's last one, which no lifetime figure here includes"
        ),
    )
    units = sub.add_parser("units", help="magnitude audit: zero capacities, inferred units, percent scales")
    _add_path_arg(
        units,
        Path.home() / ".claude" / "stats-cache.json",
        "the usage cache whose fields are audited",
    )
    units.add_argument("--json", action="store_true", help="machine-readable payload")
    units.add_argument(
        "--cumulative",
        action="store_true",
        help="add the CUMULATIVE verdict: a running total summed as a daily increment",
    )
    capture = sub.add_parser(
        "capture",
        help=(
            "was a billed day with no transcript captured and removed, or never "
            "written? joins the prompt history against the transcript day table"
        ),
    )
    _add_path_arg(
        capture,
        Path.home() / ".claude" / "stats-cache.json",
        "the usage cache whose billed day table is compared",
    )
    capture.add_argument(
        "--projects",
        default=str(Path.home() / ".claude" / "projects"),
        help="the transcript directory whose day coverage is measured (default ~/.claude/projects)",
    )
    capture.add_argument(
        "--history",
        default=str(Path.home() / ".claude" / "history.jsonl"),
        help=(
            "the prompt history that survives transcript cleanup, read for its "
            "project and day only (default ~/.claude/history.jsonl)"
        ),
    )
    capture.add_argument("--json", action="store_true", help="machine-readable payload")
    loop = sub.add_parser("loop", help="repeat detection over session transcripts (arguments hashed, never printed)")
    _add_path_arg(
        loop,
        Path.home() / ".claude" / "projects",
        "the transcript directory to scan",
    )
    loop.add_argument("--json", action="store_true", help="machine-readable payload")
    loop.add_argument("--max-files", type=int, default=None, help="only the newest N transcripts")
    drift = sub.add_parser(
        "drift",
        help="receipt schema drift: diff this receipt's field set against the last other version recorded",
    )
    _add_path_arg(
        drift,
        Path.home() / ".claude" / "stats-cache.json",
        "the receipt whose field set is diffed",
    )
    drift_shapes = Path.home() / ".cache" / "quotamirror" / "shapes.json"
    drift.add_argument(
        "--store",
        default=str(drift_shapes),
        help=(
            "where field-set snapshots are kept, one per receipt version (paths and type names "
            f"only; default {_tilde(drift_shapes)})"
        ),
    )
    drift.add_argument("--json", action="store_true", help="machine-readable payload")
    drift.add_argument(
        "--no-record", action="store_true", help="compare without writing a snapshot"
    )
    revise = sub.add_parser(
        "revise",
        help=(
            "the same keys read twice: both readings and the signed difference, so a "
            "downward revision is not reported as less usage"
        ),
    )
    _add_path_arg(
        revise,
        Path.home() / ".claude" / "stats-cache.json",
        "the receipt whose counters are read twice",
    )
    revise.add_argument(
        "--store",
        default=str(READING_STORE_DEFAULT),
        help=(
            "where earlier readings are kept, newest 5 per receipt (token numbers under a path "
            f"digest, mode 0600; default {_tilde(READING_STORE_DEFAULT)})"
        ),
    )
    revise.add_argument("--json", action="store_true", help="machine-readable payload")
    revise.add_argument(
        "--no-record", action="store_true", help="compare without recording this reading"
    )
    recent = sub.add_parser(
        "recent",
        help=(
            "tokens inside a declared trailing window placed by a recorded day (last N days; "
            "a floor, not a full-window bill, when days are missing)"
        ),
        add_help=False,
    )
    recent_input = recent.add_argument_group(
        "input", "the transcript directory and how much of it is read"
    )
    recent_place = recent.add_argument_group("window", "where the trailing window sits")
    recent_output = recent.add_argument_group("output", "what the command prints")
    recent_general = recent.add_argument_group("options")
    recent_general.add_argument("-h", "--help", action="help", help="show this help message and exit")
    _add_path_arg(
        recent_input,
        Path.home() / ".claude" / "projects",
        "the transcript directory to measure",
    )
    recent_input.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="only the newest N transcripts (default: None -- every transcript is read)",
    )
    recent_place.add_argument(
        "--days",
        type=int,
        default=RECENT_DAYS_DEFAULT,
        help=f"window length in days, inclusive of the anchor day (default: {RECENT_DAYS_DEFAULT})",
    )
    recent_place.add_argument(
        "--until",
        default=None,
        help=(
            "YYYY-MM-DD anchor for the last day of the window (default: None -- the newest recorded "
            "day is used, so the clock never places the window)"
        ),
    )
    recent_output.add_argument("--json", action="store_true", help="machine-readable payload")
    recent_output.add_argument(
        "--by-day",
        action="store_true",
        help=(
            "print one row per day in the window; a day with no record prints 'no record', never 0 "
            "(the rows sum to the same total, they are not a second accounting)"
        ),
    )
    quiet = sub.add_parser(
        "quiet",
        help=(
            "which days are silent on both sides, and which only look silent: the receipt's "
            "day table against the transcripts' token days"
        ),
    )
    _add_path_arg(
        quiet,
        Path.home() / ".claude" / "stats-cache.json",
        "the receipt whose day table is compared",
    )
    quiet.add_argument(
        "--transcripts",
        default=str(Path.home() / ".claude" / "projects"),
        help="the transcript directory compared against that day table (default ~/.claude/projects)",
    )
    quiet.add_argument(
        "--max-files", type=int, default=None, help="only the newest N transcripts"
    )
    _add_floor_args(quiet)
    quiet.add_argument(
        "--compare-reading",
        metavar="PATH",
        action="append",
        default=None,
        help=(
            "a reading saved earlier (a `quiet --json` payload or its reading block) to compare "
            "this one with; repeat it oldest-first and every neighbouring pair is compared, not "
            "only the last; without it this reading stands alone"
        ),
    )
    quiet.add_argument(
        "--manifest",
        action="store_true",
        help=(
            "carry the name, size, mtime and content hash of every file read inside the reading, "
            f"so a comparison can name the file that moved (capped at {MANIFEST_LIMIT} files)"
        ),
    )
    quiet.add_argument(
        "--store",
        metavar="DIR",
        default=None,
        help=(
            "keep this reading in DIR, so the next run can compare against it without a saved "
            "file; needs --manifest (a stored reading that cannot name a file cannot be chained)"
        ),
    )
    quiet.add_argument("--json", action="store_true", help="machine-readable payload")
    quiet.add_argument(
        "--since",
        default=None,
        metavar="YYYY-MM-DD",
        help=(
            "declared start of the window (default: None -- the window starts where the two "
            "stores' spans meet); use it to ask about a slice instead of the whole receipt, "
            "and the days it leaves out are counted outside"
        ),
    )

    nested = sub.add_parser(
        "nested",
        help=(
            "totals split by scope, each stamped includes_descendants + accounting + a measured "
            "window (Claude transcripts)"
        ),
        add_help=False,
    )
    nested_input = nested.add_argument_group(
        "input",
        "the transcript directory and how much of it is read",
    )
    nested_measure = nested.add_argument_group(
        "measurement",
        "an optional receipt placed beside this command's own measured window",
    )
    nested_thresholds = nested.add_argument_group(
        "day cross-check",
        "the two numbers that decide a day's verdict",
    )
    nested_output = nested.add_argument_group("output", "what the command prints")
    nested_general = nested.add_argument_group("options")
    nested_general.add_argument("-h", "--help", action="help", help="show this help message and exit")
    _add_path_arg(
        nested_input,
        Path.home() / ".claude" / "projects",
        "the transcript directory to measure",
    )
    nested_input.add_argument("--max-files", type=int, default=None, help="only the newest N transcripts")
    nested_measure.add_argument(
        "--cache",
        default=None,
        help=(
            "stats-cache.json whose declared day table is placed beside this command's measured "
            "window; omit and only one of the two windows is known"
        ),
    )
    _add_floor_args(nested_thresholds)
    nested_output.add_argument(
        "--days-store",
        default=None,
        metavar="DIR",
        help=(
            "keep this run's per-day comparison rows in DIR, so the next run can say which "
            "days entered, left or were restated instead of printing a bare different total"
        ),
    )
    nested_output.add_argument("--json", action="store_true", help="machine-readable payload")
    compare = sub.add_parser(
        "compare",
        help=(
            "two harnesses: every total stamped with includes_descendants + accounting + window, "
            "the three witnesses, and the day overlap"
        ),
        add_help=False,
    )
    compare_input = compare.add_argument_group(
        "input",
        "the two receipts and how much of them is read",
    )
    compare_measure = compare.add_argument_group(
        "measurement",
        "an optional second witness placed beside the cache's declared day table",
    )
    compare_thresholds = compare.add_argument_group(
        "day cross-check",
        "the two numbers that decide a day's verdict",
    )
    compare_verdicts = compare.add_argument_group(
        "verdicts",
        "what is computed on top of the two totals",
    )
    compare_output = compare.add_argument_group("output", "what the command prints")
    compare_general = compare.add_argument_group("options")
    compare_general.add_argument("-h", "--help", action="help", help="show this help message and exit")
    compare_input.add_argument(
        "--codex",
        default=str(Path.home() / ".codex" / "sessions"),
        help="rollout directory of the second harness (Codex CLI sessions)",
    )
    _add_path_arg(
        compare_input,
        Path.home() / ".claude" / "stats-cache.json",
        "the claude-side receipt compared with those rollouts",
    )
    compare_input.add_argument(
        "--max-sessions", type=int, default=None, help="only the newest N rollouts"
    )
    compare_measure.add_argument(
        "--claude-transcripts",
        default=None,
        help=(
            "Claude transcript directory; opt-in second measurement of the claude window from record "
            "timestamps, so the cache's declared day table and the records are printed side by side"
        ),
    )
    _add_floor_args(compare_thresholds)
    compare_verdicts.add_argument(
        "--poll-share",
        action="store_true",
        help="add COORDINATION SPEND: share of turns that only polled, always with its denominator",
    )
    compare_output.add_argument("--json", action="store_true", help="machine-readable payload")
    args = parser.parse_args(argv)

    if args.command is None:
        payload = start_report(DEFAULT_CACHE)
        sys.stdout.write(render_start(payload))
        return 0 if payload["readable"] else 2
    if args.command in {"nested", "compare", "quiet"}:
        try:
            _floor(args.min_tokens, args.tolerance)
        except ValueError as exc:
            _refuse(f"{exc}")
            return 2

    max_files = getattr(args, "max_files", None)
    if max_files is not None and max_files < 1:
        _refuse(f"--max-files must be at least 1, got {max_files}")
        return 2

    if args.command == "recent":
        root = Path(args.path)
        if not root.exists():
            _refuse(f"no transcripts at {root}")
            return 2
        if args.days < 1:
            _refuse("--days must be at least 1")
            return 2
        if args.until is not None:
            try:
                date.fromisoformat(args.until)
            except ValueError:
                _refuse(f"--until must be YYYY-MM-DD, got {args.until!r}")
                return 2
        payload = recent_window(root, days=args.days, until=args.until, max_files=args.max_files)
        payload["source"] = str(root)
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            sys.stdout.write(render_recent_window(payload, by_day=args.by_day))
        return 0

    if args.command == "quiet":
        try:
            cache = load_cache(args.path)
        except OSError as exc:
            _refuse(f"cannot read {args.path}: {exc.strerror or exc}")
            return 2
        except (json.JSONDecodeError, ValueError) as exc:
            _refuse(f"{exc}")
            return 2
        root = Path(args.transcripts)
        if not root.exists():
            _refuse(f"no transcripts at {root}")
            return 2
        if args.since is not None:
            try:
                _declared_start(args.since)
            except ValueError as exc:
                _refuse(f"{exc}")
                return 2
        priors = []
        store_dir = None
        corpus = None
        store_prior = None
        store_prior_reason = None
        store_skipped = 0
        if args.store:
            store_dir = Path(args.store)
            if store_dir.is_symlink():
                _refuse(f"refusing symlink reading store: {store_dir}")
                return 2
            if not args.manifest:
                _refuse(
                    "--store needs --manifest: a stored reading that cannot name "
                    "a file cannot be chained"
                )
                return 2
            corpus = store_corpus_key(root)
            if args.compare_reading:
                store_prior_reason = (
                    "--compare-reading was given, so the stored reading is not used as the prior"
                )
            else:
                block, name, taken_at, store_skipped = load_stored_reading(store_dir, corpus)
                if block is not None:
                    store_prior = {"name": name, "taken_at": taken_at}
                    store_prior_reason = None
                    priors.append(block)
                elif store_skipped:
                    store_prior_reason = (
                        f"{store_skipped} stored reading(s) for this corpus could not be read "
                        "as readings"
                    )
                else:
                    store_prior_reason = "no stored reading for this corpus yet"
        scan = scan_usage(root, max_files=args.max_files, manifest=args.manifest)
        for supplied in args.compare_reading or []:
            try:
                priors.append(read_prior_reading(supplied))
            except ValueError as exc:
                _refuse(f"{exc}")
                return 2
        prior = priors[-1] if priors else None
        payload = quiet_days(
            cache,
            scan,
            min_tokens=args.min_tokens,
            tolerance=args.tolerance,
            prior=prior,
            priors=priors,
            since=args.since,
        )
        payload["source"] = str(Path(args.path).resolve())
        payload["transcript_root"] = str(root.resolve())
        payload["files"] = len(scan["files"])
        payload = redact_home(payload)
        if store_dir is not None:
            # The comparison sentence names the flag it lacked; when the store
            # was asked for a prior and holds none, that is the true reason.
            comparison = payload.get("reading_compare") or {}
            if not store_prior and not args.compare_reading and not comparison.get("available"):
                comparison["reason"] = (
                    "no stored reading for this corpus yet and --compare-reading was not "
                    "given, so this reading stands alone"
                )
            try:
                written = store_reading(store_dir, corpus, payload)
            except (OSError, ValueError) as exc:
                _refuse(f"cannot store this reading: {exc}")
                return 2
            payload["reading_store"] = {
                "available": True,
                "corpus": corpus,
                "dir": redact_home({"dir": str(store_dir)})["dir"],
                "name": written["name"],
                "kept": written["kept"],
                "pruned": written["pruned"],
                "skipped": store_skipped,
                "prior": store_prior,
                "prior_reason": store_prior_reason,
            }
        # The capture census asks what the day table cannot: whether a day with
        # no record was ever written. It reads a second store, so it is measured
        # here and rendered inside the same block as the record-rate row.
        arbitration = payload.get("arbitration")
        if isinstance(arbitration, dict):
            arbitration["capture"] = redact_home(
                capture_census(
                    cache,
                    root,
                    Path(args.path).expanduser().parent / "history.jsonl",
                    # The census reads the whole corpus, so a narrowed reading
                    # hands it the window only to say which slice it covers.
                    window=(
                        payload.get("window")
                        if payload.get("window_basis") == "declared"
                        else None
                    ),
                )
            )
            # The census is measured after the meter check, so its finding has
            # to reach the sentence the check already wrote - otherwise the
            # capture row answers a question the line above calls unanswered.
            close_capture_gap(arbitration, arbitration["capture"])
            # The two blocks describe the same days from opposite sides: the
            # settlement names the days that bill with no record, the census
            # names the days the history covers. Joined here, once, where both
            # are already measured - no second read of either store.
            settlement = arbitration.get("settlement")
            if isinstance(settlement, dict):
                settlement["absent_prompts"] = absent_prompts(
                    settlement, arbitration["capture"]
                )
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(render_quiet(payload), end="")
        return 0

    if args.command == "nested":
        root = Path(args.path)
        if not root.exists():
            _refuse(f"no transcripts at {root}")
            return 2
        cache = None
        if args.cache:
            try:
                cache = load_cache(args.cache)
            except OSError as exc:
                _refuse(f"cannot read {args.cache}: {exc.strerror or exc}")
                return 2
            except (json.JSONDecodeError, ValueError) as exc:
                _refuse(f"{exc}")
                return 2
        payload = nested_audit(
            root, max_files=args.max_files, cache=cache,
            min_tokens=args.min_tokens, tolerance=args.tolerance,
        )
        payload["source"] = str(root)
        payload["cache_source"] = args.cache
        if args.days_store:
            store_dir = Path(args.days_store).expanduser()
            corpus = store_corpus_key(root)
            arbitration = (payload.get("inflation") or {}).get("arbitration") or {}
            if not arbitration.get("available"):
                payload["day_store"] = {
                    "available": False,
                    "reason": arbitration.get("reason") or (
                        "no comparable day table was computed, so there is no row to store"
                    ),
                }
            else:
                current = day_table_of(payload)
                # read before writing: the stored table is the baseline this run
                # is compared against, never the table this run just produced
                prior, prior_name, prior_at, skipped = load_day_table(store_dir, corpus)
                try:
                    written = store_day_table(store_dir, corpus, current)
                    payload["day_store"] = {
                        "available": prior is not None,
                        "name": prior_name,
                        "taken_at": prior_at,
                        "skipped": skipped,
                        "rows": len(current["comparable"]),
                        "stored_as": written["name"],
                        "movement": day_movement(prior, current) if prior else None,
                    }
                except (OSError, ValueError) as exc:
                    _refuse(f"cannot use day store {store_dir}: {exc}")
                    return 2
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            sys.stdout.write(render_nested(payload))
        return 0

    if args.command == "compare":
        try:
            cache = load_cache(args.path)
        except OSError as exc:
            _refuse(f"cannot read {args.path}: {exc.strerror or exc}")
            return 2
        except (json.JSONDecodeError, ValueError) as exc:
            _refuse(f"{exc}")
            return 2
        root = Path(args.codex)
        if not root.is_dir():
            _refuse(f"no rollouts at {root}")
            return 2
        if args.claude_transcripts and not Path(args.claude_transcripts).exists():
            _refuse(f"no transcripts at {args.claude_transcripts}")
            return 2
        payload = compare_harnesses(
            root,
            cache,
            max_sessions=args.max_sessions,
            claude_transcripts=args.claude_transcripts,
            min_tokens=args.min_tokens,
            tolerance=args.tolerance,
        )
        payload["source"] = str(root.resolve())
        payload["claude_source"] = args.claude_transcripts
        if args.poll_share:
            payload["poll_share"] = poll_share(root, max_sessions=args.max_sessions)
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            text = render_compare(payload)
            if args.poll_share:
                text += "\n" + render_poll_share(payload["poll_share"])
            sys.stdout.write(text)
        return 0

    if args.command == "revise":
        cache_path = os.path.abspath(args.path)
        try:
            cache = load_cache(cache_path)
        except OSError as exc:
            _refuse(f"cannot read {cache_path}: {exc.strerror or exc}")
            return 2
        except (json.JSONDecodeError, ValueError) as exc:
            _refuse(f"{exc}")
            return 2
        store_path = Path(args.store)
        try:
            # compare against what was already on disk, then append this reading:
            # one reading can only show the present, two make a revision visible
            store = load_readings(store_path)
            payload = revise_report(store, cache_path, cache)
            if not args.no_record:
                record_reading(store_path, cache_path, cache)
        except (OSError, ValueError) as exc:
            _refuse(f"cannot use store {store_path}: {exc}")
            return 2
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            sys.stdout.write(render_revise(payload, recorded=not args.no_record))
        return 0

    if args.command == "drift":
        cache_path = os.path.abspath(args.path)
        try:
            cache = load_cache(cache_path)
        except OSError as exc:
            _refuse(f"cannot read {cache_path}: {exc.strerror or exc}")
            return 2
        except (json.JSONDecodeError, ValueError) as exc:
            _refuse(f"{exc}")
            return 2
        store_path = Path(args.store)
        try:
            # read before writing: the shape sitting in the store is the baseline
            # this receipt is diffed against for a change *inside* one version
            store = load_store(store_path)
            payload = drift_report(store, cache_path, cache)
            if not args.no_record:
                record_shape(store_path, cache_path, cache)
        except (OSError, ValueError) as exc:
            _refuse(f"cannot use store {store_path}: {exc}")
            return 2
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            sys.stdout.write(render_drift(payload))
        return 0


    if args.command == "loop":
        root = Path(args.path)
        if not root.exists():
            _refuse(f"no transcripts at {root}")
            return 2
        payload = loop_audit(root, max_files=args.max_files)
        payload["source"] = str(root)
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            sys.stdout.write(render_loop(payload))
        return 0

    if args.command == "units":
        try:
            cache = load_cache(args.path)
        except OSError as exc:
            _refuse(f"cannot read {args.path}: {exc.strerror or exc}")
            return 2
        except (json.JSONDecodeError, ValueError) as exc:
            _refuse(f"{exc}")
            return 2
        payload = audit_units(cache)
        payload["source"] = args.path
        if args.cumulative:
            payload["cumulative"] = audit_cumulative(cache)
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            text = render_units(payload)
            if args.cumulative:
                text += "\n" + render_cumulative(payload["cumulative"])
            sys.stdout.write(text)
        return 0

    if args.command == "capture":
        try:
            cache = load_cache(args.path)
        except OSError as exc:
            _refuse(f"cannot read {args.path}: {exc.strerror or exc}")
            return 2
        except (json.JSONDecodeError, ValueError) as exc:
            _refuse(f"{exc}")
            return 2
        projects = Path(args.projects).expanduser()
        history = Path(args.history).expanduser()
        payload = capture_census(cache, projects, history)
        payload["source"] = args.path
        payload = redact_home(payload)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            sys.stdout.write(render_capture(payload))
        return 0

    if args.today is not None:
        try:
            date.fromisoformat(args.today)
        except ValueError:
            _refuse(f"--today must be YYYY-MM-DD, got {args.today!r}")
            return 2

    try:
        cache = load_cache(args.path)
    except OSError as exc:
        _refuse(f"cannot read {args.path}: {exc.strerror or exc}")
        return 2
    except (json.JSONDecodeError, ValueError) as exc:
        _refuse(f"{exc}")
        return 2

    payload = summarize(cache, today=args.today)
    if getattr(args, "claude_transcripts", None):
        root = Path(args.claude_transcripts).expanduser()
        if not root.exists():
            _refuse(
                f"--claude-transcripts {args.claude_transcripts}: no such directory, so no "
                "day after the receipt could be measured"
            )
            return 2
        try:
            window = transcript_window(root)
        except OSError as exc:
            _refuse(f"cannot read {args.claude_transcripts}: {exc.strerror or exc}")
            return 2
        payload["beyond_receipt"] = beyond_receipt(payload, window)
    payload["source"] = args.path
    payload = redact_home(payload)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        sys.stdout.write(render_text(payload, source=payload["source"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
