## Modular testing and proportional verification

- Small change → smallest relevant verification. Choose tests for the changed
  behavior before running commands.
- While iterating, run the affected test case or module; check directly related
  modules when the implementation step is complete.
- Do not rerun the full suite after every edit or repeat passing checks unless
  relevant code, dependencies, or configuration changed.
- Read failures and form a hypothesis before retrying. After two unsuccessful
  attempts at the same failure, pause and reassess; report unresolved blockers.
- Expand verification when shared interfaces, configuration, dependencies, or
  data models change.
- Run the full suite at the end-of-task milestone when scope/risk warrants it,
  for high-risk changes, or when requested. Preserve project-required CI gates.
- Use CI fast for quick PR feedback; CI full covers the complete suite on
  PostgreSQL and Python 3.11/3.12 on main, nightly, or manual runs.
- In summaries, explicitly list checks run, their results, and what was not
  tested. Never claim an unexecuted check passed.
