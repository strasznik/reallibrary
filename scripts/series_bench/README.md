# Series assignment benchmark (research)

How sure is the app when it puts a file into a series? `world.py` builds synthetic comic libraries with a known
answer (invented titles, writers and scan groups), `bench.py` files every file in arrival order and scores each
decision against the library as it stands at that moment. The prototype under test is
`backend/app/services/series_match.py` (not wired into the app).

```bash
backend/.venv/bin/python scripts/series_bench/bench.py                       # this checkout's rules + the prototype
backend/.venv/bin/python scripts/series_bench/bench.py --seeds 21 22 --orders name shuffle --families
backend/.venv/bin/python scripts/series_bench/bench.py --baseline-backend /tmp/v1.3/backend --label 1.3
backend/.venv/bin/python scripts/series_bench/bench.py --no-baseline --designs R+cat R+cat-writers R+cat-force
backend/.venv/bin/python scripts/series_bench/bench.py --no-baseline --abstained out   # asked files stay in the Dump
backend/.venv/bin/python scripts/series_bench/bench.py --profile my-rates.json    # noise rates of your own library
```

`--baseline-backend` takes any backend folder (e.g. a `git archive v1.3 backend` extract): the app's own Dump path
runs there (`organizer.propose`, `accept_target`, `library.assign_series`) in a temporary database; no file exists
or is moved. A backend whose Dump asks when unsure (`services/run_match.py`) is driven like a user would: the
question is answered with the series of the answer (or its run's year), or left unanswered with `--abstained out`.

## Books named after their story

`contents_bench.py` scores the other question, which run a book's collected list names (`services/contents.py`), on
lists misread on purpose (`--bad`: how often). A *sure* answer is filed or offered as certain, so its share of wrong
ones is the number to watch: none without misreadings, about one in a hundred at `--bad 0.1` (nearly all a year misread
into another run of the same title). Unsure answers are only offered. `tests/test_contents_first.py` keeps both.

## What is scored

Per file: **correct** (joined the series of its answer, or started one when there was none), **wrong join**
(misfiled), **wrong new** (a fragment: its series already existed), **abstained** (the matcher asked). "Precision of
answers" = correct / (files - abstained). B-cubed precision and recall describe the final grouping of the files
that were filed.

An abstained file goes where the answer says, as the user would put it (`--abstained user`, the default), or
stays out of the library (`--abstained out`): the second is the harder test, because later files cannot lean on a
file the user placed. `-force` designs never ask (they guess like the app does today), which separates what the
rules gain from what asking gains.

Three policies say what a series is (`world.py`); the app's own rules are scored under each, the prototype under
`run`:

- `line` - the 1.3 rules: issues and editions named like the run go to the run they reprint; a named line
  ("<Title> by <Writer>", its omnibus, fan-made and second editions, junk tails such as "Vol. 3 Collection") is a
  series of its own per run it reprints; Epic Collection style lines are one series;
- `run` - a series is a run: every edition goes to the run it reprints, whatever its line name; an Epic Collection
  style line stays a series of its own;
- `family` - like `line`, but a creator line is one series across the writer's runs.

The synthetic world includes what real libraries were found to hold: creator lines that restart or continue their
numbers, second editions and "complete collections" printed years later, omnibuses of an old run, TPBs detected as
omnibuses, another scan of a volume, translations, ComicVine renames, noise in collected lists, runs a year apart,
cover dates a year ahead of the start year, collected lists that name a run a year off its start, creators
spelled two ways, and a cached volume list that misses half
of the runs and also lists translations and one-book volumes.

## Matchers

- the baseline (`--label`): the app's rule chain (`library._pick_run`, `_reprinted_run`, `_begun_by`, the run rule
  of repeated volume numbers). Never abstains.
- `R`: the prototype without the cached ComicVine volume list; `R+cat`: with it (start years, issue counts,
  publishers; no request is made).
- `-<rule>`: the same without one rule (`writers`, `recency`, `counts`, `line`, `dates`, `catalogue_filter`,
  `range_year`, `single`, `near`: a run a year off the named one is not considered); `-force` never abstains.

## Design notes

The prototype answers `join`, `new` or `abstain` with reasons and ranked candidates. A wrong join is worse than a
question, so it joins only on evidence:

- a series is a run with an explicit start year (exact when a collected list, ComicVine or the user named it;
  approximate when it was read off a first cover date). The run is decided first, the series follows from it; a
  run the library has no series of can be started ("new series <Title> (1964)");
- the runs of a title come from the library and from the cached ComicVine volume list as a catalogue, without the
  entries that are no runs (volumes of one to three issues, another publisher's volumes);
- a run that began after an edition, or whose issue could not be out by the edition's year, is impossible;
- everything else is weighed: the run year a collected list names and a shared ComicVine volume decide alone; the
  run's issue count, the creators of the files already in the run (the same issues by other writers count against
  it), how soon the edition followed its issues, and the volumes of its own line already there add or subtract;
- the best run needs enough evidence and a clear lead; a run known from the catalogue alone needs one point more;
  a title with one known run and nothing against it keeps filing there; a collected list that has not been read
  yet is a reason to ask;
- a single issue joins the run that could have reached its number in its year (the run's own issues date it),
  else starts a run or asks when two runs could have published it.

How it would plug in: the Dump proposal shows the decided run, or "uncertain - choose" with the candidates in the
matcher's order and its reasons (abstain = no automatic proposal); the accept re-checks the user's choice against
the same evidence and warns; an admin consistency report runs the matcher over the library against the files whose
run is certain (database only, on request) and lists fragments and misfiled items with click-to-accept actions.
