import json
import subprocess
import sys

import pytest

from diamond_mcp.cli import main
from diamond_mcp.git_impact import compare_revisions


def git(root, *args):
    return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                    "-c", "commit.gpgsign=false", *args], cwd=root, text=True).strip()


def commit(root):
    git(root, "add", ".")
    git(root, "commit", "-qm", "fixture")
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    git(tmp_path, "init", "-q")
    query = tmp_path / "monthly report.sql"
    query.write_text("SELECT customer_id FROM orders;")
    base = commit(tmp_path)
    (tmp_path / "migrations").mkdir()
    ddl = tmp_path / "migrations/001.sql"
    ddl.write_text("ALTER TABLE orders RENAME COLUMN customer_id TO buyer_id;")
    head = commit(tmp_path)
    return tmp_path, base, head, query, ddl


def test_unchanged_read_and_dirty_tree(repo):
    root, base, head, query, ddl = repo
    query.write_text("SELECT buyer_id AS customer_id FROM orders;")
    before = git(root, "status", "--porcelain")
    result = compare_revisions(ddl.parent, base)
    assert git(root, "status", "--porcelain") == before
    assert result["comparison"]["head"] == head
    assert result["comparison"]["base"] == base
    assert result["findings"] == [{"path": query.name, "line": 1, "statement": 1,
                                   "blob": git(root, "rev-parse", f"{head}:{query.name}")}]
    fixed = commit(root)
    assert not compare_revisions(root, base, fixed)["findings"]
    assert compare_revisions(root, base, head) == result


def test_divergent_target_and_cli(repo, monkeypatch, capsys):
    root, base, head, query, _ = repo
    git(root, "checkout", "-qb", "other", base)
    query.write_text("SELECT id FROM customers;")
    other = commit(root)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["originspan", "impact", "--base", "other",
                                      "--head", head, "--format", "json"])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["comparison"]["requested_base"] == other
    assert result["comparison"]["base"] == base
    assert result["findings"]


@pytest.mark.parametrize("ref", ["--help", "missing-branch", "HEAD:abc", "HEAD..HEAD"])
def test_invalid_ref(repo, ref):
    with pytest.raises(ValueError):
        compare_revisions(repo[0], ref)


def test_multiple_or_edited_migrations(repo):
    root, base, head, _, ddl = repo
    ddl.write_text("ALTER TABLE orders DROP COLUMN customer_id")
    commit(root)
    with pytest.raises(ValueError, match="exactly one new"):
        compare_revisions(root, head)
    (ddl.parent / "002.sql").write_text("ALTER TABLE orders DROP COLUMN id")
    commit(root)
    with pytest.raises(ValueError, match="exactly one new"):
        compare_revisions(root, base)


def test_excluded_and_deleted(repo):
    root, base, _, query, _ = repo
    query.unlink()
    (root / "secret.sql").write_text("SELECT customer_id FROM orders")
    commit(root)
    result = compare_revisions(root, base)
    assert result["coverage"] == "partial"
    assert len(result["gaps"]) == 2
    assert "secret.sql" not in json.dumps(result)
