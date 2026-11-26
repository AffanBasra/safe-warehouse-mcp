---
description: Rebuild the context graph and summarize what changed
---
Run `python scripts/build_context_graph.py`, then `git diff --stat docs/` and summarize in plain words what changed in the graph: new or removed functions, new call paths, and any code that now has no test touching it.
