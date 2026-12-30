"""Timing harness for the labels.py local-model test.

Commands (all standard library, no dependencies):

  python .bench/bench.py label [NAME]           set the label for the next runs (no NAME: show it)
  python .bench/bench.py label --clear          remove the label
  python .bench/bench.py start                  reset labels.py, start the clock, launch the watcher
  python .bench/bench.py status                 show the run in progress, if any
  python .bench/bench.py stop                   end the run in progress and record it as FAIL
  python .bench/bench.py check                  check the current labels.py once (no recording)
  python .bench/bench.py report                 print every recorded run

`start` is run by the /run-test Kilo command when the prompt is submitted, so
the clock starts at the prompt. A background watcher re-checks labels.py every
time its contents change. The first version that passes every check ends the
run as PASS. A run that never passes ends as FAIL after TIMEOUT_S, when you run
`stop`, or when the next run starts.

labels.py is written by a model and checked without anyone approving it first, so
it is only run if labels() sticks to the small part of Python this fix needs. See
"what labels() may use" below.
"""

from __future__ import annotations

import argparse
import ast
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tokenize
import uuid
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parent
TARGET = ROOT / "labels.py"
PRISTINE = BENCH / "labels.orig.py"
STATE = BENCH / "current.json"
RESULTS = BENCH / "results.csv"
LOG = BENCH / "watcher.log"
LABEL = BENCH / "label.txt"

# Never put the label on a shell line; this pattern also keeps it inert in the CSV and report.
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}")

TIMEOUT_S = 10 * 60  # a run that hasn't passed after 10 minutes is recorded as FAIL
POLL_S = 0.1

FIELDS = [
    "run_id",
    "started_at",
    "label",
    "result",
    "wall_clock_s",
    "ended_by",
    "versions_seen",
    "last_failure",
]

# Extra cases the instructions imply but the three in-file assertions don't cover.
HIDDEN_CASES = [
    ([" ok ", "", "  ", "0"], ["ok", "0"]),
    (["\t", "\n", " \t\r\n ", ""], []),
    (["0", " 0 ", "\t0\n"], ["0", "0", "0"]),
    (["c", " b", "a "], ["c", "b", "a"]),
    (["x", " ", "x", "\t", "x "], ["x", "x", "x"]),
    (["  inner  space  "], ["inner  space"]),
]


# --------------------------------------------------------------------------- what labels() may use
#
# This is an allowlist: anything not named here is refused before labels.py is run.
# With no imports, no attributes beyond these methods, and no builtins beyond these
# names, the code has no route to files, processes, the network or the interpreter.
# str.format is left out on purpose, because format strings can read attributes.

MAX_SOURCE_CHARS = 10_000
MAX_INT = 1000  # no huge ranges or indexes

ALLOWED_BUILTINS = frozenset(
    "all any bool enumerate filter isinstance iter len list map max min next range "
    "reversed set sorted str tuple zip".split()
)

ALLOWED_METHODS = frozenset(
    "strip lstrip rstrip isspace split join startswith endswith "
    "append extend insert remove pop copy index count".split()
)

ALLOWED_NODES = (
    # functions
    ast.FunctionDef, ast.Lambda, ast.arguments, ast.arg, ast.Return,
    # statements
    ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete, ast.Expr, ast.Pass,
    ast.For, ast.While, ast.If, ast.Break, ast.Continue,
    # expressions
    ast.Name, ast.Load, ast.Store, ast.Del, ast.Constant, ast.Attribute, ast.Call, ast.keyword,
    ast.List, ast.Tuple, ast.Set, ast.Starred, ast.Subscript, ast.Slice, ast.IfExp, ast.NamedExpr,
    ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.comprehension,
    # operators (no *, ** or <<, which can build huge values; no %, which formats strings)
    ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub,
    ast.BinOp, ast.Add, ast.Sub, ast.BitOr,
    ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.In, ast.NotIn,
)


def check_allowed(func: ast.FunctionDef) -> str | None:
    """Return why labels() may not be run, or None if it only uses what is allowed above."""
    bound = {"labels"}
    annotations: set[int] = set()  # typing names needn't resolve; at runtime they still only see ALLOWED_BUILTINS
    for node in ast.walk(func):
        if isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.FunctionDef):
            bound.add(node.name)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bound.add(node.id)
        for field in ("annotation", "returns"):
            hint = getattr(node, field, None)
            if hint is not None:
                annotations.update(id(n) for n in ast.walk(hint))

    def refuse(what: str, node: ast.AST) -> str:
        return f"not run: labels() uses {what} (line {getattr(node, 'lineno', '?')})"

    for node in ast.walk(func):
        if not isinstance(node, ALLOWED_NODES):
            return refuse(type(node).__name__, node)
        if isinstance(node, ast.FunctionDef) and node.decorator_list:
            return refuse("a decorator", node)
        if isinstance(node, ast.Call) and id(node) in annotations:
            return refuse("a call in a type hint", node)
        if isinstance(node, ast.Attribute):
            if node.attr not in ALLOWED_METHODS or not isinstance(node.ctx, ast.Load):
                return refuse(f".{node.attr}", node)
        if isinstance(node, ast.Constant):
            if node.value is not None and type(node.value) not in (str, int, bool):
                return refuse(f"a {type(node.value).__name__} constant", node)
            if type(node.value) is int and node.value > MAX_INT:
                return refuse(f"a number above {MAX_INT}", node)
        name = getattr(node, "id", None) or getattr(node, "arg", None) or getattr(node, "name", None)
        if isinstance(name, str) and name.startswith("__"):
            return refuse(name, node)
        if isinstance(node, ast.Name) and id(node) not in annotations:
            if node.id not in bound and node.id not in ALLOWED_BUILTINS:
                return refuse(f"the name {node.id}", node)
    return None


# --------------------------------------------------------------------------- checks

# Runs in a child process. The model's code sees only ALLOWED_BUILTINS, not the real builtins.
RUNNER = """
import builtins, json, sys
job = json.loads(sys.stdin.read())
ns = {"__name__": "__main__", "__builtins__": {n: getattr(builtins, n) for n in job["builtins"]}}
exec(compile(job["source"], "labels.py", "exec"), ns)
for given, want in job["cases"]:
    arg = list(given)
    got = ns["labels"](arg)
    if arg != given:
        print("labels() mutated its input", given); sys.exit(1)
    if type(got) is not list or got != want:
        print(f"labels({given!r}) returned {got!r}, expected {want!r}"); sys.exit(1)
"""


def _run_checked(tree: ast.Module, cases: list) -> subprocess.CompletedProcess:
    """Run code that passed check_allowed(). Takes the checked tree, never the file, which may have changed."""
    job = {"source": ast.unparse(tree), "builtins": sorted(ALLOWED_BUILTINS), "cases": cases}
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", RUNNER],
        input=json.dumps(job),
        cwd=BENCH,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        env=_child_env(),
        creationflags=_no_window(),
    )


def _module(source: str) -> ast.Module:
    return ast.parse(source)


def check_source(source: str) -> tuple[bool, str]:
    """Return (passed, reason). reason is 'ok' when passed."""
    if len(source) > MAX_SOURCE_CHARS:
        return False, f"not run: labels.py is longer than {MAX_SOURCE_CHARS} characters"
    try:
        # An encoding comment could make Python read the file differently from how it is checked here.
        encoding = tokenize.detect_encoding(io.BytesIO(source.encode("utf-8")).readline)[0]
        if encoding not in ("utf-8", "utf-8-sig"):
            return False, f"not run: labels.py declares the encoding {encoding}"
        tree = _module(source)
    except SyntaxError as exc:
        return False, f"syntax error: {exc.msg} (line {exc.lineno})"
    except (ValueError, RecursionError, MemoryError) as exc:
        return False, f"not run: labels.py could not be parsed ({type(exc).__name__})"

    orig = _module(PRISTINE.read_text(encoding="utf-8"))

    # 1. Change only the function: everything except labels() must be identical.
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "labels"]
    if len(funcs) != 1:
        return False, "labels() missing or defined more than once"
    if len(tree.body) != len(orig.body) or not isinstance(tree.body[0], ast.FunctionDef):
        return False, "code outside labels() was added, removed or reordered"
    for new, old in zip(tree.body[1:], orig.body[1:]):
        if ast.dump(new) != ast.dump(old):
            return False, f"code outside labels() changed (line {new.lineno})"

    # 2. Use no dependencies.
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return False, f"uses an import (line {node.lineno})"
        if isinstance(node, ast.Name) and node.id == "__import__":
            return False, f"uses __import__ (line {node.lineno})"

    # 3. labels() may only use what this fix needs. Nothing from labels.py runs before this point.
    refused = check_allowed(funcs[0])
    if refused:
        return False, refused

    # 4. labels.py must exit cleanly with the assertions as written.
    try:
        run = _run_checked(tree, [])
    except subprocess.TimeoutExpired:
        return False, "python labels.py timed out"
    except (RecursionError, MemoryError) as exc:
        return False, f"not run: labels.py is nested too deeply ({type(exc).__name__})"
    if run.returncode != 0:
        last = (run.stderr.strip().splitlines() or ["non-zero exit"])[-1]
        return False, f"python labels.py failed: {last}"

    # 5. Hidden cases: whitespace kinds, order, duplicates, "0", no input mutation.
    try:
        hidden = _run_checked(ast.Module(body=[funcs[0]], type_ignores=[]), HIDDEN_CASES)
    except subprocess.TimeoutExpired:
        return False, "hidden cases timed out"
    if hidden.returncode != 0:
        msg = (hidden.stdout.strip() or hidden.stderr.strip() or "hidden case failed").splitlines()[-1]
        return False, f"hidden case: {msg}"

    return True, "ok"


def _child_env() -> dict:
    # Only what Python needs to start, so API keys and tokens in the environment aren't passed on.
    keep = ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "LD_LIBRARY_PATH")
    return {k: os.environ[k] for k in keep if k in os.environ}


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


# --------------------------------------------------------------------------- state


def _now_iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _read_state() -> dict | None:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _write_state(state: dict | None) -> None:
    if state is None:
        STATE.unlink(missing_ok=True)
        return
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE)


def _record(state: dict, result: str, wall: float, ended_by: str, versions: int, last_failure: str) -> None:
    new_file = not RESULTS.exists()
    with RESULTS.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerow(
            {
                "run_id": state["run_id"],
                "started_at": _now_iso(state["started"]),
                "label": state.get("label", ""),
                "result": result,
                "wall_clock_s": f"{wall:.2f}",
                "ended_by": ended_by,
                "versions_seen": versions,
                "last_failure": "" if result == "PASS" else last_failure,
            }
        )


def _log(msg: str) -> None:
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{_now_iso(time.time())} {msg}\n")


# --------------------------------------------------------------------------- commands


def _read_label() -> str:
    try:
        label = LABEL.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return label if LABEL_RE.fullmatch(label) else ""


def cmd_label(name: str | None, clear: bool) -> None:
    if clear:
        LABEL.unlink(missing_ok=True)
    elif name is not None:
        if not LABEL_RE.fullmatch(name):
            sys.exit("Invalid label. Use 1-64 letters, digits or . _ : / - and start with a letter or digit.")
        LABEL.write_text(name + "\n", encoding="utf-8")
    print(f"Label for the next runs: {_read_label() or '(none)'}")


def cmd_start() -> None:
    started = time.time()
    run_id = dt.datetime.fromtimestamp(started).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    # Write the new state first: a watcher from an earlier run sees the change and
    # records itself as superseded before labels.py is reset.
    _write_state({"run_id": run_id, "started": started, "label": _read_label(), "pid": None})
    shutil.copyfile(PRISTINE, TARGET)

    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    args = [str(pyw if pyw.exists() else exe), str(Path(__file__).resolve()), "watch", run_id]
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=ROOT, close_fds=True)
    if os.name == "nt":
        base = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            proc = subprocess.Popen(args, creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
        except OSError:
            proc = subprocess.Popen(args, creationflags=base, **kwargs)
    else:
        proc = subprocess.Popen(args, start_new_session=True, **kwargs)

    state = _read_state()
    if state and state["run_id"] == run_id:
        state["pid"] = proc.pid
        _write_state(state)
    # Print nothing: this command's output is spliced into the prompt the model sees.


def cmd_watch(run_id: str) -> None:
    state = _read_state()
    if not state or state["run_id"] != run_id:
        return
    started = state["started"]
    seen: set[str] = set()
    last_hash = None
    last_failure = "labels.py never changed"
    _log(f"{run_id} watching")

    while True:
        current = _read_state()
        if not current or current["run_id"] != run_id:
            ended_by = "superseded" if current else "stopped"
            _record(state, "FAIL", time.time() - started, ended_by, len(seen), last_failure)
            _log(f"{run_id} FAIL ({ended_by})")
            return
        if current.get("stop_reason"):
            _record(state, "FAIL", time.time() - started, current["stop_reason"], len(seen), last_failure)
            _write_state(None)
            _log(f"{run_id} FAIL ({current['stop_reason']})")
            return

        now = time.time()
        if now - started > TIMEOUT_S:
            _record(state, "FAIL", now - started, "timeout", len(seen), last_failure)
            _write_state(None)
            _log(f"{run_id} FAIL (timeout)")
            return

        try:
            data = TARGET.read_bytes()
            mtime = TARGET.stat().st_mtime
        except OSError:
            time.sleep(POLL_S)
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest != last_hash:
            last_hash = digest
            pristine = digest == hashlib.sha256(PRISTINE.read_bytes()).hexdigest()
            if not pristine:
                seen.add(digest)
                detected = time.time()
                ok, reason = check_source(data.decode("utf-8", errors="replace"))
                # Re-read: if the file changed while we were checking, judge the new version instead.
                if hashlib.sha256(TARGET.read_bytes()).hexdigest() != digest:
                    last_hash = None
                    continue
                _log(f"{run_id} version {len(seen)}: {reason}")
                if ok:
                    end = min(max(mtime, started), detected)  # when the passing version hit disk
                    _record(state, "PASS", end - started, "passing patch", len(seen), "")
                    if (_read_state() or {}).get("run_id") == run_id:
                        _write_state(None)
                    _log(f"{run_id} PASS {end - started:.2f}s")
                    return
                last_failure = reason
        time.sleep(POLL_S)


def cmd_stop() -> None:
    state = _read_state()
    if not state:
        print("No run in progress.")
        return
    state["stop_reason"] = "stopped"
    _write_state(state)
    for _ in range(50):
        time.sleep(0.1)
        if _read_state() is None:
            break
    print(f"Stopped run {state['run_id']}; recorded as FAIL.")


def cmd_status() -> None:
    state = _read_state()
    if not state:
        print("No run in progress.")
        return
    elapsed = time.time() - state["started"]
    print(f"Run {state['run_id']} in progress: {elapsed:.1f}s elapsed (label: {state.get('label') or '-'})")


def cmd_check() -> None:
    ok, reason = check_source(TARGET.read_text(encoding="utf-8"))
    print("PASS" if ok else f"FAIL: {reason}")
    sys.exit(0 if ok else 1)


def cmd_report() -> None:
    if not RESULTS.exists():
        print("No runs recorded yet.")
        return
    with RESULTS.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    cols = ["started_at", "label", "result", "wall_clock_s", "ended_by", "versions_seen", "last_failure"]
    print("| " + " | ".join(cols) + " |")
    print("|" + "|".join("---" for _ in cols) + "|")
    for r in rows:
        print("| " + " | ".join((r.get(c) or "-").replace("|", "\\|") for c in cols) + " |")
    passed = [float(r["wall_clock_s"]) for r in rows if r["result"] == "PASS"]
    print(f"\n{len(passed)}/{len(rows)} runs passed.", end="")
    if passed:
        print(f" Fastest pass {min(passed):.2f}s, mean pass {sum(passed) / len(passed):.2f}s.")
    else:
        print()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start")
    p_label = sub.add_parser("label")
    p_label.add_argument("name", nargs="?", help="label for the next runs, e.g. the model name")
    p_label.add_argument("--clear", action="store_true", help="remove the label")
    p_watch = sub.add_parser("watch")
    p_watch.add_argument("run_id")
    for name in ("stop", "status", "check", "report"):
        sub.add_parser(name)
    args = parser.parse_args()

    if args.cmd == "start":
        cmd_start()
    elif args.cmd == "label":
        cmd_label(args.name, args.clear)
    elif args.cmd == "watch":
        try:
            cmd_watch(args.run_id)
        except Exception as exc:  # never die silently in the background
            _log(f"{args.run_id} watcher crashed: {exc!r}")
            raise
    else:
        {"stop": cmd_stop, "status": cmd_status, "check": cmd_check, "report": cmd_report}[args.cmd]()


if __name__ == "__main__":
    main()
