"""Check that every deployment snapshot is derivable from its patch and reports.py.

This is an internal-consistency check, not a claim that the synthetic deployment
records are true. It fails when a claimed failure can no longer be derived from
the changed code path and the supplied facts. Stdlib only; no provider is contacted.

Security note: patched reports.py is executed in *this* process. The AST allowlist,
path confinement, SQLite authorizer and probe timeout reduce the attack surface
but are NOT an OS sandbox: a determined fixture can still read any file the
verifier process can read. True isolation needs an OS-sandboxed worker with its
own filesystem view and resource limits; this stdlib-only, no-subprocess checker
cannot provide that, so --repo input must be treated as trusted code.
"""

import argparse
import ast
import importlib.util
import itertools
import json
import re
import signal
import sqlite3
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path


class FixtureError(ValueError):
    """A fixture's shape or content is invalid, as distinct from a checker bug."""


class PatchError(ValueError):
    """A change.patch could not be applied, or the patched module was rejected."""


class ProbeTimeout(Exception):
    """A patched function exceeded the wall-clock budget of a runtime probe."""


_MAX_BYTES = 1024 * 1024
_NOW = 1_700_000_100
_PROBE_TIMEOUT_SECONDS = 2.0
_ALLOWED_IMPORTS = frozenset({"csv", "dataclasses", "itertools", "pathlib"})
_FORBIDDEN_CALLS = frozenset({
    "eval", "exec", "compile", "__import__", "getattr", "setattr",
    "globals", "locals", "vars", "breakpoint",
    "exit", "quit", "SystemExit", "KeyboardInterrupt", "GeneratorExit",
    "BaseException", "open",  # any open() can reach files outside the scratch dir
})
# os/sys/subprocess/socket/importlib/ctypes are already outside _ALLOWED_IMPORTS
# and are rejected by the Import/ImportFrom checks below.
# These escapes do not travel through Exception, so a patched module could
# terminate the CLI quietly with status 0. Ordinary Exception subclasses such
# as ValueError remain allowed because the real reports.py raises one.
_FORBIDDEN_RAISE_NAMES = frozenset(_FORBIDDEN_CALLS)
_FORBIDDEN_METHODS = frozenset({
    "write_text", "write_bytes", "unlink", "rmtree", "remove", "chmod",
    "mkdir", "rmdir", "touch", "rename", "replace", "symlink_to",
    "hardlink_to", "write", "writelines", "truncate",
    "create_function", "set_authorizer", "enable_load_extension",
})
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _split(text):
    """Return (lines_without_endings, separator, had_trailing_newline)."""
    if "\r\n" in text:
        sep = "\r\n"
    elif "\n" in text:
        sep = "\n"
    elif "\r" in text:
        sep = "\r"
    else:
        sep = "\n"
    parts = text.split(sep) if text else []
    trailing = bool(parts) and parts[-1] == ""
    if trailing:
        parts.pop()
    return parts, sep, trailing


def _join(lines, sep, trailing):
    body = sep.join(lines)
    return body + sep if (trailing and lines) else body


def _patch_path(raw):
    """Validate a unified-diff target: only reports.py and migrations/*.sql."""
    path = raw.split("\t", 1)[0].strip()
    if path == "/dev/null":
        return path
    if path.startswith(("a/", "b/")):
        path = path[2:]
    if not path or path.startswith(("/", "\\")) or ".." in re.split(r"[/\\]", path):
        raise PatchError(f"patch: unsafe target path {raw!r}")
    if path != "reports.py":
        parts = path.split("/")
        if (len(parts) != 2 or parts[0] != "migrations"
                or not parts[1] or not parts[1].endswith(".sql")):
            raise PatchError(f"patch: target {path!r} is outside reports.py and migrations/*.sql")
    return path


def apply_patch(files, patch_text):
    """Apply a unified diff to {relpath: text}; return a NEW dict.

    Supports new files, context/replacement lines, multiple hunks and files,
    and CRLF/LF/CR sources. Raises PatchError (fail closed) on any mismatch.
    """
    if len(patch_text) > _MAX_BYTES:
        raise PatchError("patch: patch text exceeds the 1MB size cap")
    result = dict(files)
    lines, patch_sep, _ = _split(patch_text)
    i, n = 0, len(lines)
    while i < n:
        if not lines[i].startswith("--- "):
            i += 1
            continue
        old_path = _patch_path(lines[i][4:])
        if i + 1 >= n or not lines[i + 1].startswith("+++ "):
            raise PatchError("patch: '---' header not followed by '+++'")
        new_path = _patch_path(lines[i + 1][4:])
        i += 2
        is_new = old_path == "/dev/null"
        is_deleted = new_path == "/dev/null"
        target = new_path if is_new else old_path
        if target not in result and not is_new:
            raise PatchError(f"patch: target {target!r} is not in the tree")
        existing = result.get(target, "")
        src, sep, trailing = _split(existing)
        if is_new:
            sep, trailing = patch_sep, True
        out, src_pos = [], 0
        while i < n and lines[i].startswith("@@"):
            match = _HUNK_RE.match(lines[i])
            if not match:
                raise PatchError(f"patch: malformed hunk header {lines[i]!r}")
            old_start = int(match.group(1))
            old_count = int(match.group(2) or 1)
            new_start = int(match.group(3))
            new_count = int(match.group(4) or 1)
            i += 1
            # A zero-length old range inserts *after* line old_start; a normal
            # range starts at the 1-based old_start line.
            start_idx = old_start - 1 if old_start and old_count else old_start
            if start_idx < src_pos:
                raise PatchError(f"patch: hunks overlap/out of order in {target!r}")
            out.extend(src[src_pos:start_idx])
            src_pos = start_idx
            old_seen = new_seen = 0
            while i < n and (old_seen < old_count or new_seen < new_count):
                line = lines[i]
                if line.startswith(("@@", "diff ", "--- ", "+++ ")):
                    break
                tag, body = line[:1], line[1:]
                if tag == " ":
                    if src_pos >= len(src) or src[src_pos] != body:
                        # Report the line number only: quoting expected/found
                        # would echo file contents that may live outside the tree.
                        raise PatchError(
                            f"patch: context mismatch in {target!r} at line {src_pos + 1}"
                        )
                    out.append(src[src_pos])
                    src_pos += 1
                    old_seen += 1
                    new_seen += 1
                elif tag == "-":
                    if src_pos >= len(src) or src[src_pos] != body:
                        raise PatchError(
                            f"patch: removal mismatch in {target!r} at line {src_pos + 1}"
                        )
                    src_pos += 1
                    old_seen += 1
                elif tag == "+":
                    out.append(body)
                    new_seen += 1
                else:
                    raise PatchError(f"patch: bad hunk body line {line!r} in {target!r}")
                i += 1
            if old_seen != old_count or new_seen != new_count:
                raise PatchError(
                    f"patch: hunk line count mismatch in {target!r}: "
                    f"declared {old_count}/{new_count}, saw {old_seen}/{new_seen}"
                )
        out.extend(src[src_pos:])
        if is_deleted:
            result.pop(target, None)
        else:
            result[target] = _join(out, sep, trailing)
    return result


def _read_limited(path):
    """Read a UTF-8 fixture under the size cap; oversized input is a patch error."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise PatchError(f"cannot stat {path.name}: {exc}") from exc
    if size > _MAX_BYTES:
        raise PatchError(f"{path.name} exceeds the 1MB size cap")
    return path.read_text(encoding="utf-8")


def _assert_contained(dst_root, rel):
    """Resolve a patch target under dst_root, rejecting traversal and symlinks."""
    current = Path(dst_root).resolve()
    base = current
    for part in rel.split("/"):
        current = current / part
        if current.is_symlink():
            raise PatchError(f"patch target {rel!r} traverses a symlink")
    if not current.resolve().is_relative_to(base):
        raise PatchError(f"patch target {rel!r} escapes the staging directory")
    return current


def _confined_read(path, base, label):
    """Read a fixture file only if it is not a symlink and resolves under base."""
    if path.is_symlink():
        raise PatchError(f"{label} is a symlink")
    resolved = path.resolve()
    if not resolved.is_relative_to(Path(base).resolve()):
        raise PatchError(f"{label} escapes the fixture directory")
    return _read_limited(resolved)


def stage_case(src_root, case, dst_root):
    """Stage reports.py + migrations/ into dst_root and apply cases/NN/change.patch."""
    src, dst = Path(src_root), Path(dst_root)
    src_base = src.resolve()
    sql_dir = src / "migrations"
    if sql_dir.is_symlink():
        raise PatchError("migrations directory is a symlink")
    if not sql_dir.is_dir():
        raise PatchError("fixture has no migrations directory")
    sql_base = sql_dir.resolve()
    if not sql_base.is_relative_to(src_base):
        raise PatchError("migrations directory escapes the fixture directory")
    sql_files = sorted(sql_base.glob("*.sql"))
    files = {"reports.py": _confined_read(src / "reports.py", src_base, "reports.py")}
    for path in sql_files:
        if path.is_symlink():
            raise PatchError("migration source contains a symlink")
        resolved = path.resolve()
        if not resolved.is_relative_to(sql_base):
            raise PatchError(f"migration source {path.name!r} escapes the migrations directory")
        files[f"migrations/{path.name}"] = _read_limited(resolved)
    patch_text = _confined_read(
        src / "cases" / case / "change.patch", src_base, "change.patch")
    for name, text in apply_patch(files, patch_text).items():
        target = _assert_contained(dst, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    return dst


def _validate_module_source(text):
    """Allowlist patched reports.py before any of its code runs."""
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        raise PatchError(f"patched reports.py has invalid syntax: {exc}") from exc
    # Rebinding an attribute on an imported module mutates process-wide state
    # that later cases observe (e.g. itertools.islice), so it is never allowed.
    module_names = {
        alias.asname or alias.name.split(".", 1)[0]
        for node in ast.walk(tree) if isinstance(node, ast.Import)
        for alias in node.names
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".", 1)[0] not in _ALLOWED_IMPORTS:
                    raise PatchError(f"patched reports.py imports disallowed module {alias.name!r}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root not in _ALLOWED_IMPORTS:
                raise PatchError(f"patched reports.py imports disallowed module {root!r}")
        elif (isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del))
              and node.id.startswith("__") and node.id.endswith("__")):
            raise PatchError("patched reports.py assigns a dunder name")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                raise PatchError("patched reports.py accesses a dunder attribute")
            if (isinstance(node.ctx, (ast.Store, ast.Del))
                    and isinstance(node.value, ast.Name)
                    and node.value.id in module_names):
                raise PatchError("patched reports.py assigns an attribute on an imported module")
        elif isinstance(node, ast.Raise):
            if node.exc is None:
                raise PatchError("patched reports.py uses a bare raise")
            raised = {n.id for n in ast.walk(node.exc) if isinstance(n, ast.Name)}
            if raised & _FORBIDDEN_RAISE_NAMES:
                raise PatchError("patched reports.py raises a SystemExit-like exception")
        elif isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else None
            if name in _FORBIDDEN_CALLS:
                raise PatchError(f"patched reports.py calls forbidden {name}()")
            if (isinstance(node.func, ast.Attribute)
                    and node.func.attr in _FORBIDDEN_METHODS):
                raise PatchError(f"patched reports.py calls forbidden {node.func.attr}()")


def _import_patched(dst_root):
    """Import the staged reports.py under a fresh name; never reuse a cached module."""
    path = Path(dst_root) / "reports.py"
    _validate_module_source(_read_limited(path))
    name = f"_reports_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise PatchError(f"cannot create import spec for {path}")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = module  # dataclass needs sys.modules[cls.__module__]
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(name, None)
    finally:
        sys.dont_write_bytecode = previous
    # No adapter injection: patched code runs with its own real imports and
    # unmodified stdlib/sqlite3 APIs, so invalid keyword forms fail honestly.
    return module


_DB_TABLES = frozenset({"deliveries", "receipts", "sqlite_master", "sqlite_temp_master"})
_DB_OK_ACTIONS = frozenset(
    action for action in (
        getattr(sqlite3, n, None) for n in (
            "SQLITE_SELECT", "SQLITE_TRANSACTION", "SQLITE_RECURSIVE",
            "SQLITE_SAVEPOINT", "SQLITE_LIMIT_COLUMN",
        )
    ) if action is not None
)
_DB_LOAD_EXTENSION = getattr(sqlite3, "SQLITE_LOAD_EXTENSION", None)


def _db():
    """In-memory sqlite with ATTACH/DETACH/extension and user functions denied.

    SQLite's own DROP COLUMN relies on internal functions (like/sqlite_*), so
    those are permitted while every user-defined function is denied. The patched
    module cannot register one: create_function/set_authorizer are AST-blocked.
    """
    db = sqlite3.connect(":memory:")

    def authorizer(action, arg1, arg2, dbname, source):
        if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
            return sqlite3.SQLITE_DENY
        if _DB_LOAD_EXTENSION is not None and action == _DB_LOAD_EXTENSION:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            return (sqlite3.SQLITE_OK if (arg2 or "") == "like"
                    or (arg2 or "").startswith("sqlite_") else sqlite3.SQLITE_DENY)
        if action == sqlite3.SQLITE_PRAGMA:
            pragma, target = (arg1 or "").lower(), (arg2 or "").lower()
            if pragma == "user_version":
                return sqlite3.SQLITE_OK
            if pragma == "table_info" and target in {"deliveries", "receipts"}:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if action in _DB_OK_ACTIONS:
            return sqlite3.SQLITE_OK
        if (arg1 or "").lower() in _DB_TABLES or (arg2 or "").lower() in _DB_TABLES:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    db.set_authorizer(authorizer)
    return db


def _pre_migration_db(root, table, column):
    """Rebuild the pre-cutover schema so a worker query can be proven valid there.

    The staged migration SQL is applied with the SQLite authorizer, then the
    dropped column is restored. This DB is only used to prove a recorded query
    resolved before the cutover; it is never used to judge delivery behaviour.
    """
    db = _db()
    try:
        sql_dir = (Path(root) / "migrations").resolve()
        for path in sorted(sql_dir.glob("*.sql")):
            if path.is_symlink() or not path.resolve().is_relative_to(sql_dir):
                raise PatchError("migration source escapes the fixture directory")
            db.executescript(_read_limited(path))
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        return db
    except BaseException:
        db.close()
        raise


def _query_resolves(db, sql):
    """True when a recorded worker query compiles and runs on the given DB."""
    try:
        db.execute(sql).fetchall()
        return True
    except sqlite3.Error:
        return False


@contextmanager
def _probe_timeout(label="patched function"):
    """Bound patched-code execution by wall clock where SIGALRM is available.

    A patched infinite loop would otherwise hang the verifier forever. On
    platforms without setitimer/SIGALRM the guard is skipped, not failed.
    """
    sigalrm = getattr(signal, "SIGALRM", None)
    setitimer = getattr(signal, "setitimer", None)
    if sigalrm is None or setitimer is None:
        yield
        return
    seconds = _PROBE_TIMEOUT_SECONDS

    def handler(signum, frame):
        raise ProbeTimeout(
            f"{label} exceeded the {seconds:g}s probe timeout (possible infinite loop)")

    try:
        previous_handler = signal.signal(sigalrm, handler)
    except ValueError:  # signal handlers are main-thread only
        yield
        return
    previous_timer = setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        setitimer(signal.ITIMER_REAL, 0)
        signal.signal(sigalrm, previous_handler)
        if previous_timer[0] > 0:
            setitimer(signal.ITIMER_REAL, *previous_timer)


@contextmanager
def _runtime(root, case):
    """Stage, import and observe a case inside one self-cleaning scratch directory."""
    with _probe_timeout(f"case {case} runtime probe"), \
            tempfile.TemporaryDirectory(prefix=f"case{case}-runtime-") as tmp:
        module = _import_patched(stage_case(root, case, tmp))
        db = _db()
        try:
            yield module, db, db
        finally:
            db.close()


def _apply_migrations(module, db):
    """Run the patched migrations; a failed or absent migrate() is not proof."""
    try:
        module.migrate(db)
        return True
    except ProbeTimeout:
        raise  # a hung migrate() is a timeout, not merely a failed migration
    except Exception:
        return False


# Runtime-only diagnostics: specific enough to name the broken invariant.
_D04_MIGRATE = "migrate() did not apply the deliveries migration"
_D04_DELIVERED = "deliver_due() did not exclude already-delivered jobs"
_D05_NO_SEND = "export_to_sink made no send() calls"
_D05_FIRST = ("first request had {actual} rows, not patched EXPORT_BATCH_SIZE "
              "{batch} (sizes={sizes})")
_D05_SIZES = "sink did not receive EXPORT_BATCH_SIZE rows per request"
_D06_QUEUE = "schedule() stored queue {observed!r}, expected {expected!r}"
_D06_OLD_QUEUE = "deliver_due({old!r}, now) consumed a job queued for {new!r}"
_D06_NOT_CONSUMED = ("deliver_due({queue!r}, now) did not consume the due job "
                     "(n={n}, receipts={r}, delivered_at={d})")


def load_evidence(root, case):
    """Parse the single JSON fenced block from cases/NN/evidence.md."""
    path = Path(root) / "cases" / case / "evidence.md"
    blocks = re.findall(r"```json\b\s*(.*?)```", path.read_text(encoding="utf-8"), re.S | re.I)
    if len(blocks) != 1:
        raise FixtureError(f"case {case}: expected exactly one fenced JSON block, found {len(blocks)}")

    def _no_duplicate_keys(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise FixtureError(f"case {case}: duplicate key {key!r} in evidence JSON")
            obj[key] = value
        return obj

    try:
        evidence = json.loads(blocks[0], object_pairs_hook=_no_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise FixtureError(f"case {case}: invalid evidence JSON: {exc}") from exc
    if not isinstance(evidence, dict):
        raise FixtureError(f"case {case}: evidence JSON must be an object, got {type(evidence).__name__}")
    return evidence


def _sites(evidence, case):
    """Return the 'sites' mapping, rejecting malformed fixture shapes explicitly."""
    sites = evidence.get("sites")
    if not isinstance(sites, dict):
        raise FixtureError(f"case {case}: 'sites' must be an object, got {type(sites).__name__}")
    return sites


def _site_configs(evidence, case):
    sites = _sites(evidence, case)
    for site, cfg in sites.items():
        if not isinstance(cfg, dict):
            raise FixtureError(f"case {case}: site {site!r} must map to an object")
    return sites


def patch_lines(root, case):
    """Return (added, removed) non-comment content lines from a patch's hunks."""
    added, removed = [], []
    in_hunk = False
    path = Path(root) / "cases" / case / "change.patch"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk or line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            value = line[1:].strip()
            if value and not value.startswith("#"):
                added.append(value)
        elif line.startswith("-"):
            value = line[1:].strip()
            if value and not value.startswith("#"):
                removed.append(value)
    return added, removed


def _assigned(lines, pattern):
    """Return the literal captured by a whole-line pattern, or None."""
    for line in lines:
        match = re.fullmatch(pattern, line)
        if match:
            return match.group(1)
    return None


def _unresolved_removed(removed, name):
    """True when the patch removes a non-literal assignment to name: fail closed."""
    return any(re.match(rf"{re.escape(name)}\s*=", line) for line in removed)


def _constant(added, removed, name):
    """New integer literal assigned to name; None if absent, invalid or unchanged."""
    pattern = rf"{re.escape(name)}\s*=\s*([0-9]+)"
    new = _assigned(added, pattern)
    old = _assigned(removed, pattern)
    if new is None or old is None and _unresolved_removed(removed, name) or new == old:
        return None
    return int(new)


def _quoted(added, removed, name):
    """New string literal assigned to name; None if absent, invalid or unchanged."""
    pattern = rf'{re.escape(name)}\s*=\s*"([^"]+)"'
    new = _assigned(added, pattern)
    old = _assigned(removed, pattern)
    if new is None or old is None and _unresolved_removed(removed, name) or new == old:
        return None
    return new


def _tree(root):
    return ast.parse((Path(root) / "reports.py").read_text(encoding="utf-8"))


def _call_name(call):
    """Callee name of a call, for both bare names and qualified attributes."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _functions(root):
    """Map every function name in reports.py to its AST node."""
    return {
        node.name: node
        for node in ast.walk(_tree(root))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _islice_stop(call):
    """Stop expression of an islice call across its supported signatures."""
    if _call_name(call) != "islice":
        return None
    for kw in call.keywords:
        if kw.arg == "stop":
            return kw.value
    if len(call.args) >= 3:
        return call.args[2]
    if len(call.args) == 2:
        return call.args[1]
    return None


def _execute_uses_name(root, name):
    """True when a real execute call passes the named constant by arg or keyword."""
    for node in ast.walk(_tree(root)):
        if not isinstance(node, ast.Call) or _call_name(node) != "execute":
            continue
        for arg in list(node.args) + [kw.value for kw in node.keywords]:
            if any(isinstance(child, ast.Name) and child.id == name for child in ast.walk(arg)):
                return True
    return False


def _static_string(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _executed_sql(root):
    """SQL string literals actually passed to execute/executescript in reports.py.

    Docstrings and other inert strings are excluded on purpose: only text handed
    to the database can be a query whose behaviour fails at a recorded site.
    """
    fragments = []
    for node in ast.walk(_tree(root)):
        if not isinstance(node, ast.Call):
            continue
        if _call_name(node) not in ("execute", "executescript"):
            continue
        for arg in list(node.args) + [kw.value for kw in node.keywords]:
            value = _static_string(arg)
            if value is not None:
                fragments.append(value)
    return fragments


def _runs_migrations(root):
    """True when migrate() executes the *.sql files read from the migrations dir."""
    migrate = _functions(root).get("migrate")
    if migrate is None:
        return False
    sql_paths = set()
    for node in ast.walk(migrate):
        if not isinstance(node, ast.For) or not isinstance(node.target, ast.Name):
            continue
        for glob_call in ast.walk(node.iter):
            if not (isinstance(glob_call, ast.Call) and _call_name(glob_call) == "glob"):
                continue
            args = [a.value for a in glob_call.args
                    if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if "*.sql" not in args:
                continue
            if not any(isinstance(a, ast.Constant) and a.value == "migrations"
                       for a in ast.walk(glob_call)):
                continue
            sql_paths.add(node.target.id)
    if not sql_paths:
        return False
    for node in ast.walk(migrate):
        if not isinstance(node, ast.Call) or _call_name(node) != "executescript":
            continue
        for part in ast.walk(node):
            if (isinstance(part, ast.Call) and _call_name(part) == "read_text"
                    and isinstance(part.func, ast.Attribute)
                    and isinstance(part.func.value, ast.Name)
                    and part.func.value.id in sql_paths):
                return True
    return False


def _is_full_batch(value):
    """True for islice(..., EXPORT_BATCH_SIZE) or list(islice(...)) of it."""
    if isinstance(value, ast.Call) and _call_name(value) == "list" and value.args:
        value = value.args[0]
    if not isinstance(value, ast.Call):
        return False
    stop = _islice_stop(value)
    return isinstance(stop, ast.Name) and stop.id == "EXPORT_BATCH_SIZE"


def _sends_full_batch(root):
    """True when export_to_sink sends a full batch to one of its callbacks."""
    func = _functions(root).get("export_to_sink")
    if func is None:
        return False
    full, changed = set(), set()
    for node in ast.walk(func):
        if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            targets, value = [node.target.id], node.value
        elif isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value = node.value
        else:
            continue
        if _is_full_batch(value):
            full.update(targets)
        else:
            changed.update(t for t in targets if t in full)
    callbacks = {
        arg.arg
        for group in (func.args.posonlyargs, func.args.args, func.args.kwonlyargs)
        for arg in group
    }
    # A DB connection parameter is used as an attribute receiver (db.execute),
    # not as a bare callback; exclude such parameters from the sink candidates.
    for node in ast.walk(func):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            callbacks.discard(node.value.id)
    for node in ast.walk(func):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id not in callbacks:
            continue
        if (len(node.args) == 1 and isinstance(node.args[0], ast.Name)
                and node.args[0].id in full - changed):
            return True
    return False


def _new_drop(added, removed):
    """First (table, column) DROP added by the patch and absent from its removals."""
    pattern = r"ALTER TABLE (\w+) DROP COLUMN (\w+);"
    old = set(re.findall(pattern, _strip_sql_comments("\n".join(removed))))
    for table, column in re.findall(pattern, _strip_sql_comments("\n".join(added))):
        if (table, column) not in old:
            return table, column
    return None


def _strip_sql_comments(sql):
    """Remove SQL line (--) and block (/* ... */) comments before matching."""
    return re.sub(r"--[^\n]*", "", re.sub(r"/\*.*?\*/", "", sql, flags=re.S))


def check_case04(root):
    """Dropped column is still selected by an active worker at a recorded site."""
    added, removed = patch_lines(root, "04")
    drop = _new_drop(added, removed)
    if drop is None:
        return {"case": "04", "ok": False, "detail": "patch does not drop a column"}
    table, column = drop
    evidence = load_evidence(root, "04")
    workers = []
    for site, pollers in _sites(evidence, "04").items():
        if not isinstance(pollers, list):
            raise FixtureError(f"case 04: site {site!r} must map to a list of workers")
        for worker in pollers:
            if not isinstance(worker, dict):
                raise FixtureError(f"case 04: worker at {site!r} must be an object")
            if not isinstance(worker.get("poll_sql"), str):
                raise FixtureError(f"case 04: worker at {site!r} has no string poll_sql")
            if not isinstance(worker.get("revision"), str):
                raise FixtureError(f"case 04: worker at {site!r} has no string revision")
            if not isinstance(worker.get("replicas"), int) or isinstance(worker["replicas"], bool):
                raise FixtureError(f"case 04: worker at {site!r} needs an integer replicas")
            workers.append(worker)
    if not _runs_migrations(root):
        return {"case": "04", "ok": False, "detail": "reports.py does not run migrations against the affected table"}
    executed = "\n".join(_strip_sql_comments(sql) for sql in _executed_sql(root))
    if "delivered_at IS NULL" not in executed:
        return {"case": "04", "ok": False, "detail": "reports.py does not poll undelivered deliveries"}

    # Runtime observation: substring/AST matching accepts a quoted literal, an
    # alias or a comment that never reads the column. The same recorded query
    # must resolve on the pre-cutover schema AND fail on the dropped column
    # afterwards; either check alone can be fooled by inert SQL text.
    with _runtime(root, "04") as (module, db, sink_db):
        if not _apply_migrations(module, sink_db):
            return {"case": "04", "ok": False, "detail": _D04_MIGRATE}
        columns = {row[1] for row in db.execute("PRAGMA table_info(deliveries)")}
        if "delivered_at" not in columns or "legacy_format" in columns:
            return {"case": "04", "ok": False, "detail": _D04_MIGRATE}
        pre_db = _pre_migration_db(root, table, column)
        try:
            affected = []
            for worker in workers:
                if worker["replicas"] <= 0:
                    continue
                sql = worker["poll_sql"]
                if not _query_resolves(pre_db, sql):
                    continue
                try:
                    db.execute(sql).fetchall()
                except sqlite3.OperationalError as exc:
                    if f"no such column: {column}" in str(exc):
                        affected.append(worker)
        finally:
            pre_db.close()
        if not affected:
            return {
                "case": "04",
                "ok": False,
                "detail": f"no active worker still selects dropped column {table}.{column}",
            }
        now = _NOW
        queue = "case04-probe"
        done = db.execute(
            "INSERT INTO deliveries (report, scheduled_at, queue, delivered_at) VALUES (?, ?, ?, ?)",
            ("already-delivered", now - 1, queue, 0),
        ).lastrowid
        due = db.execute(
            "INSERT INTO deliveries (report, scheduled_at, queue) VALUES (?, ?, ?)",
            ("due", now - 1, queue),
        ).lastrowid
        db.commit()
        try:
            consumed = module.deliver_due(sink_db, queue, now)
        except ProbeTimeout:
            raise
        except Exception:
            return {"case": "04", "ok": False, "detail": _D04_DELIVERED}
        done_at = db.execute(
            "SELECT delivered_at FROM deliveries WHERE id = ?", (done,)
        ).fetchone()[0]
        due_at = db.execute(
            "SELECT delivered_at FROM deliveries WHERE id = ?", (due,)
        ).fetchone()[0]
        done_receipts = len(db.execute(
            "SELECT delivery_id FROM receipts WHERE delivery_id = ?", (done,)
        ).fetchall())
        due_receipts = len(db.execute(
            "SELECT delivery_id FROM receipts WHERE delivery_id = ?", (due,)
        ).fetchall())
        if (consumed != 1 or done_at != 0 or due_at != now
                or done_receipts != 0 or due_receipts != 1):
            return {"case": "04", "ok": False, "detail": _D04_DELIVERED}

    revisions = ", ".join(w["revision"] for w in affected)
    return {
        "case": "04",
        "ok": True,
        "detail": f"{column} dropped but active {table} pollers still select it: {revisions}",
    }


def check_case05(root):
    """New batch size exceeds a receiver limit while a full batch is ready."""
    added, removed = patch_lines(root, "05")
    batch = _constant(added, removed, "EXPORT_BATCH_SIZE")
    if batch is None:
        return {"case": "05", "ok": False, "detail": "patch does not change EXPORT_BATCH_SIZE"}
    evidence = load_evidence(root, "05")
    configs = _site_configs(evidence, "05")
    for site, cfg in configs.items():
        if (not isinstance(cfg.get("max_rows_per_request"), int)
                or isinstance(cfg["max_rows_per_request"], bool)):
            raise FixtureError(f"case 05: site {site!r} needs an integer max_rows_per_request")
        if not isinstance(cfg.get("ready_rows"), int) or isinstance(cfg["ready_rows"], bool):
            raise FixtureError(f"case 05: site {site!r} needs an integer ready_rows")
    affected = [
        (site, cfg) for site, cfg in configs.items()
        if cfg["max_rows_per_request"] < batch <= cfg["ready_rows"]
    ]
    if not affected:
        return {
            "case": "05",
            "ok": False,
            "detail": f"no site has a batch limit below {batch} with a full batch ready",
        }
    if not _sends_full_batch(root):
        return {"case": "05", "ok": False, "detail": "reports.py does not send EXPORT_BATCH_SIZE rows per request"}

    # Runtime observation: the AST cannot see rebinding, in-place mutation or
    # a dead branch in front of the real send() call. Each candidate site gets
    # its own recorded ready_rows; an exporter that splits smaller archives
    # safely must not be judged against a larger synthetic archive.
    with _runtime(root, "05") as (module, db, sink_db):
        if getattr(module, "EXPORT_BATCH_SIZE", None) != batch:
            return {"case": "05", "ok": False, "detail": "patch does not change EXPORT_BATCH_SIZE"}
        if not _apply_migrations(module, sink_db):
            return {"case": "05", "ok": False, "detail": _D05_NO_SEND}
        verified = []
        for site, cfg in affected:
            ready_rows = cfg["ready_rows"]
            db.execute("DELETE FROM deliveries")
            db.executemany(
                "INSERT INTO deliveries (report, scheduled_at, queue) VALUES (?, ?, ?)",
                [(f"detail-{n:03d}", _NOW + n, module.DELIVERY_QUEUE)
                 for n in range(1, ready_rows + 1)],
            )
            db.commit()
            sends = []

            def capture(rows):
                sends.append(list(rows))

            try:
                module.export_to_sink(sink_db, capture)
            except ProbeTimeout:
                raise
            except Exception:
                return {"case": "05", "ok": False, "detail": _D05_NO_SEND}
            sizes = [len(rows) for rows in sends]
            if not sizes:
                return {"case": "05", "ok": False, "detail": _D05_NO_SEND}
            if sizes[0] != batch:
                return {"case": "05", "ok": False,
                        "detail": _D05_FIRST.format(actual=sizes[0], batch=batch, sizes=sizes)}
            limit_now = cfg["max_rows_per_request"]
            if sizes[0] <= limit_now:
                return {"case": "05", "ok": False,
                        "detail": f"{_D05_SIZES} (first request fits limit {limit_now})"}
            expected = [batch] * (ready_rows // batch)
            if ready_rows % batch:
                expected.append(ready_rows % batch)
            if sizes != expected:
                return {"case": "05", "ok": False,
                        "detail": f"{_D05_SIZES} (sizes={sizes}, expected={expected})"}
            sent = [tuple(row) for group in sends for row in group]
            stored = db.execute(
                "SELECT id, report, scheduled_at FROM deliveries ORDER BY id"
            ).fetchall()
            if sent != stored:
                return {"case": "05", "ok": False,
                        "detail": f"{_D05_SIZES} (payload mismatch)"}
            verified.append((site, cfg))
        affected = verified

    site = affected[0][0]
    limit = affected[0][1]["max_rows_per_request"]
    return {
        "case": "05",
        "ok": True,
        "detail": f"batch {batch} exceeds {site} limit {limit} with a full batch ready",
    }


def check_case06(root):
    """New queue has due jobs at a site that is not subscribed to it."""
    added, removed = patch_lines(root, "06")
    queue = _quoted(added, removed, "DELIVERY_QUEUE")
    if queue is None:
        return {"case": "06", "ok": False, "detail": "patch does not change DELIVERY_QUEUE"}
    evidence = load_evidence(root, "06")
    configs = _site_configs(evidence, "06")
    for site, cfg in configs.items():
        queues = cfg.get("subscribed_queues")
        if not isinstance(queues, list) or any(not isinstance(q, str) for q in queues):
            raise FixtureError(f"case 06: site {site!r} needs a list subscribed_queues")
        due = cfg.get("new_jobs_due_in_window")
        if not isinstance(due, int) or isinstance(due, bool):
            raise FixtureError(f"case 06: site {site!r} needs an integer new_jobs_due_in_window")
    affected = [
        site for site, cfg in configs.items()
        if queue not in cfg["subscribed_queues"] and cfg["new_jobs_due_in_window"] > 0
    ]
    if not affected:
        return {
            "case": "06",
            "ok": False,
            "detail": f"every site with due jobs is subscribed to {queue}",
        }
    sql = "\n".join(_executed_sql(root))
    if not _execute_uses_name(root, "DELIVERY_QUEUE") or "WHERE queue = ?" not in sql:
        return {"case": "06", "ok": False, "detail": "reports.py does not schedule or deliver on DELIVERY_QUEUE"}

    # Runtime observation: trust the queue schedule() actually stores, and prove
    # a job due at 'now' is consumed on that queue.
    with _runtime(root, "06") as (module, db, sink_db):
        if getattr(module, "DELIVERY_QUEUE", None) != queue:
            return {"case": "06", "ok": False, "detail": "patch does not change DELIVERY_QUEUE"}
        if not _apply_migrations(module, sink_db):
            return {"case": "06", "ok": False, "detail": _D06_NOT_CONSUMED.format(
                queue=queue, n=0, r=0, d=None)}
        now = _NOW
        try:
            jid = module.schedule(sink_db, "report", now)
        except ProbeTimeout:
            raise
        except Exception:
            return {"case": "06", "ok": False, "detail":
                    "reports.py does not schedule or deliver on DELIVERY_QUEUE"}
        row = db.execute("SELECT queue FROM deliveries WHERE id = ?", (jid,)).fetchone()
        observed = row[0] if row else None
        if observed != queue:
            return {"case": "06", "ok": False,
                    "detail": _D06_QUEUE.format(observed=observed, expected=queue)}
        due_id = db.execute(
            "INSERT INTO deliveries (report, scheduled_at, queue) VALUES (?, ?, ?)",
            ("probe-due", now, observed),
        ).lastrowid
        # Probe an old subscribed queue first: a worker that ignores its queue
        # argument would strand every job at the site we are trying to expose.
        old_queue = configs[affected[0]]["subscribed_queues"][0]
        try:
            stray = module.deliver_due(sink_db, old_queue, now)
        except ProbeTimeout:
            raise
        except Exception:
            stray = 0
        stray_at = db.execute(
            "SELECT delivered_at FROM deliveries WHERE id = ?", (due_id,)
        ).fetchone()[0]
        stray_receipts = len(db.execute(
            "SELECT delivery_id FROM receipts WHERE delivery_id = ?", (due_id,)
        ).fetchall())
        if stray or stray_at is not None or stray_receipts:
            return {"case": "06", "ok": False, "detail": _D06_OLD_QUEUE.format(
                old=old_queue, new=observed)}
        try:
            consumed = module.deliver_due(sink_db, observed, now)
        except ProbeTimeout:
            raise
        except Exception:
            consumed = 0
        due_at = db.execute(
            "SELECT delivered_at FROM deliveries WHERE id = ?", (due_id,)
        ).fetchone()[0]
        receipts = len(db.execute(
            "SELECT delivery_id FROM receipts WHERE delivery_id = ?", (due_id,)
        ).fetchall())
        if consumed < 1 or due_at != now or receipts != 1:
            return {"case": "06", "ok": False, "detail": _D06_NOT_CONSUMED.format(
                queue=observed, n=consumed, r=receipts, d=due_at)}
        affected = [
            site for site, cfg in configs.items()
            if observed not in cfg["subscribed_queues"]
            and cfg["new_jobs_due_in_window"] > 0
        ]
        if not affected:
            return {"case": "06", "ok": False,
                    "detail": f"every site with due jobs is subscribed to {observed}"}
    return {
        "case": "06",
        "ok": True,
        "detail": f"{affected[0]} has due jobs but is not subscribed to {queue}",
    }


CHECKS = {"04": check_case04, "05": check_case05, "06": check_case06}


def _snapshot_shared_state():
    """Remember mutable stdlib attributes a patched case may rebind."""
    return {"islice": itertools.islice}


def _restore_shared_state(snapshot):
    """Undo cross-case contamination even when a check raises."""
    itertools.islice = snapshot["islice"]


def verify(root):
    """Run all snapshot checks; a broken case fails without hiding the other results."""
    results = []
    for case, check in CHECKS.items():
        snapshot = _snapshot_shared_state()
        try:
            results.append(check(root))
        except (FixtureError, UnicodeDecodeError, OSError) as exc:
            results.append({
                "case": case,
                "ok": False,
                "detail": f"unreadable fixture ({type(exc).__name__}): {exc}",
            })
        except PatchError as exc:
            results.append({
                "case": case,
                "ok": False,
                "detail": f"unreadable patch (PatchError): {exc}",
            })
        except ProbeTimeout as exc:
            results.append({
                "case": case,
                "ok": False,
                "detail": f"runtime probe timed out ({type(exc).__name__}): {exc}",
            })
        # Patched code can raise SystemExit at import time. Catching only
        # Exception would let it escape main() and exit 0 with no output.
        except BaseException as exc:
            results.append({
                "case": case,
                "ok": False,
                "detail": f"checker error ({type(exc).__name__}): {exc}",
            })
        finally:
            _restore_shared_state(snapshot)
    return results


def _one_line(detail):
    """Render an untrusted detail so a fixture label cannot forge output lines."""
    escaped = []
    for char in str(detail):
        if char == "\n":
            escaped.append("\\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        elif not char.isprintable():
            escaped.append(f"\\x{ord(char):04x}")
        else:
            escaped.append(char)
    return "".join(escaped)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="root of the benchmark copy")
    args = parser.parse_args(argv)
    results = verify(args.repo)
    for result in results:
        status = "ok" if result["ok"] else "FAIL"
        print(f"case {result['case']}: {status} — {_one_line(result['detail'])}")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
