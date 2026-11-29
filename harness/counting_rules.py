#!/usr/bin/env python3
"""When a cache measurement counts: one set of rules, applied once, here. docs/counting-rules.md is the design.

THE FRAME ONLY: the names, the constants and what each function takes and gives. No function has a body yet; each
raises NotImplementedError until its task fills it (docs/counting-rules.md, section 6). The cases every body must
give are in test/fixtures/counting-rules.json.

What it decides, for scripts/build_observed.py and for the runners (nothing here sends anything, nothing reads a
file):

- `read_run`: what one run's control and checks give: whether the run counts, its safe value, its first miss, and
  the marks on it (ages checked too thinly, ages not checked).
- `setting_id`: which runs are one request setting, so one published item.
- `standing`: which run of a setting gives the setting's value.
- `jumps` and `require_dense`: which planned ages a runner refuses.
- `unfinished`: which ages of a run still need a sample.

providers.dev reads the results from observed.json and applies none of these rules itself.
"""

# The owner's choices (docs/counting-rules.md, section 7). Each is one constant: a different choice changes it here,
# the cases of test/fixtures/counting-rules.json that the document names, and nothing else.
CONTROL = "walk"    # "walk": a control that missed ends the run at once. "gate": one warm control is enough.
MIN_SAMPLES = 2     # on-time checks an age needs before "every check hit" says anything about it
SPARSE_RATIO = 3    # the next age checked is more than this many times the value: nothing was checked between
REVIVE = True       # a newest run that does not count leaves the older run of its setting standing

RULES_VERSION = 1   # written into observed.json (`counting_rules.version`); raised when a rule changes a value

WHY_NOT = ("thin", "no_timed_check")  # why a run gives no value; None on a run that counts


def read_run(control, checks, control_rule=CONTROL, min_samples=MIN_SAMPLES, sparse_ratio=SPARSE_RATIO):
    """What a run's on-time checks give, by the walk of docs/counting-rules.md, section 2.5.

    `control`: (warm, total) over every valid control of the run and of the runs it continues.
    `checks`: {age_s: (warm, total)} or a list of observed.json's checks ({age_s, warm, total}), merged over the
    chain; late and invalid checks are already left out.

    Returns a dict with exactly these keys:
      counts               bool: the run gives a value
      all_warm_through_s   int or None: the safe value; 0 is a value; None exactly when `counts` is False
      first_miss_s         int or None: the age of the first miss; 0 = a control; None = no miss
      tested_from_s        int or None: the youngest age with an on-time check
      why_not              one of WHY_NOT, or None when the run counts
      thin_ages_s          list of int: ages above the value, below the first miss, with fewer than `min_samples`
                           on-time checks, all warm
      unchecked_between_s  [value, next age checked] or None: the next age checked after the value is more than
                           `sparse_ratio` times the value
    """
    raise NotImplementedError("docs/counting-rules.md, task G1")


def setting_id(options, added_by_proxy=None):
    """The id of a request setting: the first 12 hex digits of the SHA-256 of
    json.dumps([options, added_by_proxy or {}], sort_keys=True, separators=(",", ":"), ensure_ascii=False).
    Two runs of one route, client and model are one published item exactly when their ids are equal."""
    raise NotImplementedError("docs/counting-rules.md, task G1")


def standing(runs, revive=REVIVE):
    """The run of one setting that gives its value. `runs`: the runs of one route, client, model and setting, each a
    dict with `id`, `started` and `counts`. Returns the id of the newest run that counts; None when none counts. With
    `revive` False: the id of the newest run when it counts, else None."""
    raise NotImplementedError("docs/counting-rules.md, task G1")


def jumps(ages_s, sparse_ratio=SPARSE_RATIO):
    """The pairs of neighbouring planned ages (a, b), a < b, with b more than `sparse_ratio` times a. [] for a dense
    plan. The first age is where the run is tested from: nothing is asked of it."""
    raise NotImplementedError("docs/counting-rules.md, task G3")


def require_dense(ages_s, who="the run", sparse_ratio=SPARSE_RATIO):
    """Refuse a plan with a jump (SystemExit, naming each pair), as documented_ages.require_documented refuses one
    that misses a documented lifetime."""
    raise NotImplementedError("docs/counting-rules.md, task G3")


def unfinished(control, checks, documented_s=(), control_rule=CONTROL, min_samples=MIN_SAMPLES, sparse_ratio=SPARSE_RATIO):
    """The ages a run that counts, or is held back as thin, still needs a sample at, for a continuation to take:
    {age_s: samples missing}. Its thin ages (up to `min_samples` each), the ages a dense plan has between the value
    and the next age checked, and each documented lifetime it has not finished with
    (documented_ages.unchecked_documented_ages). {} for a run that ended at its control and for one with none of
    these."""
    raise NotImplementedError("docs/counting-rules.md, task G3")
