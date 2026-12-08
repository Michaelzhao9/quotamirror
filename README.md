# quotamirror

A local, read-only auditor for AI-agent usage receipts.

Usage meters often expose several totals for the same activity: per-model totals, per-day rollups, running counters, deltas, and repeated transcript records. `quotamirror` compares those views, names their accounting basis, and refuses to turn missing prices or incompatible windows into a plausible-looking bill.

## What it reads

By default the receipt commands open Claude Code's local usage cache at `~/.claude/stats-cache.json`
(per-model totals, per-day rollups, counters and session/message counts).
`--claude-transcripts` adds the JSONL transcripts under `~/.claude/projects`, and `loop` / `nested`
read that transcript store instead of the cache. Nothing else is read. `drift` and `revise` write
their own small stores under `~/.cache/quotamirror`, and `quiet --store DIR` writes one when you
name a directory; every other command writes nothing.

## Why

A receipt can be syntactically valid and still be misleading:

- non-zero tokens with `costUSD: 0.00` may mean “price unavailable,” not “free”;
- daily and model totals may disagree;
- a running counter may be summed as if it were a per-turn delta;
- repeated streamed writes may count one message more than once;
- root and subagent work may be mixed without saying so;
- two totals may cover different date windows;
- a cached receipt may be stale.

`quotamirror` prints the evidence and the denominator behind every verdict. It does not compute provider prices.

## Install

Requires Python 3.9+ and has no runtime dependencies.

```bash
git clone https://github.com/Michaelzhao9/quotamirror.git
cd quotamirror
python3 quotamirror.py --help
```

## Start here

Run with no command and `quotamirror` says what is on this machine before asking you to choose:

```text
$ python3 quotamirror.py
quotamirror - what is on this machine
  receipt : ~/.claude/stats-cache.json
  found   : 9 model(s), 41 day(s) of dailyActivity, as of 2026-10-25
  scope   : the receipt commands open this one path; a transcript command reads ~/.claude/projects instead

START WITH
  scan     lifetime tokens per model, and every place a dollar figure is a placeholder
  units    fields that are zero on every model while tokens are not
  recent   tokens in the last N days, with the days that carry no record named
  quiet    which days are silent on both sides, and which only look silent
  nested   the same totals split by scope (reads ~/.claude/projects)
  compare  two counters side by side (also needs Codex rollouts)
  --help   every command, every flag
```

The counts come from the file, not from an estimate. If nothing is at that path the screen says
`found : nothing - No such file or directory` and exits `2` instead of printing zero models; a file
that is not a receipt names the reason it was rejected.

## Commands

### `scan` — reconcile one receipt

```bash
python3 quotamirror.py scan
python3 quotamirror.py scan --path /path/to/stats-cache.json
python3 quotamirror.py scan --today 2026-01-28
python3 quotamirror.py scan --json
```

Reports per-model and per-day totals, signed gaps, days with activity but no token records, price status, and snapshot age.

A receipt can be recognisable and still hold no `modelUsage` entries — a half-written
cache, or one whose per-model field was renamed. The sum over an empty dict is not a
measurement, so the section prints `not measured` with the reason instead of
`TOTAL 0`, the attribution line refuses to compare one view, and a receipt with no
days at all no longer claims every activity day has a token record. When the day view
(`dailyModelTokens`) does hold tokens, `scan` prints that sum with its day count next
to the refusal, labelled as a lower bound rather than the lifetime total.

A signed gap between the two lifetime views is only readable if the per-day view covers
the same span. `scan` measures that span from the receipt's own two day tables and prints
it with the gap: when the token table starts after the first activity row, the per-day
figure is called a floor over the days it covers and the number of leading activity days
is named. The total line names the view its percentage divides by and keeps the gap's own
sign — on a receipt whose per-model view holds 200,000 tokens, `gap 12,800
(+6.40% of the per-model view)`, not `(6.40%)` — so a shortfall and
an excess cannot print the same number. When the per-model view sums to 0 there is no
denominator, so no percentage is printed and a sentence says why; JSON carries
`gap_share` (absolute, `null` without a denominator), `gap_share_signed` and
`gap_share_of`. Each gap model also prints how many day rows name it and what share of its total
those rows account for, so `300 of 200,000 (0.15%)` and a model the token table
never mentions read differently. That second model prints `no day row`, not `daily 0`: an
absent row is not a row that measured zero. JSON gains `attribution.span_verdict`
(`day_view_is_a_floor`, `same_span`, `not_comparable`), `days_before_day_table`,
`day_table_first`, `gap_models`, `gap_models_without_day_rows`, and per gap `presence`,
`day_rows` and `coverage` (`null` when no row names the model). Nothing outside the
receipt is consulted: a store that holds no per-day record before the table's first date
cannot make that period measurable, so the span is reported as covered or not covered,
never estimated.

**`TOTAL` may be a bill that stopped being written.** On the machine this was measured on,
`~/.claude/stats-cache.json` was last written 2026-10-25 while the transcripts ran on to
2026-12-07: 35 days and 17.6B token(s) behind a line that calls itself lifetime, and the only
way to see it was to run `quiet` and read its tail line. From 0.108.0
`scan --claude-transcripts DIR` measures that second window from the usage records and prints
it under the receipt:

```
BEYOND THIS RECEIPT (measured from the transcripts, not declared by the receipt)
  35 day(s) after 2026-10-25 (2026-10-26 .. 2026-12-07), 17,564,276,284 token(s)
  in usage records
  -- no lifetime figure above includes them; a receipt token and a record token
  are not the same measure
  reading 900 file(s), 176,493 usage record(s)
```

The block never adds the two sides into one "real" lifetime total, because a receipt token is
an attribution total and a transcript token is a usage record: JSON carries `beyond_receipt`
with `days`, `first`, `last`, `tokens`, `files`, `records` and `same_measure: false`. Two
absences are measured as absences and printed with what they were measured over — no day after
the receipt (`no transcript day after 2026-10-25 (900 file(s) read, ...)`, which says the
receipt is the newest reading in this store), and a receipt with no day row at all
(`not measured - ...`). The horizon is the receipt's own far end, the same one `quiet` takes
(the newest day either table reaches, or `lastComputedDate` when that is newer), so a cache
whose day table runs past its `lastComputedDate` cannot make the two commands print different
tails — a test runs both and compares the numbers.

### `units` — audit magnitude and counter shape

```bash
python3 quotamirror.py units
python3 quotamirror.py units --cumulative
python3 quotamirror.py units --json
```

Checks zero capacities, series units inferred by exact arithmetic, suspicious percent scales, monotone cumulative counters, and fine-grained versus coarse totals.

The capacity all-clear states how many models it audited, and changes its sentence when
there were none: `0 modelUsage entries in this receipt - no capacity field can be audited,
and none is claimed to be absent`. An all-clear over zero models is a claim about a file
nobody read; models present with no tokens read `not audited`, because a zero capacity and
an unreported one look identical there.

### `loop` — repeated tool calls

```bash
python3 quotamirror.py loop
python3 quotamirror.py loop --max-files 50 --json
```

Reads session transcripts, hashes tool names plus canonical arguments, and reports exact repeats. Arguments, prompts, file contents, and shell commands are never emitted or stored.

### `drift` — receipt schema changes

```bash
python3 quotamirror.py drift
python3 quotamirror.py drift --json
python3 quotamirror.py drift --no-record
python3 quotamirror.py drift --store ./shapes.json --path ./fixture.json
```

Stores a format-version marker plus a normalized schema: dotted field paths and type names grouped by declared receipt version, with the time that shape was seen. Model dictionary keys are replaced with `<model>`, date-shaped dictionary keys with `<date>`, and the receipt is identified by a SHA-256 digest of its canonical path rather than by the path itself. Model names, receipt values, and the receipt path are not stored. The store is atomically replaced with mode `0600`; a symlink destination is refused. Without `--store` it lives at `~/.cache/quotamirror/shapes.json`, one snapshot per receipt version. Beside each path it stores how many members of the collapsed family carried it - `modelUsage.<model>.costUSD: 8 of 9` - because a field dropped from one model and kept on the other eight produces an identical path set. The same count is kept for list members, so `dailyActivity[].toolCallCount: 40 of 41` is a fact this command can report and a bare path set could not. Those counts are numbers of carriers, never values. A legacy schema-1 store is replaced rather than migrated because its keys may contain the private data this format removes; a schema-2 store is migrated, keeping its baselines and marking that their presence was not recorded.

Two axes, printed separately. **Across versions**: the current receipt against the most recent shape recorded at a *different* version - the opencode 2.2.0 shape, where a field carrying a price was deleted and every meter built on it showed nothing. **Within one version**: the current receipt against the shape already sitting in the store, read *before* this run writes. That second axis exists because a version number is the vendor's claim that the shape did not move, and a harness can drop a field without bumping it; the command used to overwrite the only snapshot it had before anything could be diffed against it. A field that carries a price and disappears at an unchanged version is named as `meter_field_removed` with the line `WITHOUT a version change`. A field that survives on some models and vanishes from others is a different verdict, `meter_field_narrowed`, printed as `NARROWED` with both counts (`8 of 9 model(s) (was 9 of 9)`); a model leaving the receipt entirely is not called a narrowing, because then every field loses one carrier and the shape really is unchanged. That naming needs the same counts read twice at this version (see below); one read prints `possible_narrowing` instead. When the store has nothing at that version the section reads `not measured` and says which of the two reasons applies; no count is printed, because a zero there would be a claim the run cannot make.

A shape recorded by an older build (no timestamp) is still comparable - it just reports `before timestamps were kept` as its baseline. Presence has two axes - keyed families (`<model>`, `<date>`) and list members - and a baseline can carry one without the other. A shape recorded before either existed, or a schema-3 baseline written before list members were counted, is comparable on the path set only: it reports `unchanged_shape_only` and names the axis it never measured (`model / day counts` or `list members`) instead of implying a clean bill, because a field dropped from one member of that family would look exactly the same. A store written by an older build is migrated in place and keeps its baselines.

**The read itself can be wrong.** A receipt that parses but has lost a whole subtree is what a read taken while the file was being written looks like - and it is also what a vendor deletion looks like. Until 0.27.0 the command took the second reading on sight: it named the vanished priced field as removed by the vendor, and then, because recording follows reporting, it replaced the baseline with the short read, so restoring the full file printed ten ADDED fields nobody had added. Both halves are refused now. A read that is a strict subset of the shape recorded at the same version reports `possible_partial_read`, lists the vanished fields with `(unconfirmed)`, and says `baseline kept`; nothing about the vendor is claimed. The same smaller shape read twice is what makes the removal real and lets it be recorded, and the full shape again makes the first read the partial one. The suspicion is remembered as a 16-character digest of the pending shape, not as a second copy of its paths.

**Neither axis can speak from one read.** The two guards above cover a read against a record at the *same* version. The upgrade path had neither: version A has a full shape recorded, the harness publishes version B, and the first read at B is shorter - and that one read was compared straight against A and printed `meter_field_removed`, a vendor deletion asserted from a read nobody had confirmed. A vendor that dropped a subtree and a read taken while the file was being rewritten are the same picture there, and version B has no earlier record to settle it. So a removal-only difference against another version's baseline, on the first read at the current version, is reported as `removal_unconfirmed`: the paths are listed with `(unconfirmed)`, both explanations are named, and no deletion is claimed. The read is still recorded - the same smaller shape read twice at that version is what makes it a `meter_field_removed`, and the fuller shape again means the first read was the short one. A read that also *added* a path is excluded from this guard, because a truncated copy of the baseline cannot have grown, so growth there is unaffected. A *narrowing* - a field gone from some members of a family, which leaves the path set intact - is subtraction too, and from one read it is indistinguishable from an incremental writer caught mid-update, so the first read at a new version reports `narrowing_unconfirmed` with both counts per row and names no narrowing; the same narrower shape read twice is what makes it `meter_field_narrowed`.

**The same ambiguity at an unchanged version.** A narrowing there leaves the path set - and therefore the shape digest - identical, so the guard that catches a shrinking path set had nothing to test, and until 0.31.0 that axis named a narrowing from a single read. It now reports `possible_narrowing`: the older counts stay the baseline, both counts are printed per row with `(unconfirmed)`, no `NARROWED` block appears, and neither does the "a meter that sums across models undercounts" sentence - both would assert the thing the verdict refuses. The challenge is remembered as a digest of the rows themselves (path plus both counts), because the shape cannot tell one narrowing reading from another. The same narrower counts read twice are what make it `meter_field_narrowed` and let them become this version's record; counts that keep moving (`9 of 9` then `8 of 9` then `7 of 9`) are a fresh suspicion every time and never confirm. A read that also grew a path is excluded from this guard for the same reason as on the upgrade path: a truncated copy cannot carry a path its source did not have.

**The record can be the wrong one.** The mirror case had no guard: a receipt that *grew* past the stored shape printed `schema_changed` / `ADDED (10)`, which is the tool asserting a vendor addition from a record nobody ever confirmed - and the first read at a brand-new version is exactly such a record. Each baseline now carries `reads`, the number of reads that produced that exact shape at that version, and one read is not a confirmation. Against a baseline with `reads: 1`, a read that only has more is reported as `possible_short_baseline`: the new fields are listed with `(unconfirmed)`, the two explanations are named (the vendor added them, or the single recorded read was short), and the fuller shape is what gets recorded - a truncated read cannot grow past the record it truncated, so it is strictly more information. The second identical read makes that baseline a record, and only then is a later growth reported as `schema_changed`. Growth against a twice-read baseline is unaffected, and a legacy baseline that never recorded a read count is not reinterpreted (it keeps `schema_changed`).

**The record can be contradicted afterwards.** Confirming a narrowing makes the narrow counts *the record*, and that record had no way to be wrong out loud. A later read in which the carrier is back compared as nothing: the narrowing check looks for counts that fell, the shape is byte-identical, so the verdict was `unchanged` and the sentence was "no priced field lost a carrier" - about the field the tool had itself recorded as lost on 8 of 9 models and which this read holds on 9 of 9. The store was still carrying `narrowing_confirmed_at`, the tool's own claim that it would not happen. Since 0.32.0 a presence gain at an unchanged version is its own verdict: `meter_field_regained` when the field carries a price, `field_regained` otherwise, printed as `REGAINED (n)` with both counts (`9 of 9 model(s) (was 8 of 9)`) and the timestamp of the narrowing it contradicts. A family that *grew* is not a returning carrier - a new model arriving with the field raises both numbers at once - so a row only counts while the family size is unchanged on both sides; the real-corpus probe rolls a 10th model into a narrowed record and the verdict stays `unchanged`. The sentence says what it can support: a stale copy of the older bytes and a record that was simply wrong look the same from here, so the return is not attributed to the vendor, and the fuller read becomes the record (a truncated read cannot grow past what it truncated). The regain is printed even when a bigger verdict takes the paragraph - a read that also loses a whole path reports `possible_partial_read` and still lists the `REGAINED` rows, because a presence gain is a measurement, not a suspicion.

### `revise` — the same keys, read twice

```bash
python3 quotamirror.py revise
python3 quotamirror.py revise --json
python3 quotamirror.py revise --no-record
python3 quotamirror.py revise --store ./readings.json --path ./fixture.json
```

A receipt describes the present, but it is not immutable. The same key read twice can carry a *smaller* number the second time, because the vendor recomputed history. `revise` records one reading — per-model lifetime token totals plus one cell per day and model — and the next run compares against it: both readings, the signed difference, and how many keys were comparable on each side.

Only the downward direction needs no further explanation: a monotone counter cannot un-spend tokens, so a key that reads lower was **revised**, and the report says so instead of calling it less usage. An upward change may be new work or a late write onto an older day, and two readings cannot tell those apart. A key present in only one reading is never counted as zero — it is reported as appeared or absent. A day that the earlier receipt had already declared computed is flagged `closed`, because a change there is the entry being rewritten rather than work landing on it.

The first run prints a first reading and records it; the second is what makes a revision visible. The store keeps the newest five readings per receipt under a SHA-256 digest of the receipt's path, atomically replaced with mode `0600` (a symlink destination is refused). It holds token numbers and model IDs — not paths, prompts, or transcript text. Without `--store` it lives at `~/.cache/quotamirror/readings.json`; both commands print that default in `--help`, because a file the tool writes and does not name is a file the user has to find in the source.

Two cases print a refusal instead of a number. A receipt with no monotone token counter
records `0 keys` and says so — read again and it will still be 0 keys, so no revision can
ever be stated from that pair. And when no key is present in both readings, the net line
reads `net: nothing to sum` rather than `net +0 tokens`: a sum over nothing is not a total.
An absent `lastComputedDate` prints `not recorded in this receipt` instead of `None`.

### `compare` — cross-harness accounting

```bash
python3 quotamirror.py compare
python3 quotamirror.py compare --json --max-sessions 50
python3 quotamirror.py compare --poll-share
python3 quotamirror.py compare \
  --claude-transcripts ~/.claude/projects
```

Compares Codex rollout deltas, running totals, and response records with Claude receipt views. Every total is stamped with scope, accounting mode, window, and basis. Totals from different windows are not subtracted.

`--poll-share` reports coordination-only turns at both request and user-turn granularity, with tokens and turn counts printed beside each percentage.

With `--claude-transcripts`, the CLAUDE section prints the same `observation` line as `nested`, and a scan that read nothing is reported as an unmeasured second window instead of being placed beside the cache's:

```text
  transcript   : not measured -- store_empty -- no transcript file was read under --claude-transcripts, so the second window was never measured (an empty scan is an absence of observation, not an observation of zero usage)
  observation   : store_empty -- 0 file(s) read, 0 usage record(s) read
  cache table  : 2026-05-03..2026-10-25 (38 day(s), basis=declared_attribution)
```

Without the flag the line reads `not_read` and names the flag that would measure it, so the three zeros (unread, empty store, no usage records) never look alike.

### `recent` — tokens inside a declared trailing window

```bash
python3 quotamirror.py recent
python3 quotamirror.py recent --days 30
python3 quotamirror.py recent --days 7 --by-day
python3 quotamirror.py recent --until 2026-10-31 --days 7
python3 quotamirror.py recent --json
```

Answers the "last N days" question without the three ways it is usually answered wrongly.

**The window is placed by a record, not by the clock.** The anchor is the newest day the
transcripts carry; `--until` supplies one instead, and the printed line says which
(`measured from the records this run read` vs `given, not measured`). A store whose newest
record is three weeks old therefore reports three weeks ago, instead of a "last 7 days"
window computed from today that would be empty — and an empty window reads as zero usage.

**A day with no record makes the total a floor, and the floor is printed.** The count of
days inside the window that carry no record is on the same line as the total
(`5 of 7 day(s) in the window carry a record; the total is a floor for those 7 days`), with
the missing dates listed. `VERDICT: window_measured (floor)`. A quiet day and a day the
meter never wrote look identical here, and the command says so rather than picking one.

**`--by-day` prints the window one day per row, and a blank day prints `no record`.** The
total alone cannot be audited: a reader cannot see which days it covers, and a `0` in a
per-day table would be the exact reading this command exists to prevent, so no row ever
carries one. The rows are the window's own day tables, not a second accounting — their sum
is the printed total by construction, and on the corpus they were checked against
`transcript_window`'s day table to the token.

**A window no day falls into prints no total at all.** `--until` can place the window where
the store has nothing (`VERDICT: no_records_in_window`), and a `TOTAL 0` there would say
"zero usage measured" when what happened is that nothing was read. The window and the anchor
are still printed, so the reader can see where the blank sits, and the day rows still name
every day in it — none of them as a number.

**Records with no timestamp belong to no window.** Their tokens are counted as *outside*
the window, beside the tokens on days before and after it, so the total is never presented
as the whole store. On the corpus this was built against that line carries 46 earlier days.

Per-model rows share one basis — non-cache-read tokens, named on every row — and `cache_read`
is printed inside the window but outside the share, with its share of the window beside it.
The raw record sum is printed next to the deduped total when repeated writes of one message
inflate it. Merge rule and day attribution are `nested`'s, so this window and that lifetime
total cannot disagree about the same corpus (there is a test that reads both and subtracts).

### `quiet` — which days are silent, and which only look silent

```bash
python3 quotamirror.py quiet
python3 quotamirror.py quiet --json
python3 quotamirror.py quiet --transcripts ~/.claude/projects --max-files 200
python3 quotamirror.py quiet --json > reading-a.json
python3 quotamirror.py quiet --compare-reading reading-a.json   # what changed since?
python3 quotamirror.py quiet --compare-reading a.json --compare-reading b.json  # walk a chain, oldest first
python3 quotamirror.py quiet --manifest --json > reading-a.json  # ...and name the file
python3 quotamirror.py quiet --manifest --store ./readings       # keep it; the next run finds it
python3 quotamirror.py quiet --manifest --store ./readings       # ...and compares against it
python3 quotamirror.py quiet --since 2026-09-30                  # ask about a slice, not the whole receipt
```

`recent --by-day` can say a day carries no token record. It cannot say *why*, and inside a
single store it never will: a holiday and a day the meter failed to write leave the same shape.
`quiet` does not try to guess from one store. It reads every day table this machine has — the
receipt's `dailyActivity` (messages per day), the receipt's `dailyModelTokens` (tokens per day)
and the transcripts' token days — and reports which side holds a record.

**A day the receipt counts messages on is not quiet.** That is the base rule. The receipt is
a positive statement of its own — it says 900 messages happened — so a day it names while
the transcripts hold nothing is never printed as a blank.

**A day the receipt bills is not unmetered.** `dailyModelTokens` states a token total per day.
When it has a row for a day the transcripts hold nothing for, "no token record" would hide a
number the receipt in hand carries, so the row says whose number it is:

```
  DAYS: measured 24 | receipt bills, transcripts silent 3 | activity without tokens 1 | tokens without activity 0 | silent 40
  totals      receipt 5,040,000 | transcripts 1,260,000 -- the two sides are not the same measure
  meter check  24 day(s) stated by both token meters (>= 1,000,000, tolerance 2%)
    receipt                 4,080,000
    transcripts as written  2,800,000  (every usage record)
    transcripts deduped     1,260,000  (one message counted once)
    receipt / as written 1.46x | receipt / deduped 3.24x
    per message  2,040 receipt vs 900 transcript message(s) | 2,000.0 vs 1,400.0 token(s) each | 2.267x more messages, 1.429x tokens each, together 3.24x -- the gap is in both, and neither factor alone accounts for it
    evidence     14 of 24 day(s) match the record sum exactly, and on those the ratio is 1.00x | the 10 short day(s) carry the gap; the amount they are short by is the missing amount the witness line counts
    per day      against the deduped figure: 0 of 24 day(s) agree with their own pair (tolerance 2%) | 24 receipt-heavy, 0 transcript-heavy | widest 4.20x (2026-09-03), narrowest 2.10x (2026-08-21) -- no_agreement
    by model     against the deduped figure: 0 of 3 model(s) agree | 3 receipt-heavy, 0 transcript-heavy | ratio 3.00x..8.00x | largest gap claude-alpha (71% of the excess) -- every_model_receipt_heavy
    by cell      4 of 10 cell(s) match the record sum: 12.5% of the bill (510,000 of 4,080,000) | 3 short (2,700,000, 66.2%), 1 no model (80,000, 2.0%), 2 no day (790,000, 19.4%) | 0 match the deduped figure | 1 cell(s) below the floor do not vote
    largest short 2026-09-03 claude-alpha 1,900,000 billed vs 620,000 written
    cells verdict partial_record_sum -- some cells match the record sum to the token and some do not, so the bill is partly a write sum and partly a shortfall this corpus cannot fill
    no model     0 of 1 voting cell(s) have another model on the same day inside the 2.0% band; the closest any name came that day is claude-beta at 1.90x on 2026-09-05 -- on those days this spend has no near quantity under any name
    by name      1 of 4 name(s) sit on one table only: 1,500,000 token(s) on the records side, 0 on the receipt
      records only claude-alpha-2 1,500,000 vs claude-alpha-1 1,510,000 on the receipt (0.993x, inside the 2.0% band)
    names verdict name_pairs_found -- 1 name(s) sit on one table only, and 1 of them carry a quantity that exactly one same-family name on the other table holds to within the tolerance -- evidence of one spend under two names, not proof, which is why both figures are printed
    witness      14 day(s) exact | 10 short (2,780,000 billed, 1,280,000 missing) -- checked 31.9% of 4,080,000 billed tokens; exact where evidence survives
  meter check: neither -- neither transcript figure is within tolerance of the receipt, so repeated writes do not account for the gap on their own and the remainder is not explained here

  one side holds a record, the other does not:
    2026-09-03    900 message(s)  receipt bills 4,200 token(s)  transcripts hold none
```

Every figure above is invented to show the shape; a real run prints what its own two stores
hold. The billed tokens are counted separately (`receipt_tokens_billed`) and are never added
into the transcript side; the verdict is `billed_without_transcripts`, because a transcript
total inside such a window is a floor and not a measurement of it. A row that sums to zero, and
a receipt with no such table, do not upgrade a day: a zero states nothing.

**The verdict does not blame an edge it has not measured.** The window judged here is the
intersection of the two spans, so a day it reports on always lies between the first and the
last day the transcripts reach. Until 0.57.0 the reason sentence still said the corpus "does
not reach those days" — a cause contradicted by the `transcripts` span printed above it, since
the days it named sat inside that span. The sentence now counts the billed days that fall
inside the span (`receipt_billed_days_inside_span`) and says what the count supports: all of
them inside, the corpus reaches those dates and holds nothing for them, a hole inside the span
and not its edge; any of them outside, it prints the split instead of the claim.

**A window that ends before the corpus does says where it ends.** The window is the
intersection of the two spans, so a transcript day *after* the receipt's last stated day is
judged by nothing. On a real machine whose cache stopped a month before the transcripts did,
that left a month of activity off the end of the window with no line of the screen saying so:
the two spans above it were the only evidence, and a reader who saw a large silent count had
no reason to compare them. 0.60.0 counts those days, names their span and their token total,
and says the window ends before them:

```
  window      2026-05-03 .. 2026-05-25 (23 day(s))
  tail        2 day(s) after the receipt's last day (2026-05-28 .. 2026-05-31,
              1,200 token(s)), not judged: the window ends there
```

`days_after_receipt`, `transcript_tail` and `transcript_tail_tokens` carry the same three
facts in `--json`. They are not added to `days_in_window` and do not enter any verdict: the
receipt states nothing about those days, so nothing about them is claimed — they are outside
what this comparison can see. A cache that stopped a month early is exactly what a window
with no end noted looks like, and this tool exists to stop that reading.

**A window you declare is the window every axis is measured on.** The default window is the
two stores' shared span, which answers "where do these two disagree". It is the wrong window
for "is *last month* consistent": a six-month receipt whose older days no longer have records
drags every ratio toward the missing months. `--since YYYY-MM-DD` clamps the start, and the
window line says the start was declared rather than computed so a clamped window cannot be
read as a shared span that happens to start there. A start that leaves no shared day is
refused by name (`empty_declared_window`) instead of printing a window of zero measured days,
which would read as agreement.

The clamp used to move only the window line, the day rows and the totals: the `witness`, `by
cell`, `by name`, `record rate` and `settlement` blocks were still built from the receipt's
whole day table, so a 26-day window could be followed by a line counting 36 days — one word
with two tail numbers, and no way to tell a finding from a bug. The clamp now happens once,
on the day-keyed tables themselves, so every block below the window line counts the window it
is printed under; the days cut away stay counted in `days_outside_window` and nowhere else.
The `token meter` row is the one place the two spans are still both true: the table states a
per-day total on 38 days over the receipt's whole span, and the sum is over the 24 of them
inside the window. It prints each with its own count (`24 of them in the window`) rather than
one count beside the other number, because the count a sum is printed next to is the count a
reader divides by — 34,863,942,431 over 38 is 917M a day, over 24 it is 1.45B.
`--json` names the window each axis was measured on (`arbitration.axis_window`, with
`arbitration.axis_window_basis: declared`; both `null` when the window was computed).
Measured on the machine this was written on, `quiet --since 2026-09-30`:

```
  window      2026-09-30 .. 2026-10-25 (26 day(s)), start declared from --since
              (the shared span reaches 2026-05-03); the days before it are
              counted outside
    witness      4 day(s) exact | 11 short (18,463,087,709
                 billed, 17,041,262,748 missing) |
                 9 absent (11,170,277,057 billed, no record)
                 -- checked 15.0% of 34,863,942,431 billed tokens; exact where
                 evidence survives; widest short day 2026-10-09 391.42x
```

The witness's own `receipt_total` is now the same number the `token meter` line states for
the window (34,863,942,431 here), which is the check that the two lines are about one window:
before the clamp reached the axes, the two figures were the window's bill and the receipt's
lifetime bill side by side under one heading. The same applies to cells (`44 cell(s)` in this
window) and to the settlement's day list, whose first and last day are the window's own.

**Two totals printed side by side invite a subtraction, so the difference is measured.** The
transcript corpus can differ from the receipt in one mechanical way a reader can check: a
streamed response may write its usage record more than once, so the same days hold a *record
sum* (every write) and a *deduped* total (one message, largest value per bucket). The
`meter check` block adds the receipt's own day table to both figures over the days both meters
state a number for, prints all three and the two factors, and returns one of
`record_sum_matches` / `deduped_matches` / `both_match` / `neither`. `neither` is a real
answer: it says repeated writes do not account for the gap on their own and leaves the remainder
unexplained rather than picking the nearest cause. Days below `--min-tokens` (default 1,000,000) are counted and do not
vote; `--tolerance` (default 0.02) is the width that decides a match, and both numbers in force
are printed with the verdict so the run can be repeated.

**A factor between two totals is not a statement about what differs.** `receipt / deduped 3.24x`
can come from one store counting more messages, from each message carrying more tokens, or from
both, and the factor alone cannot say which. The `per message` row divides each side's tokens by
its own message count — the receipt's stated `messageCount` for the same days, the scan's distinct
`message.id`s booked on them — and prints both counts, both rates and the two factors they
multiply out to — three decimals each, with their product printed from the unrounded value, so the
two numbers on the row multiply out to the factor printed above it instead of to a neighbouring
one. The verdict is `message_count`, `message_size`, `both` or `both_match` against the
same `--tolerance`. A day votes only when the receipt states a positive count for it *and* the
scan can count its messages; the days left out are named on a second line with the token factor
computed over the days that did divide, so the factor printed above is never carried down to a
smaller set. What this does **not** say: that the two counters count the same unit. The receipt's
`messageCount` and a transcript's distinct message ids are each store's own unit (the totals line
already says the two sides are not the same measure), so the row attributes the token factor to a
difference in *how many messages each store counts*, never to a cause.

**The aggregate ratio states what it divides by.** `receipt / as written 1.46x` divides the whole
bill by the records that survive, so on a corpus with holes it is not a factor between two meters
— it is the bill over evidence. The `evidence` line splits the deciding days by the witness
verdicts printed below it (`14 of 24 day(s) match the record sum exactly, and on those the ratio is
1.00x`) and says where the gap sits. The short-day gap is not printed twice: when the days that
split counts are the same
days the witness line counts, the line points at that figure instead of repeating it, and it prints
its own number only when the two day sets differ — the witness axis is deliberately not
window-limited and the meter check is, so the sets have to be compared, not assumed.

**A matching total is not a matching day.** Two sums over the same days can agree while no
single day does — one day where the receipt is heavy and another where the transcripts are
cancel exactly. So the same block compares every deciding day with its own pair and prints
`N of M day(s) agree with their own pair`, the number of receipt-heavy and transcript-heavy
days, and the widest and narrowest factor with the date each came from. `every_day_agrees`
means the two meters count the same thing daily; `aggregate_only` means the totals match but the
days do not, so the match is arithmetic rather than agreement; `no_agreement` means the
aggregate did not match either figure and the labels are printed as counts only; `not_measured`
means no aggregate was available. The per-day axis never changes the aggregate verdict; it
stops a cancelled-out total from being read as one.

**A row that divides by one figure says which.** The block prints two transcript figures, and the
per-day axis divides by whichever one the aggregate matched — both of them when both matched.
Until 0.67.0 that divisor was left implicit, and on a real receipt the screen contradicted itself
on adjacent lines: `16 of 27 day(s) exact, and on those the ratio is 1.00x` (against the record
sum) directly above `0 of 27 day(s) agree with their own pair` (against the deduped total). Both
sentences were true and neither said what it divided by. The rows now read `against the record
sum: …`, `against the deduped figure: …` or `against both transcript figures: …`, the same phrase
the aggregate ratios use, and `per_day_basis` / `by_model_basis` carry the same statement in
`--json`.

**A short day is short because records are missing, not because their tokens are.** The block
divides each day's billed message count by the usage records the corpus holds for that day:
`record rate 0.60 record(s) per billed message on the 16 exact day(s) (0.31..1.19) against 0.04
(0.01..0.20) on the 11 short day(s)`. The exact days calibrate the rate; a short day below every
rate an exact day produces reads `records_absent`, which puts the missing tokens on whole records
the corpus does not hold. It does not explain why those records are absent — until 0.69.0 the
meter check's closing sentence said so while a `capture` row underneath named the removed days,
and the two lines contradicted each other; the sentence now reads the census's finding when the
census can measure one, and keeps the old words when it cannot. Days with no `messageCount` are
counted and enter no rate — they are never a zero divisor.

**A gap in one model can hide behind a gap in another.** Both axes above sum every model
together, so a model the receipt counts twice as heavily and a model it counts half as heavily
cancel and print as agreement. The same deciding days are therefore split by model name, with
each side's total, the factor between them, and the same tolerance: `N of M model(s) agree`,
the receipt-heavy and transcript-heavy counts, the range of factors, and which model holds the
largest single gap with that gap's share of the total excess. `every_model_agrees`,
`every_model_receipt_heavy`, `mixed` and `no_shared_model` name the shape; `largest_gap_share`
is what separates a residual sitting in one model from one spread across all of them, and a
factor range (rather than one factor) rules out a single scaling mistake on its own. A model
only one side names is listed as `receipt only` or `transcripts only` and counted by neither —
a renamed model and a model the other store does not meter leave the same hole, so the line
reports the hole instead of choosing a cause. On the corpus this was built against no model
agrees and every one is receipt-heavy, with the factor varying by model: the residual is not
one model's artifact, and it is still not attributed here. This axis' transcript side is the
deduped total (one message counted once), so its row names that figure rather than leaving the
reader to guess which of the two printed totals it divided by.

**Neither axis above covers the whole bill, so the bill is split into the unit the receipt itself
states.** The per-day axis sums every model on a day; the per-model axis sums every day a model ran.
A day can agree while one model on it is far short, and a model can agree while one of its days
holds nothing — both rows can be right while the bill they describe is not covered. `dailyModelTokens`
states a token number per day *per model*, and until 0.70.0 no row printed it. Each such cell now
goes into exactly one bucket — `matched`, `short`, `over`, `no day`, `no model` — against the
transcripts' record sum (the figure this receipt's day table was measured to be), and the buckets
add up to the receipt's own day total to the token, which is what makes the partition a statement
about the whole bill rather than another share of it. An absence is split by what the corpus could
have held: `no day` is a date with no records at all, `no model` is a date the corpus reaches where
none of its records name this model, so a renamed model and a pruned day are not printed as the same
thing. The deduped figure is counted beside it (`N match the deduped figure`) because the per-model
row above divides by that one, and two rows on one screen must not appear to disagree about their
divisor. A cell below `--min-tokens` is counted in the partition and does not vote: a hundred tiny
matching cells must not outvote the one cell that carries the bill. `largest short` names the single
cell holding the most billed tokens with a record far behind it, and `record_sum_confirmed`,
`partial_record_sum`, `no_cell_matches`, `no_record_anywhere` and `no_cell_above_floor` say which
shape survived. What this cannot say is *why* a cell the corpus reaches holds a small number:
pruned transcripts, a rotated log, another machine or a model the two stores name differently all
leave the same picture, and the row states the shortfall rather than choosing a cause.

**The `no model` bucket gets the one test that can tell a rename from a hole.** A cell in that
bucket reads like an accusation and answers nothing: the records reach that day, and not one of
them names this model — which happens both when the spend was written under another name that day
and when it was never written to this corpus at all. The `no model` row runs the evidence the
`by name` block already uses, one day at a time: does another model on the *same* day hold a
quantity inside the same tolerance band? A quantity alone is a coincidence, so the row also counts
how many of those hits carry a name in the same family, and `family_candidate` — "exactly one
same-family name holds this quantity on that day" — is claimed only for a cell at or above the
floor and only when exactly one name fits. `family_ambiguous` names no pairing when two
generations sit inside the band, `quantity_only` says a size matched under a different family, and
`no_candidate` prints the closest any name came that day, with its factor. That figure is what
makes a zero checkable: on the corpus this was built against, 0 of 7 voting `no model` cells had a
same-day name inside 2%, and the closest any name came was 0.508x, so those tokens are not a rename
on that evidence. What it still cannot say is why the records are missing, and it looks only at the
same calendar day: a spend the client recorded under a neighbouring date, or a rename that also
moved its volume across days, reads as `no_candidate` here exactly like a pruned record would.

**The ratio divides by the records that survive, so it says which days still have evidence.**
A factor computed against a corpus that lost records is not a meter factor. The `witness` line
therefore asks a different question of every day the receipt bills: does the corpus still hold
the usage records behind that day's total? Three answers are counted and kept apart —
`exact` (the receipt's day total equals the sum of the records, so the day is witnessed and the
two stores agree on it), `short` (the corpus holds some records and fewer tokens than the
receipt states, so that day's evidence is incomplete), and `absent` (no record at all: the
receipt states a number nothing on this machine can check). A fourth, `over`, covers the
opposite direction — the corpus heavier than the receipt — and is never folded into the
evidence holes, because that is a real disagreement and not a missing measurement. The line
prints each count with its billed tokens, the missing amount behind the short days,
`checked X% of N billed tokens`, and the widest short day with its factor:

```
    witness      2 day(s) exact | 1 short (1,000,000 billed, 800,000 missing) | 1 absent (400,000 billed, no record) -- checked 41.7% of 2,400,000 billed tokens; exact where evidence survives; widest short day 2026-09-03 5.00x
```

The verdicts are `every_day_exact`, `exact_where_evidence_survives`, `no_exact_day`,
`corpus_heavier_on_a_witnessed_day` and `no_day_above_floor`. The scope is every billed day
above the floor, deliberately not the window where both stores reach: a day the corpus never
reached is exactly the `absent` case, and intersecting first would drop those days. The axis is
the one place in this command that can say the ratio is arithmetic on a lossy denominator —
`checked_share` is that share — and it still names no cause for the missing records.

**The witness total says which days it leaves out.** A floor keeps small days out of the axis,
so `N` above is not always the number printed in the header. Synthetic shapes illustrate it: a
header stating 2,400,000 tokens on 4 days in the window beside a witness axis weighing
2,350,000 on 3 — the 50,000 difference sits on one sub-floor day, and before 0.56.0 nothing
said so. The sentence now names its own denominator — `above the 1,000,000-token floor
(1 day(s) holding 50,000 token(s) are below it)` — and the payload carries `min_tokens`,
`days_below_floor` and `tokens_below_floor`, so the two totals on one screen reconcile by
addition. When no day sits below the floor the phrase is absent, because then the witness
total *is* the header's bill and there is nothing to reconcile.

**On a witnessed day, repeats can be counted instead of guessed.** A day being `exact` is what
earns the right to compare the record sum with the deduped total: on that day the record set is
demonstrably complete, so the difference cannot be records that went missing — it is the same
message written more than once, which is how a streamed response lands in a corpus. The `repeat`
line prints that difference over the witnessed days only, with the deduped total and the number
of days kept out of this share:

```
    repeat       300,000 of 1,000,000 token(s) written on 2 day(s) are the same message written again (30.0%); deduped 700,000, 1 day(s) kept out of this share
    repeat/short 90,000 of the 200,000 token(s) 3 short day(s) hold dedupe away (45.0%) -- a rate over the records present, not a share of the 1,400,000 they bill
```

Two refusals sit behind it. With no witnessed day the line reads `repeat share not measured` and
says why: a dedupe over incomplete records is a floor on the repeat count, not a share of it. And
short or absent days are counted as excluded rather than pooled into the denominator, so the
number describes the days whose evidence survives and nothing else. The verdicts are
`repeat_measured`, `no_repeat_observed` — a measured zero, printed with the number of days it was
measured over — and `no_exact_day`.

**A short day's records still dedupe, so their repeat rate is measured too — against a different
denominator.** Refusing the *share* is not the same as having nothing to say: on a short day the
corpus holds records, and those records still collapse to distinct messages. That rate divides by
the records present, not by the tokens the receipt bills, so it gets its own line and never enters
the number above:

```
    repeat/short 90,000 of the 200,000 token(s) 3 short day(s) hold dedupe away (45.0%) -- a rate over the records present, not a share of the 1,400,000 they bill
```

The two numbers answer different questions and are printed apart on purpose. On the corpus this was
built against both rates land in the same broad band — a majority of the written tokens on the exact
days, and a majority of the surviving ones on the short days — so the repeat rate measured where the
evidence is complete is not an artefact of picking the good days, and a repeat whose first write
landed on a short day is no longer outside every number. (The measured figures stay in the run
report; the examples here are synthetic.) What stays outside is the *bill*: the short days' billed
tokens are still unattributed, and the line says so by naming the amount it is not a share of.
`absent` days hold no records at all, are counted in the block (`absent_days`) and contribute
nothing.

**Where the repeats sit is a second question, and it needs no witnessed day.** The dedupe is keyed
by `message.id` across every file the run read, so a message written into a resumed or compacted
transcript is already booked once in every total above — and nothing on the screen said how much of
that dedupe was a second file's copy rather than a streamed write landing twice inside one file. The
`repeat/files` row answers that from the corpus itself, with the repeats as its denominator and no
witnessed day required:

```
    repeat/files 300,000 of the 500,000 repeated token(s) in the whole corpus read are a message written into more than one transcript file (60.0%); the dedupe counts each once, so no number above moves
```

The row names its scope (`in the whole corpus read`) because the rows above it divide by the
window's written tokens while this figure is over everything read; the two are not comparable and
the line does not pretend they are. Its verdicts are `repeat_measured`, `no_multi_file_repeat` —
every repeat sits inside one file, a measured zero with a real denominator — and
`no_repeat_observed`, where nothing is written twice, so there is no denominator and no percentage
is printed (0.0% would be a number dividing by nothing).

**What that partition settles, and what it does not.** A dedupe only ever removes tokens from the
written side, so a repeat makes a receipt-over-transcripts ratio *larger*, never smaller: a ratio
above 1 cannot be explained by counting one message twice. Naming where the repeats sit therefore
closes that explanation instead of opening one. It does not say why a message appears in two files —
a resumed session, a compacted transcript and a copied directory all leave the same shape — and it
says nothing about the bill.

**A witness verdict is a statement about a reading, so the reading is printed.** Two runs of the
same code over the same window can print a different witness split with nothing in the payload to
say whether the corpus changed or the tool read a different corpus: a rotated log and a file cut
by `--max-files` leave the same shape. The `reading` line therefore states what this run opened
and parsed, in two digests, because one of them cannot carry the claim alone:

```
    reading      12 file(s) read, 4,210 usage record(s), 2.26 MiB -- the corpus this verdict read
                 digest 5c1d0a9b7e3f (path+size+mtime_ns)
                 content 9e02b41c77ad (file bytes)
```

`content` is a SHA-256 over each file's bytes. Comparing two payloads, equal `content` means the
same bytes stood on disk, so a moved total is a parsing change rather than a corpus change; a
different `content` means the corpus differed. `digest` over (name, size, mtime) is kept because it
is free and a moved one is still a reason to look, but it is **not** a statement about the bytes:
it stays equal when a file is edited and its mtime put back with the size unchanged, and it moves
when a file is only touched. On 40 real transcripts a two-hour mtime touch moved `digest` and left
`content` identical, and a one-byte token edit with the mtime restored left `digest` at its old
value while `content` moved. The `per_day` map in `--json`
then says how many files and records stood behind each witnessed day, which is what turns "that
day's record sum fell" into "three files held it last run, one holds it now". Two record counts are
kept apart by name: `records_parsed` is every usage record read, while a day's `records` is what
the day table attributes to it (a message streamed across midnight is billed on its first day, but
the file holding the second write still appears under the second day's `files`). Three limits are
stated rather than blurred: both digests name a reading on this machine only (names are local
facts), a corpus that is being written while the scan runs changes them by design, and with no
scan in hand the block is `no_reading` and says so instead of printing zeros.

**Two readings can be compared, and the pair is classified.** A single reading cannot say whether
the corpus moved, and two digests in one payload only answer it for a reader willing to do the
comparison by hand. `--compare-reading PATH` takes a saved reading (a `quiet --json` payload or
its reading block) and the run prints one verdict instead:

```
                 prior    12 file(s), 4,210 record(s), 2.26 MiB
                 change   files +0, bytes +0, records +0 (this run minus the supplied one)
                 verdict  metadata_only -- no byte moved; only (name, size, mtime) did --
                          a touch, not an edit
```

The five classes are decided by the pair, never by one side: `same_reading` (both digests equal),
`metadata_only` (content equal, path digest not - no byte in the corpus moved, so the corpus was
not edited and what moved is (name, size, mtime)), `bytes_differ` (same file count and same byte
total, different content), `size_differs` (same file count, a different total) and
`file_set_differs` (a different number of files). Three refusals are verdicts too: `no_prior` when
nothing was supplied, `no_current_reading` when this run holds no reading, and `not_comparable`
when the supplied block has no byte axis (a payload from before 0.48.0) or when the two
contradict each other - two readings produced under the same rule cannot hold the same content
digest with a different file or record count, so such a pair is one of them edited or taken under
another rule. Without the flag the line reads `compare not measured -- --compare-reading was not
given`; a comparison that did not happen is never printed as agreement.

**More than two readings are walked, not just paired.** `--compare-reading` may be given more
than once, and the readings are then taken oldest first: each neighbouring pair gets the same
five words, and the chain says which pair is the one that moved. A chain can say what a pair
cannot - a hole in the middle is named by position instead of being skipped, so three readings
never quietly compare as two, and a return to bytes already seen is counted (`repeated_pairs`)
rather than attributed, because an edit that was undone and another tree with the same bytes
leave the same evidence. What it cannot say is when: no reading carries a timestamp, so the
order is the order handed in and every payload prints that sentence.

```
    chain         3 reading(s) walked oldest first, 2 neighbouring pair(s) --
                  reading 3 is this run
    order         no reading stamps when it was taken, so the order below is the order
                  handed in (oldest first) and is the caller's claim, not a measured sequence
    1 -> 2  file_set_differs (files -20, bytes -52447423, records -2994)
    2 -> 3  size_differs (files +0, bytes +143830, records +20)
    chain verdict bytes_moved -- at least one neighbouring pair holds different
                  bytes; 2 of 2 pair(s) moved bytes
```

**One position, one label.** The reading taken now is numbered like every other reading — it is
simply the last position — and the chain header says `reading 3 is this run`. The pair rows carry
no second name for that side, so `2 -> 3` on a pair row and `on reading 3` on a name row are
statements about the same reading; a five-reading screen that printed `4 -> this run` beside
`absent on reading 5` asked a reader to decide which label to trust. The payload labels every
reading by its position and stamps the current side with `current: true`, so a consumer that
needs provenance reads a flag instead of matching a string.

**A reading can be kept, so the next run has a prior without a file to save.** `--store DIR`
writes this reading into `DIR` and, on a later run, uses the newest stored reading for the same
corpus as the prior — the chain no longer depends on remembering where the last JSON went:

```
    store        2 reading(s) held for this corpus in ~/readings
    saved        this one written as 6f1a2c9d7e30-20261127T072231Z.json
    stored       the prior above is 6f1a2c9d7e30-20261120T061455Z.json,
                 taken 2026-11-20T06:14:55Z
```

The corpus key is a SHA-256 digest of the resolved transcript root, so `~/x` and an absolute
path to the same directory share one store, and two different corpora do not. One file per
reading, named `<key>-<UTC stamp>.json`, written at mode `0600` through a temporary file, with
the newest five kept per corpus and older ones pruned — a short recent history is what a chain
needs, and an unbounded store would be a corpus of its own. A second reading inside the same
second gets a `-N` suffix, and the suffix is one past the highest already written, not the first
free number: pruning removes the oldest files, so "first free" could hand a new reading the name
a pruned one had held, and the store would then read an old reading as the newest. The suffix is
compared as a number, so the tenth reading in a second sorts after the second and not before it.
What goes to disk is the reading,
never its verdicts: the comparison block embeds the prior's whole manifest, so storing it would
make each file record its own comparisons and double in size. A stored file that cannot be read
as a reading is skipped and counted (`1 stored file(s) could not be read and were skipped`); it
is never deleted, never treated as the newest reading, and never fails the run — a convenience
that breaks is not a reason to refuse the measurement in hand. A store directory too long to fit
the line is shortened from the left with `...` and says `(full path in --json)`, because a path
has no spaces to fold on. `--store` requires `--manifest`,
because a reading that cannot name a file cannot be chained; `--compare-reading` wins over the
stored prior when both are given, and the payload says the store was not used.

**A verdict says the corpus moved; a manifest says which file.** The two digests are one-way, so
naming a file needs the per-file facts both readings must carry. `--manifest` puts them in the
reading - name (relative to the transcript root), size, mtime_ns, a sha256[:16] of the bytes and a
sha256[:16] of the first 4 KiB, for every file read - and the comparison then prints a `named` line
beside the verdict:

```
                 verdict  metadata_only -- no byte moved; only (name, size, mtime) did --
                          a touch, not an edit
                 named    touched 1: <project>/<session>.jsonl
```

Five lists come out of the pair: `touched` (same bytes, different size-or-mtime), `edited` (same
name, different bytes), `moved`, `added` and `removed`. That is the row the verdict alone cannot
produce - a rename and an in-place edit of the same length both read as `bytes_differ`, and only
the name lists tell them apart. A rename is the case that needed its own list: it arrives as one
`added` plus one `removed`, which is the same shape a file added beside a deleted one takes, so
the manifest's size and content hash pair the two names and the line reads
`moved 1: <old>.jsonl -> <new>.jsonl`. The pairing is only made when it is forced - two files
with identical content on either side make every pairing a guess, and those names stay in
`added`/`removed` with a second line saying how many were left unpaired. A move is never also
counted as a file that appeared: the three lists partition the changed names, so a name is
printed once.

**A rename that also changed bytes is still one file, and the change has a direction.** A transcript
is often renamed while it is still being written, so the new name carries different bytes from the
old one: neither size nor whole-file hash matches, and until 0.65.0 that read as one name leaving and
another entering - one event printed twice. The manifest's second hash is the first 4 KiB, which an
append leaves untouched, so after the exact pass a leftover name is paired with a leftover name
carrying the same prefix, still only when the match is forced one-to-one. What the pairing proves is
that the two names are one file; it does not prove the file grew, so the direction is read off the
two sizes the row already holds (`appended` / `shortened` / `rewritten`) and `grown` is true only in
the first case:

```
                 named    moved 1: <old>.jsonl ->
                          <new>.jsonl (appended, 1,291,744 -> 1,291,822 bytes)
                 named    moved 1: <old>.jsonl ->
                          <new>.jsonl (shortened, 186,403 -> 174,403 bytes)
                 named    moved 1: <old>.jsonl ->
                          <new>.jsonl (rewritten past the 4 KiB prefix, 47,821 bytes on both sides)
```

The per-shape counts are `moved_grown_total`, `moved_shortened_total` and `moved_rewritten_total`,
and an exact rename (same size, same hash) carries no shape at all rather than a made-up zero.

**A name too long for the line is shortened on every screen that prints one.** A relative transcript
path can be longer than the 80-column screen, and the wrap helper cannot break a token without
spaces - so until 0.102.0 the single-pair `named` row printed each name whole and produced a
105-column line on the same screen whose chain rows shortened theirs. Both screens now cut a long
name in the middle with `…` (both ends are kept: the directory and the file name) and print one
`names full` row saying how many were shortened and that the full name is in `--json`; the payload
still carries every name whole, so nothing is lost off the screen. When every name fits, the line is
byte-identical to before and no `names full` row appears.

**A column is not a character.** The 80-column contract is measured in display columns, not
characters: an East Asian character takes two columns on a terminal, so a 41-character name of wide
characters occupied 81 columns while the fit test called it short. Until 0.104.0 the shortening and
the row's own fit test both counted characters, which printed an 87-column row on the 80-column
screen. From 0.105.0 the same rule covers the paths: `_short_path`, the store rows, the quiet
reflow, the receipt reflow (`_fit`, the chokepoint every command's screen leaves through) and its
`_wrap` all measure `unicodedata.east_asian_width` (wide and fullwidth count two, everything else
one). A store directory holding Chinese characters printed 92 columns while its characters said it
fit; it now prints at most 80 and the row says `(full path in --json)`. A token that alone fills the
screen hangs under no indent, because the indent would be the only thing pushing it over. ASCII is
unchanged: a real corpus of ASCII transcript names and paths renders byte-identically, and only a
line whose columns differ from its characters changes at all. Combining marks are counted one column
rather than zero - that can only shorten a name slightly earlier, never let a line overflow.

**A mistyped command is a refusal too.** The 80-column contract covered every screen and, from
0.106.0, every sentence the tool refuses with - but not the sentences argparse writes itself. A bare
`quotamirror badcmd` printed an 85-column usage line and a 170-column `invalid choice` sentence
listing all ten commands, on the same terminal where `--max-files 0` printed one 54-column refusal.
From 0.107.0 the parser's `error()` - argparse's only path to stderr for a bad command line - hands
both pieces it prints, the usage block and then the sentence, to `_refuse`. The same 170 columns now
print as three lines of at most 75, over a usage block whose choice list, being one unbreakable
token, drops its indent instead of hanging off the screen. `--help` is untouched: it still goes to
stdout through argparse's own formatter, byte-identical. Every hand-written refusal keeps its exact
bytes and exit code, measured with `cmp` against the previous commit on six of them.

The limit is the prefix itself: a rename that also rewrites bytes inside the first 4 KiB, and any
file shorter than 4 KiB (whose prefix is its whole content), still reads as one name leaving while
another enters. What the line now says is *which* limit it hit. A single leaving name beside a
single entering one is printed with its own reason - `rewrite inside the first 4 KiB`, or `below
the 4 KiB prefix`, with the shorter side named - and when *both* sides are under that prefix the
line says that instead of naming one of them: both heads were whole files, so both readings are
total on either end and the difference is total too. Naming only the smaller file there would read
as if the other still had part of an axis left to compare. When more than one name sits on either
side the counts are given per side, because nothing can
say which left with which: a candidate pair is never printed as a pair. `--json` carries
`unpaired_pairs`, `unpaired_counts` and `unpaired_unnamed`. A reading taken by 0.64.0 or earlier
carries no prefix hash, so a comparison against it falls back to the whole-file rule and prints the
unpaired names - old readings stay readable rather than being declared malformed.

Naming refuses in six cases rather than name part of a corpus: neither
reading has a manifest, this run has none, the supplied one has none, either manifest hit the
2,000-file cap, a manifest disagrees with its own file count, or a manifest's reading never
said how many files it read at all. That last one is not pedantry: a missing file total used to
be filled in from the length of the list, so a reading taken by an older release - or passed
through anything that dropped the field - was named from it as if its list were the whole corpus.
An absent statement is not a whole one, so it now refuses instead. Each prints its own
sentence. The cost is stated rather than hidden: on an 887-file corpus (2.4 GiB) the payload grows
from 22.1 KB to 184.7 KB, about 183 bytes per file - the prefix hash is 16 of those bytes - and the
digests are unchanged by the flag: a manifest adds names, not identity.

**Five states, five names, no zeros.** `measured` (both sides count), `receipt bills,
transcripts silent` (the receipt's token table states the day, the transcripts do not reach it),
`activity without tokens` (messages counted, no table states a token number), `tokens without
activity` (transcripts yes, the message table has no row — it lags) and `silent` (no side). The
fifth term is printed only when it is non-zero, so the terms still add up to the window; a
silent day is printed as an absence and carries no number.

**A silent count in runs, not a range.** Silent days are rarely contiguous: on the machine this
was written against, 138 of them sit in 8 runs inside a 167-day span, because 21 measured days
and 8 days the receipt bills fall between them. Until 0.66.0 the line read `silent 138 day(s):
2026-05-05 .. 2026-10-18` — 167 dates behind a count of 138, and a reader who did not count the
dates read the 29 record days inside that span as silent. It now names the runs and the number of
record days the span encloses, so the two dates cannot be read as the set:

```
  silent 138 day(s) in 8 run(s), 2026-05-05 .. 2026-10-18
         -- 29 day(s) holding a record inside that span, so those two dates do
         not bound the set; no record on either side, printed as an absence and
         not as zero
```

The three numbers add up to the span (138 + 29 = 167), so a reader can redo the arithmetic. A
single contiguous run keeps the plain range, because there the range is the set.

**The two totals are printed and not reconciled.** `measured` says both stores hold a record on
a day — not that they agree on the amount, and on the corpus this was built against the two
totals differ by a multiple on the very days both reach. Both are printed side by side with
that sentence, so neither can be read as the window's usage; matching a day's two numbers is
`compare`'s and `crosscheck`'s job, not this command's.

**The window is the intersection of the two spans.** A day only one store reaches cannot be
called silent on both, so it is counted outside the window rather than judged; a day the
receipt's token table states belongs to the receipt's span even when it has no message row. The
count of excluded days is its own line — `outside     9 day(s) are reached by only one store
- not judged here` (synthetic figure) — because the state counts add up to the window only, and
the printed arithmetic would otherwise look complete while those days had been set aside.

**Nothing to compare is not a clean bill.** A receipt with no `dailyActivity`, a transcript
directory with no usage record, or two spans that do not meet print `not measured` with the
reason and no counts (`no_day_table`, `no_transcripts`, `no_overlap`). A receipt that carries
per-day token totals and no message table says so rather than claiming it states nothing. A
zero there would be a claim the run cannot make.

Measured totals are read from each side's own table — `measured_tokens` is the sum of the
scan's day entries and `transcript_tokens_in_window` is the same number by construction, so
this command cannot become a second accounting of the same corpus.

**No line is wider than the screen.** Since 0.55.0 every line `quiet` prints fits in 80
columns. Before that only the chain's rows were wrapped: the rest of the screen was assembled
as whole lines, and on a real corpus 22 of the 45 lines a run printed were wider than a
terminal, the widest 254 — a figure off the right edge is a figure the reader cannot check.
A row that has to fold keeps its label column and continues under the column where its first
value started, a break moves back to a nearby `|` or `--` rather than landing mid-sentence,
and a break is never placed between a token carrying a figure and its neighbour, so `silent
138` and `2.44 GiB` stay on one line. Only whitespace moves: the words are the same words in
the same order, and the payload — and therefore `--json` — keeps the full sentence, because
folding is a rendering step and not a measurement. Folding is the fallback, not the plan: a row
that only fits by being broken leaves its date on one line and its absence on the next, so the
per-day billed row states its own figure in one line (`991,588,155 token(s) billed, no
transcript`, 76 columns on the corpus that used to be 91). What it cannot do: a row longer than
the screen still occupies more than one line, and a token longer than the screen is printed whole
rather than truncated.

**One counter both stores write as an integer needs no denominator.** Every axis above divides
the bill by the records that survive and then argues about the quotient, so a corpus missing 45% of
its records can only ever support a *close enough* day. The receipt also states `toolCallCount` per
day, and the corpus holds the `tool_use` blocks that count was written from — two integers with no
denominator between them. Since 0.71.0 the `settlement` row puts every billed day in exactly one
group: `complete` (the corpus holds every call the receipt counted), `partial` (some of them),
`absent` (none: 0 == 0 is never called complete), `over` (the corpus holds more than was written,
which cannot be true of the same unit) and `no count` (the receipt states no call for the day). The
group lines print billed and recorded tokens and add back to the receipt's own day table, and
`settled` requires a complete day *above the floor* whose bill also matches:

```
  settlement    16 of 38 day(s) settled: every tool call the receipt counted is
                in the corpus and the bill matches
  settlement    complete 17 day(s): 4,000,000,000 billed, 4,000,000,000 recorded
  settlement    partial 11 day(s): 9,000,000,000 billed, 700,000,000 recorded
  settlement    absent 9 day(s): 5,000,000,000 billed, no record at all
  settlement    of the 9 absent day(s), 7 hold a prompt typed that day, so work
                was asked for and no usage record of it survives; 1 hold none on
                a day the history covers, which is not a day without work here:
                12 of the 21 day(s) holding a record in 2026-05-03..2026-10-25
                hold no prompt, and 31 of the 58 over the history's span
                2026-02-10..2026-11-11; 1 sit outside the history's span
                2026-02-10..2026-11-11, where a missing prompt is not evidence
  settlement    no count 1 day(s): 250,000 billed, the receipt counts no tool call
  settlement    1 complete day below the floor cannot settle anything
  settlement    capture_settles_gap: every captured day matches its records to
                the token, and the whole remaining gap sits on days the corpus
                holds only part of, or none of
```

Those four groups sum to 18,250,250,000 — the day table's own total, to the token. The row exists
because it makes the 3.01x factor falsifiable instead of mysterious: on the days where the corpus
holds every call, the bill equals the record sum exactly (a residual gap of 0), so the whole
shortfall sits on days the corpus holds part of or none of. If a complete day ever missed its own
record sum, the verdict becomes `capture_contradicted` and says so by name — that would mean the
day table is not a count of written records and every quotient above it is arithmetic on an
assumption that had just failed. The axis also closed a simpler hypothesis: the widest short day,
2026-10-09, is not a midnight-boundary artifact — it holds a single transcript spanning two UTC
days and 16.8M tokens against a 3.1B bill, and 53 messages against the receipt's 7,227.

Since 0.72.0 the `partial` group prints both of its losses against their own denominators, because
they are not the same quantity: how many of the receipt's calls the corpus holds, and how much of
the day's bill the records account for. On this corpus the 11 partial days hold 9.6% of the calls
the receipt counted and 7.7% of their bill — a per-call ratio of 0.805 inside the captured part,
which is the same as saying the *missing* calls carry 1.02x the tokens per call of the ones
present. So on partial days the token loss tracks the call loss almost exactly: what is missing is
records, not a heavier model hiding behind the same call count. The pairwise ratio is only printed
as two shares; a single number here would be a quotient over a denominator the reader cannot see.

Since 0.73.0 the `absent` group is joined to the days the prompt history covers, because "no
record at all" is a fact about this corpus rather than about the day. Each absent day is placed in
exactly one state: `prompted` (the history holds a prompt typed that day, so work was asked for and
no usage record of it survives), `unprompted` (the day sits inside the span the history covers and
holds no prompt), or `uncovered` (the day sits outside that span, where a missing prompt is not
evidence of anything). The third state is the point: a history that starts after the receipt would
otherwise read every earlier day as idle. The join adds no new read — the census is measured anyway
— and reads no prompt text and no project path, only dates.

Until 0.74.0 the `unprompted` clause ended "so nothing local shows work on it", and that was an
inference the store cannot carry. The history records prompts a person typed into one client: every
one of its entries on this machine carries exactly `display`, `pastedContents`, `project`,
`sessionId` and `timestamp` — no field names how the run was started, so a queued or non-interactive
run is not marked, and a day with no prompt is not a day with no work. Rather than guess, the join
reports the neighbouring count instead: of the days that *do* hold a record, how many hold no prompt.
A base rate answers a question about a set of days, though, and those days can be picked from a span
wider than the one the sentence is about — every absent day sits inside the receipt's own day table,
while the record days a prompt history happens to keep can start months before it. Since 0.75.0 the
figure is counted inside that receipt span, the span is printed beside the numbers, and the wider
count is given second with the span it belongs to, so neither quotient travels without its own
denominator: on this machine `14 of the 29 day(s) holding a record in 2026-05-03..2026-10-25 hold no
prompt, and 39 of the 58 over the history's span 2026-02-10..2026-11-11`. If the receipt's table
holds no record day at all, the line says that first and then gives the only base rate there is, with
its own span. A capture payload that carries no record days (an older reading) says the base rate is
not measured rather than printing a zero.

What it cannot say: whether a particular unprompted absent day was a queued run, another harness, or
genuinely idle — the count bounds the inference, it does not resolve the day. And a prompt that
produced no tokens (an aborted turn) is indistinguishable from one whose records were removed.

### `capture` — was a day with no transcript captured or never written?

```bash
python3 quotamirror.py capture
python3 quotamirror.py capture --json
python3 quotamirror.py capture --projects ~/.claude/projects --history ~/.claude/history.jsonl
```

`quiet` can say that a billed day holds no record. It cannot say whether that day's transcript
was ever written: inside one store a cleaned-up day and a day with no work leave the same shape.
A second local store survives that cleanup — the prompt history records the prompts a person
typed and the project each was typed in — so every project directory with prompts is compared
against the days its own transcripts cover:

- `hole` — the directory holds transcripts on other days and prompts on days it does not cover.
  The join is calibrated inside that directory, so those days were captured and then removed,
  not never written;
- `no_records` — prompts and no transcript at all. If the directory is on disk, work is evidenced
  and nothing survives to say how much of it was written; if it is not on disk, the join itself
  failed and nothing about removal can be claimed;
- `covered` — every prompt day holds a transcript.

Those two empty joins are different findings and the row never prints one number for both. A
directory that exists with no `*.jsonl` under it is a directory that was emptied — removal
evidence. A directory *name* with no directory behind it is a renamed or moved project: a failed
join, counted apart and never claimed as removal. A census whose every empty join is of that
second kind reports `prompt_join_failed` instead of `prompt_unbacked`, because the prompt history
alone cannot tell a deleted transcript from a path that no longer exists.

The row prints the span of the days it counted, and how much of that count sits inside the reading's
own window. The census still reads the whole corpus — clipping it would answer a different question
than "was this ever written" — so a `quiet --since` run names the window instead of shrinking the
count:

```
  capture     2,607 prompt(s) over 33 day(s) (2026-02-10..2026-11-11) have no
              transcript at all; 1,943 of them on 21 day(s) inside
              2026-09-30..2026-10-25; 14 prompt(s) in 2 directory name(s) with no
              directory on disk were not counted, a failed join and not a removal;
              no transcript in the store carries 2 path(s) as its own working
              directory, so a renamed directory does not explain them
              -- prompt_unbacked
```

(Synthetic figures, labelled as such — real totals stay off this page.) The named directory and
its per-directory counts arrive the same way in `hole` rows, and the payload carries `dir_exists`
per row plus `prompts_without_records`, `prompts_without_directory`, `dirs_missing`,
`unbacked_window`, `window` and the two `*_in_window` counts, so a reader never has to re-read
either store to ask which days a figure meant.

A name with no directory behind it is not left as a shrug. Every transcript record carries the
working directory it was written in, so the census reads the first `cwd` in each transcript file and
asks the store whether any file names the missing path. Two causes, two sentences, and the payload
carries `absent_dirs` with `files_scanned`, `files_without_cwd` and the basis beside them:

- `records_elsewhere` — the records survive under another directory name, so the join failed on the
  name and the clause names that directory and its record count;
- `no_record_anywhere` — no transcript in the store was ever written in that path, so a renamed or
  moved directory does not explain the absence.

A store whose files carry no `cwd` at all reports the axis `available: false` with its reason and
the row keeps its old wording: a cause is named only where the store can be asked.

What it does not answer is who removed them. Cleanup, rotation and a machine switch leave the
same shape here, so the verdict stops at `captured and removed`, and the meter check's closing
sentence now reads that finding rather than calling the remainder unexplained. One case adds no
clause to that sentence: a census that measured nothing (no history file, no readable prompt)
prints `not measured` with its reason and contributes no row at all. A census that measured
nothing never removes a sentence it cannot answer.

### `nested` — root and subagent scope

```bash
python3 quotamirror.py nested
python3 quotamirror.py nested --json
python3 quotamirror.py nested --cache ~/.claude/stats-cache.json
python3 quotamirror.py nested \
  --cache /path/to/cache.json \
  --min-tokens 1000000 \
  --tolerance 0.02
```

Separates root, sidechain, and combined usage; prints raw-record and message-id-merged totals; and, when a cache is supplied, checks which total the cache's daily cells support.

Every run also prints an `observation` line, because a zero over a directory that held no transcript is not a measured zero:

```text
  transcripts   : 0 file(s), 0 usage record(s) -> 0 after dedupe by message id
  observation   : store_empty -- 0 file(s) read, 0 usage record(s) read
  verdict: unobserved
```

`store_empty` (nothing was there to read), `no_usage_records` (files were read and none carried a usage block) and `usage_observed` are three different facts, and only the last one supports a statement about usage.

A file whose `open()` raised is a fourth fact and is never folded into the other three. It is counted as `unread` (`files_skipped` in the JSON), reported on its own line, and subtracted from `files_read`, so the observation says `1 of 2 file(s) read` instead of calling both read. The transcripts count on the line above says the same thing, because the record sum beside it only ever came from the file that opened:

```text
  transcripts   : 1 of 2 file(s) read, 1 usage record(s) -> 1 after dedupe by message id
  observation   : usage_observed -- 1 of 2 file(s) read, 1 usage record(s) read
  1 file(s) could not be read (counted, not fatal)
  1 unparseable line(s) counted, not fatal
```

An unreadable file and an unparseable line were once published as one number, under a field called `skipped_lines` in `nested` and `files_skipped` in `recent` - the same quantity under two contradicting units, and neither of them the truth. Both commands now keep `files_skipped` (files the walk found but could not open) and `skipped_lines` (records inside files that were read) apart, and a screen that has only the first prints no sentence about lines at all.

## Reading the help

Every option says what it reads or writes and which default it uses. `--path` names the default for the command you are running, because the default is not the same everywhere: the receipt commands open `~/.claude/stats-cache.json`, while `loop` and `nested` open the transcripts under `~/.claude/projects`.

`compare` prints its nine options under headings - `input`, `measurement`, `day cross-check`, `verdicts`, `output` - so a tolerance is not mistaken for an input directory in a flat list.

## Example receipt

The repository examples and tests are synthetic. A deliberately inconsistent fixture may contain:

```text
per-model total: 1,200,000 tokens
per-day total:   1,199,000 tokens
signed gap:      -1,000 tokens
costUSD:         0.00 for models with non-zero usage
snapshot date:   three days before the requested comparison date
```

The expected result is not a guessed bill. It is a receipt stating that the price is unknown, the daily view is short by 1,000 tokens, and the snapshot is stale.

## Verdict principles

1. **Unknown is not zero.** Missing or placeholder prices remain unknown.
2. **A ratio names both sides.** Numerator, denominator, counts, and tolerances are printed.
3. **A column is not truth.** When one file carries multiple counters, all witnesses are reported.
4. **A total declares scope.** Root, sidechain, combined, or unknown is explicit.
5. **A total declares accounting.** Delta and cumulative values are never blended.
6. **Windows must match.** Different date ranges are compared as coverage, not bills.
7. **No evidence means no verdict.** Missing transcripts or baselines produce unavailable/no-baseline states.
8. **A zero declares which zero it is.** `store_empty`, `no_usage_records` and `usage_observed` are separate states, and a coverage sentence is not printed about records that were never read. Every overlap obeys the same rule — the two harnesses' day tables and Claude's two counters alike: `shared_days`, `disjoint_windows` and `no_shared_day` are different statements, so `in both : 0` carries the reason it cannot be anything else. `DAY CROSS-CHECK` follows it too: its verdict `no_overlap` means only *this check could not judge*, and a `coverage` field says which case it was — `all_below_floor` (shared days exist but none reaches `--min-tokens`), `disjoint_windows` / `no_shared_day` (the two ranges share no day), `no_days` (one side produced no day at all, printed as `not measured` with no one-sided count) or `not_read` (the flag was never passed). A section that has two possible tables also names the one it read: with `--claude-transcripts`, `compare` prints DAY OVERLAP twice — `claude side: cache day table` and `claude side: transcript record dates` — because the cache's declared days and the measured record days can land on opposite sides of the Codex window, and one block labelled plain `claude` would speak for both.
9. **Read-only toward harnesses.** The tool never changes vendor caches or transcripts.
10. **A decrease is a revision, not less usage.** A monotone counter read twice can only read lower if the record was rewritten.
11. **A list says how many items it did not print.** Every printed list has a count on the same line, so a list that simply stops reads as the whole list of a count it contradicts. One sentence covers every site — the first N items and, only when it truncated, `+N more`: `38 day(s) are listed by the cache with no transcript here: ... +30 more`, `claude only : 42 (... +36 more)`, `appeared in this reading only (6): ... +2 more`. Before this, five sites used three conventions — a bare `...`, no marker at all, or eight dates under the word `38` — and the last two read as complete.
12. **A record can be contradicted by the next read.** Confirming a narrowing makes the narrow counts the record; a read that then has the carrier back is a measurement about that record, not a no-op. It prints `REGAINED (n)` with both counts, and says only what it can support - the field is here, not who put it back.
13. **An unreadable receipt is one sentence, and there are three ways to be unreadable.** A file the loader cannot parse used to surface the decoder's own words — `Expecting value: line 1 column 1 (char 0)` — which names neither the file nor its size, and cannot distinguish a receipt that was never written from one caught mid-write. Now: `is empty (N bytes) - a receipt that was never written, or one that is being rewritten right now`; `is not valid JSON (… at line L column C, N bytes read) - a receipt caught mid-write looks like this, and nothing is claimed about the tokens it would have held`; `is not UTF-8 text (byte 0xNN at offset K, N bytes read)`. All three exit 2 and print no count, because a file that could not be parsed is not a receipt that held nothing.
14. **A truncated inventory declares the corpus it did not read.** `--max-files` cuts the file list before anything is opened, so every count and total on the screen is over the newest N files only. A line that prints that count and stops is a total that omitted its scope — the defect this tool exists to name — so `loop`, `recent`, `nested` and `quiet` each print `capped : K of N file(s) -- newest K read, other N-K never read`, with both numbers and which one was read, and the same three fields (`files`, `files_available`, `files_capped`) ride in the JSON. When the cap does not bite nothing is printed, so an uncapped run is byte-identical to before. A value that cannot be a count is refused instead of reinterpreted: `--max-files 0` (which Python's `files[-0:]` reads as *every* file) and any negative value (a slice from the far end) exit 2 with `quotamirror: --max-files must be at least 1, got 0`.
15. **A ratio needs two measured sides.** A coverage share divides the day view by the per-model total, so it needs a per-model total that exists. When the day table names a model the per-model view does not, `scan` used to print `900 of 0` and a `gap -900` beside it - a division whose bottom is the absence of a measurement, which reads as a measured shortfall of zero. It now prints `ghost-model: 900 in the day view, no per-model row - no denominator`, and a model whose per-model row exists but holds 0 tokens prints `per-model row holds 0 - not a denominator`: two different claims, two different sentences. The JSON gap rows carry `model_rows` (0 or 1) and `direction` (`day_only`, `model_only`, `both`), and a row with a measured denominator still prints `150 of 1,000 (15.00%)` exactly as before.
16. **A day booked on its earliest day says what that moved.** `scan_usage` gives each `message.id` to the earliest day any of its records carries (`day_attribution: earliest_recorded_day`), so a day called short may simply have had its records booked a day earlier - and a day whose only records were booked elsewhere has no merged total at all and leaves the comparison unannounced. `quiet` now prints an `attribution` line: how many ids were recorded on more than one day inside the compared days, the record tokens they carry on a later day, and that figure as a share of the short-day gap (no percentage when no gap was measured - a share needs a denominator). A zero inside the window is printed with the corpus it is a zero of (`10 across the whole corpus carry ... token(s) on a later day, none of them in this window`), so a scope is never read as an absence. Billed days whose only transcript records were booked earlier are counted with the tokens billed there, because a day that no total reaches must not leave the screen silently. The line carries no verdict about why a day is short - it says how much the rule could move and leaves the size of the gap to the numbers printed beside it. Every figure in this file comes from a synthetic run; measured figures from a real machine stay out of the repository.

17. **A day's figure names the table it was read from.** `scan` prints a lifetime `TOTAL` from `modelUsage` and a busiest day from `dailyModelTokens`, and those two tables need not cover the same models, so a part can outrun the whole it is printed under: a synthetic receipt holds 1,000 tokens in the per-model view and 1,900 on one day, because that day's row names a model the per-model view has no row for. The line now reads `busiest day 2026-05-03 with 1,900 tokens in the day table`, and when one day alone exceeds the lifetime total printed above it, the screen says so and points at the rows that explain it - `that day alone holds more than the lifetime total above (1,900 > 1,000): the two views count different models, and the gap rows below name which`. Nothing extra is printed when no single day outruns the total, so a receipt whose views agree keeps its old screen. A count of days is written `day(s)` everywhere on this screen (`(1 day(s) before today)`, `token records 1 day(s)`) instead of a bare `days`, which read `1 days` beside a count of one - figures in this file are synthetic.

18. **A total that never wins says how far it stood.** `record_sum_confirmed` used to print a bare count — `16 of 27 comparable day(s) match the record sum and none match the merged total` — which cannot distinguish a day the merged figure missed by a rounding error from one it missed by 40 tolerance widths, so a rule that is simply outnumbered reads as a rule that is broken. Every comparable day now carries `merged_band_miss`: how many times the `--tolerance` band the merged total sat outside the day's cache figure (`null` when merged is 0, because a distance from nothing is not a distance), beside `duplicate_share`, the share of that day's record sum its duplicate tokens hold. When no day matches the merged total the verdict names the smallest miss and the day it came from: `(every comparable day carries 48.3% to 61.8% duplicate tokens and the closest any comparable day came to the merged total was 46.74 times the 2% band, so no comparable day put it inside)`. The JSON carries `merged_band_miss_min` / `merged_band_miss_day` / `duplicate_share_min` / `duplicate_share_max`. A day the merged total did win prints no such sentence — the clause is measured, not assumed.

19. **A day that matches neither total says which side it fell on.** `11 matching neither` is a count with no direction: a cache above every record on disk (records this machine no longer holds) and a cache below the deduped total (the cache itself is short) are opposite findings that printed identically. Every comparable day now carries `neither_shape` — `above_record_sum` when the day's cache figure exceeds the whole record sum, `below_merged` when it is under the deduped total, `between_totals` for the case in between — and `null` on every day that matched one of the two. The verdict names the split in one sentence: `the 7 day(s) matching neither all bill more than every surviving record (9,120,000,000 token(s), 61.5% of the compared bill), so the difference there is records this machine does not hold, not repeated writes`, or, when the days disagree, `of the 3 day(s) matching neither, 1 bill more than every surviving record, 1 sit between the two totals and 1 bill below the deduped total`. The JSON carries `neither_above_record_sum` / `neither_between_totals` / `neither_below_merged` / `neither_above_tokens`. Where no comparable day matched neither, the clause is absent rather than printed with zeros. The `mixed` verdict carried its neither count without the split until item 21. Figures in this example are synthetic.

20. **A comparable total keeps its rows, and the next run says what moved.** A total like `25,400,000,000` is unauditable on its own: a later run prints a different number and nothing says whether the corpus changed, the floor moved a day out, or the same days were counted differently. `nested --days-store DIR` writes one `days-<corpus>-<stamp>.json` per run (mode 0600, the newest 5 kept) holding the comparable rows, the one-sided days, the below-floor days, and the floor and tolerance that decided all three; no corpus path is stored. The next run reads that table *before* writing its own and prints `taken ... -- comparable bill X vs Y then, moved +Z`, split into days that entered, days that left (each with its reason: below the token floor, in the cache table only, in the transcripts only, gone from both) and days restated, with a residual printed rather than absorbed when the three do not add up to the move. A stored table whose rows do not reproduce its own stated total is flagged as inconsistent, and the move is then measured against its stated total. With no earlier table the line says so and claims no move - never `moved 0`. The same refusal covers the two cases where the arithmetic still returns zero but nothing was compared: a run that compared no day at all (a capped transcript read whose window misses the receipt's day table) prints `this run compared no day at all, so there is no bill to move` with the stored row count beside it, and a stored table that compared no day prints `the earlier table compared no day at all, so nothing here can be called a change` followed by the days and tokens this run does compare. Neither case prints `moved`, an entered day or a closing sentence about how the corpus was counted, because one comparison minus nothing is not a change. `day_store.movement.verdict` carries the same distinction (`no_rows_compared` / `no_prior_rows` / `unchanged` / `moved`) with `rows_before` and `rows_after`. The two rules that decide which days may enter are read back from the stored table, not assumed to hold: when the token floor or the match tolerance moved between the two runs the screen says so (`token floor : 1,000,000 then vs 3,000,000,000 now -- a day under either floor is left out, so a change here is a change of rule, not of the corpus`), the closing sentence stops blaming the corpus, and identical rows under a different rule stop claiming *the two runs counted the same days the same way*. A stored table that records no floor is reported as unknown (`so whether the floor moved cannot be told`), never as an equal one. The payload carries `floor_before` / `floor_after` / `floor_changed` and `tolerance_before` / `tolerance_after` / `tolerance_changed`, with `null` meaning the table did not record it.

21. **A tie between two shapes is not the same as no shape at all.** The day cross-check's last branch printed one sentence for every case where neither total won: `the comparable days split evenly (0 record sum, 0 merged, 2 matching neither), so neither shape describes the table`. Zero on both sides is not an even split - no day matched anything, so the table describes no shape at all - and a real one-vs-one tie printed the count of non-matching days without saying which side they fell on. The two cases now read differently: `0` matched on both sides gives verdict `no_match` and the sentence `no comparable day matched either total (2 matching neither out of 2 compared), so neither shape is supported by a day`, while an even non-zero split keeps `mixed` and appends the same direction clause the other two verdicts carry (`; of the 2 day(s) matching neither, 1 bill more than every surviving record and 1 bill below the deduped total`). A corpus whose days all match keeps its old screen; the verdict string is the only thing that changes for readers of the JSON. The branch also stopped assuming that a day matching nothing is a day matching *neither*: a day inside BOTH tolerance bands (`both`) matched both totals at once, and a receipt with no repeated writes has `merged == record sum == cache` on every day. That case is now `both_totals_confirmed` — `every one of 2 comparable day(s) matches both the record sum and the merged total within 2%, and the largest duplicate share on a comparable day is 0% -- the two transcript figures are that close to the same number, so this corpus gives the day table no way to be told apart as either shape` — and a mix of both-days and neither-days is `no_single_total`, printing the four columns and their sum: `0 of 3 comparable day(s) match the record sum alone, 2 match both totals, 0 match the merged total alone and 1 match neither (3 = 3), so no day puts one total ahead of the other`. Only a run with no both-day keeps `no_match`, byte for byte. Figures in this example are synthetic.

22. **A gap on the Claude side names which of the scan's two totals it divides.** `CLAUDE, TWO COUNTERS` closes with one sentence about the days both counters hold: `on the 29 day(s) both counters hold, the transcript scan reads 8,000,000,000 token(s) less than the cache table`. The transcript scan carries two totals for those same days - a deduped one (one count per message) and a record sum (every usage record) - and the sentence divided the deduped one without saying so. On a screen that already says `16 of 27 comparable day(s) match the record sum`, a reader subtracting the printed record sum from the printed cache figure gets `4,000,000,000`, not `8,000,000,000`, and nothing on the page reconciles the two. The residual now names each figure and the distance between them: `its deduped day total reads 2,000,000,000 token(s) less than the cache table, while its record sum reads 4,000,000,000 token(s) less -- the two scan figures sit 2,000,000,000 token(s) apart, which is every repeated write`. The record-sum figure is now the same subtraction `DAY CROSS-CHECK` performs, to the token, because a day too small to decide the verdict still carries its own duplicate count. Two neighbouring cases get their own wording instead of borrowing that one: when the two figures carry the same number (`no message on these days was written twice`) the sentence prints one figure once rather than a difference of zero, and when the cache equals the deduped figure but not the record sum it says `its record sum reads ... more` instead of the old `the two agree exactly`, which was true of one figure and false of the other. The JSON carries `record_sum_tokens`, `record_sum_gap` and `duplicate_tokens_on_shared_days` beside the untouched `transcript_tokens` / `gap`. Only the cases where at least one figure differs from the cache are reworded; a corpus where both agree keeps its old sentence verbatim. Figures in this example are synthetic.

23. **A refusal the tool did not write is still a refusal.** Every screen leaves through `_receipt` and every hand-written refusal through `_refuse`, so both fold to 80 columns - but argparse's own error path bypassed both. `quotamirror badcmd` printed a 170-column `invalid choice` sentence and an 85-column usage line next to hand-written refusals that print one folded sentence, so the most likely refusal a new reader meets was the one that ran off the screen. `_RefusalParser.error()` now folds the usage block and the sentence through `_refuse(prefix=False)`, which keeps each line's own indent and adds none; a word too wide to fold (the `{scan,units,...}` choice list) drops its indent instead of overflowing, and the exit code stays `2` with nothing on stdout. Help is not refolded: `--help` goes to stdout through argparse's own formatter and is byte-identical. One writer for stderr is a rule enforced by a test, not by memory: `tests/test_stderr_single_exit.py` reads the module source and fails if `sys.stderr` is named anywhere but inside `_refuse` - added to a second function it fails, which is how it was checked. Figures in this example are synthetic.

## Privacy

- All processing happens locally.
- Transcript text and tool arguments are never returned in reports.
- `loop` hashes arguments in memory and stores no argument values.
- `drift` stores a format-version marker, normalized field paths, type names, per-family presence counts (numbers of models, days or list members, never values), how many reads produced each shape, declared version keys, the wall-clock time each shape was seen, and a non-reversible path digest. It does not store absolute receipt paths, model names, counters, or receipt values. Writes use atomic replacement with mode `0600`, and symlink store destinations are refused.
- `revise` stores per-reading token numbers and model IDs under a non-reversible path digest, keeps the newest five readings, and writes with mode `0600` through atomic replacement (symlink destinations are refused). It stores no absolute paths, prompts, or transcript text; `--no-record` writes nothing at all.
- `quiet --store` stores one file per reading, holding the reading block and the counts a comparison needs — file, record and byte totals, both digests, per-day file names, and the `--manifest` (name, size, mtime, short hash of the bytes, short hash of the first 4 KiB) when one was asked for. It stores no prompt, tool argument, or message text; the only paths it keeps are the transcript root (with the home prefix replaced by `~`) and the file names relative to it. Readings are keyed by a SHA-256 digest of the transcribed directory, kept at five per corpus, and written at mode `0600` through atomic replacement (a symlink store is refused). Without `--store` `quiet` writes nothing.
- Human and JSON reports replace the current home-directory prefix with `~` by default. Explicit paths outside the current home are left unchanged.
- Tests and documentation contain synthetic fixtures only.
- This repository contains no personal usage totals, captured local usernames, prompts, credentials, or transcript content.

The process still opens local files that may contain private text. Run it only against data you own.

## Exit codes

- `0`: report produced
- `2`: unreadable input, unsupported shape, missing required path, or invalid argument. A bare
  `quotamirror` with no receipt at the default path also exits `2`: it found nothing to describe.

Individual commands may expose additional refusal states in their JSON payloads; they do not silently convert unavailable data to zero.

## Tests

```bash
uv run --with pytest pytest -q
```

The suite covers receipt reconciliation, unit and cumulative checks, loop deduplication, schema drift, two-reading revisions, cross-harness witnesses, polling shares, nested scope, trailing-window tokens (including agreement with `nested` on the same corpus), day-level cross-checks, arbitration between record-sum and message-id-merged totals, that every command can format its own `--help`, that every option carries a description naming its own default, and that `scan`'s days after the receipt agree with `quiet`'s tail on one corpus.

## Limitations

- `recent` places its window by the newest recorded day, so it measures the last N days *of the store*, not the last N days of wall-clock time; a store that stopped being written three weeks ago reports three weeks ago. Use `--until` to place the window where you meant it, and read the anchor line to see which was used.
- `recent` cannot tell a quiet day from a day the meter failed to write: both are days with no record, both make the total a floor, and both are printed as `no record`. `--by-day` makes each one visible as a row instead of a date in a comma list, and it makes a run of blank days obvious, but it cannot label them - a store only holds what it wrote, so a holiday and a broken meter leave the same shape. A truly empty window prints no total at all rather than `0`. `quiet` is the one place this is separated, and only where two independent stores both reach: a day the receipt counts messages on is not quiet, whatever the transcripts hold. Outside that intersection nothing is claimed.
- `quiet` does not say *why* a day carries messages and no tokens. It separates the days the receipt's own token table bills — the number is stated, the transcripts simply do not reach those days — from the days no table states a number for, and refuses to call either quiet. The cause itself (pruned transcripts, a client that writes none, an unmetered day) is still not decidable from the stores, and a transcript total over a window containing billed days is a floor. The `meter check` block does measure the *shape* of the gap on days both meters speak (record sum, deduped, or neither), but it can only rule the repeated-write explanation in or out — when it returns `neither`, the remainder is not a meter factor but the records the corpus no longer holds — the `evidence` line splits the ratio by the days whose records survive — and this command still names no cause for it. The `witness` line narrows that remainder without attributing it: on this machine the receipt's day total equals the sum of that day's surviving usage records exactly on every day the corpus still holds them (verified by a recount outside the tool), while the corpus as a whole holds far fewer written tokens inside the receipt's span than the receipt states — so the factor is arithmetic over a lossy denominator, the missing amount is measured, and why those records are gone (pruning, a rotated log, another machine) is not decidable here. The per-day axis says whether agreement holds day by day, not why it fails: a day whose transcript total is far smaller than the receipt's own number is printed, but the reason for that one day (pruned transcripts, a rotated log, a partial write) is still outside what the two stores state. The per-model axis has the same limit in another direction: it can say the gap is spread across every model and that no single factor explains it, but it cannot say what moves the number. A model renamed between receipt versions splits into a receipt-only and a transcript-only row, which is listed rather than merged — merging on a similarity guess would invent an identity nobody wrote. The `by name` block now states that case instead of only listing it: each name that sits on one table only is reported with the same-family name on the other table (they must differ only in their last hyphen segment, or one must sit inside the other at a segment boundary with three segments shared — a vendor prefix alone is not a family), both quantities, and their factor, and `paired` means the two quantities agree inside the same tolerance every other pair on this screen is judged by. A pairing is drawn only when exactly one same-family name holds the quantity: when two or more do the row is `ambiguous`, prints the candidate names instead of a pairing, and says why — two generations of one model can both sit inside the band, and naming the larger would invent an identity neither table states. When several names fit the family and none fits the quantity, the row names the nearest factor and no sibling. That is evidence that one spend carries two names, not proof: two tables that happen to hold the same quantity under adjacent version numbers would read the same, and nothing here shows which name the vendor billed. The block also cannot say whether the two names are one model or two models of one generation — only that the quantities match. A witness verdict is also a statement about one *reading*: the corpus is mutable, and a day that measures `exact` can measure `short` on a later run of the same binary over the same window. The `reading` line and its `per_day` map are what make those two runs comparable — equal `content` digests mean the same bytes were read, so a moved split is a parsing change rather than a corpus change; the (name, size, mtime) `digest` beside it is cheaper but cannot carry that claim, since an edit that keeps both size and mtime leaves it equal and a touch moves it. What the line cannot do: both digests are local (names are facts about this machine), they change while the corpus is still being written, and `per_day` says *which* files hold a day, not why a record that used to be there is gone. The cause of such a drop (files removed, a rotated log, a read that reached less) is still not decidable from the output. The `by cell` partition says how much of the bill sits in cells the corpus cannot fill down to the token and how much is short, but a cell with a record far below its bill is not attributed: pruned records, a rotated log, a partial write and a client that names the model differently in the two stores leave the same cell.
- `quiet --compare-reading` may be repeated, and a sequence is walked rather than only its last pair: the readings are taken in the order handed in (oldest first), each neighbouring pair is classified with the same five words, and the chain names the pair that moved. Nothing inside a reading stamps when it was taken, so the order is the caller's claim — every payload prints that sentence, and a sequence handed in out of order yields a chain that is true of that order and not of the corpus's history. A reading with no byte axis is a named hole instead of a skipped row: the pairs beside it are reported as not compared and the chain verdict is `hole`, because a three-reading chain that quietly compares as two would misplace the step that moved. `repeated_pairs` counts positions whose bytes match with a different pair in between — a change that was undone, or another tree holding the same bytes, which the readings cannot separate; a pair whose counts contradict its equal digest is counted as a contradiction rather than as a return. Without `--store` the command writes nothing at all, and the caller keeps the JSON — so a fourth reading nobody hands in stays outside every verdict. With `--store` the newest five readings per corpus are kept and the previous one is used as the prior automatically; a stored file cannot say whether it was taken before or after another, so a store returns the newest by its own name - the stamp, then the same-second suffix read as a number - and within one store the sequence is real rather than claimed. `--manifest` names the files behind a change, but only when *both* readings carry one and neither hit the 2,000-file cap; a comparison without manifests reports counts and refuses to name, and the cap makes a name possibly missing, so a capped manifest refuses rather than name a subset. A rename is named as a move only when the pairing is forced by (size, sha256[:16]); two files with identical content on either side leave those names in `added`/`removed` and print how many could not be paired, so a corpus that holds the same bytes under several names - copied or resumed transcripts - is counted but never guessed at. A manifest is also a second copy of facts the digests already cover, which is why it is opt-in and roughly 219 bytes per file in the payload. The names are relative to the transcript root, so the digests still compare equal for a corpus copied from another machine with the same relative layout — identity of location is never tested — and a manifest moved to a machine with different mtimes names every file as `touched` until the two readings come from one place.

**A chain says which step a file entered or left.** The pair rows say whether bytes moved between two readings; they cannot say which file did, and a 2000-entry manifest does not fit on a line. When every reading in the chain was taken with `--manifest`, the chain also walks the names: each file is counted as `in every reading`, `entered` (first appears on reading *k*), `left` (last seen on reading *k*), `blink` (gone and back, which is not the same as gone), or `visit` (seen only inside the chain - absent before its first sighting and after its last, so it never came back and is counted apart from a blink; the counts are `entered`, `left`, `blink`, `visit`, and `changed` sums all four). A row that names an absence names every position the name is missing from, including the readings before its first sighting and after its last: a five-reading chain once printed `blink b.jsonl -- on reading(s) 2, 3, 4, absent on` with nothing after it, and counted that file as blinked although it never returned. The text prints up to four changed names with their step numbers, shortens a name that cannot fit while saying that the full name is in `--json`, and refuses to name anything at all when a reading carries no manifest, when one is truncated at the 2,000-file cap, or when a manifest disagrees with its own file count or when its reading never stated one at all - a partial list read as a whole one would report a file that never left as `left`. It follows names *and* pairs them: at each neighbouring step a name that vanished is paired with one that appeared carrying exactly the same bytes, using the same (size, sha256[:16]) rule the pair rows use, so a rename is counted once instead of as one departure plus one arrival. The pair is only made when the match is forced one-to-one and only between neighbouring readings that both carry a manifest — two files with identical content print `the match is not one-to-one` and are counted in `renamed_ambiguous_total`, and a name with no content hash is never paired. A rename that also changed bytes is paired on the manifest's first-4-KiB hash, and the chain names the direction the same way the pair rows do: `renamed a.jsonl -> b.jsonl on reading 2, same first 4 KiB, bytes grew 1,291,744 -> 1,291,822 -- one file renamed and appended to`, `... bytes fell 186,403 -> 174,403 -- one file renamed and shortened`, or `... 47,821 bytes on both sides and different content -- one file renamed and rewritten past the prefix`; a rename that rewrites bytes *inside* that prefix, and any file shorter than 4 KiB, stays unpaired and reads as one name leaving while another entering, and the unpaired block names which of the two limits it hit. The chain block counts them as `renamed_grown_total`, `renamed_shortened_total` and `renamed_rewritten_total`. The per-name counts are left alone so they keep summing, each row also carries `renamed_to`/`renamed_from`, and the text prints up to four `renamed a.jsonl -> b.jsonl on reading 2, same size and content hash` lines (names shortened for the screen, full names in `--json`). For example, with one file renamed between readings 2 and 3 of a three-reading chain:

```
    names         15 file name(s) across 3 reading(s): 13 in every reading, 1
                 entered, 1 left, 0 blinked
    renamed       0d6af2d3-…-8be988.jsonl -> renamed-0d6a.jsonl on reading
                 3, same size and content hash -- the name that left and the
                 one that entered are this one file
    left          0d6af2d3-…-8be988.jsonl -- last on reading 2, absent on
                 reading 3, so this file is now named renamed-0d6a.jsonl
    entered       renamed-0d6a.jsonl -- entered on reading 3, the last
                 reading, renamed from 0d6af2d3-…-8be988.jsonl
```

The two rows a rename leaves behind name each other in the same words the renamed line uses: read alone, `left` beside `entered` is exactly the departure-plus-arrival reading the renamed line exists to prevent, and a reader who stops at those rows would take it. Both sentences come from `renamed_to`/`renamed_from` already in `--json`, so the screen and the payload cannot disagree about which two names are one file.

Where a name *stayed*, though, the name is its own identity, so the manifest's content hash is compared step by step: a file edited in place is named with the step its bytes changed (`edited_at`), the summary line counts it (`N edited in place`), and a chain whose names all held while bytes moved answers `names_held_content_moved` instead of `names_stable`, which would be an all-clear printed beside a pair row that found different bytes. A name whose hash is missing on either side of a step is counted in `content_unmeasured` and never called edited — an absent hash is not a hash that matched. The names are relative to the transcript root, as the manifest already is.

- `recent` measures tokens, never a share of a plan allowance: no quota ceiling is in the store, and none is assumed.
- `quiet`'s `repeat/short` rate is measured over the records a short day still holds, and those records may not be a representative sample of what the day wrote: if the missing records were themselves the repeats, this rate understates the day's repeat share, and if they were unique it overstates it. The command prints the amount it divides by and the bill it is not a share of, and it does not correct for the unknown mix — a correction would be a guess wearing a number.

- Receipt field names and shapes are harness-specific and can change.
- Token values are trusted as written; this is not provider-side billing verification.
- No price table is bundled, by design.
- Exact-argument repeat detection is a floor, not proof that repeated work was wasteful.
- Message-id merging assumes one ID represents one response.
- Timestamp windows are bounded by records with usable timestamps.
- Scope depends on the harness exposing root/subagent metadata.
- A schema field that keeps the same name and type but changes meaning is invisible to `drift`.
- `drift`'s within-version axis sees only the shape sitting in the store, so a change made and reverted between two runs is missed, and the first run at a version has nothing to compare against.
- Confirmation takes two runs in every direction now: a deletion seen once at one version, a deletion or a narrowing seen once across a version change, a narrowing seen once at an unchanged version, and a baseline recorded from one read that a later read outgrew are all reported as suspicions, never as verdicts. The cost is that the first run after a real vendor upgrade prints `removal_unconfirmed` or `narrowing_unconfirmed`, and the first run after a same-version narrowing prints `possible_narrowing`, each asking to be run again - that is the tool refusing to guess, not a missing measurement.
- The same-version narrowing guard is confirmed on the counts, not on the shape: the path set is byte-identical before and after, so the challenge is a digest of the rows. A vendor that narrows in two steps (`9 of 9`, then `8 of 9`, then `7 of 9`) therefore needs two agreeing reads at *each* step, and a receipt whose counts move on every read is never confirmed. Two identical readings are also what a cached stale copy of an earlier read would produce, so repetition alone cannot distinguish a vendor from a reader stuck on old bytes.
- Presence now speaks in both directions at an unchanged version, but on one axis only. A record can legitimately be a narrow shape, and a later read that regains the carrier prints `REGAINED (n)` with both counts instead of `unchanged` (until 0.32.0 it printed the all-clear). Three limits remain: the return is *described*, not explained - a stale copy of the older bytes and a record that was wrong look identical, so nothing says the vendor restored the field; the family size must be unchanged for a row to count, so a carrier that arrives with a new model is not called a return.
- The cross-version axis now has a *regain* policy, and it is deliberately a weaker claim than the same-version one: a field the other version's record held on 8 of 9 models and this read holds on 9 of 9 prints `REGAINED ACROSS VERSIONS (n)` with both counts and the baseline's read count, instead of the ordinary difference it used to report. It is a different word because it is a different statement - the older record only had fewer carriers, and a record written while the file was being rewritten has the same two counts as a narrowed one. So nothing here says the vendor restored the field, and a baseline with no read count says so out loud. The family-size guard still applies: a carrier arriving with a new model is not a return. Like the rest of the drift axis this is only exercised by fixtures on this machine, because a second receipt version has never appeared here.
- `reads` counts reads of one exact shape at one version, and a *short* baseline that every later read agrees with stays short: if the tool never sees the fuller shape, nothing distinguishes a short record from a vendor deletion. A baseline written by an older build has no read count and is not reinterpreted.
- Presence counts members, not values: a field that all 41 days carry and 40 leave at 0 reads exactly like a field every day fills in.
- A presence count cannot tell a dropped field from a member that left the window: `dailyActivity[]` keeps a rolling set of days, so a day falling out of it lowers the count the same way a vendor removing the field would. Two lists under different keys also fold into one count, so `2 of 8` can mean 1 of 3 plus 1 of 5.
- The day store compares two runs made against the same corpus path. A narrower read (`--max-files`) keeps the same key, so days leaving the comparison is a statement about what this run read, not about what the vendor holds - which is exactly the case the line names, and exactly the case it cannot rule out.
- `revise` only sees the readings it recorded: a revision made before the first reading, or after the latest, falls outside both snapshots. Two readings also cannot separate new work from a late write onto an older day.
- `observation` describes what this run read, not what the harness wrote: a transcript directory that was moved, or a `--max-files` cap that excluded everything, reads as `store_empty` or `no_usage_records` even when the harness holds usage elsewhere. The two are distinguished because one is "nothing here" and the other is "these files had no usage", but neither proves the harness never used a model.

## License

MIT — see [LICENSE](LICENSE).
