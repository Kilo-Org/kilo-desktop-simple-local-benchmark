---
description: Run the timed labels.py benchmark (takes no arguments; set a label first with bench.py label)
---
Fix labels() so blank or whitespace-only strings are dropped after
trimming. Preserve input order, duplicates, and the literal string
"0". Change only the function, not the assertions. Use no dependencies.
Run python labels.py and show me the diff.

!`python RUN-setup_bench.py-FIRST/.bench/bench.py start`
