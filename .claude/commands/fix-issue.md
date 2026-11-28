---
description: Fix one issue from docs/KNOWN_ISSUES.md, test first, with me in the loop
---
We are fixing issue #$ARGUMENTS from docs/KNOWN_ISSUES.md. I want to learn, so go step by step and stop where marked.

1. Read the issue and the code it points to. Explain the root cause in plain words.
2. Propose a failing test. Show it to me. STOP and wait for me to approve or write it myself.
3. Run the test and show it fails for the right reason.
4. Propose the smallest fix. Explain why, and any other option you rejected. STOP and wait.
5. Apply it. Run `ruff check . && ruff format . && pytest`. All tests must pass.
6. Run `python scripts/build_context_graph.py`.
7. Update docs/KNOWN_ISSUES.md: mark the issue fixed with a one-line note.
8. Suggest a commit message. Do not commit unless I say so.

Never weaken a safety layer to make a test pass.
