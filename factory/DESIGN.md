# CourseFlow factory design

## Services

| Service | Product in this factory | Note |
|---|---|---|
| Ticket tracker | GitHub Issues | Labels are the dependable router for runs. |
| Ticket source | None yet | People file tickets by hand. A feedback button or monitor is a later addition. |
| Git host | GitHub | Branches, pull requests and reviews. |
| Orchestrator | GitHub Actions | The workflow file receives the event and starts the run. |
| Runner | GitHub-hosted Actions runner | A fresh Ubuntu machine per run (labels: ubuntu-latest), gone when the run ends. |
| Observability platform | None, on purpose | The Actions run pages show every step and its log. |

## Tasks

### Task: implementer (exists, built in Module 1)

1. What triggers it? A person with write access applies the label `factory:build` to an issue (event `issues`, activity `labeled`). Any other label is ignored.
2. What does it do, and which services does it read and write? It reads the ticket from the ticket tracker (GitHub Issues) and the code from the git host (GitHub). The agent edits files under app/ and tests/ inside a 25-turn limit. The workflow then runs the tests, pushes the branch factory/issue-N and opens a draft pull request, both in the git host.
3. What does it trigger next? Nothing yet. The draft pull request waits for a person.
4. Where does a human re-enter? The person who writes the ticket, the person who applies the label, and the person who reads the draft and decides to merge.
5. What stops two runs doing the same work? A concurrency group named factory-issue-N, so one run per issue at a time and a pending run waits. A guard job counts open pull requests from the branch factory/issue-N, and the agent job runs only when the count is 0.

### Task: automated review (planned, Module 8)

1. What triggers it? A pull request opens with no automated review yet, or a human labels it.
2. What does it do, and which services does it read and write? Reads the diff from the git host and the ticket from the ticket tracker. Writes its review as a comment on the pull request.
3. What does it trigger next? A rework run on a fail. On a pass it ends and the pull request waits for human review.
4. Where does a human re-enter? On a pass, the human reads the pull request and decides to merge. A human can also label a pull request to request a review.
5. What stops two runs doing the same work? One concurrency group per pull request, and a check that this commit has no review yet.

### Task: rework (planned, Module 8)

1. What triggers it? An automated review run fails a pull request.
2. What does it do, and which services does it read and write? Reads the review comments from the git host. Fixes only what the review named and pushes to the same branch.
3. What does it trigger next? An automated review run. After a set number of fails it ends and labels the pull request as waiting for a human.
4. Where does a human re-enter? When the pull request is labelled as waiting for a human.
5. What stops two runs doing the same work? One concurrency group per pull request, and a counter that caps the number of tries.

## Brakes and throttles

- Automated checks in place today: the test suite, run by the workflow before it pushes.
- Automated review in place today: none.
- Human review in place today: a person reads the draft pull request before merging.
- The next trigger I will add, and how I will throttle it: automated review, on one pull request in ten at first.

## Module 3: the laptop runner and the three stops

- Runner, second product: a disposable container on the laptop, started by `factory/run-agent.sh` from the `factory-agent` image. It works on a copy of the committed state of the repository and is removed when the run ends, even after a timeout. The GitHub-hosted runner from Module 1 stays for runs the orchestrator starts.
- Implementer task, answer 2 (what it does): the agent runs headless with `claude -p`, an allowed-tools list and the `acceptEdits` mode. A run leaves `result.json`, `change.patch` and `summary.json`.
- Implementer task, answer 5 (what stops a run): three stops, and they are not all enforced from outside the agent.
  - The wall-clock timeout (`--timeout`, exit code 124) is the one stop enforced from outside. The wrapper kills the container, so it works even when the agent is stuck.
  - The turn limit (`--max-turns`) is enforced by the agent process itself, between turns.
  - The budget (`--budget`) is enforced by the agent process too, against its own client-side cost estimate, and spend can pass the cap.
- A clean exit code does not mean the ticket is done: the tests decide.

## Module 4: the ticket form and admission control

- Ticket source: the issue form `.github/ISSUE_TEMPLATE/factory-ticket.yml`. Blank issues are off, so every ticket arrives with the same sections. The spec for a bigger change lives in `specs/` and is either the ticket or pointed at by it.
- Risk tier: every ticket says low, medium or high. A high-tier ticket (data, money, authentication or concurrency) is always held for a person, whatever its quality.
- Task: admission. It decides whether a ticket may be built. It runs a script, `factory/admission.py`, and uses no agent.
  1. What triggers it: an issue is opened or edited. The `issues` event only runs the workflow file on the default branch.
  2. What it does, and what it reads and writes: reads the issue body, checks the six sections and at least three acceptance criteria written as Given-When-Then or `shall`, then writes the label `factory:ready` or `needs-human` and keeps one comment up to date.
  3. What it triggers next: nothing. Admission never adds `factory:build`, and a label added with the default token starts no other workflow.
  4. Where a human re-enters: on every `needs-human` ticket, to rewrite it or to decide; and on every `factory:ready` ticket, because a maintainer still applies `factory:build`.
  5. What stops two runs doing the same work: a concurrency group per issue (`admission-ISSUE-NUMBER`, `cancel-in-progress: false`), one comment that is updated and not added, and a job condition that skips an issue already labelled `factory:build`.

## Module 5: the harness and how each rule is held

- The harness is everything around the agent: the instruction files (`AGENTS.md`, `docs/`), the hooks in `.claude/settings.json`, the architecture lint and the skill. They are committed, so the wrapper copies them into every run and a pull request shows every change to them.
- Applied migrations are history (`migrations/`): advice in `migrations/README.md`, the file header and `AGENTS.md`; enforced by the PreToolUse hook `factory/hooks/protect-paths.py`. The hook fails closed. Its check on shell commands catches only obvious writes, so it is not a sandbox.
- Database writes belong in `app/bookings.py`: advice in `docs/decisions/0001-bookings-go-through-one-function.md` and `AGENTS.md`; checked by the lint `factory/lint_arch.py`, whose message tells the agent where to move the write and why.
- The ruff check, the lint and the tests pass before the agent stops: the Stop hook `factory/hooks/fast-checks.py`. It blocks at most three times in a session, then lets the agent stop and leaves a note for a person.
- Test conventions: advice only, in the skill `.claude/skills/test-conventions/`. The known-bug tests and the rule about dependencies are advice only, in `AGENTS.md`.
- What stops a run: the three stops from Module 3 are unchanged. The timeout is enforced from outside by the wrapper, and the turn limit and the budget by the agent process. The Stop hook adds no fourth stop. It keeps the agent working inside the turn limit and the timeout, never beyond them.
- What the runs showed: the advisory rule held in every sample, so legible docs are the first line. The hook fired once, on the ticket that could be done no other way. The Stop hook and the lint message produced a rework in the runs where nothing else knew the rule. These are single runs, and no rate is claimed.
- Where a human re-enters: on a hook block, which the agent reports and does not work around; and on every pull request that touches `.claude/`, `factory/hooks/` or `migrations/`.

## Module 6: the issue-to-PR pipeline and how it is held

- This section replaces the "Task: implementer" entry above, which describes the Module 1 demo workflow. The task is now `.github/workflows/implementer.yml`, and the demo workflow is deleted.
- What triggers it: the label `factory:build` applied to an issue (event `issues`, activity `labeled`). Any other label starts a run whose jobs are all skipped, in its own throw-away concurrency group. The group `factory-issue-N` keeps one run per ticket.
- Who may start it: the person who applies the label needs write, maintain or admin access. A ticket held with `needs-human` needs a maintainer or admin, because applying the label is the human decision. Otherwise the ticket needs `factory:ready`. The rule is `factory/authorise.py`, and it reads the labels from the ticket when the run starts, not from the event. The action checks write access again on its own.
- Which check means done: a label `check:<name>`, where the name is a key in `factory/acceptance.py`. Nothing from the ticket text is ever executed.
- Six jobs: authorise, guard (one open pull request per ticket), prefilter (a tripwire over the ticket text, not a defence), build, publish, report. Every job asks for its own permissions and the workflow default is none. Build holds a read-only token and runs the agent and the gates. Only publish can write code: it pushes `factory/issue-N` and opens a draft pull request. Report writes the status comment and the labels.
- Ticket text is data: it reaches a file through `env`, the prompt names the file, no `${{ }}` from the ticket is used in a command or a prompt, and checkout does not keep a token.
- What the agent may do: edit files and run `uv run pytest`, `uv run ruff` and the architecture lint, with an explicit permission mode. What a run may change: `app/` and `docs/`, new tests and new numbered migrations. Nothing else. `factory/changed_paths.py` reads the result, and runs again in publish.
- The gates belong to the workflow: ruff, the lint, the tests and the named check run after every agent step. A failed gate gets at most two repair rounds. The cap is the number of agent steps in the workflow (three), and a test fails on a fourth.
- Where a human re-enters: on every escalation (gates still failing, a path violation, a refusal by the pre-check or the authorise rule), where the ticket gets `needs-human`, one status comment, no branch and no pull request, and the attempt is in the run artifact for 7 days; on every draft pull request, which a person reads and merges; and when a maintainer decides a held ticket by applying the label.
- What stops a run: the turn limit of each agent step (`FACTORY_MAX_TURNS`, default 40) and the time limit of the build job (`FACTORY_BUILD_TIMEOUT_MINUTES`, default 25), both repository variables, not in the file. A cancel and a timeout end the run as cancelled, and the comment says which.
- What the run conclusion means: an escalation concludes success with a warning, so that red means the factory is broken. A fault in the run (agent error, failed push) concludes failure. Count outcomes from the status comment, not from the conclusion alone.
- A pull request opened with the default token starts no other workflow, so the gates run before the pull request exists. No pull request workflow has been added.
- What was not run live: the path-violation outcome, the no-change outcome, and a second person with lower access applying the label. The runs in `run-comparison-m6.md` are single samples, and no rate is claimed from them.

## Module 7: verification

- Holdout scenarios live in a private evaluator repository. The credential is the environment secret `EVALUATOR_TOKEN` of the `evaluator` environment, and only the `evaluate` job uses it. The agent cannot read the scenarios or the token.
- The result is bound to the git tree id and the patch hash. `publish` checks both again before it pushes.
- A holdout failure goes to a person with no repair round. The feedback names the behaviour category and nothing else, so each round does not teach the next patch the scenarios.
- A gate that cannot run stops the pull request (it fails closed). Not applicable is counted and is never a pass.
- The gate needs a green baseline. A small correct change on a base with the open bug was blocked, the ticket that fixed the bug was the first change through it, and the same small ticket passed afterwards.
- The LLM judge is advice on a laptop and is not in the workflow. It agreed with 10 of 10 labels on ten easy diffs, which shows it is not broken and does not show it is reliable.
- Known limit: the candidate runs as the same user as the runner. A separate user or a container is the sandbox in Module 9.

## Module 8: review and merge policy

- The reviewer reads cold: a read-only token, the tools Read, Glob and Grep, no checkout of the pull request, and REVIEW.md, AGENTS.md and .claude/ from the default branch. The model proposes and code decides the verdict.
- A finding is kept only with a rule from REVIEW.md, a file in the diff and a quote that is a line of that file's diff. A finding that does not quote the diff is dropped and counted. An unusable reply blocks.
- Rework fixes only what the review named, makes one attempt, runs the checks and the hidden scenarios again before it pushes, and is capped at two rounds counted by the Factory-Rework-Round trailer in the commits. After the cap a person takes over. needs-human is cleared by a person.
- Evidence is bound to the head commit, and the checks and scenarios to the tree. Stale or missing evidence fails closed.
- The risk tier comes from the paths. An unknown path is high tier. A risk label can raise the tier and never lower it. A high tier needs a code owner's approval of this commit.
- The merge policy has four outcomes and never merges. The fourth, merge without human review, is built and tested and is switched off in factory/merge-policy.json until Module 13.
- The work-in-progress limit is FACTORY_WIP_LIMIT. A full queue is a wait and not an escalation. Queue depth and pickup delay are measured by queue_stats.py.
- Known limits: CODEOWNERS and the statuses are advice until a branch protection rule or a ruleset requires them. A reviewer that wrongly says pass is stopped only by other evidence. Statuses can be written by any workflow of the repository.

## Module 9: factory security

- Every input the agent reads is untrusted: ticket text, repository files, dependencies, tool output, web pages and pull request text. factory/THREATS.md maps each to the OWASP Top 10 for Agentic Applications and to the layer that limits it.
- The agent runs in a container on an internal network with isolated gateways. A proxy allows one host name, compares names without DNS, and logs every request. The sandbox needs Docker Engine 28 or newer and refuses to run on less.
- The agent's patch is hostile input. A trusted copy of the default branch is made outside the workspace before the first agent step, and the patch is judged by it before it is applied. One tree goes from the path check to the push.
- The gates that run the agent's code have no network and no credential. For pytest this is a sandboxed check, not proof. The holdout candidate runs in its own container.
- Text leaves a job only through a scan. gitleaks and Semgrep run on the change as a gate. A scan cannot catch every encoding.
- Every job is untrusted until a person has reviewed it. A policy file is a person's change.
- Known limits: GitHub enforcement of required checks and rulesets is advisory until switched on, and was not demonstrated. The model credential is inside the sandbox and the agent can read it. Data can leave through the allowed host. The reviewer's model step is not in the sandbox and is the one open gap. A container escape and gVisor or microVMs were not tried.
