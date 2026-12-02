# The gateway (optional part of Module 11)

A LiteLLM proxy between the agent and the model API. It gives you three controls that a subscription does not: a budget for each run, a cap for each day, and a cost tag for each task. It needs an API key, because a subscription token signs in to the vendor's own service and cannot be put behind a proxy that you run. If you have no API key, read the recorded run (`recorded-run/08-gateway-stub/`): it ran the same files against a local stub of the model API.

| File | What it is |
|---|---|
| `compose.yaml` | LiteLLM, its Postgres database and, in the `stub` profile, the stub. Every image by digest. Only the proxy is published, on `127.0.0.1:4000`; the database and the stub are on an internal network with no route out. |
| `litellm.yaml` | The proxy in front of the real model API. The API key stays in the proxy. |
| `litellm-stub.yaml` | The proxy in front of the stub, with made-up prices so a budget runs out after a number of requests you can work out. |
| `stub_upstream.py` | Answers in the shape of the model API with a fixed token usage, and counts the requests that reached it. |
| `prove_budgets.py` | Makes a team with a daily cap and two run keys with a budget each, sends requests until the gateway refuses, and reads the spend per key, per team and per tag. |
| `run-agent.sh` | One agent run through the gateway (it refuses a budget that is not a number above zero, and a model with no price). Its run folder, with the virtual key, is `~/factory/gateway-runs`, outside the repository: a new virtual key with this run's budget, in the daily team, with the task's tag on every request. The agent container is on its own internal network with the proxy and nothing else: it cannot reach the database or the stub. |
| `tests/test_gateway.py` | The files' rules (published ports, pins, no secret written down) and the stub. |

## Why LiteLLM needs a database here

LiteLLM's budgets page says: "Every budget on this page is enforced against spend read from the database." Virtual keys, teams and the spend log live in Postgres; without it the proxy cannot make keys at all (https://docs.litellm.ai/docs/proxy/users).

## With the stub (no API key)

```bash
umask 077
mkdir -p ~/factory/gateway-secrets
od -An -N16 -tx1 /dev/urandom | tr -d ' \n' | sed 's/^/sk-/' > ~/factory/gateway-secrets/master
od -An -N16 -tx1 /dev/urandom | tr -d ' \n' > ~/factory/gateway-secrets/db
export LITELLM_MASTER_KEY=$(cat ~/factory/gateway-secrets/master)
export GATEWAY_DB_PASSWORD=$(cat ~/factory/gateway-secrets/db)
docker compose -f gateway/compose.yaml --profile stub up -d
uv run python -I gateway/prove_budgets.py --run-budget 0.05 --daily-cap 0.08
printf 'Say hello in one word. Do not use any tool.\n' > ~/factory/hello.md
gateway/run-agent.sh --task 9 --prompt-file ~/factory/hello.md --budget 0.05 --daily-cap 0.5 --max-turns 2
```

The master key and the database password are random values that exist only on your machine; nothing prints them.

## With your own API key (not run in the recording)

The recording never used a real key. These are the steps; the files are the same ones the stub run used, with `litellm.yaml` in place of `litellm-stub.yaml`.

1. Put your API key in the shell that starts the gateway, without echoing it: `read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY`.
2. Choose the model: `export GATEWAY_UPSTREAM_MODEL=anthropic/MODEL_ID`, with the model id from your provider's model list. LiteLLM prices requests from its own price list for that id, and a model that list does not know is priced at zero, which would switch every budget off.
3. Check the price. `LITELLM_MASTER_KEY=... uv run python -I gateway/prove_budgets.py --check-cost` (and `run-agent.sh` itself) asks the gateway for the model's price and **refuses to go on** unless both the input and the output price per token are above zero. If your model id is not in LiteLLM's list, copy the two prices from your provider's price page into `litellm.yaml`, under the model entry: `model_info: {input_cost_per_token: ..., output_cost_per_token: ...}` (dollars per token), and restart the gateway. The check only proves a price exists, not that it is right: compare it with the page.
4. Start it without the stub: `GATEWAY_CONFIG=litellm.yaml docker compose -f gateway/compose.yaml up -d` (with `LITELLM_MASTER_KEY` and `GATEWAY_DB_PASSWORD` exported as above).
5. Run `gateway/run-agent.sh` with a small `--budget` first, and check the key's spend afterwards.
6. `unset ANTHROPIC_API_KEY` when you are done, then the teardown below.

What a real run would add that the stub cannot show: real prices, prompt caching (the stub reports no cache tokens), and requests in flight when a budget runs out.

## What the stub run showed

See `recorded-run/08-gateway-stub/` and its line in `recorded-run/RUNS.md`. In short: a run key with a budget of 0.05 accepted three requests of 0.02 and refused the fourth, so the last accepted request took the spend past the budget (the check happens before a request, against what was spent so far). The team's daily cap of 0.08 refused the second key after one request although that key had budget left. The refused requests never reached the stub. The spend log added the cost up per task tag. The agent CLI, routed through the gateway, reported its own cost estimate for the same request, which differed from what the gateway charged: the gateway's number is the one that enforces the budget.

## Teardown

```bash
docker compose -f gateway/compose.yaml --profile stub down -v
rm -rf ~/factory/gateway-secrets ~/factory/gateway-runs
unset LITELLM_MASTER_KEY GATEWAY_DB_PASSWORD
```

`down -v` removes the containers, the networks and the `spend` volume (every key, team and spend record). The pulled images stay as a cache; remove them by the digests in `compose.yaml` if you want the disk back.
