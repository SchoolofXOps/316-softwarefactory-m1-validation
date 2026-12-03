# Module 14, Part 2: what this folder holds

One tool, `trace_change.py`. It follows one change through every record the factory left about it and checks that the records are about the same bytes. It reads GitHub with `gh api --method GET` only, and two files you save from the cluster. It runs no model and changes nothing.

## Why a chain of links, not a list of green ticks

Every gate writes its own record, and each record is honest about something. The implementer's evidence block names a commit. The holdout binding names a git tree. A commit status names a tree in its description. The review and policy comments name a head commit. The deploy pull request names a merge commit and an image digest. The Rollout runs a digest, and the AnalysisRun belongs to one pod-template hash. A green tick on each says nothing about whether they are the same change. A link between two of them does.

| Link | What it compares |
|---|---|
| `pr-merged-as-this-commit` | the pull request's merge commit and the commit you asked about |
| `factory-made-it` | the evidence block names an implementer run and its first commit, and the factory's bot opened the pull request |
| `holdout-on-the-first-commit` | the tree the evaluate job's scenarios ran against, and that commit's own tree |
| `scenarios-on-the-head-tree` | the reviewer's `factory/scenarios` status tree, and the head commit's tree (a rework round moves the head) |
| `checks-on-the-head-tree` | the same for the standing gates |
| `review-on-the-head`, `policy-on-the-head` | the head named in the factory's own review and policy comments (a person's comment does not count) |
| `deploy-names-the-merge` | the deploy pull request's title and the merge commit; the digest it wrote |
| `cluster-runs-the-deployed-digest` | the digest in the Rollout's pod template, and the digest the deploy wrote |
| `analysis-of-that-release` | a successful AnalysisRun whose pod-template hash is the Rollout's current one |

## Run it

```bash
KC=~/factory/m10-scratch/kubeconfig
kubectl --kubeconfig "$KC" --context kind-factory-m10 -n courseflow get rollout courseflow -o json > rollout.json
kubectl --kubeconfig "$KC" --context kind-factory-m10 -n courseflow get analysisrun -o json > analysis.json
uv run python -I deep-dive/m14/trace_change.py collect --repo OWNER/REPO --sha MERGE_COMMIT \
  --rollout rollout.json --analysis analysis.json --out bundle.json
uv run python -I deep-dive/m14/trace_change.py show --bundle bundle.json
```

`show` exits 1 if any link is broken. A broken link is the finding: two records that each look fine are about different bytes.

## What it cannot see

- It trusts GitHub's own fields (merge commit, head, tree, status author). A status can be posted by any workflow in the repository that holds `statuses: write`; the factory's review and policy comments are checked for the bot's login, statuses are not.
- The hidden scenarios' own names stay in the evaluator repository. The link says the scenarios ran on that tree, not which ones applied. `factory/report.py` checks that the feature's own category passed, not just "not failed".
- An image built from the merge commit is trusted to be that commit: the deliver workflow builds from `github.sha` on the default branch, and the link checks the deploy pull request's title, not the image's build provenance.
