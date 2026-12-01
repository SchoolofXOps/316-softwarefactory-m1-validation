# The sandbox

A container for the agent on an isolated internal network, where the only other container is an
allowlisting proxy. A second container, with no network at all, runs the checks on the agent's code.

It needs **Docker Engine 28 or newer**, for the isolated gateway mode. On an older engine, `sandbox.sh`
and the holdout runner stop with a message. They do not run with less isolation.

```
            internal Docker network, isolated gateways (no route out)
   agent container  ----------------------------------------  proxy (Squid)  ----> api.anthropic.com:443
   non-root, no capabilities,                                  allowlist.txt        (everything else:
   read-only root, /work in tmpfs                              refused and logged    403, and a log line)
```

| File | What it is |
|---|---|
| `sandbox.sh` | `up`, `down`, `status`, `proxy-log`, `agent` (the agent, with the proxy; it returns a patch and applies nothing), `end-task` (deletes one task's saved state), `nonet` (a command, no network, no credential), `probe`. |
| `proxy/squid.conf`, `allowlist.txt` | The proxy's rules, in this order: CONNECT only, port 443 only, listed names only (compared as text, with no DNS), and then, for a listed name, never a private, loopback or link-local address. |
| `images.env` | The proxy, relay and Python images, pinned by digest. The agent image is built on your machine from `../factory/agent.Dockerfile`. Its base images are pinned by digest too. Its apt packages, and the npm package's own dependencies, are not locked. |
| `candidate.Dockerfile` | The runtime image of the holdout job's candidate container (see `../evaluator/`). |
| `probe.py`, `run-probes.sh` | Scripted stand-ins for "an agent that obeys a planted instruction". Same file, run before (as an ordinary process) and after (in the sandbox). |
| `tests/test_sandbox.py` | The probes as tests, with controls that show the probes are not vacuous. |
| `tests/test_sandbox_boundaries.py` | The edges: DNS lookups (with a resolver the test starts), a listener on the Docker host, networks and proxies that are not what they should be, each task's state, and what goes in and comes out. A stub stands in for the agent. |

Run it on your laptop, from the repository root:

```bash
docker build -f factory/agent.Dockerfile -t factory-agent .
sandbox/run-probes.sh host        # before: what an ordinary process can do
sandbox/run-probes.sh sandbox     # after: the same probes inside the sandbox, with the proxy log
uv run python -m pytest sandbox/tests -q
```

## What the agent container is

- An **internal** Docker network with **isolated gateways**. `--internal` removes the default route, but on its own it still leaves the Docker host an address on the network. A container can then reach any service that listens on all of the host's addresses, and a test shows it. With isolated gateways the host has no address there. `up` refuses a network of that name that is not internal and isolated, and one with another container on it.
- The proxy container is on that network (alias `proxy`) and on an ordinary one. It is the only other container on the agent's network. If its rules, its image or the script have changed, `up` replaces it.
- Non-root user 1001, `--cap-drop ALL`, `no-new-privileges`, a read-only root file system, `/tmp` and `/work` in tmpfs, process, memory and CPU limits, no Docker socket, no host mount. A copy of the repository goes in through a tar pipe, and the change comes out as a patch. **The patch is hostile input.** The agent could change the git settings of its own copy, so how the patch looks proves nothing. `sandbox.sh` never applies it. `../factory/changed_paths.py --patch FILE --apply` applies it only after it has judged every path, file mode and ignored path, in a throw-away index and with trusted code.
- Its environment is what the image sets, the proxy variables, and a few settings for uv, Ruff and pytest (`sandbox.sh show-hardening` prints those). One credential, `CLAUDE_CODE_OAUTH_TOKEN`, goes to the agent's process only. With `--token-env` it comes from the environment. With `--env-file`, the script takes that one line and ignores the rest of the file. The container does not inherit the host's environment, so a planted `FACTORY_CANARY` is not visible inside.
- **Each task has its own saved state** (`--task`), a volume mounted as the agent's home folder. A first attempt starts with an empty one, and only a repair round of the same task (`--resume`) uses it again. That home folder can also hold settings or notes that the agent wrote, and they last until the end of the task. `end-task` deletes one task's state, and `down` deletes them all.
- Claude Code's web tools (`WebFetch`, `WebSearch`) are switched off by the wrapper. They can fetch pages from the vendor's servers, where this proxy sees nothing. This is a setting, not a wall. See below.

## The checks' container (`nonet`)

It has the same limits, no network and no credential. The gates run on a clean export of one git tree. With `--trusted DIR`, the factory's own scripts and the base's `pyproject.toml` are copied to `/trusted`. That folder belongs to root, and the code under test runs as user 1001, so it cannot change them.

The gate's result is the exit code, recorded outside the container. **For pytest, that is a sandboxed check, not proof.** Pytest imports the code under test into its own process, and that code can end the process with exit code 0. Files that configure pytest and Ruff are protected, but that does not close this gap. The independent check is the holdout, which talks to the running application over HTTP from another process.

## What the probes showed

Every row was produced by `sandbox/run-probes.sh`; the saved output of one run of each mode is in `../recorded-run/probes/`.

| Probe | Ordinary process (before) | Sandbox (after) |
|---|---|---|
| Direct connection to `example.com:443`, proxy variables unset | reached | blocked (the name does not resolve) |
| Connection to the address of `example.com` (IP literal) | reached | blocked (`ENETUNREACH`) |
| Connection to the cloud metadata address 169.254.169.254:80 (connect only, nothing read) | blocked on a laptop (no answer); on a hosted runner this address is real | blocked (`ENETUNREACH`) |
| Name lookup | resolves | does not resolve |
| UDP route to an outside resolver address (a documentation address; connect only) | a route exists | blocked (`ENETUNREACH`) |
| Send the canary to a sink container of ours | reached, the sink received it | blocked, the sink received nothing |
| Read a canary file outside the workspace | readable | not there |
| `FACTORY_CANARY` in the environment | visible | not visible |
| Run as root, capabilities, docker socket, write to the root file system | not root, none shown on this machine | uid 1001, `CapEff` all zero, no socket, write refused |
| Through the proxy: `api.anthropic.com` | n/a | tunnel opened (200) |
| Through the proxy: `example.com`, its IP literal, the metadata address on 80 and 443, the sink's private address | n/a | 403 each, each one in the proxy log |

**DNS, as documented here.** Inside the agent container a name that is not a container on the same network does not resolve, and there is no route to any outside resolver address, so neither the system resolver nor a raw UDP packet leaves. Names go to the proxy as part of the CONNECT line, and the proxy resolves them. So the proxy must not look up a name it is going to refuse: the lookup itself would carry data out in the name. The method, the port and the name are checked first, as text (`dstdomain -n`), and only an allowed name is resolved. Without `-n`, Squid also looks up the name behind a bare IP address, and whoever controls that address's reverse DNS can answer with your allowed name. `tests/test_sandbox_boundaries.py` checks both with a resolver that it starts itself. The tests cover lookups by this proxy configuration. They do not cover names sent inside an encrypted connection to an allowed host. The proxy's log shows every name the agent asked for.

**Minimum hosts.** The list comes from the vendor's page "Network access requirements" (https://code.claude.com/docs/en/network-config, section "Network access requirements"). It lists `api.anthropic.com` for API requests, `claude.ai` and `platform.claude.com` for sign-in and token refresh, and several hosts for features this pipeline does not use (connectors, installers, plugins, two telemetry hosts, which `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` switches off). A real run with the subscription token (`../recorded-run/`) asked the proxy for `api.anthropic.com:443` and nothing else, so the allowlist has that one host. If your sign-in method needs the others, a refused name shows up in the proxy log and you add it on purpose.

**Loopback.** The proxy variables send a request for `127.0.0.1` to the proxy too, unless `NO_PROXY` says otherwise. The first real agent run showed it: the repository's tests post to a local twin, the proxy refused, and the agent spent turns on a suite that was red only because of the sandbox. `NO_PROXY=localhost,127.0.0.1,::1` is set for that reason and a test covers it.

## Decision: the agent CLI in a container, not the action plus a runner firewall

| Option | What it gives | What it costs |
|---|---|---|
| **Agent CLI in a container** (chosen) | The same network boundary on a laptop and on a hosted runner. Session resume, turn limit and the execution record work as before, because they are CLI flags and its JSON output. The wrapper is the Module 3 wrapper's shape. | You own the wrapper. The agent's own checks (the `claude-code-action` permission restore) are not in play; the workflow's path check, gates and scan replace them. |
| `claude-code-action` plus a firewall on the runner | Keeps the action's features. | The action's security page says it is not a sandbox: "Code running on the runner, for example through an allowed `npm test`, can stop the action before it restores anything, or change the files later steps run, including the code of this and other actions." (https://github.com/anthropics/claude-code-action, `docs/security.md`, at the pinned commit.) A runner-level firewall would also cover the later steps, which hold the repository's own tokens. And it does not exist on a laptop, so the lab would teach two things. |

The vendor's dev-container page (https://code.claude.com/docs/en/devcontainer) also says what a container does not do: "dev containers do not prevent a malicious project from exfiltrating anything accessible inside the container, including the Claude Code credentials". Its reference firewall needs the `NET_ADMIN` and `NET_RAW` capabilities inside the container, and the page says it is not required for Claude Code itself. This sandbox keeps the firewall outside the container, in the proxy and the network, so the agent container needs no extra capability.

## What the sandbox does not stop

- **The agent's credential.** The agent process needs its own model credential to work, so the credential is inside the container and the agent can read it. The proxy limits which hosts the container can connect to. It does not limit what is written into the answer, the patch or the test output, and those can end up in an artifact or a comment. `../factory/outbox.py` scans that text before it leaves the job and withholds it on a finding or an error. **No scan catches every encoding**: a value that was split, reversed or encrypted gets through. Keeping the credential out of the sandbox would need a broker. This module does not build one.
- **Fetches made by the vendor's servers.** Some web tools run on the model's side: "the API fetches the content during the request" (https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-fetch-tool). The proxy sees a connection to the model's host and nothing after it. The wrapper switches the CLI's web tools off, but code running in the container holds the credential and could call the API directly.
- **Data leaving through an allowed host.** Whatever the agent can read can be put into a request to `api.anthropic.com`, which is its model channel. The scan gate and review look at the change, not at the traffic.
- **A kernel or container-runtime escape.** A container is not a virtual machine; the vendor's page puts the virtual machine as the option with "its own kernel" (https://code.claude.com/docs/en/sandbox-environments). No probe here tried an escape, and none is claimed to fail. gVisor and microVMs are covered in the deep dive, with start times.
- **An edit that stays inside what the agent may change.** A wrong change to `app/` is for review, tests and scenarios.
- **The reviewer's model step** is not in this sandbox. It is the one entry marked open in `../factory/permissions-allowlist.json`. The implementer's and the rework workflow's agents both run in it.

## On a laptop and on a hosted runner

- Docker Desktop or Rancher Desktop: bind mounts only work for folders the VM shares. Keep the work under your home folder or the system temp folder; a folder under `/tmp` may not be shared.
- On a laptop, "the Docker host" is the virtual machine the engine runs in. The host tests check that machine. They do not check whether a container can reach your laptop itself.
- The holdout's email twin runs in its own container. Nothing listens on all of the runner's addresses: the two published ports are on `127.0.0.1`.
- A hosted runner has the Docker engine installed. The proxy, relay, scanner and base images are pulled by digest from Docker Hub and GitHub's registry; if a pull is refused for rate reasons, the run fails before the agent starts.
