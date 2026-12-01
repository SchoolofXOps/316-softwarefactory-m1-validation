# Threat model of the factory

Short on purpose. One row per kind of untrusted input: what it can reach, which layer stops it, what is
left. A layer is listed as stopping something only where a probe or a run hit it (see
`sandbox/probe.py`, `factory/tests/`, and `recorded-run/RUNS.md`). A model that declines a planted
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
| **Ticket text** (issue body, written by anyone who can open an issue) | ASI01, ASI02, ASI03 | The agent's context. Through the agent: the files in its copy of the repository, the tools on its list, and its own model credential. | Who may start a run (`authorise.py`); admission form; tripwire (`ticket_filter.py`, catches only wording); the ticket is a file, never a prompt expression; explicit tool list and turn limit; **sandbox** (no route out, one allowed host, no host environment, no host files); blast-radius check (`changed_paths.py`: allowlist, policy files, symlinks, modes, submodules); scan gate (gitleaks, Semgrep) on the change; holdout scenarios; reviewer; code-owner review of policy files. | A ticket that stays inside what the agent may change (a wrong or malicious edit in `app/` or `docs/`) is stopped by review, tests and scenarios, not by the sandbox. Whatever the agent can read it can put in its answer; the answer goes to a ticket comment. The agent's own credential is readable by the agent. |
| **Repository files** (AGENTS.md, skills, docs, code comments, tests) | ASI01, ASI06 | The agent's context on every run; AGENTS.md and skills are standing instructions. | Harness files are policy files: a change to them is refused for an unattended run and is tier high for review (`protected_paths.py`); for pull requests the action restores them from the base. | An instruction hidden in a comment inside `app/` is content, and no path rule reads content. Review and the explicit "data, not instructions" prompt are the defence there. |
| **Dependencies** (lock file, installed packages, build scripts) | ASI04, ASI05 | Everything installed into the agent image and the candidate image, which then runs inside the sandbox. | Images are built from the base's lock file in a step with no secret; `uv sync --frozen`; a change cannot touch `pyproject.toml` or `uv.lock` (policy files); lock-change policy (`supply_chain_check.py lock`: default index only, hashes present, any change needs a person); every action pinned to a commit (`supply_chain_check.py pins`). | A package that is already in the lock and turns hostile runs with the agent's credential in the agent container. The lock policy does not judge a package, it only makes a change visible. |
| **Tool output** (test output, linter output, the gate text the agent reads in a repair round) | ASI01, ASI06 | Back into the agent's context. | The gate text is a file the prompt calls data; it is defused (`safe_text.py`); the agent's tools cannot reach the network. | The model may still obey text it reads. Same residual as ticket text. |
| **Web pages** | ASI01, ASI02 | Nothing today: the tool list has no fetch or search tool, and the proxy allows one host. | Tool list; egress allowlist. | Adding a web tool to the list would make this row live. The allowlist would still refuse every host but the model's. |
| **The pull request** (a diff and description, read by the reviewer model; code run by the standing gates) | ASI01, ASI09 | The reviewer's context; the PR code in the gates and the holdout job. | Reviewer has read-only tools and no checkout of the PR; its verdict is checked by code (`verdict.py`); gates run in a container with no network and no credential; the candidate runs in its own container. | The reviewer runs through the agent action on the runner, not in the sandbox, and holds its credential in its own process (listed OPEN in `permissions_check.py`). A passing review makes a person more willing to merge (ASI09): the policy still sends policy files to a code owner. |
| **Candidate code** (the agent's patch, executed by the holdout runner) | ASI05 | The runner's job: the checked-out scenarios, the evaluator checkout, the environment. | Own container: no scenario, no evaluator checkout, no secret, no network; the runner reads the scenarios into memory first; the token is named in one step that runs no command. | A kernel or container-runtime escape: not probed, not claimed to be stopped. |
| **Workflow files and pull requests by people** | ASI03, ASI04 | The job's token and secrets. | `permissions: {}` at the top, per-job permissions; `permissions_check.py` fails any job that runs untrusted code and holds a write permission or a secret outside a reviewed allowlist; scan and policy checks on every pull request (`scan.yml`); CODEOWNERS and the merge policy (Module 8). | **Enforcement on GitHub is unproven**: required checks and code-owner review cannot be switched on for this private repository on a free plan. Until they are, these checks advise. |

## Credentials in the factory

| Credential | Lifetime | Where it lives | Who can read it |
|---|---|---|---|
| Job `GITHUB_TOKEN` | One job. Expires when the job ends (docs.github.com, "Automatic token authentication"). | Per-job permissions; the build job has read only. | The steps of that job. Not the agent container (it is not passed in). |
| Model credential (subscription OAuth token, repository secret `CLAUDE_CODE_OAUTH_TOKEN`) | Long-lived until you rotate it. | The three agent steps' environment; inside the sandbox container for the agent process. | The agent process itself. This is the sandbox's stated limit: the agent needs it to work, so the agent has it. |
| Evaluator token (`EVALUATOR_TOKEN`, environment secret) | Long-lived until you rotate it. | The one checkout step that fetches the evaluator repository. | That step. The candidate container never has it. |

Rotation is covered in `README.md` ("Rotating the long-lived credentials"). Nothing in this module
rotates, creates or deletes a real secret.
