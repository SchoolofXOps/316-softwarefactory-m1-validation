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
