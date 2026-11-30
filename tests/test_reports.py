"""Final reports preserve pytest verdicts and correlate completed evidence exactly."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

from aworkspace import catalog, engine, reports


def pytest_html(path, outcomes=None):
    data = {
        "tests": {
            name: [{"result": outcome, "extras": [], "log": "original traceback"}]
            for name, outcome in (outcomes or {"test_peer": "Passed"}).items()
        }
    }
    path.write_text(
        '<html><head></head><body><div id="data-container" data-jsonblob="'
        + html.escape(json.dumps(data), quote=True)
        + '"></div></body></html>'
    )


def report_data(path):
    return json.loads(html.unescape(re.search(r'data-jsonblob="([^"]*)"', path.read_text())[1]))


def evidence(directory, *, outcome="passed", artifacts=()):
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(
        json.dumps({"run_id": directory.name, "outcome": outcome, "artifacts": list(artifacts)})
    )
    write_events(directory, [])


def event(name, time, *, test="test_peer", step="Connect <peer>", **attributes):
    return {
        "name": name,
        "monotonic_ns": int(time * 1e9),
        "source": "ble",
        "test_id": test,
        "step_id": step,
        "attributes": {"step": step, **attributes},
    }


def write_events(directory, events):
    manifest = json.loads((directory / "manifest.json").read_text())
    events = [*events, event("run_finished", 100, test=None, outcome=manifest["outcome"])]
    for item in events:
        item["run_id"] = manifest["run_id"]
    (directory / "events.jsonl").write_text("\n".join(map(json.dumps, events)))


def test_expandable_steps_links_escaping_and_repeated_labels(tmp_path):
    output = tmp_path / "report.html"
    pytest_html(output)
    run = tmp_path / "evidence" / "run"
    artifacts = [
        {
            "artifact_id": name,
            "path": name + " #.pcap",
            "size": 3,
            "complete": True,
            "context": {"test_id": test},
        }
        for name, test in (("one", "test_peer"), ("two", "test_peer"), ("serial", None))
    ]
    evidence(run, artifacts=artifacts)
    for artifact in artifacts:
        (run / artifact["path"]).write_bytes(b"123")
    write_events(
        run,
        [
            event("step_started", 1),
            event("step_started", 2, step="Capture"),
            event("artifact_committed", 3, step="Capture", artifact_id="one"),
            event("step_finished", 4, step="Capture", outcome="passed"),
            event("step_started", 5, step="Capture"),
            event("artifact_committed", 6, step="Capture", artifact_id="two"),
            event("step_finished", 7, step="Capture", outcome="passed"),
            event("step_finished", 8, outcome="passed"),
        ],
    )
    reports.enrich(output, run)
    reports.enrich(output, run)
    document = output.read_text()
    row = report_data(output)["tests"]["test_peer"][0]
    assert row["result"] == "Passed" and row["log"] == "original traceback"
    assert len(row["extras"]) == 1
    details = row["extras"][0]["content"]
    assert "Connect &lt;peer&gt;" in details and "↳ Capture" in details
    assert "7.000" in details and details.count("2.000") == 2
    assert details.count("one%20%23.pcap") == details.count("two%20%23.pcap") == 1
    assert "serial" not in details
    assert document.count('id="autospan-evidence-summary"') == 1
    assert "Session evidence and serial logs" in document
    for href in re.findall(r'href="([^"]*)"', document + details):
        assert (output.parent / unquote(html.unescape(href))).is_file()


def test_teardown_failure_incomplete_and_skipped_tests_are_visible(tmp_path):
    output = tmp_path / "report.html"
    pytest_html(output, {"test_peer": "Passed", "test_skipped": "Skipped"})
    run = tmp_path / "run"
    evidence(run, outcome="failed")
    write_events(
        run,
        [
            event("step_started", 1),
            event("step_finished", 2, outcome="failed", error='<script>alert("x")</script>'),
            event("step_started", 3, step="Unfinished"),
            event("step_started", 4, test=None, step="Session teardown"),
            event(
                "step_finished",
                5,
                test=None,
                step="Session teardown",
                outcome="failed",
                error="close failed",
            ),
            event("component_close_failed", 6, test=None, error="serial close failed"),
        ],
    )
    reports.enrich(output, run)
    data = report_data(output)["tests"]
    details = data["test_peer"][0]["extras"][0]["content"]
    assert "FAILED" in details and "INCOMPLETE" in details
    assert "&lt;script&gt;" in details and "<script>" not in details
    assert data["test_peer"][0]["result"] == "Passed"
    assert data["test_skipped"][0]["result"] == "Skipped"
    assert "No named steps recorded" in data["test_skipped"][0]["extras"][0]["content"]
    assert "Final run verdict: FAILED" in output.read_text()
    assert "Session teardown" in output.read_text() and "close failed" in output.read_text()
    assert "component_close_failed: serial close failed" in output.read_text()


def test_manifest_paths_cannot_escape_run(tmp_path):
    output = tmp_path / "report.html"
    pytest_html(output)
    run = tmp_path / "run"
    evidence(
        run,
        artifacts=[
            {
                "artifact_id": "bad",
                "path": "../../outside.txt",
                "complete": True,
                "size": 1,
                "context": {},
            }
        ],
    )
    with pytest.raises(ValueError, match="escapes evidence"):
        reports.enrich(output, run)


@pytest.mark.parametrize("exitcode", [0, 1])
@pytest.mark.parametrize("use_workspace_root", [False, True])
def test_hosted_report_finalizes_after_command_and_preserves_exitcode(
    tmp_path, monkeypatch, exitcode, use_workspace_root
):
    root = tmp_path / "workspace" if use_workspace_root else None
    output = tmp_path / "report.html"
    pytest_html(output)  # A stale report must not be reused.
    args = [
        "python",
        "-m",
        "autospan",
        "test",
        "--config",
        "bench.yaml",
        "--",
        "--html",
        output.name,
    ]

    def run(command, **kwargs):
        assert output.is_file()
        parent = Path(command[command.index("--evidence-dir") + 1])
        assert parent.is_relative_to((root or tmp_path) / "artifacts/evidence")
        pytest_html(
            Path(command[-1].split("=", 1)[1]), {"test_peer": "Failed" if exitcode else "Passed"}
        )
        evidence(parent / "run", outcome="failed" if exitcode else "passed")
        if exitcode:
            raise subprocess.CalledProcessError(exitcode, command)

    monkeypatch.setattr(engine, "_run_report_child", run)
    if exitcode:
        with pytest.raises(subprocess.CalledProcessError) as exc:
            engine.run_hosted_tests(args, cwd=tmp_path, env={}, workspace_root=root)
        assert exc.value.returncode == exitcode
    else:
        engine.run_hosted_tests(args, cwd=tmp_path, env={}, workspace_root=root)
    assert "Final run verdict: " + ("FAILED" if exitcode else "PASSED") in output.read_text()


def test_unfinalized_evidence_is_not_reported_as_complete(tmp_path, monkeypatch):
    output = tmp_path / "report.html"
    monkeypatch.setattr(
        engine,
        "_run_report_child",
        lambda args, **kwargs: pytest_html(Path(args[-1].split("=", 1)[1])),
    )
    with pytest.raises(catalog.WorkspaceError, match="incomplete"):
        engine.run_hosted_tests(
            ["python", "-m", "autospan", "test", "--", f"--html={output}"],
            cwd=tmp_path,
            env={},
        )
    assert "Evidence report incomplete" in output.read_text()


@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("explicit", [False, True])
def test_collection_does_not_replace_report(tmp_path, monkeypatch, hosted, explicit):
    output = tmp_path / "report.html"
    output.write_text("previous report")
    calls = []
    monkeypatch.setattr(engine, "run", lambda args, **kwargs: calls.append(args))
    command = ["autospan", "test", "--"] if hosted else ["pytest"]
    args = ["python", "-m", *command, *([f"--html={output}"] if explicit else []), "--co"]
    runner = engine.run_hosted_tests if hosted else engine.run_pytest
    runner(args, cwd=tmp_path, env={})
    if hosted:
        i = args.index("--")
        args[i:i] = ["--evidence-dir", str(tmp_path / "artifacts/collections")]
    assert calls == [[*args, "-p", "no:html", "-p", "pytest_html.plugin", "--html="]]
    assert output.read_text() == "previous report"


def test_auto_reports_keep_previous_runs_and_log_failed_runs(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    child = (
        "import pathlib,sys; "
        "report=pathlib.Path(sys.argv[-1].split('=',1)[1]); "
        "report.write_text('<html>result</html>'); "
        "print('child stdout'); print('child stderr', file=sys.stderr); "
        "print(report); sys.exit(int(sys.argv[1]))"
    )
    base = tmp_path / "artifacts/runs"
    latest = base / "latest.txt"
    context = {"cwd": checkout, "env": os.environ.copy(), "workspace_root": tmp_path}

    args = [sys.executable, "-c", child]
    engine.run_pytest([*args, "0", "--html=auto"], **context)
    passed = base / latest.read_text().strip()
    with pytest.raises(subprocess.CalledProcessError, match="exit status 3"):
        engine.run_pytest([*args, "3", "--html", "auto"], **context)
    failed = base / latest.read_text().strip()

    assert passed != failed
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", passed.name)
    assert (passed / "report.html").is_file()
    for directory, status, exit_code in [(passed, "passed", 0), (failed, "failed", 3)]:
        metadata = json.loads((directory / "run.json").read_text())
        assert (metadata["status"], metadata["exit_code"]) == (status, exit_code)
        assert metadata["report_available"] and metadata["log_available"]
        log = (directory / "run.log").read_text()
        assert "child stdout" in log and "child stderr" in log and ".report-" not in log

    monkeypatch.setattr(engine, "run", lambda *args, **kwargs: None)
    engine.run_pytest([*args, "0", "--html=auto", "--collect-only"], **context)
    assert latest.read_text().strip() == failed.name
    assert set(base.iterdir()) == {passed, failed, latest}


def test_short_artifact_root_override(tmp_path, monkeypatch):
    workspace = tmp_path / "deep" / "nested" / "workspace"
    workspace.mkdir(parents=True)
    short_root = tmp_path / "out"
    monkeypatch.setenv("AUTOSPAN_ARTIFACTS_ROOT", str(short_root))
    with engine._record_test_run(workspace, {"project": "long-project-name"}, config=None) as (
        run,
        metadata,
    ):
        assert run.is_relative_to(short_root / "runs")
        assert metadata["project"] == "long-project-name"
    assert (short_root / "runs" / "latest.txt").is_file()
    assert not (workspace / "artifacts").exists()


def test_artifact_root_requires_absolute_override(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOSPAN_ARTIFACTS_ROOT", "relative/path")
    with pytest.raises(catalog.WorkspaceError, match="absolute"):
        engine.artifacts_root(tmp_path)


def test_automatic_preflight_defers_required_gate_coverage_to_execution(tmp_path):
    options = ["--hardware", "--require-gate", "hardware", "--require-gate=custom"]
    command = engine._TestCommand(["autospan", "test", "--"], options, [])
    collection = command.collection(tmp_path)
    assert "--hardware" in collection
    assert "--require-gate" not in collection
    assert "--require-gate=custom" not in collection
    assert command.arguments()[-4:] == options


def test_auto_report_stores_selection_not_raw_command(tmp_path, monkeypatch):
    cwd = tmp_path / "checkout"
    cwd.mkdir()

    def run_child(command, *, cwd, env, hidden, log):
        pytest_html(Path(hidden))

    monkeypatch.setattr(engine, "_run_report_child", run_child)
    engine.run_pytest(
        ["python", "-m", "pytest", "tests/test_live.py", "-k", "live", "--html=auto"],
        cwd=cwd,
        env={},
        workspace_root=tmp_path,
        run_info={
            "project": "example",
            "mode": "development",
            "test_paths": ["tests/test_live.py"],
            "environment_fingerprint": "env-key",
            "source_dirty": {"example": True},
        },
    )
    base = tmp_path / "artifacts/runs"
    record = json.loads((base / (base / "latest.txt").read_text().strip() / "run.json").read_text())
    assert record["mode"] == "development"
    assert record["environment_fingerprint"] == "env-key"
    assert record["source_dirty"] == {"example": True}
    assert record["execution"]["markers"] is None
    assert record["execution"]["keyword"] == "live"
    assert record["execution"]["test_paths"] == ["tests/test_live.py"]
    assert "raw_arguments" not in record


def test_auto_hosted_report_keeps_bench_digest_and_linked_evidence(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    config = checkout / "bench.yaml"
    config.write_bytes(b"components: {}\n")

    def run_child(command, *, cwd, env, hidden, log):
        evidence_root = Path(command[command.index("--evidence-dir") + 1])
        assert (evidence_root.parent / "run.log").is_file()
        evidence(evidence_root / "hosted")
        pytest_html(Path(hidden))

    monkeypatch.setattr(engine, "_run_report_child", run_child)
    engine.run_hosted_tests(
        ["python", "-m", "autospan", "test", "--config", "bench.yaml", "--", "--html=auto"],
        cwd=checkout,
        env={},
        workspace_root=tmp_path,
        run_info={"project": "demo", "profile": "lab", "source_revisions": {"demo": "abc"}},
    )
    base = tmp_path / "artifacts/runs"
    directory = base / (base / "latest.txt").read_text().strip()
    metadata = json.loads((directory / "run.json").read_text())
    assert metadata["config_sha256"] == hashlib.sha256(config.read_bytes()).hexdigest()
    assert metadata["source_revisions"] == {"demo": "abc"}
    assert metadata["profile"] == "lab"
    document = (directory / "report.html").read_text()
    for target in ("evidence/hosted/manifest.json", "run.json", "run.log"):
        assert f'href="{target}"' in document


def test_run_log_write_failure_does_not_interrupt_child(tmp_path, monkeypatch, capsys):
    class BrokenLog:
        def __init__(self, stream):
            self.stream = stream

        def write(self, line):
            if self.stream.tell():
                raise OSError("disk full")
            self.stream.write(line)

        def close(self):
            self.stream.close()

    original_open = Path.open

    def open_path(path, *args, **kwargs):
        if path.name == "run.log" and args == ("w",):
            return BrokenLog(original_open(path, *args, **kwargs))
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    child = (
        "import pathlib,sys; "
        "print('setup'); "
        "pathlib.Path(sys.argv[-1].split('=',1)[1]).write_text('<html>result</html>'); "
        "print('cleanup'); sys.exit(3)"
    )
    with pytest.raises(subprocess.CalledProcessError, match="exit status 3"):
        engine.run_pytest(
            [sys.executable, "-c", child, "--html=auto"],
            cwd=tmp_path,
            env=os.environ.copy(),
            workspace_root=tmp_path,
        )
    captured = capsys.readouterr()
    assert "setup" in captured.out and "cleanup" in captured.out
    assert captured.err.count("Cannot save complete test log") == 1
    assert "disk full" in captured.err
    runs = tmp_path / "artifacts/runs"
    directory = runs / (runs / "latest.txt").read_text().strip()
    assert (directory / "report.html").is_file()
    metadata = json.loads((directory / "run.json").read_text())
    assert metadata["exit_code"] == 3 and "disk full" in metadata["log_error"]
    assert metadata["log_available"] and (directory / "run.log").read_text() == "setup\n"


def test_failed_run_keeps_exit_status_when_latest_pointer_cannot_be_written(
    tmp_path, monkeypatch, capsys
):
    original_publish = reports.publish

    def publish(source, destination):
        if destination.name == "latest.txt":
            raise OSError("pointer cannot be replaced")
        original_publish(source, destination)

    def run_child(args, **kwargs):
        pytest_html(Path(kwargs["hidden"]))
        raise subprocess.CalledProcessError(3, args)

    monkeypatch.setattr(reports, "publish", publish)
    monkeypatch.setattr(engine, "_run_report_child", run_child)
    with pytest.raises(subprocess.CalledProcessError, match="exit status 3"):
        engine.run_pytest(
            ["python", "-m", "pytest", "--html=auto"], cwd=tmp_path, env={}, workspace_root=tmp_path
        )
    (directory,) = (tmp_path / "artifacts/runs").iterdir()
    metadata = json.loads((directory / "run.json").read_text())
    assert (metadata["status"], metadata["exit_code"]) == ("failed", 3)
    assert "pointer cannot be replaced" in capsys.readouterr().err


def test_failed_json_write_preserves_previous_record_and_cleans_up(tmp_path):
    record = tmp_path / "run.json"
    record.write_text('{"status":"running"}')
    with pytest.raises(TypeError, match="JSON serializable"):
        engine.atomic_json(record, {"status": object()})
    assert json.loads(record.read_text()) == {"status": "running"}
    assert list(tmp_path.iterdir()) == [record]


@pytest.mark.skipif(os.name != "posix" or not shutil.which("make"), reason="GNU Make required")
@pytest.mark.parametrize("autoload", [False, True])
@pytest.mark.parametrize(
    "mode",
    ["report", "report-with-terminator", "collect", "collect-with-report", "collect-from-ini"],
)
def test_report_plugin_loading_avoids_stdlib_collision(tmp_path, capfd, autoload, mode):
    """Exercise real pytest loading with a local reporter entry point, without pip."""
    original = Path(__file__).resolve().parents[1]
    (tmp_path / "Makefile").write_bytes((original / "Makefile").read_bytes())
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ws.py").write_text("import json,sys; print(json.dumps(sys.argv[1:]))\n")
    result = subprocess.run(
        ["make", "--no-print-directory", "test", f"PYTHON={sys.executable}", "REPORT=report.html"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
    )
    forwarded = json.loads(result.stdout)
    options = forwarded[forwarded.index("--") + 1 :] if mode != "collect" else []
    collect_only = mode.startswith("collect")
    if mode == "collect-from-ini":
        (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = --collect-only\n")
    elif collect_only:
        options.append("--collect-only")

    # Model pytest-html's actual module/entry-point names. Real pytest must load
    # it exactly once even when stdlib html was imported before pytest started.
    package = tmp_path / "pytest_html"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "fixtures.py").touch()
    (package / "plugin.py").write_text(
        "from pathlib import Path\n"
        "def pytest_addoption(parser):\n"
        "    parser.addoption('--html', dest='htmlpath')\n"
        "    parser.addoption('--self-contained-html', action='store_true')\n"
        "def pytest_sessionfinish(session):\n"
        "    path = session.config.getoption('htmlpath')\n"
        "    if path:\n"
        "        Path(path).write_text('<html>completed report</html>')\n"
    )
    (tmp_path / "fixture_metadata.py").touch()
    distribution = tmp_path / "workspace_report_fixture-1.0.dist-info"
    distribution.mkdir()
    (distribution / "METADATA").write_text("Name: workspace-report-fixture\nVersion: 1.0\n")
    (distribution / "entry_points.txt").write_text(
        "[pytest11]\nhtml = pytest_html.plugin\nmetadata = fixture_metadata\n"
    )
    (tmp_path / "test_case.py").write_text("def test_case():\n    assert True\n")
    output = tmp_path / "report.html"
    output.write_text("previous report")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(tmp_path)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "" if autoload else "1"
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    engine.run_pytest(
        [
            sys.executable,
            "-c",
            "import html,sys,pytest; sys.exit(pytest.main(sys.argv[1:]))",
            "-q",
            "-W",
            "error::pytest.PytestAssertRewriteWarning",
            *options,
            *(["--"] if mode == "report-with-terminator" else []),
            "test_case.py",
        ],
        cwd=tmp_path,
        env=env,
    )
    captured = capfd.readouterr()
    assert "PytestAssertRewriteWarning" not in captured.out + captured.err
    expected = "previous report" if collect_only else "<html>completed report</html>"
    assert output.read_text() == expected


@pytest.mark.parametrize("exitcode", [0, 1])
def test_plain_pytest_reports_stage_results_without_hosted_evidence(
    tmp_path, monkeypatch, exitcode
):
    output = tmp_path / "report.html"
    output.write_text("stale report")

    def run(command, **kwargs):
        assert output.is_file()
        assert "--evidence-dir" not in command
        pytest_html(Path(command[-1].split("=", 1)[1]))
        if exitcode:
            raise subprocess.CalledProcessError(exitcode, command)

    monkeypatch.setattr(engine, "_run_report_child", run)
    args = ["python", "-m", "pytest", f"--html={output}"]
    if exitcode:
        with pytest.raises(subprocess.CalledProcessError) as caught:
            engine.run_pytest(args, cwd=tmp_path, env={})
        assert caught.value.returncode == exitcode
    else:
        engine.run_pytest(args, cwd=tmp_path, env={})
    assert "data-jsonblob" in output.read_text()
    assert "incomplete" not in output.read_text()


def test_original_test_failure_survives_incomplete_marker_failure(tmp_path, monkeypatch, capsys):
    original = subprocess.CalledProcessError(2, ["pytest"])

    def fail(*args, **kwargs):
        raise original

    monkeypatch.setattr(engine, "_run_report_child", fail)
    monkeypatch.setattr(
        reports, "mark_incomplete", lambda *args: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(subprocess.CalledProcessError) as caught:
        engine.run_hosted_tests(
            ["python", "-m", "autospan", "test", "--", "--html=report.html"], cwd=tmp_path, env={}
        )
    assert caught.value is original
    assert "disk full" in capsys.readouterr().err


def test_spawn_error_produces_current_diagnostic_report(tmp_path, monkeypatch):
    output = tmp_path / "report.html"
    output.write_text("stale passing report")
    original = FileNotFoundError("interpreter vanished")

    def fail(*args, **kwargs):
        raise original

    monkeypatch.setattr(engine, "_run_report_child", fail)
    with pytest.raises(FileNotFoundError) as caught:
        engine.run_hosted_tests(
            ["python", "-m", "autospan", "test", "--", f"--html={output}"], cwd=tmp_path, env={}
        )
    assert caught.value is original
    assert "stale passing" not in output.read_text()
    assert "interpreter vanished" in output.read_text()


@pytest.mark.parametrize("automatic", [False, True])
def test_concurrent_reports_never_combine_other_runs_results(tmp_path, monkeypatch, automatic):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2)
    output = tmp_path / "report.html"
    original_enrich = reports.enrich

    def enrich(report, directory):
        # Both children have written before enrichment starts. A shared output
        # necessarily contains the other child's results for one of the runs.
        assert set(report_data(report)["tests"]) == {directory.name}
        original_enrich(report, directory)

    def run(command, **kwargs):
        parent = Path(command[command.index("--evidence-dir") + 1])
        identifier = parent.parent.name if automatic else parent.name
        destination = Path(
            [arg.split("=", 1)[1] for arg in command if arg.startswith("--html=")][-1]
        )
        pytest_html(destination, {identifier: "Passed"})
        evidence(parent / identifier)
        barrier.wait(timeout=3)

    monkeypatch.setattr(engine, "_run_report_child", run)
    monkeypatch.setattr(reports, "enrich", enrich)

    def invoke():
        engine.run_hosted_tests(
            [
                "python",
                "-m",
                "autospan",
                "test",
                "--",
                "--html=auto" if automatic else f"--html={output}",
            ],
            cwd=tmp_path,
            env={},
            workspace_root=tmp_path,
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(invoke) for _ in range(2)]
        for future in futures:
            future.result(5)
    if automatic:
        runs = tmp_path / "artifacts/runs"
        run_dirs = sorted(path for path in runs.iterdir() if path.is_dir())
        assert len(run_dirs) == 2
        assert (runs / "latest.txt").read_text().strip() in {path.name for path in run_dirs}
        for path in run_dirs:
            report = path / "report.html"
            assert set(report_data(report)["tests"]) == {path.name}
            assert json.loads((path / "run.json").read_text())["status"] == "passed"
    else:
        (identifier,) = report_data(output)["tests"]
        assert f"Run {identifier}." in output.read_text()


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_report_publication_recovers_from_windows_file_contention(tmp_path, monkeypatch, winerror):
    output = tmp_path / "report.html"
    original_replace = Path.replace
    attempts = []

    def replace(source, destination):
        attempts.append(source)
        if len(attempts) <= 2:
            error = PermissionError("Another publisher holds the destination")
            error.winerror = winerror
            raise error
        return original_replace(source, destination)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(
        engine,
        "_run_report_child",
        lambda args, **kwargs: pytest_html(Path(args[-1].split("=", 1)[1])),
    )
    engine.run_pytest(["python", "-m", "pytest", f"--html={output}"], cwd=tmp_path, env={})
    assert report_data(output)["tests"]["test_peer"][0]["result"] == "Passed"
    assert len(attempts) == 3 and len(set(attempts)) == 1
    assert not list(tmp_path.glob(".report-*.html"))


@pytest.mark.parametrize("winerror", [None, 5, 32, 33])
@pytest.mark.parametrize("exitcode", [0, 1])
def test_report_publication_failure_is_bounded_and_retains_results(
    tmp_path, monkeypatch, capsys, winerror, exitcode
):
    output = tmp_path / "report.html"
    attempts = []
    original_error = PermissionError("Report is locked")
    if winerror is not None:
        original_error.winerror = winerror

    def replace(source, destination):
        attempts.append(source)
        raise original_error

    def run(args, **kwargs):
        pytest_html(Path(args[-1].split("=", 1)[1]))
        if exitcode:
            raise subprocess.CalledProcessError(exitcode, args)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(engine, "_run_report_child", run)
    error_type = subprocess.CalledProcessError if exitcode else catalog.WorkspaceError
    with pytest.raises(error_type) as caught:
        engine.run_pytest(["python", "-m", "pytest", f"--html={output}"], cwd=tmp_path, env={})
    if exitcode:
        assert caught.value.returncode == exitcode
    else:
        assert caught.value.__cause__ is original_error
    if winerror is None:
        assert len(attempts) == 1
    else:
        assert 1 < len(attempts) <= 10
    assert len(set(attempts)) == 1
    assert not output.exists()
    (pending,) = tmp_path.glob(".report-*.html")
    assert report_data(pending)["tests"]["test_peer"][0]["result"] == "Passed"
    assert "Final HTML report:" not in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="Windows denies replacement of open files")
def test_native_windows_report_publication_waits_for_reader(tmp_path):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    pending, output = tmp_path / "pending.html", tmp_path / "report.html"
    pending.write_text("complete new report")
    output.write_text("previous complete report")
    started = Event()

    def publish():
        started.set()
        reports.publish(pending, output)

    with ThreadPoolExecutor(1) as pool:
        with output.open("rb"):
            future = pool.submit(publish)
            assert started.wait(timeout=5)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.1)
        future.result(timeout=5)
    assert output.read_text() == "complete new report"
    assert not pending.exists()


@pytest.mark.parametrize("kind", ["truncated", "wrong-run", "wrong-verdict"])
def test_rejects_unfinalized_or_mixed_events(tmp_path, kind):
    output = tmp_path / "report.html"
    pytest_html(output)
    run = tmp_path / "run"
    evidence(run)
    path = run / "events.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    if kind == "truncated":
        records = []
    elif kind == "wrong-run":
        records[-1]["run_id"] = "another-run"
    else:
        records[-1]["attributes"]["outcome"] = "failed"
    path.write_text("\n".join(map(json.dumps, records)))
    with pytest.raises(ValueError, match="finalized evidence"):
        reports.enrich(output, run)


def test_report_deletion_failure_stops_before_running_tests(tmp_path, monkeypatch):
    output = tmp_path / "report.html"
    output.mkdir()
    monkeypatch.setattr(engine, "run", lambda *a, **kw: pytest.fail("tests must not start"))
    with pytest.raises(catalog.WorkspaceError, match="previous HTML report.*tests not started"):
        engine.run_hosted_tests(
            ["python", "-m", "autospan", "test", "--", f"--html={output}"], cwd=tmp_path, env={}
        )
