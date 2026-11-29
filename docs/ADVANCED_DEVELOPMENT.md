# Advanced editable development

Plugin runs require clean checkouts at prepared commits. Use the Kconfig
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
