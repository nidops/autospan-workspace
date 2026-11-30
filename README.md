# AutoSpan Workspace

Develop and run AutoSpan projects from a shared workspace. Define repositories
in a catalog, prepare isolated Python environments, and use a common set of
commands for tests, consoles, and reports across projects.

Workspace manages source revisions, environments, and command dispatch. AutoSpan
provides test execution, resource management, and evidence. Plugins supply the
drivers, protocols, and scenarios for each application domain.

AutoSpan is installed from PyPI; project plugins come from Git repositories.
No plugin is required or selected by default. Start with the
[new-user guide](docs/GETTING_STARTED.md) for the complete workflow.

Workspace targets Linux, Windows and macOS. It requires Python 3.11+, Git,
venv support and access to the selected repositories. The CI matrix covers
all three operating systems with Python 3.11 through 3.14.
The Python CLI is available on every platform; GNU Make provides optional shortcuts.
Hardware drivers and external tools have their own platform requirements.

## Quickstart

Clone the workspace, create a local catalog, and prepare the tools:

```sh
git clone https://github.com/nidops/autospan-workspace.git
cd autospan-workspace
cp repos.example.yaml repos.local.yaml
python3 scripts/ws.py tools
python3 scripts/ws.py plugins
```

On Windows, use `python` and your shell's copy command.

Choose a plugin from the catalog, or add your project's repository to
`repos.local.yaml` with `plugin: true`, its URL, revision, and Python distribution
name. Replace `PLUGIN_NAME` below with its catalog name:

```sh
python3 scripts/ws.py select --plugin PLUGIN_NAME
# If the project defines a bench profile, select it once instead:
# python3 scripts/ws.py select --plugin PLUGIN_NAME --profile PROFILE_NAME
python3 scripts/ws.py bootstrap
python3 scripts/ws.py doctor
python3 scripts/ws.py test -- -q
```

`select` stores the plugin and profile. Add `--config bench.local.yaml` to
bind a bench, or run `make select CONFIG=bench.local.yaml` to bind it to the
current selection. `bootstrap` prepares the plugin environment, including the
profile's separately packaged scenario projects. Routine `make hw-list`,
`make hw`, `make test` and `make console` reuse the saved context. For a one-run
override, pass `CONFIG=other.local.yaml` to the command you want to run.
Pinned plugin commands require clean checkouts at the prepared commits.
Bind `MODE=development` with `make select` to use live editable sources in
separate development environments without committing each test change.
Use Git to change the checked-out revisions.
Pip resolves Python dependencies from the plugin's package metadata. Catalog
`depends` entries select additional source repositories to include in that environment.

## Create a plugin

Use AutoSpan 1.0.0's `autospan new sample` to generate a runnable plugin.
The [starter walkthrough](docs/GETTING_STARTED.md#create-a-plugin) installs the
framework, commits the generated project and runs it through Workspace
without BLE. Workspace manages that source; AutoSpan supplies the scaffold.

## Tests, hardware and reports

A selected plugin supplies its own test paths and, optionally, a
`autospan-workspace.yaml` with console configuration and named profiles.
`make test` runs the checkout's configured software tests by default. A saved
or explicit bench config routes tests through AutoSpan to scenarios contributed
by installed plugins. `make console` starts the AutoSpan console. In editable
mode, bind a bench with `make select CONFIG=bench.local.yaml` or pass one on the
console command. The editable environment must contain AutoSpan.

Select and prepare a plugin-owned hardware profile once, with its private bench
configuration in `bench.local.yaml`:

```sh
make select PLUGIN=PLUGIN_NAME PROFILE=lab CONFIG=bench.local.yaml
make bootstrap
make doctor
make hw-list
make hw-list TEST=example_case
make hw
make hw TEST=example_case
```

If the profile already points to your bench file, omit `CONFIG=` during
selection. Hardware commands require a valid bench before executing tests.

`hw-list` only collects. `hw` forwards `--hardware` without imposing a marker filter;
explicitly selected ordinary scenarios are not silently excluded.
AutoSpan owns gates, resources, execution and evidence. These commands require
the scenario distributions to be installed and activated in the selected environment.
The profile's `scenario_packages` declares nested distributions such as `tests/`;
bootstrap installs them alongside the plugin in its managed environment. The
profile's `plugins` list enables the required AutoSpan entry points for tests and
the console. Select and bootstrap again when changing scenario package sets.
`TEST_PATH=` selects tests within those installed scenarios for hosted runs.
`TEST=` uses pytest `-k`; `PYTEST_ARGS=` forwards pytest options.

`make test` and `make hw` save each test session under `artifacts/runs/`
at the workspace root. Each run has a self-contained `report.html`, live
test output in `run.log` and a `run.json` record with the outcome and source
revisions. If a log write fails, `run.json` records the error in `log_error`.
Run directories use a compact UTC timestamp and random ID. To shorten paths on
Windows, set `AUTOSPAN_ARTIFACTS_ROOT` to an absolute path such as `C:\as-artifacts`.
Hosted runs keep finalized AutoSpan evidence alongside the HTML. Hardware
runs include the initial collection in `collection/` and its output in `run.log`.
`artifacts/sessions/` holds console evidence and session metadata; interactive
console execution continues from the selected project checkout. Workspace
passes an absolute evidence root, preserving project-relative resource paths.
`artifacts/runs/latest.txt` names the most recently published run, including
failed preflights. Hosted collection-only sessions store their evidence under
`artifacts/collections/` and preserve the latest execution report.
An explicit relative `REPORT=path/to/report.html` resolves from the executing
checkout. Use an absolute path under the workspace's `artifacts/` to keep a
plugin checkout clean. Keep the evidence directory with the HTML to preserve
artifact links.

See [plugin workflow](docs/PLUGIN_WORKFLOW.md) for the command interface,
[architecture](docs/ARCHITECTURE.md) for checkout behavior, and
[security reporting](SECURITY.md) for responsible vulnerability disclosure.

## Sources and environments

```text
repos/                      One Git checkout per catalog repository
.envs/<plugin>/              Installed plugin environments
.generated/plugins/         Active state and optional source snapshots
.tools/                     Workspace tooling
repos.local.yaml            Private repository catalog
*.local.yaml                Private bench configuration
```

In plugin mode, `bootstrap` and `sync` check out the configured revisions in
missing clones and verify existing clones are clean and at the requested commits.
Workspace builds pinned packages from clean copies of their recorded Git commits.
The environment keeps the installed project wheels under `wheels/`.
Use Git to update an existing clone, then rerun `bootstrap` or `sync`. `install`
uses the already prepared commits. `doctor` checks the source
commits and the environment together. Use separate workspaces when you need
different revisions of the same repo at the same time.

Use full commit hashes in the local catalog for repeatable source selection.
`make freeze` records source hashes and installed packages; it is an inventory,
not a portable dependency lock. Pip still resolves Python dependencies at installation.
To return to the same sources and inspect what was installed, see
[recording and repeating a run](docs/REPRODUCING_RUNS.md).
After upgrading from a release with managed worktrees, check out the desired
revisions in `repos/` and rerun `bootstrap`. Workspace leaves the old worktrees
on disk.

## Advanced editable development

Use the [advanced development guide](docs/ADVANCED_DEVELOPMENT.md) to install
from the same checkouts with local edits enabled.

## Example: BLE

BLE demonstrates the same catalog, environment and test commands used by other
AutoSpan plugins. Its device configuration and scenarios belong to the BLE repository.

To try the workspace with [AutoSpan BLE](https://github.com/nidops/autospan-ble/tree/master),
select its optional catalog entry using the `ble` alias. The example catalog tracks
`master`; use a full Git SHA when you need to keep the source revision fixed:

```sh
make select PLUGIN=ble
make bootstrap
make doctor
make test
make console CONSOLE_ARGS="--plain --exec 'ble status'"
```

This example runs the plugin's software suite and opens its simulated bench.
For device configuration and physical acceptance, follow the plugin's
[console guide](https://github.com/nidops/autospan-ble/blob/master/docs/CONSOLE.md)
and [bench guide](https://github.com/nidops/autospan-ble/blob/master/docs/BENCH_BRINGUP.md).
The BLE `lab` profile installs the separate `autospan-ble-acceptance` distribution
from `tests/`, providing the `ble-acceptance` plugin in Workspace's managed
environment. Configure `bench.local.yaml`, then
run `make select PLUGIN=ble PROFILE=lab`, `make bootstrap`, and `make hw-list`
without additional plugin-enable flags. `make hw-list` does not acquire hardware.
A normal BLE bootstrap without `lab` intentionally excludes `ble-acceptance`.
For editable development, `make preset PROFILE=ble`
loads the supplied BLE component selection after `make deselect`.

See [plugin configuration](docs/PLUGIN_WORKFLOW.md),
[architecture](docs/ARCHITECTURE.md), and [contributing](CONTRIBUTING.md).
