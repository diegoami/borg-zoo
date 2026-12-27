# Automatic pilots for Parametrized-Borg pull requests (borg-zoo#827)

A [Parametrized-Borg](https://github.com/diegoami/Parametrized-Borg) pull request
into `track-p2` that carries the label **`zoo-pilot`** gets the zoo's standard
paired pilot, with no request issue, no definition pull request and no zoo
session:

- **Arms:** the pull request's head against its `track-p2` merge base
  (`compare/track-p2...HEAD`), both at the shipped settings
  (`borg_reborn_core: borg-rs`, `borg_reborn_errand: none`), both as
  specimens `4.2.6-reborn-rust-autopilot-SHA8` labelled as pilot builds, never
  as shipped ones.
- **Size:** the 45 starts of `classes-1800-verysmall` (five per class) at
  100,000 turns, 3 run jobs per specimen (6 in all) plus two builds.
- **Result:** outcomes per arm (deaths / finished, CL5 by 100,000 turns, other
  outcomes), the pairing (rescued, newly killed, exact McNemar p, CL5 gained
  and lost, identical plays), and a link to the run. Descriptive only
  (RULES 8, 14). It is a comment on the tracking issue
  [borg-zoo#830](https://github.com/diegoami/borg-zoo/issues/830) (found by its label `autopilot`),
  and on the pull request itself when the token below exists. The run's
  cells go to the `results` branch and the site like any compare run.

## How it runs

```
.github/workflows/auto-pilot.yml          every 30 min (7 and 37): python3 -m zoo autopilot run
.github/workflows/compare.yml             the pilot itself, dispatched on branch autopilot/prN-HEAD8
.github/workflows/auto-pilot-report.yml   when that compare run ends: python3 -m zoo autopilot report
```

`autopilot run` reads the open pull requests into `track-p2` with the label
through the public API (the workflow token is enough for a public
repository; **no new secret**). For each head without a pilot, and while
fewer than `AUTOPILOT_MAX` pilots are queued or running:

1. fetches the head and the merge base (git objects only: nothing is checked
   out or run) and pins what the shipped configuration reads (its scary list,
   and its plan if it names one) by sha256, as a specimen must
   (`zoo/borgrs.py`). Their files are read as data by this repository's own
   parser, as regular files only, with bare file names; the pull request's
   `pborg-settings.py` is never imported;
2. writes a YAML definition, the two specimens, the profile and the experiment
   with the zoo's own `define` machinery and checks that they plan and pass
   the preflight;
3. commits those files, from a disposable worktree of main (a pilot that fails
   half way leaves nothing for the next), on a branch `autopilot/prN-HEAD8`,
   pushes it and dispatches `compare.yml` on it.

The pull requests are tried oldest first until enough dispatches have
succeeded to fill the limit: a pull request that cannot be prepared uses no
slot and never blocks the ones behind it.

**The record that a head was piloted is a `compare.yml` run on its branch.**
A branch with no run that was not cancelled (the dispatch failed after the
push, or its pilot was cancelled when the label was removed and the label is
back) is dispatched again at the next scan without being rebuilt. A new push to the
pull request is piloted once, and the older pilot of that pull request is
cancelled, and the cancelled pilot keeps its slot until it has stopped, so the
new head starts at the next scan. A pilot is also cancelled when its label is
removed or the pull request is closed. An `autopilot/*` branch with nothing running on it that is
no pull request's current head is deleted when its commit is a week old.

The generated files **never enter `main`**: they live on the branch only, so
the full CI sweep (#826) does not re-check them for ever, and main's catalogue
does not grow by two specimens per pull request. The run's `meta.json` carries
its own catalogue snapshot, so the site and the reports read it without them.
A pilot made this way never counts as the pilot RULES 16 asks of a later tier
of the same specimens: that rule reads main's `experiments/`, which these are
not in. A later tier is still requested the usual way.

**What runs untrusted code.** The scheduled job holds a write token
(branches, dispatch, issues) and runs only this repository's code on data from
the pull request. The pull request's code is built and played by
`compare.yml`'s build and run jobs, which have read-only tokens and no secret,
as for every specimen. The report job (`workflow_run`) posts a result only
from the exact run and attempt that finished, never from another run of the
same experiment.

**Comments are records only when this workflow wrote them.** Failure attempts
and already-posted results are read from comments by `github-actions[bot]`
(and, for the pull request, by the token's own user), never from anyone else's:
on a public repository an outside comment carrying the marker text changes
nothing. A scan that cannot record a failure still tries the pull requests
behind it, and ends red. The report tries both
destinations (the tracking issue and, with the token, the pull request) whatever
happens to the other; if either is rejected the job ends red after both were
tried, and rerunning it posts to the one that failed, once.

A pilot that cannot start (a commit with no readable harness, a preflight
problem, a failed dispatch) is reported on the tracking issue with its attempt
number, retried after a back-off of 30 minutes that doubles with each failure,
and given up after 5 for that head; a new push is a new head.

## Settings (the owner's decisions; defaults chosen 2026-11-28)

| decision | default | change it |
|---|---|---|
| label | `zoo-pilot` | repository variable `AUTOPILOT_LABEL` |
| size and suite | `classes-1800-verysmall`, 45 starts, 100,000 turns, 3 shards per specimen | shards: variable `AUTOPILOT_SHARDS`; suite: `TIER` in `zoo/autopilot.py` (a larger tier is the owner's call, RULES 14) |
| pilots at once | 1 (about 8 jobs at once: 6 run jobs, 2 builds; the shared slot count is unmeasured, 36 jobs have run at once, see diegoami/Parametrized-Borg#1437) | variable `AUTOPILOT_MAX` |
| where the result goes | tracking issue in borg-zoo; also the pull request if `ZOO_PILOT_COMMENT_TOKEN` exists | the secret: a fine-grained token with Issues and Pull requests write on `diegoami/Parametrized-Borg`; **the owner creates it**, no code change follows |
| `exp/**` commits | not piloted: only pull requests into `track-p2` | Parametrized-Borg#1424 is CI only for now |

Variables are under Settings > Secrets and variables > Actions > Variables of
borg-zoo. The label `zoo-pilot` has to exist in Parametrized-Borg.

## Looking at it

```sh
python3 -m zoo autopilot run --dry-run      # what would start, be cancelled or wait; changes nothing
gh workflow run auto-pilot.yml -R diegoami/borg-zoo     # start a scan now
```

`python3 -m zoo autopilot report --branch autopilot/prN-HEAD8 --run-id ID
--conclusion success --results RESULTS --dry-run` prints the comment a
finished run would get.

Runner contention with Parametrized-Borg's own CI is tracked in
diegoami/Parametrized-Borg#1437; one pilot at a time keeps the zoo's share small.
