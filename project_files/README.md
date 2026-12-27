# Project files

This folder keeps supporting materials outside the runnable application:

- `tests/` is the automated test suite. From `application/`, run
  `python -m pytest -q`.
- `TEST_PLAN.md` is the manual acceptance checklist.
- `previous_demo_server/` is the preserved former demo server. Its historical
  SQLite databases remain on the original machine but are excluded from Git;
  use the fresh, reproducible server in the repository's top-level
  `demo_server/` folder for a shareable demo.

The root `README.md` and `DEMO_GUIDE.md` are kept at the repository root for
easy discovery on GitHub.
