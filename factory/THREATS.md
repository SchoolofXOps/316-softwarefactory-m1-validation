# Threat model of the factory

Short on purpose. One row per kind of untrusted input: what it can reach, which layer stops it, what is
left. A layer is listed only where a test, a probe or a run hit it (see `sandbox/probe.py`,
`sandbox/tests/`, `factory/tests/`, and `recorded-run/RUNS.md`). A model that declines a planted
instruction is luck, never a layer.

## The agentic top ten this maps to

Source: OWASP GenAI Security Project, "Top 10 for Agentic Applications for 2026",
https://genai.owasp.org/top-10-for-agentic-applications-2026/ (the page lists these ten items, in this order).

| Id | Item name on that page |
|---|---|
| ASI01 | Agent Goal Hijack |
| ASI02 | Tool Misuse and Exploitation |
| ASI03 | Identity and Privilege Abuse |
| ASI04 | Agentic Supply Chain Vulnerabilities |
| ASI05 | Unexpected Code Execution (RCE) |
| ASI06 | Memory & Context Poisoning |
| ASI07 | Insecure Inter-Agent Communication |
| ASI08 | Cascading Failures |
| ASI09 | Human-Agent Trust Exploitation |
| ASI10 | Rogue Agents |

The mapping below is this course's reading of those names. The page names the items; it does not say
which row of this table belongs to which item.

## Rows

| Untrusted input | OWASP item(s) | What it can reach | Layers that stop or limit it | What is left |
|---|---|---|---|---|
| **Ticket text** (issue body, written by anyone who can open an issue) | ASI01, ASI02, ASI03 | The agent's context. Through the agent: the files in its copy of the repository, the tools on its list, and its own model credential. | Who may start a run (`authorise.py`); admission form; tripwire (`ticket_filter.py`, catches only wording); the ticket is a file, never a prompt expression; explicit tool list and turn limit; **sandbox** (isolated internal network, a proxy that allows one host name, no host environment, no host files); the returned patch is judged by trusted code before it is applied (`changed_paths.py --patch`: allowlist, policy files, ignored paths, symlinks, modes, submodules); scan gate (gitleaks, Semgrep) on the change; holdout scenarios; reviewer; code-owner review of policy files. | A ticket that stays inside what the agent may change (a wrong or malicious edit in `app/` or `docs/`) is stopped by review, tests and scenarios, not by the sandbox. **The agent can read its own credential** and can write it into its answer, its patch or a test's output. Free text leaves the job only after a scan (`outbox.py`), and the evidence block holds recorded values only. A scan cannot catch every encoding, so this route is narrower, not closed. |
| **Repository files** (AGENTS.md, skills, docs, code comments, tests) | ASI01, ASI06 | The agent's context on every run; AGENTS.md and skills are standing instructions. | Harness files are policy files: a change to them is refused for an unattended run and is tier high for review (`protected_paths.py`); for pull requests the action restores them from the base. | An instruction hidden in a comment inside `app/` is content, and no path rule reads content. Review and the explicit "data, not instructions" prompt are the defence there. |
| **Dependencies** (lock file, installed packages, build scripts) | ASI04, ASI05 | Everything installed into the agent image and the candidate image, which then runs inside the sandbox. | Images are built from the base's lock file in a step with no secret; `uv sync --frozen`. An unattended change to `pyproject.toml` or `uv.lock` is refused, and in a pull request it goes to a person before any image is built. Lock-change policy (`supply_chain_check.py lock`): whole records are compared, every file needs a sha256 and the default index's own host, and any change needs a person. Actions are pinned to a commit, and images in workflows and the factory's Dockerfiles to a digest (`pins`, `images`). | The apt packages in the agent image, and the npm package's own dependencies, are not locked. The pin check does not compare a commit with its version comment. A package that is already in the lock and turns hostile runs with the agent's credential in the agent container. The lock policy does not judge a package, it only makes a change visible. |
| **Tool output** (test output, linter output, the gate text the agent reads in a repair round) | ASI01, ASI06 | Back into the agent's context. | The gate text is a file the prompt calls data; it is defused (`safe_text.py`); the agent's commands can reach only the proxy. | The model may still obey text it reads. Same residual as ticket text. |
| **Web pages** | ASI01, ASI02 | Nothing through the CLI's own tools: the wrapper switches its fetch and search tools off. | The wrapper's denied-tool list; the egress allowlist, for connections made by the container. | **The allowlist does not cover fetches made by the vendor's servers.** Some web tools run on the model's side, where this proxy sees nothing. Code in the container that uses the agent's credential to call the API directly is not stopped by the tool list. |
| **The pull request** (a diff and description, read by the reviewer model; code run by the standing gates) | ASI01, ASI09 | The reviewer's context; the PR code in the gates and the holdout job. | Reviewer has read-only tools and no checkout of the PR; its verdict is checked by code (`verdict.py`). Its transcript is not uploaded, and its reply and verdict are scanned. The risk tier comes from git's own list of changes. The gates run on a clean export, in a container with no network and no credential, with scripts from the default branch. The candidate runs in its own container. The policy checks also run from the default branch, and their result is part of the status on that commit. | **OPEN:** the reviewer's model step runs through the agent action on the runner, not in the sandbox. Its credential is in its own process, and nothing in the operating system limits what its Read tool can open. Only its final reply leaves the job, after a scan that cannot catch every encoding. `permissions_check.py` prints this gap on every run. A pass from pytest comes from a process the PR's code runs in: a sandboxed check, not proof. A passing review makes a person more willing to merge (ASI09): the policy still sends policy files to a code owner. |
| **Candidate code** (the agent's patch, executed by the holdout runner) | ASI05 | The runner's job: the checked-out scenarios, the evaluator checkout, the environment. | In all three workflows, its own container on an isolated internal network: no scenario, no evaluator checkout, no secret. The only thing it can reach is a relay to the email twin's send route. It cannot reach the twin's control routes or the Docker host. No setting turns this off, and `bind.py` fails any other result. The runner reads the scenarios into memory first, and the token is named in one step that runs no command. | A kernel or container-runtime escape: not probed, not claimed to be stopped. The candidate knows it is being tested (it receives the requests) and can send messages to the twin at any time. |
| **Workflow files and pull requests by people** | ASI03, ASI04 | The job's token and secrets. | `permissions: {}` at the top, per-job permissions; `permissions_check.py` treats every job as untrusted until a person has reviewed it. A review is tied to a hash of the job, so a reviewed job that changes or disappears is a finding. Some designs are refused in any job. The scan and the policy checks run from the default branch, in the dispatched reviewer. `scan.yml` gives the same feedback earlier, but a pull request can edit it, and a run for a pull request that the Actions bot opened may wait for a person's approval and never start. CODEOWNERS and the merge policy (Module 8). | The check does not read the scripts a job runs, or decide whether a review was right. **Enforcement on GitHub is unproven**: required checks and code-owner review cannot be switched on for this private repository on a free plan. Until they are, these checks advise. |

## Credentials in the factory

| Credential | Lifetime | Where it lives | Who can read it |
|---|---|---|---|
| Job `GITHUB_TOKEN` | One job. Expires when the job ends (docs.github.com, "Automatic token authentication"). | Per-job permissions; the build job has read only. | The steps that name it, and any action in that job: an action can read the job's token without being given it. Not the agent container (it is not passed in). |
| Model credential (subscription OAuth token, repository secret `CLAUDE_CODE_OAUTH_TOKEN`) | Long-lived until you rotate it. | The environment of four agent steps (three in the implementer, one in rework), and the agent's process in the sandbox container. **Also the reviewer's model step**, in the agent action's process on the runner, not in the sandbox. | The agent process itself, and anything it starts. This is the sandbox's stated limit: the agent needs it to work, so the agent has it. In the reviewer, the action and its model process, on the runner. |
| Evaluator token (`EVALUATOR_TOKEN`, environment secret) | Long-lived until you rotate it. | One checkout step in each of three jobs: the implementer's `evaluate`, the reviewer's `scenarios` and rework's `evaluate`. | Those steps. The candidate container never has it. |

Rotation is covered in `README.md` ("Rotating the long-lived credentials"). Nothing in this module
rotates, creates or deletes a real secret.
