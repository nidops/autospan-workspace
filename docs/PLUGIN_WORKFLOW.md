# Plugin environments

Each selected plugin uses the Git checkouts under `repos/` and has its own
Python environment. Use the [editable development workflow](ADVANCED_DEVELOPMENT.md)
to develop with local edits in those checkouts.

## Ownership and source of truth

| Data | Owner |
| --- | --- |
| Git URL, requested revision, workspace path, repository dependencies | `repos.local.yaml` |
| Python package requirements | Plugin's `pyproject.toml` |
| Software test paths, hosted selectors, console benches, named profiles | Plugin's `autospan-workspace.yaml` |
| Selected plugin, profile and optional bench path | `.generated/active-plugin.json` (ignored) |
| Resolved Git commits and environment identity | `.generated/plugins/<plugin>/state.json` |
| Source code and Git history | `repos/<component>/` |
| Python packages for one plugin | `.envs/<plugin>/<environment>/` |
| Hardware permissions, runtime lifecycle and evidence | AutoSpan |

New environment directory names use `<fingerprint>-<suffix>`; existing names
without a suffix remain supported. The plugin state records the exact active path.

The example catalog lists optional repositories but does not select a plugin.
Pip resolves AutoSpan and any other runtime dependencies from selected packages.
Add catalog `depends` only for source repositories that should be checked out
alongside a plugin; Python dependencies remain package-owned.

Each catalog repository has one checkout under `repos/`. Use a separate
workspace when two plugin setups need different commits of a shared dependency
at the same time.

## Selection and preparation

`plugins` lists catalog entries named `autospan-*`, except `autospan` itself.
A catalog entry can override inference with `plugin: true` or `plugin: false`.
`select --plugin PLUGIN_NAME --profile PROFILE_NAME --config PATH` records the
local plugin, profile and bench path. Profile and config are optional. Use
`select --config PATH` to bind a bench to the current plugin and profile or to
the editable workspace if no plugin is selected. Reselecting the same plugin and
profile preserves the binding. Selecting a different plugin or profile, omitting
the previously saved profile during selection, or running `deselect` clears it.
Workspace validates profile names against the checked-out plugin metadata during
preparation.

Use `select --mode development` to run the selected plugin from editable
checkouts. The binding follows the plugin across profile changes. An explicit
command for another plugin uses pinned mode.

`bootstrap --plugin PLUGIN_NAME` prepares the selected project:

1. Validate the catalog and resolve the plugin plus its transitive `depends`.
2. Resolve the plugin's requested commit. Clone it if missing or verify the
   existing checkout is clean and at the resolved commit.
3. Read its optional `revisions` overrides for declared repository dependencies.
4. Resolve and verify the dependencies in the same way.
5. Validate the plugin metadata and Python package distributions and extras.
6. Create or reuse a plugin environment, run `pip check` and activate the
   prepared state after all checks pass.

If preparation fails, the previous plugin state stays selected. Already-fetched
Git objects and new clones may remain on disk. A workspace lock serializes
preparation operations.

Plugin `sync` repeats `bootstrap`. If an existing checkout is at the wrong
commit, use Git to move it to the configured revision, then rerun preparation.
`install --plugin` verifies and reuses the previously prepared repository revisions.
A fresh build may retrieve pinned Git submodules and Python dependencies.

`doctor --plugin` checks catalog selection, checkout origin, SHA, cleanliness,
environment identity, readiness, distribution presence and
`pip check`. It does not verify physical hardware availability.

## Plugin metadata

`autospan-workspace.yaml` is optional and lives **inside each plugin Git repo**.
The schema is intentionally small:

```yaml
schema: 1
tests: [tests]
console:
  config: benches/fake.yaml
profiles:
  fake:
    tests: [tests/unit]
    console: {config: benches/fake.yaml}
  lab:
    console: {config: benches/lab.yaml}
    hardware: true
    scenario_packages: [tests]
    plugins: [example, example-acceptance]
revisions:
  autospan: 0123456789abcdef0123456789abcdef01234567
```

Unknown fields, duplicate YAML keys, unsafe relative paths and malformed
profiles are rejected. For software runs, profile tests override the top-level
test paths. Test, hardware, and console commands first use an explicit
`--config PATH`, then the config bound to the matching selection, then the
applicable profile or plugin default. A relative path saved with `select` binds
to the first existing file in the workspace root or plugin checkout, in that
order. If the file does not exist yet, the saved path points to the workspace
root. A one-run override uses the same search order. An absolute path identifies a specific file.
In editable mode, relative paths resolve from the workspace root. Keep private
config files at the workspace root or in an ignored path within the checkout.
If metadata is absent, the catalog's `tests` paths and the conventional
plugin-local `autospan.fake.yaml` console fallback apply. For new plugins,
prefer explicit metadata or a `--config` override.

`revisions` can override the catalog Git ref for any repository listed in
the plugin's transitive `depends`, but cannot override the plugin's own ref or
introduce undeclared dependencies. The shared dependency checkout must match
the effective commit for the plugin being prepared.

`--hardware` is mandatory when testing a `hardware: true` profile; `make hw` and
`make hw-list` supply it. The console adds it for a selected hardware profile.
Hardware profiles run tests through AutoSpan with the effective bench
configuration. AutoSpan remains responsible for hardware authorization and
runtime safety.

Hosted runs collect scenarios contributed by installed plugins selected in the
bench configuration. A selected Workspace project, an installed AutoSpan entry
point and a plugin enabled by `autospan.plugins` are separate choices. Catalog
`depends` selects Git source dependencies at their declared revisions; package
requirements still belong in `pyproject.toml`.

A profile may declare `scenario_packages: [tests]` to install a separately
packaged scenario distribution from a subdirectory of the plugin checkout.
Workspace installs that distribution into the same managed environment and includes
its packaging metadata and identity in the environment fingerprint. Set
`plugins: [example, example-acceptance]` in the profile when both registered plugin
entry points must be enabled during hosted execution. The list represents the
complete enabled plugin set for that profile. Profile-specific dependencies are
prepared during `bootstrap`, not installed by `hw` or by hand. Switching profiles
that change the scenario package set requires selecting and bootstrapping again.

Top-level catalog and manifest test paths apply to software runs.
Explicit test paths, or a profile's `tests` entries in hosted mode, select within
the installed scenarios; AutoSpan validates these selectors and controls pytest's
collection boundaries.

## CLI contract

```text
python scripts/ws.py plugins
python scripts/ws.py select --plugin PLUGIN_NAME --profile PROFILE_NAME --config PATH
python scripts/ws.py select --config PATH
python scripts/ws.py deselect
python scripts/ws.py bootstrap --plugin PLUGIN_NAME
python scripts/ws.py install --plugin PLUGIN_NAME
python scripts/ws.py sync --plugin PLUGIN_NAME
python scripts/ws.py doctor --plugin PLUGIN_NAME
python scripts/ws.py status --plugin PLUGIN_NAME
python scripts/ws.py test --plugin PLUGIN_NAME -- -q
python scripts/ws.py console --plugin PLUGIN_NAME -- --plain
python scripts/ws.py exec --plugin PLUGIN_NAME -- autospan plugins
python scripts/ws.py freeze --plugin PLUGIN_NAME
```

Use `--profile NAME` only when the selected plugin declares that profile in
`autospan-workspace.yaml`.

The `Makefile` forwards `PLUGIN=`, `PROFILE=`, `CONFIG=`, `TEST_PATH=`,
`PYTEST_ARGS=`, `CONSOLE_ARGS=` and `COMMAND=` to the Python CLI. `TEST=` adds a
pytest `-k` filter. `make hw` collects the selected scenarios before enabling their
execution; `make hw-list` performs the same selection with `--collect-only`.
Both reuse a saved bench or the prepared profile's bench by default. Use
`CONFIG=PATH` to override the bench for one invocation. Hardware commands
require a valid bench and fail before execution if it is missing. `hw-list`
collects the same scenario selection as `hw`, without opening devices. A provided
`TEST=` selector also sees unmarked scenarios because no implicit `-m hardware`
filter is applied. Destructive/maintenance operations remain separately gated.
Hosted tests load fixtures from the installed scenario packages.
`--plugin` must
appear before any positional test path or the `--` separator.

`make test` and `make hw` write automatic reports to the workspace's
`artifacts/runs/`. A relative `REPORT=` destination resolves from the executing
checkout. Use an absolute path under the workspace's `artifacts/` for an
explicit report outside the checkout. Explicit hosted runs leave evidence under
`artifacts/evidence/` at the workspace root. `hw-list` writes its collection evidence
under `artifacts/collections/`. An automatic hardware run keeps preflight
evidence in its own `collection/` directory and both phases share `run.log`.
The HTML report links to the run record, log, and collection diagnostics.
A failed preflight records the collection exit code and stops execution.

## Execution boundaries

Pinned plugin commands require clean checkouts at the prepared commits. For uncommitted
edits, use the [editable development workflow](ADVANCED_DEVELOPMENT.md). While a
plugin run is active, keep the source checkouts at those commits.

Pip resolves transitive dependencies at installation. `freeze` records a package
inventory and the source commits. After upgrading from managed worktrees, rerun
`bootstrap` from the required checkouts under `repos/`. Workspace leaves existing
worktrees and environments on disk.

A workspace lock serializes preparation operations. Test executions are not
serialized across processes: run one physical owner per bench. Private bench
configuration stays outside tracked source.
