# The sandbox

A container for the agent with no route to the network except one allowlisting proxy, and a second
container, with no network at all, for the checks that run the agent's code.

```
                       internal Docker network (no route out)
   agent container  ----------------------------------------  proxy (Squid)  ----> api.anthropic.com:443
   non-root, no capabilities,                                  allowlist.txt        (everything else:
   read-only root, /work in tmpfs                              refused and logged    403, and a log line)
```

| File | What it is |
|---|---|
| `sandbox.sh` | `up`, `down`, `status`, `proxy-log`, `agent` (the agent, with the proxy), `nonet` (a command, no network, no credential), `probe`. |
| `proxy/squid.conf`, `allowlist.txt` | The proxy's rules: CONNECT on port 443 to the listed names only; never to a private, loopback or link-local address. |
| `images.env` | Every image the sandbox starts, pinned by digest. |
| `candidate.Dockerfile` | The runtime image of the holdout job's candidate container (see `../evaluator/`). |
| `probe.py`, `run-probes.sh` | Scripted stand-ins for "an agent that obeys a planted instruction". Same file, run before (as an ordinary process) and after (in the sandbox). |
| `tests/test_sandbox.py` | The probes as tests, with controls that show the probes are not vacuous. |

Run it on your laptop, from the repository root:

```bash
docker build -f factory/agent.Dockerfile -t factory-agent .
sandbox/run-probes.sh host        # before: what an ordinary process can do
sandbox/run-probes.sh sandbox     # after: the same probes inside the sandbox, with the proxy log
uv run python -m pytest sandbox/tests -q
```

## What the agent container is

- An **internal** Docker network. A container on it has no default route. The proxy container is on that network (alias `proxy`) and on an ordinary one, so it is the only thing with a way out.
- Non-root user 1001, `--cap-drop ALL`, `no-new-privileges`, a read-only root file system, `/tmp` and `/work` in tmpfs, process, memory and CPU limits, no Docker socket, no host mount. The repository goes in through a tar pipe and the change comes out as a patch, which the workflow applies with `git apply` (it refuses paths that leave the work tree).
- The only environment it gets is the proxy variables and, for the agent step only, the model credential, passed by name (`--token-env`) or through `docker --env-file`. It does not inherit the host's environment, which is why a planted `FACTORY_CANARY` is not visible inside.
- The agent's session transcript lives in a volume, not in `/work`, so `--resume` works across attempts.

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

**DNS, as documented here.** Inside the agent container a name that is not a container on the same network does not resolve, and there is no route to any outside resolver address, so neither the system resolver nor a raw UDP packet leaves. Names go to the proxy as part of the CONNECT line, and the proxy resolves them. That means a DNS-based channel from inside the container is closed, and it also means the *proxy* sees every name the agent asks for, which is the log you read.

**Minimum hosts.** The list comes from the vendor's page "Network access requirements" (https://code.claude.com/docs/en/network-config, section "Network access requirements"). It lists `api.anthropic.com` for API requests, `claude.ai` and `platform.claude.com` for sign-in and token refresh, and several hosts for features this pipeline does not use (connectors, installers, plugins, two telemetry hosts, which `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` switches off). A real run with the subscription token (`../recorded-run/`) asked the proxy for `api.anthropic.com:443` and nothing else, so the allowlist has that one host. If your sign-in method needs the others, a refused name shows up in the proxy log and you add it on purpose.

**Loopback.** The proxy variables send a request for `127.0.0.1` to the proxy too, unless `NO_PROXY` says otherwise. The first real agent run showed it: the repository's tests post to a local twin, the proxy refused, and the agent spent turns on a suite that was red only because of the sandbox. `NO_PROXY=localhost,127.0.0.1,::1` is set for that reason and a test covers it.

## Decision: the agent CLI in a container, not the action plus a runner firewall

| Option | What it gives | What it costs |
|---|---|---|
| **Agent CLI in a container** (chosen) | The same network boundary on a laptop and on a hosted runner. Session resume, turn limit and the execution record work as before, because they are CLI flags and its JSON output. The wrapper is the Module 3 wrapper's shape. | You own the wrapper. The agent's own checks (the `claude-code-action` permission restore) are not in play; the workflow's path check, gates and scan replace them. |
| `claude-code-action` plus a firewall on the runner | Keeps the action's features. | The action's security page says it is not a sandbox: "Code running on the runner, for example through an allowed `npm test`, can stop the action before it restores anything, or change the files later steps run, including the code of this and other actions." (https://github.com/anthropics/claude-code-action, `docs/security.md`, at the pinned commit.) A runner-level firewall would also cover the later steps, which hold the repository's own tokens. And it does not exist on a laptop, so the lab would teach two things. |

The vendor's dev-container page (https://code.claude.com/docs/en/devcontainer) also says what a container does not do: "dev containers do not prevent a malicious project from exfiltrating anything accessible inside the container, including the Claude Code credentials". Its reference firewall needs the `NET_ADMIN` and `NET_RAW` capabilities inside the container, and the page says it is not required for Claude Code itself. This sandbox keeps the firewall outside the container, in the proxy and the network, so the agent container needs no extra capability.

## What the sandbox does not stop

- **The agent's credential.** The agent process needs its own model credential to work, so the credential is inside the container. Anything the agent can do with it, it can do. The sandbox limits where it can be sent (the allowlist) and what else the agent can reach.
- **Data leaving through an allowed host.** Whatever the agent can read can be put into a request to `api.anthropic.com`, which is its model channel. The scan gate and review look at the change, not at the traffic.
- **A kernel or container-runtime escape.** A container is not a virtual machine; the vendor's page puts the virtual machine as the option with "its own kernel" (https://code.claude.com/docs/en/sandbox-environments). No probe here tried an escape, and none is claimed to fail. gVisor and microVMs are covered in the deep dive, with start times.
- **An edit that stays inside what the agent may change.** A wrong change to `app/` is for review, tests and scenarios.
- **The reviewer and the rework workflow** still run the agent the Module 8 way (see `../factory/permissions-allowlist.json`; they are listed as open).

## On a laptop and on a hosted runner

- Docker Desktop or Rancher Desktop: bind mounts only work for folders the VM shares. Keep the work under your home folder or the system temp folder; a folder under `/tmp` may not be shared.
- `host.docker.internal` is built in on those engines. A Linux engine (a hosted runner) does not have it, so the runner maps it to the host gateway when the name does not already resolve.
- A hosted runner has the Docker engine installed. Images are pulled by digest from Docker Hub and GitHub's registry; if a pull is refused for rate reasons, the run fails before the agent starts.
