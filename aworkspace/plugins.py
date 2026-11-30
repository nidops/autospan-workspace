"""Prepare plugin environments from the ordinary checkouts under repos/."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import catalog, engine

PLUGIN_STATE_SCHEMA = 2
EXECUTION_MODES = frozenset({"pinned", "development"})


def validate_mode(mode: str) -> str:
    if not isinstance(mode, str) or mode not in EXECUTION_MODES:
        raise catalog.WorkspaceError("Execution mode must be pinned or development")
    return mode


def read_catalog(root: Path) -> dict[str, Any]:
    return catalog.read_catalog(root / "repos.local.yaml", root)


def plugin_names(doc: dict[str, Any]) -> list[str]:
    """Find plugin projects without treating framework/library packages as plugins."""
    return [
        name
        for name, spec in doc["repositories"].items()
        if spec.get("plugin", name.startswith("autospan-") and name != "autospan")
    ]


def resolve_plugin(doc: dict[str, Any], name: str) -> str:
    candidates = plugin_names(doc)
    if name in candidates:
        return name
    expanded = "autospan-" + name
    if expanded in candidates:
        return expanded
    raise catalog.WorkspaceError(
        f"Unknown plugin {name!r}. Available plugins: {', '.join(candidates) or '(none)'}"
    )


def plugin_sources(doc: dict[str, Any], plugin: str) -> list[dict[str, Any]]:
    """Dependency closure, ordered dependencies first; no global component flags."""
    needed: list[str] = []
    visited: set[str] = set()

    def visit(name: str) -> None:
        # Catalog validation rejects cycles. Do not revisit shared dependency
        # subgraphs: otherwise diamond DAGs grow exponentially.
        if name in visited:
            return
        visited.add(name)
        for dep in doc["repositories"][name].get("depends", []):
            visit(dep)
        needed.append(name)

    visit(plugin)
    flags = {catalog.symbol(name): True for name in needed}
    for name in needed:
        for feature, spec in (
            doc["repositories"][name].get("python", {}).get("features", {}).items()
        ):
            flags[catalog.symbol(name + "_" + feature, feature=True)] = spec.get("default", False)
    selected = {p["name"]: p for p in catalog.selected(doc, flags)}
    return [selected[name] for name in needed]


def read_selection(root: Path) -> dict[str, Any]:
    path = root / ".generated" / "active-plugin.json"
    _safe_directory(root, path.parent)
    if path.is_symlink():
        raise catalog.WorkspaceError(f"Plugin selection must not be a symlink: {path}")
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf8"))
    except (ValueError, OSError) as exc:
        raise catalog.WorkspaceError(f"Invalid plugin selection {path}: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema") != 1 or "plugin" not in value:
        raise catalog.WorkspaceError(f"Invalid plugin selection: {path}")
    plugin = value["plugin"]
    validate_mode(value.get("mode", "pinned"))
    if isinstance(plugin, str) and not catalog.NAME.fullmatch(plugin):
        raise catalog.WorkspaceError(f"Invalid plugin selection: {path}")
    if not isinstance(plugin, str) and (
        plugin is not None or value.get("profile") is not None or "config" not in value
    ):
        raise catalog.WorkspaceError(f"Invalid plugin selection: {path}")
    return value


def selected_plugin(root: Path) -> str | None:
    plugin = read_selection(root).get("plugin")
    return resolve_plugin(read_catalog(root), plugin) if plugin is not None else None


def _selection_for_plugin(root: Path, plugin: str) -> dict[str, Any]:
    return _matching_selection(read_catalog(root), plugin, read_selection(root))


def _matching_selection(doc: dict, plugin: str, selection: dict) -> dict:
    name = selection.get("plugin")
    if name is None:
        return {}
    try:
        selected = resolve_plugin(doc, name)
    except catalog.WorkspaceError:
        # A removed catalog entry cannot supply defaults to an explicit plugin.
        return {}
    return selection if selected == resolve_plugin(doc, plugin) else {}


def selected_profile(root: Path, plugin: str) -> str | None:
    """Return saved profile only for the active project, never for an override."""
    return _saved_profile(_selection_for_plugin(root, plugin))


def _saved_profile(selection: dict) -> str | None:
    profile = selection.get("profile")
    if profile is not None and (
        not isinstance(profile, str) or not catalog.NAME.fullmatch(profile)
    ):
        raise catalog.WorkspaceError("Invalid saved plugin profile; reselect your project")
    return profile


def selected_config(
    root: Path, plugin: str | None = None, profile: str | None = None
) -> str | None:
    """Return the bench bound to the effective plugin/profile or editable context."""
    selection = _selection_for_plugin(root, plugin) if plugin is not None else read_selection(root)
    if plugin is None and selection.get("plugin") is not None:
        return None
    return bound_config(selection, profile)


def bound_config(selection: dict, profile: str | None = None) -> str | None:
    if selection.get("profile") != profile:
        return None
    config = selection.get("config")
    if "config" in selection:
        validate_config_path(config)
    return config


def validate_config_path(config: Any) -> None:
    if not isinstance(config, str) or not config.strip() or "\x00" in config:
        raise catalog.WorkspaceError("Invalid bench configuration path. Provide a nonempty path.")


def _bench_path(root: Path, checkout: Path | None, config: str) -> Path:
    """Return the absolute bench path without following symlinks."""
    validate_config_path(config)
    path = Path(config)
    workspace_path = root / path
    if checkout is not None and not workspace_path.is_file() and (checkout / path).is_file():
        return (checkout / path).absolute()
    return workspace_path.absolute()


def _plugin_checkout(root: Path, doc: dict[str, Any], plugin: str) -> Path:
    return root / "repos" / doc["repositories"][plugin].get("path", plugin)


def update_selection(root: Path, *, config: str | None = None, mode: str | None = None) -> None:
    """Update bound values, preserving plugin, profile and other preferences."""
    if config is None and mode is None:
        raise catalog.WorkspaceError("No selection update requested")
    if mode is not None:
        validate_mode(mode)
    with engine.operation_lock(root):
        selection = read_selection(root) or {"schema": 1, "plugin": None, "profile": None}
        if mode is not None and selection["plugin"] is None:
            raise catalog.WorkspaceError("Select a plugin before binding an execution mode")
        checkout = None
        if selection["plugin"] is not None:
            doc = read_catalog(root)
            checkout = _plugin_checkout(root, doc, resolve_plugin(doc, selection["plugin"]))
        if config is not None:
            selection["config"] = str(_bench_path(root, checkout, config))
        if mode is not None:
            selection["mode"] = mode
        engine.atomic_json(root / ".generated" / "active-plugin.json", selection)
    if config is not None:
        print(f"Selected bench configuration: {selection['config']}")
    if mode is not None:
        print(f"Selected execution mode: {mode}")


def select_config(root: Path, config: str) -> None:
    update_selection(root, config=config)


def select_plugin(
    root: Path,
    name: str | None = None,
    *,
    profile: str | None = None,
    config: str | None = None,
    mode: str | None = None,
) -> str:
    doc = read_catalog(root)
    if name is None:
        candidates = plugin_names(doc)
        if not candidates:
            raise catalog.WorkspaceError("No plugins found in repos.local.yaml")
        if not os.isatty(0):
            raise catalog.WorkspaceError("Non-interactive selection requires --plugin NAME")
        for index, candidate in enumerate(candidates, 1):
            print(f"  {index}. {candidate}")
        response = input("Select plugin number: ").strip()
        if not response.isdecimal() or not 1 <= int(response) <= len(candidates):
            raise catalog.WorkspaceError("Invalid plugin selection")
        name = candidates[int(response) - 1]
    plugin = resolve_plugin(doc, name)
    if profile is not None and not catalog.NAME.fullmatch(profile):
        raise catalog.WorkspaceError(f"Invalid profile name: {profile!r}")
    with engine.operation_lock(root):
        _safe_directory(root, root / ".generated")
        try:
            previous = _matching_selection(doc, plugin, read_selection(root))
        except catalog.WorkspaceError:
            # Explicit reselection repairs a stale or malformed selection.
            previous = {}
        selected_mode = validate_mode(mode if mode is not None else previous.get("mode", "pinned"))
        if config is not None:
            config = str(_bench_path(root, _plugin_checkout(root, doc, plugin), config))
        else:
            try:
                config = bound_config(previous, profile)
            except catalog.WorkspaceError:
                pass
        selection = {"schema": 1, "plugin": plugin, "profile": profile, "mode": selected_mode}
        if config is not None:
            selection["config"] = config
        engine.atomic_json(
            root / ".generated" / "active-plugin.json",
            selection,
        )
    print(f"Selected plugin: {plugin}" + (f" / profile: {profile}" if profile else ""))
    if config is not None:
        print(f"Selected bench configuration: {config}")
    return plugin


def execution_mode(root: Path, name: str, selection: dict | None = None) -> str:
    """An explicit other-plugin command must not inherit the selected mode."""
    doc = read_catalog(root)
    plugin = resolve_plugin(doc, name)
    current = read_selection(root) if selection is None else selection
    matched = _matching_selection(doc, plugin, current)
    return validate_mode(matched.get("mode", "pinned"))


def deselect_plugin(root: Path) -> None:
    with engine.operation_lock(root):
        _safe_directory(root, root / ".generated")
        (root / ".generated" / "active-plugin.json").unlink(missing_ok=True)
    print("Cleared the selected plugin, profile and bench. Using global Kconfig selection.")


def show_plugins(root: Path) -> None:
    doc = read_catalog(root)
    active = selected_plugin(root)
    names = plugin_names(doc)
    if not names:
        print("No plugins found in repos.local.yaml")
    for name in names:
        print(f"  {name}" + (" [selected]" if name == active else ""))


def state_path(root: Path, plugin: str) -> Path:
    return root / ".generated" / "plugins" / plugin / "state.json"


def env_base(root: Path, plugin: str) -> Path:
    return root / ".envs" / plugin


def _safe_directory(root: Path, path: Path) -> None:
    """Reject preexisting symlink ancestors, including the workspace's repos root."""
    if not path.is_relative_to(root):
        raise catalog.WorkspaceError(f"Path outside workspace: {path}")
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise catalog.WorkspaceError(f"Symlink path is not allowed: {current}")
        if current.exists() and not current.is_dir():
            raise catalog.WorkspaceError(f"Expected directory: {current}")


def _require_head(path: Path, sha: str) -> None:
    head = engine.git_head(path)
    if head != sha:
        raise catalog.WorkspaceError(
            f"Checkout {path} is at {head}, expected {sha}. "
            f"Use Git to check out {sha}, or update the configured revision and run bootstrap."
        )


def _verify_checkout(
    root: Path, path: Path, source: dict[str, Any], sha: str | None = None
) -> None:
    if (path / ".git").is_symlink():
        raise catalog.WorkspaceError(f"Symlink Git metadata is not allowed: {path / '.git'}")
    engine.assert_safe_checkouts(root, [source], require_clean=False)
    if not path.exists():
        if sha is not None:
            raise catalog.WorkspaceError(f"Checkout missing: {path}. Run bootstrap to clone it.")
        return
    if engine.checkout_dirty(path):
        raise catalog.WorkspaceError(f"Checkout is dirty: {path}. Commit or stash changes first.")
    if sha is not None:
        _require_head(path, sha)


def _prepare_checkout(root: Path, source: dict[str, Any]) -> str:
    """Resolve the configured ref and clone missing sources at that commit."""
    path = engine.checkout_path(root, source)
    _verify_checkout(root, path, source)
    if path.exists():
        sha = engine.fetch_revision(root, path, source["revision"])
        _require_head(path, sha)
        return sha

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".clone-") as directory:
        clone = Path(directory)
        engine.git(
            root, "clone", "--no-checkout", "--origin", "origin", "--", source["url"], str(clone)
        )
        sha = engine.fetch_revision(root, clone, source["revision"])
        engine.git(root, "-C", str(clone), "checkout", "--detach", sha)
        if path.exists() or path.is_symlink():
            raise catalog.WorkspaceError(f"Checkout appeared during preparation: {path}")
        clone.rename(path)
    return sha


def _load_manifest(plugin_checkout: Path) -> dict[str, Any]:
    """Plugin-owned optional metadata. Package requirements remain in pyproject.toml."""
    path = plugin_checkout / "autospan-workspace.yaml"
    if not path.exists():
        return {}
    if catalog.yaml is None:
        raise catalog.WorkspaceError("PyYAML is required to load plugin metadata")
    try:
        data = catalog.yaml.load(path.read_text(encoding="utf8"), Loader=catalog.UniqueLoader)
    except (catalog.yaml.YAMLError, OSError) as exc:
        raise catalog.WorkspaceError(f"Invalid plugin metadata {path}: {exc}") from exc
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
        raise catalog.WorkspaceError(f"{path}: expected schema: 1")
    catalog._keys(data, {"schema", "tests", "console", "profiles", "revisions"}, str(path))
    revisions = data.get("revisions", {})
    if not isinstance(revisions, dict) or not all(
        isinstance(name, str) and isinstance(revision, str) and catalog.REV.fullmatch(revision)
        for name, revision in revisions.items()
    ):
        raise catalog.WorkspaceError(f"{path}: revisions must map names to Git refs")
    if "tests" in data:
        tests = data["tests"]
        if not isinstance(tests, list) or not all(isinstance(t, str) for t in tests):
            raise catalog.WorkspaceError(f"{path}: tests must be a list of relative paths")
        for item in tests:
            catalog.validate_path(item, plugin_checkout)
    if "console" in data:
        console = data["console"]
        if not isinstance(console, dict):
            raise catalog.WorkspaceError(f"{path}: console must be a mapping")
        catalog._keys(console, {"config"}, f"{path}.console")
        if "config" in console:
            catalog.validate_path(console["config"], plugin_checkout)
    profiles = data.get("profiles", {})
    if not isinstance(profiles, dict):
        raise catalog.WorkspaceError(f"{path}: profiles must be a mapping")
    for name, profile in profiles.items():
        if not isinstance(name, str) or not catalog.NAME.fullmatch(name):
            raise catalog.WorkspaceError(f"{path}: invalid profile name {name!r}")
        if not isinstance(profile, dict):
            raise catalog.WorkspaceError(f"{path}: profile {name} must be a mapping")
        catalog._keys(
            profile,
            {"tests", "console", "hardware", "scenario_packages", "plugins"},
            f"{path}.{name}",
        )
        for field in ("scenario_packages", "plugins"):
            values = profile.get(field, [])
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise catalog.WorkspaceError(f"{path}: {name}.{field} must be a list")
            if len(set(values)) != len(values):
                raise catalog.WorkspaceError(f"{path}: duplicate {field} entries")
        for package in profile.get("scenario_packages", []):
            catalog.validate_path(package, plugin_checkout)
            _safe_directory(plugin_checkout, plugin_checkout / package)
            if not (plugin_checkout / package / "pyproject.toml").is_file():
                raise catalog.WorkspaceError(f"{path}: missing scenario package: {package}")
            engine.package_name(plugin_checkout / package)
        if any(not catalog.NAME.fullmatch(v) for v in profile.get("plugins", [])):
            raise catalog.WorkspaceError(f"{path}: invalid installed plugin name")
        if type(profile.get("hardware", False)) is not bool:
            raise catalog.WorkspaceError(f"{path}: {name}.hardware must be true/false")
        if "tests" in profile:
            if not isinstance(profile["tests"], list) or not all(
                isinstance(t, str) for t in profile["tests"]
            ):
                raise catalog.WorkspaceError(f"{path}: {name}.tests must be a list")
            for item in profile["tests"]:
                catalog.validate_path(item, plugin_checkout)
        if "console" in profile:
            if not isinstance(profile["console"], dict):
                raise catalog.WorkspaceError(f"{path}: {name}.console must be a mapping")
            catalog._keys(profile["console"], {"config"}, f"{path}.{name}.console")
            if "config" in profile["console"]:
                catalog.validate_path(profile["console"]["config"], plugin_checkout)
    return data


def _effective_sources(
    sources: list[dict[str, Any]], plugin: str, manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    """Apply plugin-owned revision pins to its declared catalog dependencies."""
    overrides = manifest.get("revisions", {})
    dependencies = {source["name"] for source in sources} - {plugin}
    unexpected = set(overrides) - dependencies
    if unexpected:
        raise catalog.WorkspaceError(
            f"Plugin {plugin} overrides unknown or non-dependency revisions: "
            + ", ".join(sorted(unexpected))
        )
    return [
        {**source, "revision": overrides.get(source["name"], source["revision"])}
        for source in sources
    ]


def _profile(manifest: dict[str, Any], name: str | None) -> dict[str, Any]:
    if name is None:
        return {}
    profiles = manifest.get("profiles", {})
    if name not in profiles:
        raise catalog.WorkspaceError(f"Unknown plugin profile {name!r}")
    return profiles[name]


def _source_digest(sources: list[dict[str, Any]]) -> str:
    return hashlib.sha256(engine.selection_text(sources).encode()).hexdigest()


def _read_state(root: Path, plugin: str) -> dict[str, Any] | None:
    try:
        _safe_directory(root, state_path(root, plugin).parent)
        if state_path(root, plugin).is_symlink():
            return None
        state = json.loads(state_path(root, plugin).read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or state.get("schema") != PLUGIN_STATE_SCHEMA:
        return None
    if state.get("plugin") != plugin or not isinstance(state.get("env_key"), str):
        return None
    if not re.fullmatch(r"[0-9a-f]{20}", state["env_key"]):
        return None
    if not isinstance(state.get("heads"), dict) or not isinstance(state.get("checkouts"), dict):
        return None
    if not isinstance(state.get("selected"), list) or not isinstance(state.get("env"), str):
        return None
    if not isinstance(state.get("selection_sha256"), str):
        return None
    profile = state.get("profile")
    if profile is not None and (
        not isinstance(profile, str) or not catalog.NAME.fullmatch(profile)
    ):
        return None
    packages = state.get("scenario_packages", [])
    if not isinstance(packages, list) or not all(isinstance(p, str) for p in packages):
        return None
    if not all(
        isinstance(name, str) and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)
        for name, sha in state["heads"].items()
    ):
        return None
    if not all(
        isinstance(name, str) and isinstance(path, str) for name, path in state["checkouts"].items()
    ):
        return None
    return state


def _activate(
    root: Path,
    plugin: str,
    sources: list[dict[str, Any]],
    heads: dict[str, str],
    checkouts: dict[str, Path],
) -> None:
    for source in sources:
        if source["python"]:
            engine.check_package_metadata(checkouts[source["name"]], source)
    manifest = _load_manifest(checkouts[plugin])
    selected = selected_profile(root, plugin)
    profile_data = _profile(manifest, selected)
    extras = [checkouts[plugin] / path for path in profile_data.get("scenario_packages", [])]
    flags = {"AUTOSPAN_EDITABLE": False}
    _safe_directory(root, env_base(root, plugin))
    print(f"Preparing {plugin} / {selected or '(default)'}", flush=True)
    key, env = engine.environment(
        root,
        sources,
        flags,
        heads,
        checkouts=checkouts,
        base=env_base(root, plugin),
        **({"extra_packages": extras} if extras else {}),
    )
    engine.check_plugins(env, profile_data.get("plugins", []))
    for source in sources:
        component = source["name"]
        _verify_checkout(root, checkouts[component], source, heads[component])
    state = {
        "schema": PLUGIN_STATE_SCHEMA,
        "plugin": plugin,
        "profile": selected,
        "scenario_packages": profile_data.get("scenario_packages", []),
        "selection_sha256": _source_digest(sources),
        "selected": [source["name"] for source in sources],
        "heads": heads,
        "checkouts": {name: str(path.relative_to(root)) for name, path in checkouts.items()},
        "env_key": key,
        "env": str(env),
        "distributions": [
            source["python"]["distribution"] for source in sources if source["python"]
        ]
        + [engine.package_name(package) for package in extras],
    }
    # Publish the prepared state only after all installation checks pass.
    _safe_directory(root, state_path(root, plugin).parent)
    engine.atomic_json(state_path(root, plugin), state)
    print(f"Prepared {plugin}: {env}")


def bootstrap(root: Path, name: str) -> None:
    """Prepare ordinary checkouts at configured revisions and install the environment."""
    with engine.operation_lock(root):
        doc = read_catalog(root)
        plugin = resolve_plugin(doc, name)
        catalog_sources = plugin_sources(doc, plugin)
        plugin_source = next(p for p in catalog_sources if p["name"] == plugin)
        # The plugin's committed manifest may override dependency revisions.
        heads = {plugin: _prepare_checkout(root, plugin_source)}
        manifest = _load_manifest(engine.checkout_path(root, plugin_source))
        sources = _effective_sources(catalog_sources, plugin, manifest)
        for source in sources:
            if source["name"] != plugin:
                heads[source["name"]] = _prepare_checkout(root, source)
        checkouts = {source["name"]: engine.checkout_path(root, source) for source in sources}
        _activate(root, plugin, sources, heads, checkouts)


def install(root: Path, name: str) -> None:
    """Reinstall from the already prepared checkout revisions."""
    with engine.operation_lock(root):
        plugin, sources, state, checkouts, _ = _current(root, name)
        _activate(root, plugin, sources, state["heads"], checkouts)


def _current(
    root: Path, name: str, doc: dict | None = None
) -> tuple[str, list[dict[str, Any]], dict[str, Any], dict[str, Path], dict[str, Any]]:
    if doc is None:
        doc = read_catalog(root)
    plugin = resolve_plugin(doc, name)
    catalog_sources = plugin_sources(doc, plugin)
    state = _read_state(root, plugin)
    if state is None:
        raise catalog.WorkspaceError(
            f"Plugin {plugin} not prepared; run bootstrap --plugin {plugin}"
        )
    plugin_source = next(p for p in catalog_sources if p["name"] == plugin)
    plugin_sha = state["heads"].get(plugin)
    if plugin_sha is None:
        raise catalog.WorkspaceError(f"Plugin {plugin} prepared commit missing. Run bootstrap.")
    plugin_checkout = engine.checkout_path(root, plugin_source)
    _verify_checkout(root, plugin_checkout, plugin_source, plugin_sha)
    manifest = _load_manifest(plugin_checkout)
    sources = _effective_sources(catalog_sources, plugin, manifest)
    if state["selection_sha256"] != _source_digest(sources) or state["selected"] != [
        p["name"] for p in sources
    ]:
        raise catalog.WorkspaceError(
            f"Plugin {plugin} catalog changed; run bootstrap --plugin {plugin}"
        )
    if set(state["heads"]) != {p["name"] for p in sources}:
        raise catalog.WorkspaceError(f"Plugin {plugin} source selection changed")
    checkouts = {source["name"]: engine.checkout_path(root, source) for source in sources}
    if state["checkouts"] != {
        name: str(path.relative_to(root)) for name, path in checkouts.items()
    }:
        raise catalog.WorkspaceError(f"Plugin {plugin} checkout paths changed. Run bootstrap.")
    for source in sources:
        component = source["name"]
        if component != plugin:
            _verify_checkout(root, checkouts[component], source, state["heads"][component])
    return plugin, sources, state, checkouts, manifest


@dataclass
class _RunContext:
    env: Path
    checkout: Path
    manifest: dict
    state: dict
    profile: str | None
    selection: dict
    tests: list[str]

    def run_info(self) -> dict:
        return {
            "project": self.state["plugin"],
            "mode": self.selection.get("mode", "pinned"),
            "profile": self.profile,
            "source_revisions": self.state["heads"],
            "environment_fingerprint": self.state["env_key"],
            "source_dirty": self.state.get(
                "source_dirty", dict.fromkeys(self.state["heads"], False)
            ),
        }

    def scenario_profile(self) -> dict:
        profile = _profile(self.manifest, self.profile)
        if profile.get("scenario_packages", []) != self.state.get("scenario_packages", []):
            raise catalog.WorkspaceError(
                "Profile uses different scenario packages; select it and bootstrap first"
            )
        if self.profile != self.state.get("profile"):
            engine.check_plugins(self.env, profile.get("plugins", []))
        return profile


def _ready(
    root: Path, name: str, profile: str | None = None, selection: dict | None = None
) -> _RunContext:
    doc = read_catalog(root)
    plugin, sources, state, checkouts, manifest = _current(root, name, doc)
    selection = _matching_selection(
        doc, plugin, read_selection(root) if selection is None else selection
    )
    saved_profile = _saved_profile(selection)
    env = Path(state["env"])
    base = env_base(root, plugin)
    _safe_directory(root, base)
    if base.is_symlink() or env.is_symlink() or env.parent != base:
        raise catalog.WorkspaceError(
            "Active environment path is outside the plugin environment directory"
        )
    if env.name != state["env_key"] and not env.name.startswith(state["env_key"] + "-"):
        raise catalog.WorkspaceError("Active environment name does not match its fingerprint")
    profile_name = state.get("profile")
    profile_data = _profile(manifest, profile_name)
    if state.get("scenario_packages", []) != profile_data.get("scenario_packages", []):
        raise catalog.WorkspaceError("Prepared scenario packages changed; rebootstrap the profile")
    if profile is None and selection and saved_profile != profile_name:
        raise catalog.WorkspaceError("Saved profile changed; run bootstrap to prepare it")
    extras = [checkouts[plugin] / p for p in profile_data.get("scenario_packages", [])]
    key = engine.env_fingerprint(
        sources,
        state["heads"],
        {"AUTOSPAN_EDITABLE": False},
        root,
        checkouts=checkouts,
        **({"extra_packages": extras} if extras else {}),
    )
    if key != state["env_key"]:
        raise catalog.WorkspaceError("Source or environment fingerprint changed; reinstall plugin")
    if not (env / ".ready").is_file() or (env / ".ready").read_text() != key:
        raise catalog.WorkspaceError("Active plugin environment is not ready")
    expected = [p["python"]["distribution"] for p in sources if p["python"]]
    expected += [engine.package_name(package) for package in extras]
    if state.get("distributions") != expected:
        raise catalog.WorkspaceError("Installed distribution selection changed")
    engine.check_installed(env, expected)
    profile = profile if profile is not None else saved_profile
    engine.check_plugins(env, profile_data.get("plugins", []))
    return _RunContext(
        env, checkouts[plugin], manifest, state, profile, selection, sources[-1]["tests"]
    )


def _development(
    root: Path, name: str, profile: str | None = None, selection: dict | None = None
) -> _RunContext:
    """Use live checkout sources without Git modifications or pinned-state changes."""
    doc = read_catalog(root)
    plugin = resolve_plugin(doc, name)
    selection = _matching_selection(
        doc, plugin, read_selection(root) if selection is None else selection
    )
    effective_profile = profile if profile is not None else _saved_profile(selection)
    sources = plugin_sources(doc, plugin)
    checkouts = {source["name"]: engine.checkout_path(root, source) for source in sources}
    with engine.operation_lock(root):
        for component, checkout in checkouts.items():
            _safe_directory(root, checkout)
            if (checkout / ".git").is_symlink():
                raise catalog.WorkspaceError(f"Symlink Git metadata is not allowed: {checkout}")
            if not checkout.is_dir() or not (checkout / ".git").exists():
                raise catalog.WorkspaceError(
                    f"Development checkout {component} missing: {checkout}; prepare it once first"
                )
        engine.assert_safe_checkouts(root, sources, require_clean=False)
        manifest = _load_manifest(checkouts[plugin])
        sources = _effective_sources(sources, plugin, manifest)
        profile_data = _profile(manifest, effective_profile)
        extras = [checkouts[plugin] / path for path in profile_data.get("scenario_packages", [])]
        heads = {component: engine.git_head(checkout) for component, checkout in checkouts.items()}
        base = env_base(root, plugin) / "development"
        _safe_directory(root, base)
        key, env = engine.environment(
            root,
            sources,
            {"AUTOSPAN_EDITABLE": True},
            heads,
            base=base,
            extra_packages=extras or None,
        )
        engine.check_plugins(env, profile_data.get("plugins", []))
    state = {
        "plugin": plugin,
        "profile": effective_profile,
        "scenario_packages": profile_data.get("scenario_packages", []),
        "heads": heads,
        "source_dirty": {name: engine.checkout_dirty(path) for name, path in checkouts.items()},
        "env_key": key,
    }
    return _RunContext(
        env,
        checkouts[plugin],
        manifest,
        state,
        effective_profile,
        selection,
        sources[-1]["tests"],
    )


def _execution_context(
    root: Path, name: str, profile: str | None, selection: dict | None
) -> _RunContext:
    if selection is None:
        selection = read_selection(root)
    mode = execution_mode(root, name, selection)
    resolver = _development if mode == "development" else _ready
    return resolver(root, name, profile, selection)


def inspect(root: Path, name: str, *, profile: str | None = None) -> list[str]:
    try:
        _ready(root, name, profile)
        return []
    except (catalog.WorkspaceError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        return [str(exc)]


def doctor(root: Path, name: str) -> bool:
    errors = inspect(root, name)
    if errors:
        print(f"Doctor [{name}]: FAILED")
        for error in errors:
            print(" - " + error)
        return False
    print(f"Doctor [{name}]: OK")
    return True


def status(root: Path, name: str) -> None:
    doc = read_catalog(root)
    plugin = resolve_plugin(doc, name)
    state = _read_state(root, plugin)
    print(f"Plugin: {plugin}")
    print(f"Saved profile: {selected_profile(root, plugin) or '(default)'}")
    print(f"Execution mode: {execution_mode(root, plugin)}")
    print(f"Prepared profile: {state.get('profile') or '(default)' if state else '(not prepared)'}")
    print(f"Environment: {state['env'] if state else '(not prepared)'}")
    if state:
        for component, sha in state["heads"].items():
            print(f"  {component}: {sha[:12]}")
    for error in inspect(root, plugin):
        print("Warning: " + error)


def active(
    root: Path, name: str, *, profile: str | None = None
) -> tuple[Path, Path, dict[str, Any]]:
    context = _ready(root, name, profile)
    return context.env, context.checkout, context.manifest


def _profile_options(profile_data: dict[str, Any]) -> list[str]:
    names = profile_data.get("plugins", [])
    return ["--set", "autospan.plugins=" + json.dumps(names)] if names else []


def test(
    root: Path,
    name: str,
    paths: list[str],
    options: list[str],
    *,
    profile: str | None = None,
    config: str | None = None,
    selection: dict | None = None,
) -> None:
    context = _execution_context(root, name, profile, selection)
    env, checkout, manifest = context.env, context.checkout, context.manifest
    profile, profile_data = context.profile, context.scenario_profile()
    if config is None:
        config = bound_config(context.selection, profile)
    if profile_data.get("hardware") and "--hardware" not in options:
        raise catalog.WorkspaceError("Hardware profile requires explicit --hardware gate")
    if "--hardware" in options and not profile_data.get("hardware") and config is None:
        raise catalog.WorkspaceError(
            "Select and bootstrap a hardware profile, or pass CONFIG=bench.local.yaml"
        )
    plugin = context.state["plugin"]
    process_env = engine.execution_environment(env)
    run_info = context.run_info()
    if config is not None or profile_data.get("hardware") or "--hardware" in options:
        bench = config_path(
            root,
            checkout,
            manifest,
            profile_data,
            config,
            require_explicit="--hardware" in options,
        )
        print(f"Selected: {name} / {profile or '(default)'}", flush=True)
        # AutoSpan owns collection of installed scenario packages and validates
        # explicit selectors within those packages.
        selectors = paths or profile_data.get("tests", [])
        run_info["test_paths"] = list(selectors)
        command = [
            str(engine.python_path(env)),
            "-m",
            "autospan",
            "test",
            "--config",
            str(bench),
            *_profile_options(profile_data),
            "--",
            *selectors,
            *options,
        ]
        engine.run_hosted_tests(
            command,
            cwd=checkout,
            env=process_env,
            workspace_root=root,
            run_info=run_info,
        )
        return
    suites = paths or profile_data.get("tests", manifest.get("tests", context.tests))
    if not suites:
        raise catalog.WorkspaceError(f"Plugin {plugin} has no configured tests")
    if not paths:
        for suite in suites:
            catalog.validate_path(suite, checkout)
            if not (checkout / suite).exists():
                raise catalog.WorkspaceError(f"Plugin test path missing: {checkout / suite}")
    run_info["test_paths"] = list(suites)
    engine.run_pytest(
        [
            str(engine.python_path(env)),
            "-m",
            "pytest",
            "--import-mode=importlib",
            *suites,
            *options,
        ],
        cwd=checkout,
        env=process_env,
        workspace_root=root,
        run_info=run_info,
    )


def exec_command(root: Path, name: str, arguments: list[str]) -> None:
    if not arguments:
        raise catalog.WorkspaceError("Pass a command after --")
    context = _execution_context(root, name, None, None)
    env, checkout = context.env, context.checkout
    process_env = engine.execution_environment(env)
    executable = shutil.which(arguments[0], path=process_env["PATH"])
    engine.run([executable or arguments[0], *arguments[1:]], cwd=checkout, env=process_env)


def config_path(
    root: Path,
    checkout: Path,
    manifest: dict[str, Any],
    profile_data: dict[str, Any],
    config: str | None,
    *,
    require_explicit: bool = False,
) -> Path:
    """Resolve explicit and profile-owned benches without guessing hardware."""
    if config is not None:
        config = str(_bench_path(root, checkout, config))
    configured = config or profile_data.get("console", {}).get("config")
    if require_explicit and not configured:
        raise catalog.WorkspaceError(
            "Missing hardware bench configuration: select a prepared profile with "
            "console.config, or pass CONFIG=path/to/bench.local.yaml"
        )
    configured = configured or manifest.get("console", {}).get("config", "autospan.fake.yaml")
    path = Path(configured)
    if not path.is_absolute():
        candidates = [checkout / path]
        if profile_data.get("console", {}).get("config"):
            candidates.append(root / path)
        path = next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
    if not path.is_file():
        raise catalog.WorkspaceError(f"Bench configuration missing: {path}")
    return path


def console(
    root: Path,
    name: str,
    config: str | None,
    arguments: list[str],
    *,
    profile: str | None = None,
    selection: dict | None = None,
) -> None:
    context = _execution_context(root, name, profile, selection)
    env, checkout, manifest = context.env, context.checkout, context.manifest
    profile, profile_data = context.profile, context.scenario_profile()
    if config is None:
        config = bound_config(context.selection, profile)
    if profile_data.get("hardware") and "--hardware" not in arguments:
        arguments = ["--hardware", *arguments]
    if "--hardware" in arguments and not profile_data.get("hardware") and config is None:
        raise catalog.WorkspaceError(
            "Select and bootstrap a hardware profile, or pass CONFIG=bench.local.yaml"
        )
    path = config_path(
        root,
        checkout,
        manifest,
        profile_data,
        config,
        require_explicit="--hardware" in arguments,
    )
    info = context.run_info()
    engine.run_console(
        root, env, checkout, path, [*_profile_options(profile_data), *arguments], info
    )


def freeze(root: Path, name: str) -> Path:
    """Record the prepared source revisions and installed packages for auditing."""
    with engine.operation_lock(root):
        plugin, sources, state, _, _ = _current(root, name)
        if not doctor(root, plugin):
            raise catalog.WorkspaceError("Cannot freeze an unhealthy plugin")
        dest = root / ".generated" / "plugins" / plugin / "snapshot"
        _safe_directory(root, dest)
        dest.mkdir(parents=True, exist_ok=True)
        source_catalog = catalog.read_catalog(root / "repos.local.yaml", root)
        frozen = {
            p["name"]: {
                **source_catalog["repositories"][p["name"]],
                "revision": state["heads"][p["name"]],
            }
            for p in sources
        }
        (dest / "sources-frozen.yaml").write_text(
            catalog.yaml.safe_dump({"schema": 1, "repositories": frozen}, sort_keys=False),
            encoding="utf8",
        )
        engine.atomic_json(dest / "state.json", state)
        env = Path(state["env"])
        (dest / "requirements-frozen.txt").write_text(
            engine.run(
                [str(engine.python_path(env)), "-m", "pip", "freeze"],
                cwd=root,
                output=True,
            )
            + "\n",
            encoding="utf8",
        )
        print(f"Wrote plugin audit snapshot: {dest} (not a portable lockfile)")
        return dest
