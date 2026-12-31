# kilo-desktop-simple-local-benchmark

A small, repeatable bake-off for local coding models in [Kilo Desktop](https://kilo.ai). Every run sends a model the same prompt to fix the same tiny bug. A separate timing script records how long it took to produce a correct fix. Kilo's permission settings keep the model's file tools out of that script and its results, but they aren't a sandbox (see [Keeping runs independent](#keeping-runs-independent)).

## Before you start

**This repo runs Python scripts on your computer, and your model will edit and run a file in the workspace.** `setup_bench.py` edits two Kilo command files, `/run-test` starts `.bench/bench.py` as a background process that runs each version of `labels.py` the model writes (after checking it uses only a small set of allowed Python), and the model edits `labels.py`, runs it with `python labels.py`, and may ask to run other commands. Look through the code first, and use a workspace that contains only this repo.

**`/run-test` starts a background Python script without asking for permission.** It keeps running until the model's fix passes, you start another run, or 10 minutes pass, even if you close Kilo. To end it sooner, run `python .bench/bench.py stop` in the workspace folder. `python .bench/bench.py status` shows whether it's running.

**Review each permission request before you approve it. Your review time counts toward the result.** The timer keeps running while Kilo waits for you, so a run's time includes how long you take to review and approve the model's actions.

**Results are shared with the selected model.** `/test-results` puts the results table into the chat, and Kilo sends the chat to whichever model is selected. If that is a cloud model, the results are sent to its provider.

## The test

`labels.py` has a bug and three inline assertions:

```python
def labels(values):
	return [v.strip() for v in values if v]
 
assert labels([" ok ", "", "  ", "0"]) == ["ok", "0"]
assert labels([]) == []
assert labels([" b ", " a ", " b "]) == ["b", "a", "b"]
```

`/run-test` sends the model this prompt:

```
Fix labels() so blank or whitespace-only strings are dropped after
trimming. Preserve input order, duplicates, and the literal string
"0". Change only the function, not the assertions. Use no dependencies.
Run python labels.py and show me the diff.
```

## Prerequisites

- **Kilo Desktop**, with at least one local model that supports tool calling.
- **Git** on your PATH. Kilo Desktop uses it to clone this repo.
- **Python 3.9 or newer, runnable as `python`**. The model runs `python labels.py`, and the harness uses only the standard library.
  - On Windows, make sure `python` isn't the Microsoft Store placeholder.
  - On Windows on Arm, Miniconda has a native ARM64 installer.
  - On macOS and Linux, make `python` point at `python3`.

Restart Kilo Desktop after installing Python or Git, or after changing PATH.

## Setup

1. In Kilo Desktop, choose **New workspace → Git URL** and enter:

   ```
   https://github.com/Kilo-Org/kilo-desktop-simple-local-benchmark.git
   ```

2. In a terminal in the new workspace folder, run:

   ```
   python setup_bench.py
   ```

   The script checks the prerequisites and writes this folder's path into the Kilo commands. Kilo runs a command's shell step from its own folder, not the workspace, so the commands need the full path. The script then tells Git to ignore that local edit. Run it again if you move the folder.

## Running the test

1. Start a **New session** in this workspace with **Use: Local repository**, not **New worktree**. The timer watches `labels.py` in this folder.
2. Select your local model.
3. Optionally, set a label for the setup in a terminal in the workspace folder:

   ```
   python .bench/bench.py label nemotron-3.5-bolt-q4
   ```

   The label applies to every run until you change it, so update it when you switch models. It can use letters, digits and `. _ : / -`, up to 64 characters.
4. Send `/run-test` on its own. Don't type anything after it: Kilo handles that text before the harness can check it.
5. Review each permission request before you approve it. Your review time counts toward the result.

Use a new session for every run. To see the results, open `.bench/results.csv` or send `/test-results`. `/test-results` shares the results with the selected model, which may be a cloud model.

## How it's scored

When you send `/run-test`, the harness restores a clean `labels.py`, notes the time, and starts a background watcher. The model sees only the prompt above. The watcher checks `labels.py` every time it changes. The run passes at the first version where:

- only `labels()` changed, so the assertions and everything else in the file are identical
- there are no imports
- `labels()` uses only the basic Python this fix needs: loops, conditions, comprehensions, and common string and list operations. Anything else, such as `open`, `exec`, `try`, f-strings or decorators, fails the version without the timing script running it. (The model can still run the file itself, so keep reviewing its permission requests.)
- the code in `labels.py` runs successfully with the original assertions
- some extra cases the prompt implies give the right answer: tabs and newlines count as whitespace, a padded `" 0 "` becomes `"0"`, duplicates and order are kept, spaces inside a label are left alone, and the input list isn't modified

A run that never passes is recorded as a failure after 10 minutes, when you run `python .bench/bench.py stop`, or when you start the next run. The watcher exits as soon as the run ends, for any of these reasons or a pass. Closing Kilo doesn't stop it.

Each run adds a row to `.bench/results.csv`:

| Column | Meaning |
|---|---|
| `run_id` | unique ID for the run |
| `started_at` | when you sent `/run-test` |
| `label` | the label set with `bench.py label` |
| `result` | `PASS` or `FAIL` |
| `wall_clock_s` | seconds from the prompt to the passing version on disk (for a failure, until the run ended), including time spent waiting for you to approve permission requests |
| `ended_by` | `passing patch`, `timeout`, `stopped`, or `superseded` |
| `versions_seen` | how many different versions of `labels.py` the model wrote |
| `last_failure` | why the last failing version failed |

`.bench/watcher.log` lists every version the model wrote and the result of each check.

## Keeping runs independent

- `.kilo/kilo.jsonc` turns off Kilo's past-chat search, so a model can't look up an earlier fix.
- The same file stops models reading or editing `.bench/`, where the extra checks and results live, and stops them reading this README, which describes the checks. A model could still open these files through a shell command, so check the transcript.

## Harness commands

Run these in the workspace folder:

| Command | What it does |
|---|---|
| `python .bench/bench.py label NAME` | sets the label for the next runs (`--clear` removes it) |
| `python .bench/bench.py status` | shows the run in progress |
| `python .bench/bench.py stop` | ends the current run as a failure |
| `python .bench/bench.py check` | checks the current `labels.py` once, without recording |
| `python .bench/bench.py report` | prints all recorded runs |

## Files

| Path | Purpose |
|---|---|
| `labels.py` | the failing test |
| `setup_bench.py` | one-time setup after cloning |
| `LICENSE` | BSD 3-Clause license |
| `.kilo/command/run-test.md` | `/run-test`: the timed prompt |
| `.kilo/command/test-results.md` | `/test-results`: the scoreboard |
| `.kilo/kilo.jsonc` | settings that keep runs independent |
| `.bench/bench.py` | the timer and checker |
| `.bench/labels.orig.py` | the clean copy restored before each run |

`.gitignore` excludes `.bench/results.csv`, so your results aren't committed to Git by default. This doesn't stop them being sent to the selected model: `/test-results` shares them in the chat. To publish your results, delete that line in your fork and commit the CSV.

## License

BSD 3-Clause. See [LICENSE](LICENSE). The code is provided "as is", without warranty of any kind.
