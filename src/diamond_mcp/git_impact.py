"""Read committed SQL blobs from a local repository without changing its checkout."""
import os
from pathlib import PurePosixPath
import subprocess

from .sources import accepted
from .sql_impact import _parse, compare_inputs


def _git(root, *args, data=b""):
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(["git", *args], cwd=root, input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env, timeout=30, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        raise ValueError("Git comparison failed. Check local revisions, Git and complete history.") from None


def _resolve(root, revision):
    if not revision or revision.startswith("-") or ":" in revision or ".." in revision:
        raise ValueError("Expected one commit, branch or tag")
    return _git(root, "rev-parse", "--verify", "--end-of-options",
                revision + "^{commit}").decode("ascii").strip()


def _tree(root, commit):
    entries = {}
    excluded = 0
    for row in _git(root, "ls-tree", "--full-tree", "-rlz", commit).split(b"\0"):
        if not row:
            continue
        meta, raw = row.split(b"\t", 1)
        if not raw.lower().endswith(b".sql"):
            continue
        mode, _, oid, size = meta.split()
        path = raw.decode("utf8", errors="replace")
        if (mode not in (b"100644", b"100755") or not path.isprintable()
                or path.encode() != raw or not accepted(path)):
            excluded += 1
            continue
        entries[path] = (oid, int(size))
    return entries, excluded


def _migration(path):
    return any(p.lower() in {"migration", "migrations"} for p in PurePosixPath(path).parts[:-1])


def _blobs(root, entries):
    if len(entries) > 5000 or sum(size for _, size in entries.values()) > 32 * 1024**2:
        raise ValueError("Preview limited to 5,000 SQL files and 32 MiB total")
    request = b"".join(oid + b"\n" for oid, _ in entries.values())
    output = _git(root, "cat-file", "--batch", data=request)
    offset = 0
    for path, (oid, size) in entries.items():
        header = oid + b" blob " + str(size).encode() + b"\n"
        if not output.startswith(header, offset):
            raise ValueError("Unexpected Git blob response")
        start = offset + len(header)
        offset = start + size + 1
        yield path, output[start:start + size]


def compare_revisions(root, base, head="HEAD"):
    target, tip = _resolve(root, base), _resolve(root, head)
    common = _git(root, "merge-base", "--all", target, tip).decode("ascii").split()
    if len(common) != 1:
        raise ValueError("Expected exactly one merge base")
    before, old_skips = _tree(root, common[0])
    after, skips = _tree(root, tip)
    changes = [p for p in before.keys() | after.keys()
               if _migration(p) and before.get(p) != after.get(p)]
    if len(changes) != 1 or changes[0] in before:
        raise ValueError("Expected exactly one new SQL migration under migration/ or migrations/ "
                         "and no edited or removed migrations")
    migration = changes[0]
    entries = {migration: after[migration]}
    entries.update((p, value) for p, value in after.items() if not _migration(p))
    blobs = _blobs(root, entries)
    _, ddl = next(blobs)
    report = compare_inputs(migration, _parse(ddl), ((p, _parse(data)) for p, data in blobs))
    report["comparison"] = {"base": common[0], "head": tip, "requested_base": target,
                            "consumer_files": len(entries) - 1,
                            "migration_blob": after[migration][0].decode()}
    for item in report["findings"]:
        item["blob"] = after[item["path"]][0].decode()
    if old_skips or skips:
        report["gaps"].append({"path": "(repository)", "reason":
                               f"Excluded SQL entries at base/head: {old_skips}/{skips}"})
    if len(entries) == 1:
        report["gaps"].append({"path": "(repository)", "reason": "No eligible SQL consumers"})
    report["coverage"] = "partial" if report["gaps"] else "committed SQL only"
    return report
