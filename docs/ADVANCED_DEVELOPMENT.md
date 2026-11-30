# Advanced editable development

## Plugin development with live sources

Bind the execution mode once, alongside the selected plugin, profile and bench:

```sh
make select PLUGIN=ble MODE=development
make test TEST_PATH=tests/test_new_feature.py
make select PLUGIN=ble PROFILE=lab CONFIG=bench.local.yaml
make hw TEST=test_connection
make console
```

The first command to execute in development mode prepares a separate cached
editable environment from the existing sources under `repos/`. Python changes
and new tests are visible on the next run without committing, fetching or
bootstrapping. Changes to package metadata/extras can require a new environment.
The mode applies to test, hw, hw-list, console and exec. Bootstrap, install,
doctor and freeze operate on the pinned installation. Return with `make select MODE=pinned`.
Pinned runs continue to refuse dirty sources until developer edits are committed
or otherwise cleared. For CI select pinned mode explicitly.

Development run evidence records both the HEAD revision and whether each source
was dirty. A Git SHA does not reproduce uncommitted edits. Development artifacts
are diagnostics, not exact source snapshots.

## Global Kconfig development mode

Pinned plugin runs require clean checkouts at prepared commits. Use the Kconfig
workflow when actively editing packages in those same checkout directories.

```sh
make deselect
make menuconfig
make bootstrap
make doctor
make test
```

On Windows, or without GNU Make, use `python scripts/ws.py` followed by the
same command name. Run `python scripts/ws.py tools` before `menuconfig` to
install its dependencies. On Linux and macOS, use `python3` if needed.

Choose components and extras, then use `make bootstrap` to fetch and prepare
sources for a fresh selection. Bootstrap may change checkout HEADs and refuses
dirty checkouts.

For existing developer checkouts, use `make install` to prepare the environment
from current sources without fetching or moving HEADs. Editable installs can
observe uncommitted changes. Run `make install` again after changing package
metadata or checkout revisions.

Avoid `sync` during active development: it moves clean checkouts to configured
revisions and refuses dirty ones.

To return to plugin execution, use Git to put the checkouts at the configured
commits with a clean working tree. Then run `make select PLUGIN=NAME PROFILE=NAME`
and `make bootstrap`. If you need bench runs alongside active edits, use a
separate workspace for the bench.
