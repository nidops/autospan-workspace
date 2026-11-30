"""Console shortcuts preserve AutoSpan options and the active interpreter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from aworkspace import catalog, cli, plugins


@pytest.mark.parametrize(
    ("arguments", "forwarded"),
    [
        (
            [
                "console",
                "--config",
                "bench config.local.yaml",
                "--",
                "--hardware",
                "--plain",
                "--exec",
                "ble status",
            ],
            [
                "--config",
                "bench config.local.yaml",
                "--hardware",
                "--plain",
                "--exec",
                "ble status",
            ],
        ),
    ],
)
def test_console_runs_autospan_as_an_active_environment_module(
    tmp_path, monkeypatch, arguments, forwarded
):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(
        cli.engine,
        "workspace_console",
        lambda root, config, args: calls.append((root, ["--config", config, *args])),
    )
    cli.main(arguments)
    assert calls == [(tmp_path, forwarded)]


def test_selection_mode_requires_existing_plugin(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli.main(["select", "--mode", "development"])
    assert exc.value.code == 1
    assert "Select a plugin" in capsys.readouterr().err


def test_global_console_without_config_fails_before_dispatch(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(cli.engine, "workspace_console", lambda *args: calls.append(args))
    with pytest.raises(SystemExit) as exc:
        cli.main(["console"])
    assert exc.value.code == 1
    assert not calls
    assert "No plugin selected: pass --config PATH" in capsys.readouterr().err


def test_cli_forwards_bench_config_in_editable_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(
        cli.engine, "run_tests", lambda *args, **kwargs: calls.append((args, kwargs))
    )
    cli.main(["test", "--config", "bench.local.yaml", "--", "--hardware", "-k", "gatt"])
    assert calls == [((tmp_path, [], ["--hardware", "-k", "gatt"]), {"config": "bench.local.yaml"})]


@pytest.mark.parametrize("command", ["test", "console"])
def test_cli_rejects_empty_explicit_bench(tmp_path, monkeypatch, capsys, command):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli.engine, "run_tests", lambda *a, **kw: pytest.fail("dispatched tests"))
    monkeypatch.setattr(
        cli.engine, "workspace_console", lambda *a, **kw: pytest.fail("dispatched console")
    )
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--config", "", "--", "--hardware"])
    assert exc.value.code == 1
    assert "Invalid bench configuration path" in capsys.readouterr().err


def test_cli_can_bind_a_bench_to_the_editable_workspace(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(cli.engine, "run_tests", lambda *a, **kw: calls.append(kw["config"]))
    monkeypatch.setattr(
        cli.engine, "workspace_console", lambda root, config, args: calls.append(config)
    )

    cli.main(["select", "--config", "saved bench.local.yaml"])
    cli.main(["test", "--", "--hardware", "--collect-only"])
    cli.main(["console", "--config", "override.local.yaml"])
    cli.main(["console"])
    saved = str(tmp_path / "saved bench.local.yaml")
    assert calls == [saved, "override.local.yaml", saved]

    cli.main(["deselect"])
    with pytest.raises(SystemExit) as exc:
        cli.main(["console"])
    assert exc.value.code == 1
    assert "No plugin selected: pass --config PATH" in capsys.readouterr().err


def test_bound_plugin_bench_keeps_the_same_file_when_other_paths_appear(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    (tmp_path / "repos.local.yaml").write_text(
        "schema: 1\nrepositories:\n"
        "  demo:\n"
        "    plugin: true\n"
        "    url: /tmp/demo\n"
        "    revision: main\n"
        "    path: nested/demo\n"
    )
    checkout = tmp_path / "repos/nested/demo"
    future_bench = checkout / "future.local.yaml"
    cli.main(["select", "--plugin", "demo", "--config", str(future_bench.relative_to(tmp_path))])
    assert plugins.selected_config(tmp_path, "demo") == str(future_bench)

    checkout.mkdir(parents=True)
    bench = checkout / "bench.local.yaml"
    bench.write_text("checkout bench\n")

    cli.main(["select", "--plugin", "demo", "--config", bench.name])
    binding = plugins.selected_config(tmp_path, "demo")
    assert binding == str(bench)
    (tmp_path / bench.name).write_text("workspace bench\n")
    cli.main(["select", "--plugin", "demo"])
    assert plugins.selected_config(tmp_path, "demo") == binding

    assert plugins.config_path(tmp_path, checkout, {}, {}, bench.name) == tmp_path / bench.name
    cli.main(["select", "--config", bench.name])
    assert plugins.selected_config(tmp_path, "demo") == str(tmp_path / bench.name)

    bench.unlink()
    with pytest.raises(catalog.WorkspaceError, match="Bench configuration missing"):
        plugins.config_path(tmp_path, checkout, {}, {}, binding)

    cli.main(["select", "--config", bench.name])
    assert plugins.selected_config(tmp_path, "demo") == str(tmp_path / bench.name)


def test_plugin_reselection_recovers_from_invalid_bench_binding(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    (tmp_path / "repos.local.yaml").write_text(
        "schema: 1\nrepositories:\n  demo: {plugin: true, url: /tmp/demo, revision: main}\n"
    )
    cli.main(["select", "--plugin", "demo", "--config", "bench.local.yaml"])
    state = tmp_path / ".generated/active-plugin.json"
    selection = json.loads(state.read_text())
    selection["config"] = 42
    state.write_text(json.dumps(selection))

    cli.main(["select", "--plugin", "demo"])
    assert plugins.selected_config(tmp_path, "demo") is None


def test_config_only_select_rejects_a_removed_plugin(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    catalog_file = tmp_path / "repos.local.yaml"
    catalog_text = (
        "schema: 1\nrepositories:\n  demo: {plugin: true, url: /tmp/demo, revision: main}\n"
    )
    catalog_file.write_text(catalog_text)
    cli.main(["select", "--plugin", "demo", "--config", "bench.local.yaml"])
    state = tmp_path / ".generated/active-plugin.json"
    before = state.read_bytes()

    catalog_file.write_text(catalog_text.replace("demo:", "other:"))
    with pytest.raises(SystemExit) as exc:
        cli.main(["select", "--config", "other.local.yaml"])
    assert exc.value.code == 1
    assert state.read_bytes() == before


@pytest.mark.skipif(
    os.name != "posix" or shutil.which("make") is None,
    reason="Makefile argument regression requires a POSIX shell and GNU Make",
)
def test_make_console_keeps_config_paths_and_command_arguments_intact(tmp_path):
    original = Path(__file__).resolve().parents[1]
    (tmp_path / "Makefile").write_bytes((original / "Makefile").read_bytes())
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ws.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "console",
            f"PYTHON={sys.executable}",
            "CONFIG=bench config.local.yaml",
            "CONSOLE_ARGS=--hardware --plain --exec 'ble status'",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert json.loads(result.stdout) == [
        "console",
        "--config",
        "bench config.local.yaml",
        "--",
        "--hardware",
        "--plain",
        "--exec",
        "ble status",
    ]


@pytest.mark.skipif(
    os.name != "posix" or shutil.which("make") is None,
    reason="Makefile argument regression requires a POSIX shell and GNU Make",
)
@pytest.mark.parametrize("target", ["hw", "hw-list"])
def test_make_hardware_keeps_filter_and_bench_arguments_intact(tmp_path, target):
    original = Path(__file__).resolve().parents[1]
    (tmp_path / "Makefile").write_bytes((original / "Makefile").read_bytes())
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ws.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    for override in (
        ["CONFIG=bench config.local.yaml"],
        ["CONFIG=bench config.local.yaml", "PLUGIN=ble"],
        ["PROFILE=lab"],
        ["PROFILE=lab", "PLUGIN=ble"],
        ["CONFIG=bench config.local.yaml", "PROFILE=lab", "PLUGIN=ble"],
    ):
        result = subprocess.run(
            [
                "make",
                "--no-print-directory",
                target,
                f"PYTHON={sys.executable}",
                "TEST=gatt and forward",
                "PYTEST_ARGS=-x",
                *override,
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        args = json.loads(result.stdout)
        assert args[:1] == ["test"]
        if "CONFIG=bench config.local.yaml" in override:
            assert args[args.index("--config") + 1] == "bench config.local.yaml"
        else:
            assert "--config" not in args
        if "PROFILE=lab" in override:
            assert args[args.index("--profile") + 1] == "lab"
        else:
            assert "--profile" not in args
        assert ("--plugin" in args) == ("PLUGIN=ble" in override)
        assert args[args.index("--") + 1 :] == [
            "--hardware",
            "-v",
            "-k",
            "gatt and forward",
            *(
                ["--collect-only"]
                if target == "hw-list"
                else [
                    "-p",
                    "metadata",
                    "-p",
                    "no:html",
                    "-p",
                    "pytest_html.plugin",
                    "--html=auto",
                    "--self-contained-html",
                ]
            ),
            "-x",
        ]


@pytest.mark.skipif(
    os.name != "posix" or shutil.which("make") is None,
    reason="GNU Make check requires POSIX",
)
@pytest.mark.parametrize("target", ["hw", "hw-list"])
def test_make_hardware_does_not_require_explicit_config_at_make_layer(tmp_path, target):
    original = Path(__file__).resolve().parents[1]
    (tmp_path / "Makefile").write_bytes((original / "Makefile").read_bytes())
    result = subprocess.run(
        ["make", "--no-print-directory", "-n", target],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0
    assert "--hardware" in result.stdout
    assert "-m hardware" not in result.stdout
