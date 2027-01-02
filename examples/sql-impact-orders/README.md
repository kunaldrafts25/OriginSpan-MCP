# Review an orders column rename

The orders report returns `order_id` and `customer_id`. The database team
wants to rename `orders.customer_id` to `buyer_id`. Can the report keep its
two output names?

These are synthetic PostgreSQL files. The [file-based preview](../../docs/sql-impact-preview.md)
requires [#155](https://github.com/kunaldrafts25/OriginSpan-MCP/pull/155).
Use an installed checkout containing that change and run the commands from
`examples/sql-impact-orders/`. No database or server is needed.

## Base

Read [the original schema](base/01-schema.sql) and [the report](base/02-report.sql).
Both tables have a `customer_id`. The [customer lookup](base/03-customers.sql)
reads the one on `customers` and stays unchanged throughout. Supply it alongside
the report to check that a matching column name alone does not cause a finding.

## Rename

The migration changes the column, but the report still reads the old name.

```sh
originspan impact --migration rename/01-rename.sql rename/02-report.sql base/03-customers.sql
```

**Request a fix.** Expect one potential stale read at
[rename/02-report.sql, line 3](rename/02-report.sql#L3). The customer lookup
should have no findings.

## Repaired report

Keep the same migration. Change the report to read `o.buyer_id AS customer_id`.

```sh
originspan impact --migration rename/01-rename.sql repaired/02-report.sql base/03-customers.sql
```

**Clear this finding.** Expect zero stale reads and no gaps. The alias keeps
the original output name. Only the supplied SQL has been checked.

## Separate wildcard case

```sh
originspan impact --migration rename/01-rename.sql --format json wildcard/02-report.sql base/03-customers.sql
```

**Review manually.** Expect an empty `findings` array, a gap for
`wildcard/02-report.sql` and `"coverage": "partial"`. The preview does not
expand `o.*`. The result would expose `buyer_id` where the caller expects
`customer_id`. All three commands can exit successfully, so check the gaps
as well as the findings.
