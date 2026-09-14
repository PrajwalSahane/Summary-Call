# Engineering rules

Before changing code, answer: which user workflow or correctness requirement needs
this code, and what breaks if it is removed? Explain non-obvious decisions in the
change description; do not add a comment to every line.

- Search callers, routes, scripts, tests and external API contracts before deleting
  code. Delete unreachable implementations, unused state and unused dependencies.
- Prefer the standard library, then a library already installed, then a maintained
  stable dependency. A new dependency must replace meaningful code or solve a
  concrete requirement; record compatibility, license and bundle/runtime cost.
- Use committed lockfiles. Review changelogs and security advisories before
  upgrades. Avoid prereleases and untested major upgrades.
- Keep one implementation of each business rule. Extract by responsibility when
  it improves comprehension; avoid wrappers that only rename another function.
- Measure bundle bytes, query counts, payload size or representative timings before
  and after performance changes. Synthetic results are not production guarantees.
- Preserve firm/company authorization, decimal arithmetic, source evidence,
  audit events, optimistic revisions and posting idempotency. These safeguards
  are requirements, even when they add code.
- Never use production credentials or a live Tally company for automated tests.
  Database tests require an explicit disposable ACCOUNTING_TEST_DATABASE_URL.
- Run `uv run ruff check .`, `uv run pytest`, and the relevant frontend checks
  (`npm run lint`, `npm test`, `npm run build` in Frontend). Report any remaining
  failures accurately. Do not disable a rule simply to make a check green.
- Large refactors need small reviewable steps and behavior tests at module/API
  boundaries. Do not replace the architecture merely to reduce line count.

See Docs/CODE_QUALITY_PLAN.md for priorities and measured outcomes.
