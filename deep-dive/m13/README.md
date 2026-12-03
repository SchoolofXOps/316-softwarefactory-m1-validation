# Module 13, Part 2: what this folder holds

Three small tools. Each one calls the factory's own code where there is code to call, and none of them talks to GitHub or to a model. Run them with `uv run python -I deep-dive/m13/NAME.py`.

## 1. The demotion floor: `floor_lab.py`

Seven states of `factory/autonomy.yaml` and of the live facts the merge policy reads, and the level `factory/autonomy.py` gives `dependency-update` at tier `low`:

```
scenario                                                       granted  records  effective
promoted, approved by a code owner                             merge          0  merge
the same grant after a revert inside the window                merge          1  repair
a later status tries to clear the record                       merge          2  observe
the bot edits autonomy.yaml without a reviewed pull request    merge          1  repair
a reviewed pull request writes a new grant                     merge          1  merge
a promotion that names someone who is not a code owner         merge          0  repair
docs promoted to merge (not recognised from the change)        merge          0  repair
```

What the rows show:

- A demotion record is a commit status on the commit that holds the grant. GitHub keeps every status and cannot delete one, and the loader reads all of them, not the latest. So a later status that says "cleared" is not a way back: the real record stays in force, and the status that cannot be read is reported and ignored. An unreadable status that still names a class (`demote dependency-update ...`) drops that class, and only that class, to `observe` until a person looks.
- A record applies to one grant, matched by its `approved_at`. Writing the file again with a new date does not help the factory: without a pull request that a code owner approved at its final commit, `merge` counts as `repair`. Only a reviewed new grant is a way back up.
- `approved_by` must name a code owner of `factory/autonomy.yaml`, and a class that is only known from its paths (docs) stops at `repair` whatever the file says.

## 2. Sampling: `sampling_math.py`

The factory reads the k-th autonomous merge of a class when k is a multiple of N. If bad changes come at rate p and their place in the count is not tied to the counter, each one is read with probability 1/N. Over 20 merges:

```
1 in N  bad rate read of 20  P(bad, none read)  merges to see one
     1        1%         20               0.0%                100
     2        5%         10              24.4%                 40
     5        1%          4              14.3%                500
     5        5%          4              45.9%                100
    10       10%          2              69.6%                100
```

(The tool prints the full grid.) With 1 in 5 and a 5% bad rate, 20 merges leave a 46% chance that a bad change merged and nobody read it. Sampling is a way to learn the bad rate, not a way to stop bad changes; the revert rule is the control. The schedule is deterministic so that the audit can be tested and replayed. The cost is that it is predictable.

## 3. The cost of an error against the cost of checking: `cost_model.py`

Per change, in person-minutes: reviewing every change costs `review_minutes`; autonomy with a 1-in-N audit costs `review_minutes / N + bad_rate x error_minutes`. Below the break-even bad rate `review_minutes x (1 - 1/N) / error_minutes`, autonomy costs less.

The run records give the numbers that can be measured: how many changes the factory merged on its own, how many were reverted, how long the machine check took, and how long from merge to revert. Two numbers only you can give: how long a person takes to review one such change, and what one bad change costs you. On the recorded runs (`../../recorded-run/runs.json` in the labs folder), with 15 minutes to review and 120 minutes for one bad change:

```
bad rate in these runs: 1 of 2 (too few runs to be a rate; pass --bad-rate to try your own)
machine check per change: 1.9 minutes of gates, not a person's
merge to revert: 1.2 minutes
bad rate used: 50.0%, review 15 min, one bad change 120 min, audit 1 in 5
person-minutes per change, review every change: 15.0
person-minutes per change, autonomy + audit:     63.0
break-even bad rate: 10.0% (below it, autonomy costs less)
```

Two runs are not a rate: the lab merged a bad update on purpose. With `--bad-rate 0.02` the same inputs give 5.4 person-minutes against 15. The point is the break-even line: with these two inputs, a class earns `merge` only while fewer than one change in ten is reverted.
