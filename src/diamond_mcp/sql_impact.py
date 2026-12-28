"""Advisory, file-scoped PostgreSQL column impact preview. Never executes SQL."""
from pathlib import Path

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError


def _read(path: Path):
    if path.suffix.lower() != ".sql" or not path.is_file():
        raise ValueError("Expected a regular .sql file")
    with path.open("rb") as stream:
        data = stream.read(1_048_577)
    return _parse(data)


def _parse(data):
    if len(data) > 1_048_576:
        raise ValueError("SQL preview accepts at most 1 MiB per file")
    try:
        return [s for s in parse(data.decode("utf-8-sig"), read="postgres")
                if s is not None and not isinstance(s, exp.Semicolon)]
    except (UnicodeError, SqlglotError, RecursionError):
        return []


def _name(node):
    if not isinstance(node, exp.Identifier):
        raise ValueError("Expected a simple identifier")
    return node.name if node.quoted else node.name.lower()


def _line(identifier):
    line = identifier.meta.get("line")
    if not line:
        raise ValueError("Missing source location")
    return line


def _table(table):
    if not isinstance(table, exp.Table) or table.catalog:
        raise ValueError("Expected a table in one database")
    return tuple(_name(part) for part in table.parts)


def _change(path, sql):
    error = "Expected one explicit ALTER TABLE RENAME COLUMN or DROP COLUMN"
    if len(sql) != 1 or not isinstance(sql[0], exp.Alter):
        raise ValueError(error)
    statement = sql[0]
    actions = statement.args.get("actions") or []
    if statement.args.get("kind") != "TABLE" or statement.args.get("exists") or len(actions) != 1:
        raise ValueError(error)
    action = actions[0]
    if action.args.get("exists"):
        raise ValueError(error)
    if isinstance(action, exp.RenameColumn):
        old, new = action.this, _name(action.args["to"].this)
    elif isinstance(action, exp.Drop) and action.args.get("kind") == "COLUMN":
        columns = action.args.get("tables") or []
        if len(columns) != 1:
            raise ValueError(error)
        old, new = columns[0], None
    else:
        raise ValueError(error)
    if not isinstance(old, exp.Column):
        raise ValueError(error)
    name = _name(old.this)
    if name == new:
        raise ValueError(error)
    return {"path": str(path), "line": _line(old.this),
            "table": list(_table(statement.this)), "column": name, "replacement": new}


def _reads(statement, change):
    unsupported = "Expected a single-table SELECT without nested scopes or wildcards"
    if (not isinstance(statement, exp.Select) or statement.args.get("joins")
            or statement.args.get("into") or statement.args.get("with_")
            or statement.find(exp.Star, exp.Subquery, exp.Lateral, exp.Unnest)
            or len(list(statement.find_all(exp.Select))) != 1):
        raise ValueError(unsupported)
    source = statement.args.get("from_")
    table = source.this if source else None
    identity = _table(table)
    alias = table.args.get("alias")
    if alias and alias.args.get("columns"):
        raise ValueError("Column alias list requires resolution")
    expected = tuple(change["table"])
    if identity != expected:
        if identity[-1] == expected[-1] and min(len(identity), len(expected)) == 1:
            raise ValueError("Schema qualification differs")
        return []
    qualifier = _name(alias.this) if alias else identity[-1]
    lines = []
    for column in statement.find_all(exp.Column):
        if _name(column.this) != change["column"]:
            continue
        if column.db or (column.table and _name(column.args["table"]) != qualifier):
            raise ValueError("Unresolved column qualifier")
        if not column.table and column.find_ancestor(exp.Order, exp.Group):
            raise ValueError("Possible output alias in ordering or grouping")
        lines.append(_line(column.this))
    return sorted(set(lines))


def compare(migration: Path, queries: list[Path]) -> dict:
    return compare_inputs(migration, _read(migration),
                          ((path, _read(path)) for path in dict.fromkeys(queries)))


def compare_inputs(migration, sql, consumers):
    change = _change(migration, sql)
    findings, gaps = [], []
    for path, statements in consumers:
        if not statements:
            gaps.append({"path": str(path), "reason": "Empty or unreadable SQL syntax"})
        for index, statement in enumerate(statements, 1):
            location = {"path": str(path), "statement": index}
            try:
                lines = _reads(statement, change)
            except ValueError as exc:
                gaps.append({**location, "reason": str(exc)})
            else:
                findings.extend({**location, "line": line} for line in lines)
    return {"schema_version": "preview-1", "change": change, "findings": findings,
            "gaps": gaps, "coverage": "partial" if gaps else "supplied SQL only"}


def render(report):
    change = report["change"]
    target = ".".join([*change["table"], change["column"]])
    action = "drop" if change["replacement"] is None else f"rename to {change['replacement']}"
    lines = [f"{change['path']}:{change['line']}  {target}  (proposed {action})",
             f"Potential stale reads: {len(report['findings'])}"]
    if "comparison" in report:
        refs = report["comparison"]
        lines.insert(0, f"Merge base {refs['base']} -> head {refs['head']} (committed SQL only)")
    lines.extend(f"  {item['path']}:{item['line']}" for item in report["findings"])
    lines.extend(f"Gap: {item['path']}  {item['reason']}" for item in report["gaps"])
    lines.append(f"Coverage: {report['coverage']}. Advisory only. No runtime verification.")
    return "\n".join(lines)
