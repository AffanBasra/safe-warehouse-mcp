# Learning path

A plan to go from "Claude built this" to "I can defend every line in an FDE interview".
About 2 to 4 hours a week, alongside other study.

## Week 1: understand it
- [ ] Follow [CODE_TOUR.md](CODE_TOUR.md) end to end.
- [ ] Run the tests. Break one layer on purpose (comment out the `READ ONLY` line in `_configure`) and see which tests fail. Put it back.
- [ ] Connect Claude Desktop. Ask "Why did revenue drop in mid-October?" and read the audit log to see each query Claude ran.
- [ ] In Claude Code, run `/tour` and ask it anything you did not follow.

## Week 2: fix the bugs
- [ ] Issues 1, 2 and 3 in [KNOWN_ISSUES.md](KNOWN_ISSUES.md). Use `/fix-issue 1` etc. Write the failing test yourself before letting Claude Code fix it.
- [ ] Issue 9: run the Docker setup and fix it.

## Week 3: add a feature
- [ ] Feature 10 (`sample_rows`) or 11 (PII masking). Use `/add-tool`.
- [ ] Rerun `python scripts/build_context_graph.py` and see your new nodes in the graph.

## Week 4: make it demo-ready
- [ ] Feature 15: an eval set. This is the strongest FDE signal in the whole repo.
- [ ] Record a 2-minute video of the revenue question. Post it on X and pin the repo.

## Self-check questions

Answer these out loud without looking. If you can't, that's the part to reread.

**Safety**
1. Name the three safety layers. Which one is the real boundary, and why keep the other two?
2. Why does `"DELETE" in sql.upper()` fail as a safety check? Give two examples.
3. What is a data-modifying CTE, and which line of `validate_select` catches it?
4. Why is `query_to_xml` on the deny list when it looks harmless?
5. What does `SET LOCAL` do that `SET` does not, and why does it matter with a connection pool?

**MCP**
6. What is the difference between `list_tables` and `describe_table`, and why not merge them?
7. Where does Claude read a tool's description from in this codebase?
8. What happens if a tool raises `ValueError` instead of `ToolError`?
9. Why must nothing print to stdout?
10. What does `read_only_hint=True` change for the user?

**Data engineering**
11. Why fetch `limit + 1` rows?
12. What breaks when you page with `OFFSET` and no `ORDER BY`?
13. What does `EXPLAIN` give you that running the query does not? What does it not give you?
14. Why point this at a read replica in production?
15. A client's warehouse has 3,000 tables. What changes would you make?

**Interview curveball**
16. A client's security lead says "an LLM should never touch our database". Walk them through this design in 2 minutes.
