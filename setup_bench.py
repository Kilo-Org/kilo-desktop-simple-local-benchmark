"""One-time setup after cloning: check prerequisites and point the Kilo commands at this clone.

    python setup_bench.py

Kilo runs the `!` shell line in a command file from its own runtime folder, not
from your workspace, so the commands need the absolute path to .bench/bench.py.
This script writes that path into .kilo/command/run-test.md and test-results.md,
in a form every shell Kilo might use can run (no spaces, no quotes on Windows).
It then tells Git to ignore that local edit, so the diffs the model shows you
contain only its change to labels.py. Run it again if you move the folder.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BENCH = ROOT / ".bench" / "bench.py"
# Each command file and the fixed bench.py action it runs. Never put $ARGUMENTS here:
# Kilo would paste what the user typed straight into a shell line.
COMMANDS = {
    ROOT / ".kilo" / "command" / "run-test.md": "start",
    ROOT / ".kilo" / "command" / "test-results.md": "report",
}
# Matches the placeholder, a bare path, and the shlex-quoted path written on macOS/Linux
# (which may contain spaces), so running this script again still finds the line.
SHELL_LINE = re.compile(r"^!`python [^`\n]*?bench\.py'? [^`\n]*`[ \t]*$", re.MULTILINE)

problems = 0


def ok(msg: str) -> None:
    print(f"  OK    {msg}")


def warn(msg: str) -> None:
    print(f"  WARN  {msg}")


def fail(msg: str) -> None:
    global problems
    problems += 1
    print(f"  FAIL  {msg}")


def check_python() -> None:
    if sys.version_info < (3, 9):
        fail(f"Python {sys.version.split()[0]} is too old; the harness needs 3.9 or newer.")
    else:
        ok(f"Python {sys.version.split()[0]} ({sys.executable})")

    # The test prompt tells the model to run `python labels.py`, so `python` itself must work.
    found = shutil.which("python")
    if not found:
        fail("`python` is not on PATH. The model runs `python labels.py`, so put Python on PATH "
             "(on macOS/Linux, make `python` point at python3).")
        return
    try:
        out = subprocess.run(["python", "-c", "import sys; print(sys.version.split()[0])"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        fail(f"`python` on PATH ({found}) could not be run: {exc}")
        return
    if out.returncode != 0 or not out.stdout.strip():
        hint = (" This is the Microsoft Store placeholder; install Python and put it ahead of "
                "WindowsApps on PATH.") if "WindowsApps" in found else ""
        fail(f"`python` on PATH ({found}) doesn't run Python.{hint}")
    else:
        ok(f"`python` on PATH runs Python {out.stdout.strip()} ({found})")


def check_git() -> bool:
    if shutil.which("git"):
        ok("Git found")
        return True
    warn("Git not found; skipping the Git step.")
    return False


def shell_safe_path(path: Path) -> str | None:
    text = str(path)
    if os.name == "nt":
        if " " in text:
            import ctypes

            buf = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetShortPathNameW(text, buf, len(buf)):
                text = buf.value
        if " " in text:
            return None  # 8.3 short names are disabled on this drive
        return text.replace("\\", "/")
    return shlex.quote(text)


def write_commands() -> None:
    target = shell_safe_path(BENCH)
    if target is None:
        fail(f"The path {ROOT} contains spaces and Windows has no short name for it. "
             "Clone the repo into a folder without spaces, then run this again.")
        return
    for cmd, action in COMMANDS.items():
        name = cmd.relative_to(ROOT).as_posix()
        text = cmd.read_text(encoding="utf-8")
        new, count = SHELL_LINE.subn(lambda m: f"!`python {target} {action}`", text)
        if count != 1:
            fail(f"Couldn't find the bench.py line in {name}")
            continue
        if new != text:
            with cmd.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(new)
        ok(f"{name} -> python {target} ...")


def hide_local_edits() -> None:
    inside = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True)
    if inside.returncode != 0:
        return
    files = [c.relative_to(ROOT).as_posix() for c in COMMANDS]
    done = subprocess.run(["git", "-C", str(ROOT), "update-index", "--skip-worktree", *files],
                          capture_output=True, text=True)
    if done.returncode == 0:
        ok("Git will ignore the local path edit in the command files")
    else:
        warn(f"Couldn't hide the command-file edit from Git: {done.stderr.strip()}")


def main() -> None:
    print("Checking prerequisites")
    check_python()
    has_git = check_git()
    print("Pointing the Kilo commands at this folder")
    write_commands()
    if has_git and not problems:
        hide_local_edits()
    print()
    if problems:
        print(f"{problems} problem(s) found. Fix them and run `python setup_bench.py` again.")
        sys.exit(1)
    print("Ready. If you installed Python or changed PATH while Kilo Desktop was open, restart Kilo Desktop.")
    print("Then type /run-test in a new chat with your local model selected.")


if __name__ == "__main__":
    main()
