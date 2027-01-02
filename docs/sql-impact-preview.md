# Preview a PostgreSQL column change

Run this local check before submitting a migration. Supply one proposed change and one or more post-change query files from the same database and search path. The preview parses SQL without a database, model, server or persistent index. Use only files you have approved. This standalone command reads the explicit paths directly, outside the registered application workflow.

## Reproduce a missed query

From an installed checkout, save the following as change.sql.

```sql
ALTER TABLE orders RENAME COLUMN customer_id TO buyer_id;
```

Save the following as report.sql.

```sql
SELECT o.customer_id FROM orders AS o;
SELECT customer_id FROM customers;
```

Run both views.

```console
originspan impact --migration change.sql report.sql
originspan impact --migration change.sql --format json report.sql
```

Expect one potential stale read at report.sql line 1. The customers column belongs to another table. Change the first query to the following form and repeat.

```sql
SELECT o.buyer_id AS customer_id FROM orders AS o;
```

Expect zero flagged reads. The legacy output alias does not read the removed column. Now add a wildcard query. Coverage should become partial and the JSON gaps array should explain why.

## What counts as evidence

- One unconditional ALTER TABLE RENAME COLUMN or DROP COLUMN. The command assumes the change will be applied. It cannot prove the prior schema or rollout order.
- Explicit single-table SELECT references, with optional table aliases. Identifiers follow SQLGlot PostgreSQL parsing. Qualify schemas consistently. Use one database and search path per invocation.
- Findings are grouped per statement and line. Paths appear as supplied. Do not publish reports containing sensitive paths or identifiers.
- Use regular UTF-8 .sql files up to 1 MiB each. A failed query parse leaves a gap for that file. Joins, stars, nested scopes and ambiguous ordering may also produce gaps. SQLGlot is a parser, not a database validator.
- Advisory completion returns zero including findings or gaps. Invalid migrations and file errors fail the command. Inspect both findings and gaps. Never infer deployment safety from an empty list.

## Compare Git revisions automatically

From an approved local Git checkout, use a branch, tag or commit already present locally.

```console
originspan impact --base origin/main
originspan impact --base origin/main --head HEAD --format json
```

1. Resolve both revisions and their unique merge base. Missing history or ambiguous bases stop the comparison. The JSON comparison object records the resolved target in `requested_base`, the merge base in `base` and the selected commit in `head`.
2. Require exactly one new eligible .sql migration under a directory named migration or migrations (case insensitive). An edited, deleted or second eligible migration fails the command. Supply files explicitly for different layouts.
3. Check **all eligible head SQL files outside migration directories**, including unchanged reports. Each finding carries a Git blob ID. Paths are relative to the repository root. Read the cited version with `git show HEAD:report.sql`, substituting the recorded head hash and path.
4. Inspect gaps. Filtered paths and symlinks ending in .sql are counted without displaying names. The repository source exclusions apply. No eligible consumers yields partial coverage. Submodules, uncommitted edits, SQL embedded in code and previous deployments are outside scope.

The preview reads Git objects without switching branches. Use a complete local checkout and Git with support for `rev-parse --end-of-options`. One database and consistent search path are assumed across the checkout. The comparison reads at most 5,000 eligible head inputs including the migration and 32 MiB of combined blob content. Each input is limited to 1 MiB. Excess inputs fail the command. This does not validate prior schema state, infer deployment order or attribute the cause of an existing stale reference.

Embedded application queries, JPA bindings, dynamic SQL, general dependency traversal and runtime checks are outside this preview. The existing review command retains its knowledge-review behavior.

### Add a GitHub Actions job summary

From a checkout with both commits available, save the Git preview and append a summary to the current step.

```sh
originspan impact --base origin/main --head HEAD --format json > impact.json
python scripts/impact_job_summary.py < impact.json >> "$GITHUB_STEP_SUMMARY"
```

For a local preview, omit the redirection to `GITHUB_STEP_SUMMARY`. The formatter uses only the Python standard library. It shows the compared revisions, the migration, the total finding count and the first five distinct file and line pairs. It counts every gap by reason, even when there are no findings. Check the full JSON for the remaining locations. Findings and gaps are advisory. Invalid input exits with status 2 before writing a summary.

## Contributor baseline

Initial source revision 044ad2046ee898fbfcbbc77ff647218ffac5fd7f. Use Python 3.12 and the repository test extra. Run the focused check with `python -m pytest -q tests/test_sql_impact.py` and the complete suite with `python -m pytest -q`. Record environment, revision and any skips separately. For each new pattern include a true match, unrelated object, ambiguous case and exact location check. Track changes in #154.
