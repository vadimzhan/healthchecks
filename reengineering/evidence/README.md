# Evidence

| File | What it is | How to repeat it |
|---|---|---|
| `baseline/`, `after/` | Size, complexity, hotspots, dependencies | `python ../analysis/analyze.py --repo REPO --out DIR` |
| `results.jsonl` | 51 runs of the experiments, one line per run, 17 December 2026 | `../experiments/run.py` with the scenario, mode, delay and seed of the line |
| `results-summary.json` | Totals and averages of these runs | `python ../experiments/summarize.py results.jsonl` |
| `plan.json` | Estimate, schedule, decision matrix | `python ../governance/plan.py` |
| `demo-output.txt` | The output of one run of `demo.sh` | `../demo.sh` |

The experiments ran on a virtual machine with 2 CPU cores and PostgreSQL 16. Test and pipeline logs are in the checks of
pull request #1.
