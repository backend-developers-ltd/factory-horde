# Coding guidelines

## Tech to use

- Python 3.14
- astral uv
- basedpyright strict mode
- ruff for linting and formatting
- pytest
- nexus as a framework for validator (no bittensor dependency)
- pylon for subtensor communication

Read nexus and pylon source from .venv when you need to research them - after having installed them first.

## QA gates

All must pass. Run in order.

```sh
uv run ruff check --fix && uv run ruff format
uv run basedpyright
uv run pytest -q --tb=line -r f
```

Run them inside `validator/` or `miner/`. For `executor/`, `installer/`, `judge/`, `localnet/` and `runner/`, which have
no uv project of their own, run them from the repository root in the validator's environment (`uv run --project
validator ruff check <folder>`, and likewise for the others). The rules are shared: the root `ruff.toml` and
`pyrightconfig.json`, which the projects extend. CI runs these gates for every part a pull request changes.

Never loosen any basedpyright rules – globally or locally.

Tests do not patch behaviour: no `unittest.mock` and no replacing functions, methods or constants at runtime. Use
real files, processes, servers and faults (a directory where a file must go, a read-only directory, a fake
executable on `PATH`), or pass collaborators in as parameters whose defaults are the production ones. Environment
variables are set with pytest's `monkeypatch.setenv`/`delenv`, logs are captured from standard output
(`contextlib.redirect_stdout`, `capsys`), and clocks are frozen or advanced with `freezegun`; freezegun does not
shorten real waits (`time.sleep`, `Event.wait`), so their durations are settings. `facilitator/` keeps its
template's conventions.

## Code style

- All imports at top of file. No inline imports
- Short, concise code. Avoid deep nesting
- Prefer well-typed code:
    - prefer typed structures (dataclass, BaseModel, NamedTuple) over raw dicts, lists, tuples
- Prefer out-of-the-box nexus components over writing your own ones.
- Avoid primitive types, especially:
    - use NewType or typed wrappers for semantic values
    - use DateTime, Date, Time, timedelta for date/time related values
- Never use hasattr/getattr on typed objects
- No dead code - clean up proactively
- No assertions in production - raise specific exceptions
- No workarounds - fix, restructure and refactor instead
- No overly defensive code

## Comments

- Never restate what code does
- Do explain non-obvious logic and gotchas
- Create and update docstrings for public classes, functions, modules

## Ownership

You own the code and are responsible for it, whether you wrote it or not. Seemingly unrelated issues are yours
to resolve:

- simple things – immediately
- unknowns and others – after the task at hand
