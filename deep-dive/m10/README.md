# Module 10 deep dive: how the analysis decides, and what a real release needs

Two parts. The first is measured: what an `AnalysisRun` does with each answer Prometheus gives it, including no answer at all, and how fast the lab's canary decided. The second is a list of what a production release needs that this lab leaves out, and why.

Files:

- `analysis-experiments.yaml`: four `AnalysisRun`s with no `Rollout`, each asking Prometheus a fixed question.
- `analysis_report.py`: one line per measurement, with the time it took to decide. It reads `kubectl get analysisruns -o json` from a file or from standard input, so it works on your cluster and on the recorded files.

## Part 1: what a measurement does

### Run the four experiments

With the lab cluster up (after `cluster/create.sh`), apply the file with the lab's own kubeconfig and context, wait about half a minute, and read the runs back:

```bash
S=${M10_SCRATCH:-$HOME/factory/m10-scratch}
k() { kubectl --kubeconfig "$S/kubeconfig" --context kind-factory-m10 "$@"; }
k apply -f deep-dive/m10/analysis-experiments.yaml
k -n courseflow get analysisruns dd-pass dd-fail dd-no-data dd-no-data-lenient
k -n courseflow get analysisruns -o json | python3 deep-dive/m10/analysis_report.py
```

What came back in the recorded run (`recorded-run/07-deep-dive-analysis/`):

| Run | Question | Condition | Result |
|---|---|---|---|
| `dd-pass` | `vector(0.99)` | ours: `len(result) > 0 && result[0] >= 0.95` | Successful after three measurements, 10 seconds apart |
| `dd-fail` | `vector(0.62)` | ours | Failed at the first measurement; no second one was taken |
| `dd-no-data` | a series that does not exist | ours | Inconclusive at the first measurement |
| `dd-no-data-lenient` | the same empty answer | `len(result) == 0 \|\| result[0] >= 0.95` | **Successful**, three times, having measured nothing |

Three things follow.

1. **`failureLimit: 0` means the first bad measurement decides.** `dd-fail` stopped after one. The Argo Rollouts page gives `failureLimit` "a default value of `0`" (https://argo-rollouts.readthedocs.io/en/stable/features/analysis/). In the lab's bad release the canary was aborted on its first measurement, 30 seconds after the analysis started; the 30 seconds are the template's `initialDelay`.
2. **Write down what "no data" means, or the tool decides for you.** The analysis page's own example treats an empty result as a pass (`len(result) == 0 || result[0] >= 0.95`, same page). `dd-no-data-lenient` shows the effect: a release that served no traffic, or a query with a typo in a label, passes the analysis. The lab's template requires data for both a pass and a fail, so no data is neither, and the page says what happens next: "Inconclusive runs causes a rollout to become paused at its current step", and "Manual intervention is then needed to either resume the rollout, or abort." A pause is the right outcome when you do not know.
3. **The question is a fixed number of measurements.** `count`, `interval` and `initialDelay` decide the shortest time a good release can take. In the lab: first measurement 30 seconds after the start, then every 20 seconds, five in all, so the analysis of a good release took 110 seconds (`analysis_report.py` on `recorded-run/04-bad-change-aborted/analysisruns.json`, which holds all three canaries of the recorded run).

### How many users saw the bad release

With no traffic router, Argo Rollouts splits traffic by pods: it "makes a best effort attempt to achieve the percentage listed in the last `setWeight` step" by scaling the two ReplicaSets, for example one new pod and nine stable ones for 10 % (https://argo-rollouts.readthedocs.io/en/stable/features/canary/). The lab runs four pods, so 25 % is one pod.

The arithmetic from the recorded run, checked against what was measured:

- The load script sends 4 in 10 requests to `/api/workshops`, the route the bad change broke. On the canary pod that predicts a success rate near 0.6; the analysis measured 0.625.
- About a quarter of all requests reached the canary, so about 10 % of all requests should have failed while it ran. The load script saw 20, 24 and 23 server errors in three windows of 200 requests (`recorded-run/04-bad-change-aborted/load-during-canary.txt`).
- That lasted about 30 seconds, until the abort.

So the blast radius is a product of three numbers you choose: the first weight, the share of requests that hit the broken path, and the time to the first measurement. A traffic router lets you start with a smaller share than one pod in four. A shorter `initialDelay` decides sooner, on less data.

### Why the query uses the pod-template hash

Every pod of a release carries the label `rollouts-pod-template-hash`. Prometheus copies it onto each series (`cluster/prometheus.yaml`), and the analysis passes the canary's hash in as an argument (`podTemplateHashValue: Latest`). Without it, the query would average the canary with the stable pods: one bad pod in four would read as a success rate near 0.9 instead of 0.6, and a canary that breaks a rarer route would pass.

## Part 2: what a production release needs beyond this lab

Each line says what the lab does, and what a real service needs instead.

| Area | In this lab | In production |
|---|---|---|
| Traffic split | By pod count: one pod in four | A traffic router (a service mesh or an ingress controller) for small, exact weights, and header-based routing so your own team sees the canary first |
| Health signal | One ratio: requests that were not 5xx | Several metrics tied to your service-level objectives: error rate, latency percentiles, saturation, and a business signal (bookings completed), each with a minimum number of requests |
| Comparison | A fixed threshold, 0.95 | Compare the canary with the stable pods over the same window, so a bad hour for every pod does not fail a good release |
| Data | Each pod has its own SQLite file | One database; schema changes in steps both releases can run against (add, then use, then remove), so a rollback does not meet a schema it cannot read |
| Stopping a feature | Roll back the whole image | Feature flags, so a bad feature is turned off in seconds without a deploy |
| Before the merge | Nothing runs the new image before the merge | A preview environment per pull request, built from the same image |
| Image trust | Pinned by digest; no signature, no provenance (`provenance: false`) | Signed images, build provenance and an admission policy that refuses an image the pipeline did not build |
| Promotion | One cluster | The same digest promoted through environments, each promotion a reviewed change in Git |
| Who acts | A person merges the deploy pull request and reverts it | The same, with the watcher's report in the pull request and a paging alert when an analysis fails outside working hours |
| The watcher's GitHub identity | Your own `gh` login, which could do more than comment | A token or app that can only write pull-request comments |
| Registry access | A public package, no credential | Often a private registry, pulled with a short-lived, read-only credential managed by the platform, never a person's token |

### Where you will use this

- **A release looks fine in staging and fails in production.** The recorded bad change passed every test on a laptop and failed on the pod's read-only root file system. A canary with an analysis catches what only production configuration and production traffic reveal, and limits it to the first weight.
- **An incident review asks how many users were affected.** You can answer from three numbers: the first weight, the share of requests on the broken path, and the time to the abort.
- **Someone proposes `len(result) == 0 ||` to stop a flaky analysis from blocking releases.** You can show `dd-no-data-lenient` passing with no data, and argue for a minimum request count and an explicit pause instead.
- **A team wants an agent to promote releases.** The watcher shows the shape that keeps a person in charge: it reads, computes a verdict in code, and comments. The controller acts only on the analysis it was given; a person merges, promotes or reverts.
