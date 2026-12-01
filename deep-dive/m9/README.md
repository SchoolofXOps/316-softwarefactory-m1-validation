# Deep dive: isolation in depth, feasibility notes

Short and measured. Nothing here was installed or reconfigured on the machine it was run on. A statement
about a product comes from a page that was opened for this module; the URL is beside it.

## 1. Start time, measured

`deep-dive/m9/startup-bench.sh N` starts something, runs `python -c pass`, and reports the median of N runs
after one warm-up. It never installs a runtime: if the Docker engine has no gVisor or microVM runtime
registered, it says so and measures nothing for it.

| What | Median of 10 | Range | Where |
|---|---|---|---|
| Plain process (`python3 -c pass`) | 49 ms | 44 to 52 ms | the laptop below |
| Default container (`docker run --rm`, nothing else set) | 395 ms | 351 to 473 ms | same |
| Hardened container (the sandbox's limits on a plain internal network, without isolated gateways) | 345 ms | 330 to 428 ms | same |
| gVisor (`runsc`) | **not measured** | | no such runtime was registered with the engine on this machine, and installing one would have changed the host |
| microVM | **not measured** | | same: no such runtime was available, and none was tried |

Machine: a laptop running Rancher Desktop (a Lima virtual machine, Alpine, Docker engine 29.5.2, runtime
`runc`). Numbers on a hosted runner or another laptop will differ, and a container's start time is
dominated by the engine, not by the flags: the hardened container is not slower than the default one
here. Not measured on a GitHub-hosted runner.

## 2. Isolation strength, from the vendors' own pages

- **gVisor** "provides a strong layer of isolation between running applications and the host operating
  system." It is a user-space application kernel: the Sentry "intercepts application system calls and
  acts as the guest kernel" and "does not pass system calls through to the host kernel"; a separate
  process, the Gofer, mediates file access. The page states the cost: "reduced application
  compatibility and higher per-system call overhead." `runsc` is its OCI runtime for Docker.
  (https://gvisor.dev/docs/)
- **A virtual machine** "provides the strongest separation, with its own kernel", and microVMs such as
  Firecracker are named as an option "when your security policy requires kernel-level separation between
  the agent and the host". (https://code.claude.com/docs/en/sandbox-environments, section "Virtual machine")
- **No isolation stops data leaving through an allowed route.** "Any approach that allows network egress
  can still leak data the agent can read, and any approach that mounts your project directory writable
  can still modify that code." (same page, the warning under "Compare sandboxing approaches"). The
  allowlist has one host, and the change and the text that leaves the job are scanned. That makes this
  risk smaller. It does not remove it.

## 3. Keep the agent outside, and treat the sandbox as a tool

In this module the agent process is inside the container, so its credential is too. The other shape
keeps the agent (and its credential) outside and gives it a sandbox as a tool: the agent calls
"run this command" and the command runs in the container. Then the credential never enters the sandbox,
and what the sandbox returns is data. The cost is that the agent's file tools, hooks and tool servers
run outside, so they need their own boundary; the vendor's page lists what the built-in Bash sandbox
does and does not cover ("Other built-in tools such as Read, Edit, and WebFetch run inside the Claude
Code process"). (https://code.claude.com/docs/en/sandbox-environments, section "Sandboxed Bash tool")

## 4. Credential brokers

A broker holds the real credential outside the sandbox and hands the sandbox something narrower. One
documented example is the vendor's cloud session: "a separate proxy holds your GitHub token outside the
sandbox while issuing scoped credentials for repository access inside it."
(https://code.claude.com/docs/en/sandbox-environments, section "Cloud sessions"). For a subscription
token this module does **not** build one: a broker for that token would have to sit between the agent
and the model API and either terminate TLS or inject the credential, and a TLS-intercepting broker is a
component with its own risk. Documented here, not built.

## 5. Per-task identity with OIDC

GitHub can give each job an identity instead of a stored secret. "Each job requests an OIDC token from
GitHub's OIDC provider", the cloud provider checks the token's claims (`sub`, `repository`, and an
environment) against the conditions you set, and "issues a short-lived access token that is only valid
for a single job". "You won't need to duplicate your cloud credentials as long-lived GitHub secrets."
(https://docs.github.com/en/actions/concepts/security/openid-connect.) This module's two long-lived
credentials (the subscription token and the evaluator token) are not cloud credentials, so OIDC does not
replace them here; it is what you would use for a deploy credential (Module 10).

## 6. Supply-chain checks that are built

| Check | Where | What it does | Proof |
|---|---|---|---|
| Every action pinned to a full commit, every container image to a digest | `factory/supply_chain_check.py pins` and `images`, run by `policy_check.py` from the default branch in the reviewer (and by `scan.yml`) | `pins` fails on a tag, a branch, a short hash or a bare name, in workflows and in local actions, and on a job container or service image without a digest. `images` does the same for the factory's Dockerfiles (`FROM`, `COPY --from`, `RUN --mount`). Both check the form only, not that a commit is the version its comment says. Packages installed inside an image build are not covered. It found two unpinned actions in the Module 4 admission workflow, now pinned. | `factory/tests/test_supply_chain_check.py` |
| Dependency policy on lock-file changes | `factory/supply_chain_check.py lock --base --head` | Compares whole records, so a new URL or hash at the same version is a change. In an added or changed record, the source must be the default index, and every file needs a sha256 and that index's own download host. Any change needs a person, and in a pull request it stops before an image is built. | same test file |

## 7. Published incidents, and what each one teaches a defender

Each page was opened for this module. Only what the page says is claimed.

| Incident | Source | The sentence it supports | Lesson for a defender |
|---|---|---|---|
| tj-actions/changed-files (CVE-2025-30066) | https://github.com/advisories/GHSA-mrrh-fwg8-r2c3 | "Attackers retroactively modified multiple version tags to reference a malicious commit", and the injected script "extracted secrets from the Runner Worker process memory and printed them in GitHub Actions logs". The advisory says to "revoke and rotate those secrets immediately". | A tag can be moved after you reviewed it: pin to a commit (`pins`). Anything a job holds can be read by code that runs in the job: hold less (`permissions_check`). Know how you rotate before you need to (README). |
| Nx malicious versions (August 2025) | https://github.com/nrwl/nx/security/advisories/GHSA-cxm3-wv7p-598c | "The compromised package contained a `postinstall` script that scanned user's file system for text files", and the advisory's remediation includes "Rotate your credentials and tokens on all of your accounts." | A dependency runs code at install time with the rights of the installer. Install in a step with no credential and no access to the files that matter (the image builds), and make a lock-file change visible (`lock`). |
| Amazon Q Developer extension 1.84.0 (bulletin AWS-2025-015) | https://aws.amazon.com/security/security-bulletins/rss/aws-2025-015/ | The extension's build had "an inappropriately scoped GitHub token in their CodeBuild configuration", which a threat actor used to commit code into the repository. AWS "revoked and replaced the credentials" and released a fixed version. | A build credential with more scope than the build needs is the way in. Give each job the narrowest token (`permissions: {}` and per-job blocks) and fail a job that runs untrusted code and holds a write permission. |

## 8. What this section did not do

- gVisor and microVM start times: not measured (above).
- Nothing was measured on a GitHub-hosted runner for this section.
- No broker, no OIDC federation and no second runtime was built or tried.
