"""Offline integration checks for plugin checkout and environment preparation."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from aworkspace import catalog, cli, engine, plugins


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def origin(root: Path, name: str, *, manifest: bool = False) -> Path:
    path = root / "origins" / name
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / "README.md").write_text(name)
    (path / ".gitignore").write_text("*.local.yaml\n")
    (path / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.0.1"\n[project.optional-dependencies]\ntest=[]\n'
    )
    (path / "tests").mkdir()
    (path / "tests/test_smoke.py").write_text("def test_smoke(): assert True\n")
    if manifest:
        (path / "autospan-workspace.yaml").write_text(
            "schema: 1\ntests: [tests]\nconsole:\n  config: bench/fake.yaml\n"
            "profiles:\n  fake: {tests: [tests], console: {config: bench/fake.yaml}}\n"
            "  hardware: {hardware: true, console: {config: bench/hardware.yaml}}\n"
        )
        (path / "bench").mkdir()
        (path / "bench/fake.yaml").write_text("components: {}\n")
        (path / "bench/hardware.yaml").write_text("components: {}\n")
    git(path, "add", ".")
    git(path, "commit", "-qm", "initial")
    return path


@pytest.fixture
def lab(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "requirements-tools.txt").write_text("fixture tools\n")
    core = origin(tmp_path, "autospan")
    ble = origin(tmp_path, "autospan-ble", manifest=True)
    sample = origin(tmp_path, "autospan-sample")
    doc = {
        "schema": 1,
        "repositories": {
            "autospan": {
                "url": str(core),
                "revision": "main",
                "python": {"distribution": "autospan"},
            },
            "autospan-ble": {
                "url": str(ble),
                "revision": "main",
                "depends": ["autospan"],
                "python": {"distribution": "autospan-ble"},
                "tests": ["tests"],
            },
            "autospan-sample": {
                "url": str(sample),
                "revision": "main",
                "depends": ["autospan"],
                "python": {"distribution": "autospan-sample"},
                "tests": ["tests"],
            },
        },
    }
    (root / "repos.local.yaml").write_text(yaml.safe_dump(doc))
    env_calls = []

    def fake_environment(_root, sources, flags, heads, *, checkouts, base):
        key = engine.env_fingerprint(sources, heads, flags, _root, checkouts=checkouts)
        path = base / key
        path.mkdir(parents=True, exist_ok=True)
        (path / ".ready").write_text(key)
        env_calls.append((base.name, list(checkouts)))
        return key, path

    monkeypatch.setattr(engine, "environment", fake_environment)
    monkeypatch.setattr(engine, "check_installed", lambda *_: None)
    return root, doc, env_calls


def test_discover_plugin_aliases_and_dependency_closure(lab):
    root, _, _ = lab
    doc = plugins.read_catalog(root)
    assert plugins.plugin_names(doc) == ["autospan-ble", "autospan-sample"]
    assert plugins.resolve_plugin(doc, "ble") == "autospan-ble"
    assert [p["name"] for p in plugins.plugin_sources(doc, "autospan-ble")] == [
        "autospan",
        "autospan-ble",
    ]
    with pytest.raises(catalog.WorkspaceError, match="Unknown plugin"):
        plugins.resolve_plugin(doc, "structwire")


def test_execution_mode_persists_without_resetting_bindings(lab):
    root, _, _ = lab
    plugins.select_plugin(root, "ble", profile="fake")
    assert plugins.execution_mode(root, "ble") == "pinned"
    plugins.update_selection(root, mode="development", config="bench.local.yaml")
    assert plugins.execution_mode(root, "ble") == "development"
    assert plugins.execution_mode(root, "sample") == "pinned"
    plugins.select_config(root, "another.local.yaml")
    assert plugins.execution_mode(root, "ble") == "development"
    plugins.update_selection(root, mode="pinned")
    saved = plugins.read_selection(root)
    assert saved["profile"] == "fake"
    assert saved["config"].endswith("another.local.yaml")
    assert saved["mode"] == "pinned"


def test_plugin_catalog_can_mark_custom_name(lab):
    root, doc, _ = lab
    doc["repositories"]["autospan-ble"]["plugin"] = False
    doc["repositories"]["autospan"]["plugin"] = True
    (root / "repos.local.yaml").write_text(yaml.safe_dump(doc))
    assert plugins.plugin_names(plugins.read_catalog(root)) == ["autospan", "autospan-sample"]


def test_plugin_bootstrap_keeps_all_repos_inside_workspace_and_separate_envs(lab):
    root, _, calls = lab
    plugins.bootstrap(root, "ble")
    ble = json.loads(plugins.state_path(root, "autospan-ble").read_text())
    assert ble["selected"] == ["autospan", "autospan-ble"]
    assert ble["env"].startswith(str(root / ".envs" / "autospan-ble"))
    assert (root / "repos/autospan/.git").is_dir()
    assert (root / "repos/autospan-ble/.git").is_dir()
    assert ble["checkouts"] == {
        name: str(Path("repos") / name) for name in ("autospan", "autospan-ble")
    }
    assert not (root / "repos/.isolated").exists()
    assert plugins.doctor(root, "ble")

    plugins.bootstrap(root, "sample")
    sample = json.loads(plugins.state_path(root, "autospan-sample").read_text())
    assert sample["selected"] == ["autospan", "autospan-sample"]
    assert sample["env"] != ble["env"]
    assert plugins.doctor(root, "ble")
    assert plugins.doctor(root, "sample")
    assert calls == [
        ("autospan-ble", ["autospan", "autospan-ble"]),
        ("autospan-sample", ["autospan", "autospan-sample"]),
    ]
    assert not (root.parent / "autospan").exists()


def test_development_runs_accept_uncommitted_new_tests(lab, monkeypatch):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    checkout = root / "repos/autospan-ble"
    head = engine.git_head(checkout)
    (checkout / "tests/test_live.py").write_text("def test_live(): assert True\n")
    (checkout / "README.md").write_text("uncommitted source change\n")
    plugins.select_plugin(root, "ble", mode="development")
    observed = []

    def editable_environment(_root, sources, flags, heads, *, base=None, extra_packages=None, **kw):
        assert flags["AUTOSPAN_EDITABLE"] is True
        assert base == root / ".envs/autospan-ble/development"
        observed.append(heads.copy())
        env = base / ("d" * 20)
        env.mkdir(parents=True, exist_ok=True)
        return "d" * 20, env

    monkeypatch.setattr(engine, "environment", editable_environment)
    monkeypatch.setattr(engine, "check_plugins", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(engine, "run_pytest", lambda args, **kw: calls.append((args, kw)))
    for _ in range(2):
        plugins.test(root, "ble", ["tests/test_live.py"], ["-q"])
    assert len(calls) == 2
    for args, kw in calls:
        assert "tests/test_live.py" in args
        assert kw["run_info"]["source_dirty"]["autospan-ble"] is True
        assert kw["run_info"]["mode"] == "development"
    assert engine.git_head(checkout) == head
    assert observed[0] == observed[1]
    plugins.update_selection(root, mode="pinned")
    with pytest.raises(catalog.WorkspaceError, match="dirty"):
        plugins.test(root, "ble", [], [])


def test_bootstrap_and_run_refuse_dirty_checkout_without_changing_files(lab):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    checkout = root / "repos/autospan"
    git(checkout, "switch", "-c", "developer")
    head = engine.git_head(checkout)
    note = checkout / "README.md"
    note.write_text("uncommitted developer work")

    with pytest.raises(catalog.WorkspaceError, match="uncommitted|dirty"):
        plugins.bootstrap(root, "sample")
    with pytest.raises(catalog.WorkspaceError, match="uncommitted|dirty"):
        plugins.test(root, "ble", [], [])
    assert engine.git_head(checkout) == head
    assert git(checkout, "branch", "--show-current") == "developer"
    assert note.read_text() == "uncommitted developer work"
    git(checkout, "restore", "README.md")
    git(checkout, "config", "status.showUntrackedFiles", "no")
    (checkout / "extra_test.py").write_text("def test_extra(): pass\n")
    assert not plugins.doctor(root, "ble")


def test_plugin_install_never_fetches_and_refuses_checkout_changes(lab, monkeypatch):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    monkeypatch.setattr(engine, "fetch_revision", lambda *_: pytest.fail("unexpected fetch"))
    plugins.install(root, "ble")
    state = plugins._read_state(root, "autospan-ble")
    checkout = root / state["checkouts"]["autospan-ble"]
    (checkout / "README.md").write_text("changed")
    assert not plugins.doctor(root, "ble")
    with pytest.raises(catalog.WorkspaceError, match="uncommitted|dirty"):
        plugins.install(root, "ble")


def test_plugin_failed_install_does_not_activate_failed_state(lab, monkeypatch):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    previous = plugins._read_state(root, "autospan-ble")

    def fail(*_args, **_kwargs):
        raise catalog.WorkspaceError("pip failure")

    monkeypatch.setattr(engine, "environment", fail)
    with pytest.raises(catalog.WorkspaceError, match="pip failure"):
        plugins.bootstrap(root, "ble")
    assert plugins._read_state(root, "autospan-ble") == previous
    assert plugins.doctor(root, "ble")


def test_plugin_manifest_drives_tests_and_console(lab, monkeypatch):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    commands = []
    original_run = engine.run

    def record(args, **kw):
        if "-m" in args and ("pytest" in args or "autospan" in args):
            commands.append((args, kw))
            return ""
        return original_run(args, **kw)

    monkeypatch.setattr(engine, "run", record)
    plugins.test(root, "ble", [], ["-q"])
    args, kw = commands[-1]
    assert args[-2:] == ["tests", "-q"]
    assert kw["cwd"] == (
        root / plugins._read_state(root, "autospan-ble")["checkouts"]["autospan-ble"]
    )
    plugins.console(root, "ble", None, ["--plain"])
    args, _ = commands[-1]
    assert args[-2:] == [str(kw["cwd"] / "bench/fake.yaml"), "--plain"]
    with pytest.raises(catalog.WorkspaceError, match="missing"):
        plugins.console(root, "ble", "does-not-exist.yaml", [])


def test_plugin_catalog_change_requires_bootstrap(lab):
    root, doc, _ = lab
    plugins.bootstrap(root, "ble")
    doc["repositories"]["autospan-ble"]["revision"] = "different-ref"
    (root / "repos.local.yaml").write_text(yaml.safe_dump(doc))
    assert any("catalog changed" in e for e in plugins.inspect(root, "ble"))


def test_plugin_selection_persists_without_mutating_environments(lab):
    root, _, _ = lab
    plugins.select_plugin(root, "ble")
    assert plugins.selected_plugin(root) == "autospan-ble"
    assert not (root / ".envs").exists()
    plugins.select_plugin(root, "sample")
    assert plugins.selected_plugin(root) == "autospan-sample"
    assert not (root / "repos").exists()


def test_selected_bench_is_reused_and_overrides_are_temporary(lab, monkeypatch):
    root, _, _ = lab
    saved = root / "saved bench.local.yaml"
    override = root / "other.local.yaml"
    for bench in (saved, override):
        bench.write_text("components: {}\n")
    monkeypatch.setattr(cli, "ROOT", root)
    cli.main(["select", "--plugin", "ble", "--profile", "fake", "--config", saved.name])
    cli.main(["select", "--plugin", "ble", "--profile", "fake"])
    plugins.bootstrap(root, "ble")

    calls = []
    monkeypatch.setattr(engine, "run_hosted_tests", lambda args, **kw: calls.append(args))
    run = engine.run

    def record_console(args, **kw):
        if args[1:4] == ["-m", "autospan", "console"]:
            calls.append(args)
            return ""
        return run(args, **kw)

    monkeypatch.setattr(engine, "run", record_console)
    cli.main(["test"])
    cli.main(["test", "--config", override.name])
    cli.main(["test", "--", "--hardware", "--collect-only"])
    cli.main(["console"])
    cli.main(["console", "--config", override.name])
    cli.main(["console", "--profile", "hardware"])
    assert [args[args.index("--config") + 1] for args in calls[:-1]] == [
        str(saved),
        str(override),
        str(saved),
        str(saved),
        str(override),
    ]
    assert Path(calls[-1][calls[-1].index("--config") + 1]).parts[-2:] == (
        "bench",
        "hardware.yaml",
    )
    assert plugins.selected_config(root, "ble", "fake") == str(saved)
    assert plugins.selected_config(root, "sample", "fake") is None

    cli.main(["select", "--config", override.name])
    assert plugins.selected_profile(root, "ble") == "fake"
    cli.main(["console"])
    assert calls[-1][calls[-1].index("--config") + 1] == str(override)


def test_plugin_symlink_root_rejected(lab):
    root, _, _ = lab
    external = root.parent / "external"
    external.mkdir()
    (root / "repos").symlink_to(external, target_is_directory=True)
    with pytest.raises(catalog.WorkspaceError, match="symlink"):
        plugins.bootstrap(root, "ble")
    assert not list(external.iterdir())


def test_cli_explicit_plugin_overrides_default(lab, monkeypatch):
    root, _, _ = lab
    monkeypatch.setattr(cli, "ROOT", root)
    plugins.select_plugin(root, "ble")
    seen = []
    monkeypatch.setattr(plugins, "bootstrap", lambda root, name: seen.append(name))
    cli.main(["bootstrap", "--plugin", "sample"])
    cli.main(["bootstrap"])
    assert seen == ["sample", "autospan-ble"]


def test_manifest_validation_rejects_unsafe_paths(lab):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    state = plugins._read_state(root, "autospan-ble")
    pinned = root / state["checkouts"]["autospan-ble"]
    # The source itself is immutable; validate directly to exercise bad metadata.
    (pinned / "autospan-workspace.yaml").write_text("schema: 1\ntests: [../escape]\n")
    with pytest.raises(catalog.WorkspaceError, match="Unsafe checkout path"):
        plugins._load_manifest(pinned)


def test_profile_hardware_gate_and_override(lab, monkeypatch):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    calls = []
    original_run = engine.run

    def record(args, **kw):
        if "-m" in args and ("pytest" in args or "autospan" in args):
            calls.append(args)
            return ""
        return original_run(args, **kw)

    monkeypatch.setattr(engine, "run", record)
    monkeypatch.setattr(engine, "run_hosted_tests", lambda args, **kw: calls.append(args))
    plugins.console(root, "ble", None, [], profile="hardware")
    assert calls[-1][-1] == "--hardware"
    with pytest.raises(catalog.WorkspaceError, match="Hardware profile"):
        plugins.test(root, "ble", [], [], profile="hardware")
    plugins.console(root, "ble", None, ["--hardware"], profile="hardware")
    assert Path(calls[-1][-2]).parts[-2:] == ("bench", "hardware.yaml")
    plugins.test(root, "ble", [], ["--hardware"], profile="hardware")
    assert calls[-1][-1] == "--hardware"
    assert calls[-1][2:5] == ["autospan", "test", "--config"]
    assert Path(calls[-1][5]).parts[-2:] == ("bench", "hardware.yaml")
    assert calls[-1][6] == "--"
    with pytest.raises(catalog.WorkspaceError, match="Unknown plugin profile"):
        plugins.console(root, "ble", None, [], profile="does-not-exist")


def test_make_forwards_plugin_and_profile(tmp_path):
    import os
    import shutil
    import sys

    if os.name != "posix" or shutil.which("make") is None:
        pytest.skip("GNU Make test requires POSIX")
    original = Path(__file__).resolve().parents[1]
    (tmp_path / "Makefile").write_text((original / "Makefile").read_text())
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ws.py").write_text("import json,sys; print(json.dumps(sys.argv[1:]))\n")
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "test",
            f"PYTHON={sys.executable}",
            "PLUGIN=ble",
            "PROFILE=fake",
            "CONFIG=private.local.yaml",
            "TEST_PATH=tests/unit",
            "PYTEST_ARGS=-q",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == [
        "test",
        "--plugin",
        "ble",
        "--profile",
        "fake",
        "--config",
        "private.local.yaml",
        "tests/unit",
        "--",
        "-p",
        "metadata",
        "-p",
        "no:html",
        "-p",
        "pytest_html.plugin",
        "--html=auto",
        "--self-contained-html",
        "-q",
    ]


def test_console_evidence_lives_at_workspace_root(lab, monkeypatch):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    observed = []
    original_run = engine.run

    def record(args, **kwargs):
        if args[1:4] == ["-m", "autospan", "console"]:
            observed.append((args, kwargs))
            return ""
        return original_run(args, **kwargs)

    monkeypatch.setattr(engine, "run", record)
    plugins.console(root, "ble", None, ["--plain"])
    args, kwargs = observed[-1]
    path = Path(args[args.index("--evidence-dir") + 1])
    assert path.is_dir()
    assert path.is_relative_to(root / "artifacts/sessions")
    assert not path.is_relative_to(kwargs["cwd"])
    record = json.loads((path.parent / "session.json").read_text())
    assert record["status"] == "completed"
    assert record["source_revisions"]


def test_console_accepts_explicit_local_developer_bench(lab, monkeypatch):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    local_config = root / "repos/autospan-ble/private.local.yaml"
    local_config.write_text("components: {}\n")
    calls = []
    original_run = engine.run

    def record(args, **kw):
        if "-m" in args and "autospan" in args:
            calls.append(args)
            return ""
        return original_run(args, **kw)

    monkeypatch.setattr(engine, "run", record)
    plugins.console(root, "ble", "private.local.yaml", ["--plain"])
    assert calls[-1][-2:] == [str(local_config), "--plain"]
    assert plugins.doctor(root, "ble")


def test_different_plugin_pins_require_an_explicit_checkout_change(lab):
    root, doc, _ = lab
    core = Path(doc["repositories"]["autospan"]["url"])
    old_sha = git(core, "rev-parse", "HEAD")
    (core / "README.md").write_text("core v2")
    git(core, "add", ".")
    git(core, "commit", "-qm", "core v2")
    new_sha = git(core, "rev-parse", "HEAD")

    ble = Path(doc["repositories"]["autospan-ble"]["url"])
    manifest = ble / "autospan-workspace.yaml"
    manifest.write_text(manifest.read_text() + f"revisions:\n  autospan: {old_sha}\n")
    git(ble, "add", ".")
    git(ble, "commit", "-qm", "pin core v1 for BLE")

    plugins.bootstrap(root, "ble")
    ble_state = plugins._read_state(root, "autospan-ble")
    checkout = root / "repos/autospan"
    git(checkout, "switch", "-c", "keep-v1")
    with pytest.raises(catalog.WorkspaceError, match=new_sha):
        plugins.bootstrap(root, "sample")
    assert engine.git_head(checkout) == old_sha
    assert git(checkout, "branch", "--show-current") == "keep-v1"
    assert plugins.doctor(root, "ble")
    assert not plugins.state_path(root, "autospan-sample").exists()

    git(checkout, "switch", "--detach", new_sha)
    assert not plugins.doctor(root, "ble")
    plugins.bootstrap(root, "sample")
    sample_state = plugins._read_state(root, "autospan-sample")
    assert ble_state["heads"]["autospan"] == old_sha
    assert sample_state["heads"]["autospan"] == new_sha
    assert plugins.doctor(root, "sample")
    assert (checkout / "README.md").read_text() == "core v2"


def test_bootstrap_replaces_old_state_without_deleting_old_worktrees(lab):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    state_path = plugins.state_path(root, "autospan-ble")
    old = json.loads(state_path.read_text())
    old["schema"] = 1
    stale_checkout = (
        root / "repos/.isolated/autospan-ble/autospan-ble" / old["heads"]["autospan-ble"]
    )
    stale_checkout.mkdir(parents=True)
    (stale_checkout / "keep.txt").write_text("old checkout")
    old["checkouts"]["autospan-ble"] = stale_checkout.relative_to(root).as_posix()
    engine.atomic_json(state_path, old)

    assert not plugins.doctor(root, "ble")
    plugins.bootstrap(root, "ble")
    assert plugins.doctor(root, "ble")
    assert (stale_checkout / "keep.txt").read_text() == "old checkout"


def test_plugin_revision_override_must_reference_dependency(lab):
    root, doc, _ = lab
    ble = Path(doc["repositories"]["autospan-ble"]["url"])
    manifest = ble / "autospan-workspace.yaml"
    manifest.write_text(manifest.read_text() + "revisions:\n  autospan-ble: main\n")
    git(ble, "add", ".")
    git(ble, "commit", "-qm", "invalid override")
    with pytest.raises(catalog.WorkspaceError, match="non-dependency"):
        plugins.bootstrap(root, "ble")
    assert not plugins.state_path(root, "autospan-ble").exists()


def test_symlinked_generated_state_root_rejected(lab):
    root, _, _ = lab
    external = root.parent / "external-generated"
    external.mkdir()
    (root / ".generated").symlink_to(external, target_is_directory=True)
    with pytest.raises(catalog.WorkspaceError, match=".generated/"):
        plugins.select_plugin(root, "ble")
    assert not list(external.iterdir())


@pytest.mark.parametrize("paths", [[], ["project_scenarios/test_smoke.py"]])
@pytest.mark.parametrize("checkout_suites", [[], ["missing-checkout-tests"]])
def test_configured_tests_use_host_and_private_workspace_config(
    lab, monkeypatch, paths, checkout_suites
):
    root, _, _ = lab
    plugins.bootstrap(root, "ble")
    _, checkout, manifest = plugins.active(root, "ble")
    manifest["tests"] = checkout_suites
    monkeypatch.setattr(plugins, "_load_manifest", lambda path: manifest)
    config = root / "bench.local.yaml"
    config.write_text("autospan: {}\n")
    calls = []
    monkeypatch.setattr(
        engine, "run_hosted_tests", lambda args, **kwargs: calls.append((args, kwargs))
    )
    plugins.test(root, "ble", paths, ["--hardware", "-q"], config="bench.local.yaml")
    args, kwargs = calls[-1]
    assert args[1:] == [
        "-m",
        "autospan",
        "test",
        "--config",
        str(config),
        "--",
        *paths,
        "--hardware",
        "-q",
    ]
    assert kwargs["cwd"] == root / "repos/autospan-ble"
    assert len(calls) == 1
    calls.clear()
    with pytest.raises(catalog.WorkspaceError, match="configuration missing"):
        plugins.test(root, "ble", [], [], config="missing.local.yaml")
    assert not calls
