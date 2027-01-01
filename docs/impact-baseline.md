# Local performance baseline · SQL review preview

Source at [f4c017f](https://github.com/kunaldrafts25/OriginSpan-MCP/commit/f4c017f5550ca1948e40a5df696f29c8235970c0). The first index run used the file preview before Git integration, the second used the integrated CLI. Both used the same underlying indexing pipeline. These are observations on one shared Linux worker with an AMD EPYC 9V74 CPU, Python 3.12.16, SQLGlot 30.27.0 and Git 2.56.1. No neural embeddings, paid model or external database. Selected source modules were loaded via PYTHONPATH. Installation time is excluded.

## Index and retrieval

Times in seconds, including fresh CLI process startup. Each row uses new local state, one registration and three successive analyses. Search is the median of five calls after the edit. Peak is the largest sampled total RSS of a command and its children in that row. Disk is logical state size after search. Both sizes use MiB.

| Run | Queries | Register | Fresh | Unchanged | One edit | Search | Peak | Disk |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 20 | 0.775 | 1.49 | 0.934 | 1.141 | 0.589 | 135.6 | 1.24 |
| 1 | 100 | 0.612 | 2.631 | 1.747 | 1.997 | 0.609 | 136.5 | 5.03 |
| 1 | 500 | 0.671 | 9.379 | 5.647 | 6.213 | 0.671 | 139.4 | 24.14 |
| 2 | 20 | 0.734 | 1.535 | 0.996 | 1.201 | 0.652 | 135.7 | 1.24 |
| 2 | 100 | 0.716 | 2.628 | 1.905 | 2.064 | 0.611 | 149.3 | 5.09 |
| 2 | 500 | 0.724 | 9.402 | 5.791 | 6.324 | 0.59 | 138.7 | 24.18 |

## Git comparison

Five separate CLI runs per size, with one new migration and unchanged committed consumers. One in ten reads references the renamed column. Each run checks the number of findings and requires zero gaps. The Git scan reparses eligible SQL and does not use the persistent application index.

| Queries | Expected findings | Median seconds | Range (s) | Peak MiB |
|---|---:|---:|---:|---:|
| 20 | 2 | 0.611 | 0.59–0.713 | 69.0 |
| 100 | 10 | 0.631 | 0.61–0.632 | 68.8 |
| 500 | 50 | 0.676 | 0.651–0.713 | 69.3 |
| 4999 | 500 | 1.223 | 1.058–1.346 | 74.8 |

**Interpretation.** At 500 queries a single edit took over six seconds in both runs. Even unchanged reanalysis took over five seconds. Profile the unchanged path before choosing an optimization. The 4,999-query test reaches the file cap with one migration. A separate 5,000-query attempt failed as intended because it included a 5,001st file.

## Where does unchanged analysis spend time?

On this 500-query fixture, all 501 files hit the extraction cache on every
unchanged run. The largest measured stage was writing results for the new
analysis (3.250–4.769 s, 44–46% of wall time). Even on a hit, `Pipeline.extract`
renews the lease, writes evidence, full-text entries, edges and units, and
updates file and task state. Looking up and decoding the result took
0.230–0.525 s in total. A useful next measurement would split the write
transaction by operation before changing cache or publication semantics.

### Reproduce the profile

Use the setup below on Linux or Windows. Each command creates a synthetic
repository and a temporary SQLite state directory. The harness ignores
inherited `ORIGINSPAN_*` and `DIAMOND_*` configuration for every child, including
registration and search. It disables embeddings, pgvector, external workers
and GitHub access for both ordinary and profiled runs.
Repeat the pair three times. `--repeats` controls searches here, not analyses.

```sh
python scripts/benchmark_impact.py --mode index --counts 500
python scripts/benchmark_impact.py --mode index --counts 500 --profile
```

The profile adds aggregate counters and seconds under `analysis.profile` for
each analysis. It contains no SQL, paths or task payloads. All nine profiled
analyses completed 503 tasks (1 inventory, 501 extracts, 1 finalize) and
returned 2,506 evidence records. Each extract in this synchronous CLI either
reuses a result or calls the isolated parser. Subtracting parse calls from
extracts gave 0, 501 and 500 hits respectively for fresh, unchanged and
one-edit runs. A retry or unfinished task invalidates the sample.

Seconds below include CLI startup. Each row partitions one wall time.

| Run | Analysis | Wall | Inventory | Lookup | Parse | Write | Claim | Reconcile | Finalize | Publish | Other |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | fresh | 20.123 | 2.025 | 0.361 | 9.334 | 4.586 | 0.733 | 0.590 | 0.002 | 0.004 | 2.487 |
| 1 | unchanged | 7.593 | 0.876 | 0.230 | 0.000 | 3.476 | 0.657 | 0.493 | 0.002 | 0.003 | 1.855 |
| 1 | one edit | 8.513 | 0.941 | 0.258 | 0.927 | 3.472 | 0.617 | 0.490 | 0.002 | 0.003 | 1.801 |
| 2 | fresh | 17.290 | 1.111 | 0.242 | 8.458 | 4.123 | 0.670 | 0.557 | 0.004 | 0.004 | 2.122 |
| 2 | unchanged | 7.365 | 0.957 | 0.255 | 0.000 | 3.250 | 0.579 | 0.453 | 0.002 | 0.003 | 1.866 |
| 2 | one edit | 13.663 | 1.090 | 0.796 | 1.643 | 5.965 | 0.918 | 0.936 | 0.014 | 0.006 | 2.294 |
| 3 | fresh | 23.049 | 1.566 | 0.418 | 11.506 | 5.447 | 0.827 | 0.730 | 0.013 | 0.007 | 2.534 |
| 3 | unchanged | 10.894 | 1.258 | 0.525 | 0.000 | 4.769 | 0.888 | 0.646 | 0.010 | 0.005 | 2.791 |
| 3 | one edit | 17.486 | 4.058 | 1.061 | 1.190 | 6.311 | 1.041 | 0.846 | 0.005 | 0.005 | 2.969 |

The [profiler](../scripts/profile_impact.py) times successive intervals on
the CLI thread using a monotonic clock. Claim covers the queue call. Inventory
and finalize run from claim return to reconciliation. Extraction splits there
into lookup (including task setup and cache decoding), isolated parse (including
the wait for the parser process), and write (from the foreground lease renewal
through completion). Reconciliation after the finalizer is listed separately
as publish. Other is wall time minus these stages, including process startup,
job checks, shutdown and parent polling. Lease thread and parser activity
overlap these intervals and are never added again. The harness now subtracts
stages before rounding the wall sample to milliseconds. The original runs
in this table used the millisecond wall sample for that subtraction, so
their residuals include up to half a millisecond of rounding error.

These observations use [7f8b788](https://github.com/kunaldrafts25/OriginSpan-MCP/commit/7f8b788e99459eb1a23da603bc0672c7f55e057b)
on a shared Apple M1 Max (10 cores, 64 GiB, macOS 15.8), Python 3.12.16,
SQLite 3.55.0, SQLAlchemy 2.0.49, SQLGlot 30.27.0, psutil 7.2.2 and Git 2.39.5.
The stock worker cannot validate open handles on this host. Only the temporary
synthetic benchmark copy used Darwin's `F_GETPATH` to obtain the descriptor
path and, as on Windows, omitted the unsupported `RLIMIT_AS` setting.
Neither host adaptation is in the profiler or product. These timings do not
qualify macOS support or predict timings on the Linux worker above.

The three unprofiled runs on the same host took 24.822/15.122/9.474,
24.649/7.457/8.868 and 21.916/8.887/8.409 seconds (fresh/unchanged/one edit).
Concurrent load varied and the runs were independent. Differences between
rows cannot establish profiler overhead or a speedup.

## Reproduce

In a clean local environment with Git and Python 3.12, from the repository root:

```sh
python -m pip install '.[test]' psutil==7.2.2
python scripts/benchmark_impact.py --mode index --counts 20 100 500
python scripts/benchmark_impact.py --mode git --counts 20 100 500 4999
```

The [harness](../scripts/benchmark_impact.py) generates one short SELECT per file and one migration in disposable repositories. It records elapsed wall time and samples memory approximately every 20 ms. Short peaks can be missed and shared pages may be counted twice. Shared-worker load, process startup and warm filesystem caches affect measurements. Two index runs and five Git samples per size are insufficient for tail-latency estimates. This does not measure large mixed-language projects, correctness on real repositories, hosted concurrency, model inference or production capacity.

## Summarize repeated runs

Save the harness output as JSON lines or pipe it directly to the standard-library reader.
Use one object per line. The arrays under Raw measurements group the records for display.

```sh
python scripts/benchmark_impact.py --mode git --counts 20 100 | python scripts/summarize_impact.py
python scripts/summarize_impact.py tests/fixtures/impact_samples.jsonl
```

The second command reproduces the [synthetic example table](../tests/fixtures/impact_summary.md).
The reader pools samples by query count and operation, even across repeated environment headers.
Combine only comparable runs. Each row shows the sample count, median and range in seconds,
and the largest sampled peak in MiB. The reader rejects other unit labels and omits tail percentiles.

## Raw measurements

Each sample is [seconds, peak MiB]. Analysis pairs are [files, evidence count]. Blocks follow table order.

```json
[{"python": "3.12.16", "os": "Linux", "sqlglot": "30.27.0", "psutil": "7.2.2", "git": "git version 2.56.1"}, {"queries": 20, "samples_seconds_mib": {"register": [[0.775, 71.7]], "fresh": [[1.49, 134.9]], "unchanged": [[0.934, 73.5]], "one_edit": [[1.141, 135.6]], "search": [[0.611, 69.9], [0.57, 69.9], [0.589, 69.9], [0.569, 69.9], [0.591, 69.9]]}, "analysis": {"fresh": [21, 106], "unchanged": [21, 106], "one_edit": [21, 106], "state_bytes": 1303341}}, {"queries": 100, "samples_seconds_mib": {"register": [[0.612, 71.7]], "fresh": [[2.631, 136.0]], "unchanged": [[1.747, 75.1]], "one_edit": [[1.997, 136.5]], "search": [[0.609, 70.9], [0.653, 70.8], [0.594, 70.8], [0.57, 70.8], [0.634, 70.9]]}, "analysis": {"fresh": [101, 506], "unchanged": [101, 506], "one_edit": [101, 506], "state_bytes": 5279413}}, {"queries": 500, "samples_seconds_mib": {"register": [[0.671, 71.7]], "fresh": [[9.379, 138.4]], "unchanged": [[5.647, 76.6]], "one_edit": [[6.213, 139.4]], "search": [[0.693, 72.1], [0.65, 72.2], [0.671, 72.1], [0.671, 72.2], [0.691, 72.1]]}, "analysis": {"fresh": [501, 2506], "unchanged": [501, 2506], "one_edit": [501, 2506], "state_bytes": 25311725}}]
```

```json
[{"python": "3.12.16", "os": "Linux", "sqlglot": "30.27.0", "psutil": "7.2.2", "git": "git version 2.56.1"}, {"queries": 20, "samples_seconds_mib": {"register": [[0.734, 71.7]], "fresh": [[1.535, 134.9]], "unchanged": [[0.996, 73.5]], "one_edit": [[1.201, 135.7]], "search": [[0.652, 69.9], [0.673, 69.9], [0.656, 69.9], [0.651, 69.9], [0.59, 69.9]]}, "analysis": {"fresh": [21, 106], "unchanged": [21, 106], "one_edit": [21, 106], "state_bytes": 1295149}}, {"queries": 100, "samples_seconds_mib": {"register": [[0.716, 71.7]], "fresh": [[2.628, 149.3]], "unchanged": [[1.905, 75.1]], "one_edit": [[2.064, 136.8]], "search": [[0.611, 70.8], [0.589, 70.8], [0.611, 70.8], [0.615, 70.8], [0.653, 70.8]]}, "analysis": {"fresh": [101, 506], "unchanged": [101, 506], "one_edit": [101, 506], "state_bytes": 5340853}}, {"queries": 500, "samples_seconds_mib": {"register": [[0.724, 71.8]], "fresh": [[9.402, 138.5]], "unchanged": [[5.791, 76.5]], "one_edit": [[6.324, 138.7]], "search": [[0.59, 72.2], [0.632, 72.2], [0.59, 72.1], [0.569, 72.2], [0.654, 72.1]]}, "analysis": {"fresh": [501, 2506], "unchanged": [501, 2506], "one_edit": [501, 2506], "state_bytes": 25352685}}]
```

```json
[{"python": "3.12.16", "os": "Linux", "sqlglot": "30.27.0", "psutil": "7.2.2", "git": "git version 2.56.1"}, {"queries": 20, "samples_seconds_mib": {"git": [[0.673, 68.1], [0.713, 69.0], [0.59, 67.7], [0.611, 68.9], [0.594, 67.6]]}, "analysis": {}}, {"queries": 100, "samples_seconds_mib": {"git": [[0.631, 67.8], [0.613, 68.8], [0.61, 67.8], [0.632, 67.9], [0.632, 67.9]]}, "analysis": {}}, {"queries": 500, "samples_seconds_mib": {"git": [[0.69, 69.3], [0.713, 69.1], [0.652, 68.3], [0.651, 69.3], [0.676, 68.3]]}, "analysis": {}}]
```

```json
[{"python": "3.12.16", "os": "Linux", "sqlglot": "30.27.0", "psutil": "7.2.2", "git": "git version 2.56.1"}, {"queries": 4999, "samples_seconds_mib": {"git": [[1.346, 74.8], [1.343, 74.4], [1.119, 74.7], [1.223, 74.8], [1.058, 74.8]]}, "analysis": {}}]
```
