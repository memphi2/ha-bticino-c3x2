# Repository Guidelines

## Project structure

The Home Assistant integration lives in `custom_components/bticino_c3x2/`.
Keep the SSH transport and status contract in `api.py`, the device probe in
`native_agent/scripts/status.bash` (bundled into `device_agent/`), and setup
forms in `config_flow.py`. Update
`strings.json` and `translations/en.json` together when changing a form.
Keep device data outside this repository.
`docs/` holds public user and developer documentation only: no notes,
captures or excerpts of other software. The same holds for comments, tests,
release notes and commit messages: they say what our code does, never how
the manufacturer's software works inside, how that was found out, or values
of a real station (module ids, addresses, times).

Nothing foreign enters the repository: no firmware files or extracted
firmware content, no disassembly or decompiled code, no copied vendor
configuration, scripts or app code, no captures, logs or backups, and no
third-party source. Public tests use synthetic inputs and host executables
only. Keep only own code and the values it needs at run time. `tests/test_repo_gate.py` runs `scripts/check_repo.py` with
every suite; see `docs/legal.md`.

## Development commands

Use a virtual environment with the Python version required by the pinned Home
Assistant in `requirements-dev.txt`. Install dependencies with
`python -m pip install -r requirements-dev.txt`. Run `python -m pytest -q`
from the repository root; it runs on every core (`pytest.ini`), `-n 0` runs
in one process. Set `GST_SDK_CFLAGS` to the include flags of the GStreamer
1.20 and GLib 2.72 development headers (see `native_agent/README.md`);
without it three adapter tests skip. Without the host panel
(`make -C panel dev`, cache in `C3X2_PANEL_CACHE`) the native panel tests skip.
Build the installation archive with `bash scripts/release.sh`; see
`docs/dev/panel.md`.

## Style and tests

Use four spaces for Python indentation, snake_case for functions and modules,
and Home Assistant's async config-entry APIs. Use `ruff check .` for linting
and `ruff format --check .` for formatting. Name pytest files and cases
`test_*`. Test rejected inputs as well as successful status reads. Include a
disconnect and identity change when modifying transport or lifecycle behavior.
Report skipped checks alongside passes.

Reviews, fixes and tests cover what happens in normal operation: rings,
views, hanging up at the station or in Home Assistant, restarts, Wi-Fi
drops, updates, a renamed or replaced device. Do not report, fix or test
theoretical edge cases that need an attacker, hostile input, unrealistic
timing or a state nobody has observed.

## Commits and pull requests

Use a short imperative subject with a scope where helpful, for example
`test(agent): reject a foreign userspace`. Describe the observable change,
affected firmware versions and exact verification commands in the PR. Link
the issue when available. State what was tested.

## Device boundaries

Keep firmware images, private keys, passwords and device captures outside the
repository. Enable a capability only after identifying its C3X2 data source.
Keep physical door and light actions out of automated tests.
