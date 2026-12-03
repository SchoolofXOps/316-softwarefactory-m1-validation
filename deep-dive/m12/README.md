# Module 12 deep dive: when the factory looks after itself

Material for the Part 2 page. Every number below comes from a run in `recorded-run/` (in the lab's assets folder) or from a tool in this folder run against those files.

## 1. What counts as "the same problem": the fingerprint

The monitor and the feedback button both use one rule: one ticket per problem, and a repeat is a comment. The fingerprint decides what "the same" means, and every choice files a different number of tickets for the same events. `fingerprint_lab.py` replays a log, and a list of feedback rows, through three keys each:

```bash
uv run python -I deep-dive/m12/fingerprint_lab.py \
  --log recorded-run/01-monitor-ticket/courseflow-log-extract.txt \
  --feedback-json recorded-run/02-feedback-ticket/feedback-rows.json
```

On the recorded run (ten booking errors on workshops 1, 2 and 3; four feedback rows about one missing date):

| Key | What it hashes | Tickets it would keep open |
|---|---|---|
| monitor, narrow | the path with its workshop id, the exact status | 3 |
| monitor, **chosen** | the rule, the route template, the status class | **1** |
| monitor, broad | the status class only | 1 |
| feedback, exact | the page and the text as typed | 4 |
| feedback, **normalised** | the page and the text in lower case without punctuation | **2** |
| feedback, page only | the page | 1 |

Here, narrow keys split a single incident (a read-only database file) into one ticket per workshop. The broad key gives the same answer as the chosen one, because only one kind of error happened. On a day with two different 5xx causes, though, it would put both on one ticket, and the second cause would only ever be a comment. The chosen monitor key sits between the two: the route template and the status class, with no id, count or time.

The feedback key shows the limit of exact matching after normalising, and it showed up live: three people reported the same missing date and one person reworded it. The reworded report filed a second ticket (#97 next to #96). A person closes #97 as a duplicate. A fuzzier key, such as word overlap or embeddings, would have merged it, but it would also merge two different complaints that happen to use the same words. The fuzzier the key, the more a wrong merge costs: a problem that nobody sees. A duplicate ticket only costs one click.

## 2. Who may say "this is the same ticket"

The marker is plain text in a ticket body, and anyone who can open an issue can paste it. So `ticket_source.py` trusts only open tickets that carry the source's label (only someone with triage access or more can set a label) **and** were filed by the account the script runs as. It reads the marker on the first line only, quotes feedback text so that it cannot contain an HTML comment or an @mention, and finds the ticket through the API on every run, with nothing kept on disk. Two laptops, a restart or a cron job all find the same ticket. `test_a_ticket_someone_else_filed_with_the_marker_is_not_trusted` is the attack, written as a test.

What it does not do: a closed ticket does not catch a new breach (a regression after a fix gets a new ticket), and the window logic is "errors newer than the last one reported", so a slow trickle below the threshold never files anything.

## 3. A ratchet that can only tighten

```bash
uv run python -I deep-dive/m12/ratchet_report.py
```

```text
file                   strict errors  lines  who
app/notifications.py               2     60  ratchet
app/db.py                          9    105  ratchet
app/bookings.py                    5     40  ratchet
app/main.py                       16    133  ratchet
app/logs.py                        2     17  a person
app/metrics.py                     7     93  a person
next for the ratchet: app/notifications.py
a name added on one side: exempt=false, shrink-only ok=false
```

That is the list on the default branch while the recorded ratchet pull request (#98, `app/notifications.py`: +3 -2 in the file, one line off the list) was still waiting for review. Your numbers depend on how far your own ratchet has got. The step sizes are small on purpose: the largest file, `main.py`, has 16 errors and comes last, because it calls everything else.

Three mechanisms keep the list moving one way:

- **Intersection, not union.** `typecheck.py check` exempts only the names that are on every list it is given. In the gates, those are the base branch's list (the trusted copy) and the candidate's. A pull request that adds a name exempts nothing, even before a person reads it: the last line above.
- **`shrink-only`** fails a change that adds a name, so a person sees it as a finding rather than having to notice a line in a diff.
- **No fix by silence.** In a strict file, `# type: ignore` and inline `# mypy:` settings are findings. mypy reads only the factory's own settings file (`--config-file`), never a `mypy.ini` or `setup.cfg` in the checked folder. It also runs with `-I`, so a `mypy.py` planted in that folder is not imported.

**Order matters, found in the container.** The first version of the list started with `app/bookings.py`. When the gate ran in the no-network container (`recorded-run/05-gates-in-the-container/`), it showed that `bookings.py` cannot pass `--strict` on its own: it calls `db.transaction()`, which is untyped, and under `--strict` a call to an untyped function is an error. The ratchet may change only one file, so that file could never come off the list. The list is now in dependency order: a file comes before the files that call it. A ratchet that fails on the same file every day is a sign of the same problem. Reorder the list (taking a name off is allowed; adding one is not).

**Policy files stay with a person.** `app/logs.py` and `app/metrics.py` decide whether a release can report its own failure (Module 10), so the ratchet skips them.

## 4. Retro: a proposal is a claim that needs evidence

Two real retros ran, and both declined to change `AGENTS.md`:

- On Actions, after #99 was merged (`recorded-run/04-retro/actions-run/proposal.json`): no review comments, no rework, and the change followed the rules that were already there. "Adding a rule without evidence would be guesswork."
- On a laptop, in the sandbox, on two factory pull requests with review history (`04-retro/laptop-run/reply.txt`): the one friction it found (an agent importing `sqlite3` in `bookings.py`) is already caught by the architecture lint, with a clear message. The other friction (a script the sandbox blocked) is a tool-permission problem that no instruction can fix.

Both are good answers. A retro that always proposes something adds rules faster than anyone can check them. Every rule in `AGENTS.md` is read by every later run, so a wrong one costs on every ticket. The prompt says that changing nothing is a good answer, and the trusted step checks what a proposal contains: only `AGENTS.md`, edited in place, at most 15 lines, with a reason and evidence that name a pull request. When a proposal does come, a person reviews it. The merge policy asks a code owner to approve any change to the factory's own instructions, whatever risk tier its paths give it, and never lets it merge on its own.

**The throttle bug the declining retros exposed.** The first throttle counted merges "since the last retro proposal was opened". A retro that proposes nothing opens no pull request, so with the real value (one retro per ten merges) every merge after the tenth would have started another retro, and each retro is a model run. The gate now also reads the workflow's own earlier runs and counts from the last one whose agent step ran. `recorded-run/04-retro/gate-only-runs.txt` shows the fix live: `#99` again gives "0 of 1", with no model involved.

## 5. What "no chaining" looked like on GitHub

`recorded-run/06-no-chain/runs-during-the-recording.txt` is every workflow run during the recording. These things are worth knowing:

- A pull request opened with the job's own `GITHUB_TOKEN` (the ratchet's #98, and the delivery bumps) did not run `scan.yml`. GitHub still **listed** a `pull_request` run for it, with the conclusion `action_required` and zero jobs: it waits for a person to approve it. Nothing ran. If you approve it, `scan.yml` runs. It is a check, not a fix run.
- The labels the explore run wrote started nothing.
- A ticket filed with your own login and a `source:*` label does start the implementer workflow (`issues: labeled`). It stops at its first job, because the label is not `factory:build`: "skipped" in the table. A fix run still needs a person to add `factory:build`.
- No reviewer, rework or implementer build ran at any point. The ratchet's and the retro's pull requests change policy files (the exception list, `AGENTS.md`), so if anyone asks the reviewer for a review, the rework loop hands them to a person instead of reworking them.
