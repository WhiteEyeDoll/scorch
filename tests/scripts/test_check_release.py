"""Release automation stays local under test and rejects unintended archive content."""

import io
import os
import signal
import subprocess
import sys
import tarfile
import time
import zipfile
from contextlib import suppress
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts import check_release


def make_project(root: Path, *, readme: str = "readme") -> None:
    """Write and track the files the checks read, as a Git checkout would."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "scorch"\nversion = "0.1.0"\nrequires-python = ">=3.14"\n'
    )
    (root / "README.md").write_text(readme)
    for name in ("LICENSE", "SECURITY.md", "uv.lock"):
        (root / name).write_text(name)
    workflow = root / ".github/workflows/ci.yml"
    workflow.parent.mkdir(parents=True, exist_ok=True)
    workflow.write_text("jobs: {}\n")
    (root / "module.py").write_text("")
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "--all"], check=True)


def make_archives(
    root: Path,
    directory: Path,
    *,
    wheel_extra: str | None = None,
    source_extra: str | None = None,
    missing: str | None = None,
    version: str = "0.1.0",
) -> tuple[Path, Path]:
    make_project(root)
    directory.mkdir(parents=True, exist_ok=True)
    metadata = f"Name: scorch\nVersion: {version}\nRequires-Python: >=3.14\n"
    wheel = directory / "scorch-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("scorch/__init__.py", "")
        if missing != "py.typed":
            archive.writestr("scorch/py.typed", "")
        archive.writestr("scorch-0.1.0.dist-info/METADATA", metadata)
        if missing != "wheel-license":
            archive.writestr("scorch-0.1.0.dist-info/licenses/LICENSE", "MIT")
        if wheel_extra:
            archive.writestr(wheel_extra, "unexpected")
    source = directory / "scorch-0.1.0.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        contents = {
            "PKG-INFO": metadata,
            "README.md": "readme",
            "LICENSE": "MIT",
            "SECURITY.md": "policy",
            "pyproject.toml": "project",
            "uv.lock": "lock",
        }
        for name, content in contents.items():
            if name == missing:
                continue
            data = content.encode()
            member = tarfile.TarInfo("scorch-0.1.0/" + name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        if source_extra:
            member = tarfile.TarInfo(source_extra)
            member.size = 0
            archive.addfile(member, io.BytesIO())
    return wheel, source


def _never_run(root: Path, label: str, command: list[str]) -> None:
    pytest.fail(f"ran {label}")


def check(root: Path) -> tuple[Path, Path]:
    return check_release.check_artifacts(
        root, root / "dist", check_release.tracked_files(root)
    )


def test_current_runtime_and_source_archives_are_accepted(tmp_path: Path) -> None:
    expected = make_archives(tmp_path, tmp_path / "dist")
    assert check(tmp_path) == expected


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"wheel_extra": "tests/private.py"}, "outside runtime"),
        ({"wheel_extra": "scorch/../outside"}, "unsafe path"),
        ({"missing": "wheel-license"}, "missing its license"),
        ({"missing": "py.typed"}, "missing scorch/py.typed"),
        ({"version": "9.0.0"}, "Wheel metadata"),
        ({"source_extra": "../outside"}, "unsafe path"),
        ({"source_extra": "/outside"}, "unsafe path"),
        ({"source_extra": "scorch-0.1.0/.cache/secret"}, "untracked file"),
        (
            {"source_extra": "scorch-0.1.0/tests/.ruff_cache/0.17.3/123"},
            "untracked file: tests/.ruff_cache",
        ),
        ({"source_extra": "scorch-0.1.0/config.yaml"}, "untracked file"),
        ({"source_extra": "scorch-0.1.0/tests/preview.json"}, "untracked file"),
        ({"source_extra": "scorch-0.1.0/.env"}, "untracked file"),
        ({"missing": "SECURITY.md"}, "missing SECURITY.md"),
        ({"missing": "uv.lock"}, "missing uv.lock"),
        ({"missing": "PKG-INFO"}, "one PKG-INFO"),
    ],
)
def test_unintended_artifacts_fail_closed(
    tmp_path: Path, options, message: str
) -> None:
    make_archives(tmp_path, tmp_path / "dist", **options)
    with pytest.raises(ValueError, match=message):
        check(tmp_path)


@pytest.mark.parametrize(
    ("readme", "dangling"),
    [
        ("# Install\n[policy](SECURITY.md#reporting) [top](#install)", False),
        ("[policy](SECURITY.md#no-such-heading)", True),
        ("# Install\n[top](#instal)", True),  # codespell:ignore instal
        # Repeated headings get numbered anchors; code is not a heading.
        ("# Notes\n# Notes\n[second](#notes-1)", False),
        ("```\n# not a heading\n```\n[code](#not-a-heading)", True),
        ("[site](https://example.com/x) [mail](mailto:someone@example.com)", False),
        ("[license](./LICENSE)", False),
        # Tracked but not shipped: links are checked on the checkout.
        ("[ci](.github/workflows/ci.yml) [workflows](.github/workflows/)", False),
        ("[local](notes.md)", True),
        ("[outside](../elsewhere.md)", True),
        ("Generic `class Step[Item](BaseModel)` and ``a[b](c)``", False),
        ("```python\nvalue = table[key](argument)\n```\n", False),
        ("~~~\nx[y](z)\n~~~\n[real](missing.md)", True),
        # Reference links, images, and bracketed destinations are links too.
        ("[policy][p]\n\n[p]: SECURITY.md#reporting", False),
        ("[policy][p]\n\n[p]: missing.md", True),
        ("![logo](missing.png)", True),
        ("[spaced](<missing file.md>)", True),
        # An anchor comes from a heading's text, not its markup or targets.
        ("# See [the `policy`](SECURITY.md)\n[top](#see-the-policy)", False),
        ("Install\n=======\n[top](#install)", False),
    ],
)
def test_documents_may_link_only_to_tracked_files(
    tmp_path: Path, readme: str, dangling: bool
) -> None:
    make_project(tmp_path, readme=readme)
    (tmp_path / "SECURITY.md").write_text("# Security policy\n\n## Reporting\n")
    # Present in the checkout, but Git does not track it.
    (tmp_path / "notes.md").write_text("notes")
    tracked = check_release.tracked_files(tmp_path)
    if dangling:
        with pytest.raises(ValueError, match=r"README\.md -> "):
            check_release.check_links(tmp_path, tracked)
    else:
        check_release.check_links(tmp_path, tracked)


def test_missing_artifacts_are_rejected(tmp_path: Path) -> None:
    make_archives(tmp_path, tmp_path / "dist")
    (tmp_path / "dist/scorch-0.1.0-py3-none-any.whl").unlink()
    with pytest.raises(ValueError, match="exactly one wheel"):
        check(tmp_path)


def test_pipeline_reuses_tools_and_preserves_unrelated_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "dist/release-check"
    artifacts.mkdir(parents=True)
    (artifacts / "stale.whl").touch()
    unrelated = tmp_path / "dist/keep.txt"
    unrelated.write_text("keep")
    commands: list[list[str]] = []
    unpacked: list[Path] = []

    def fake_run(root: Path, label: str, command: list[str]) -> None:
        commands.append(command)
        if label == "Tests from the source archive":
            # The archive's own copy, outside the checkout, while it exists.
            assert not root.is_relative_to(tmp_path)
            assert (root / "uv.lock").read_text() == "lock"
            unpacked.append(root)
            return
        assert root == tmp_path
        if command[:2] == ["uv", "build"]:
            make_archives(root, root / command[command.index("--out-dir") + 1])

    monkeypatch.setattr(check_release, "run_check", fake_run)
    make_project(tmp_path)
    check_release.check_release(tmp_path)
    assert commands[0] == ["uv", "sync", "--locked", "--group", "release"]
    assert any("pytest" in command and "--cov" in command for command in commands)
    assert ["uv", "run", "--locked", "pytest"] in commands
    assert len(unpacked) == 1
    assert not unpacked[0].exists()
    install = next(
        command for command in commands if "scripts/check_install.py" in command
    )
    assert all(Path(path).parent == artifacts for path in install[-2:])
    export = next(command for command in commands if command[:2] == ["uv", "export"])
    assert "--locked" in export
    assert "--no-emit-project" in export
    assert "--no-default-groups" in export
    audit = next(command for command in commands if "pip-audit" in command)
    assert "--require-hashes" in audit
    assert "--strict" in audit
    assert "--fix" not in audit
    assert unrelated.read_text() == "keep"
    assert not (artifacts / "stale.whl").exists()


def test_failed_check_stops_before_later_phases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []

    def fail(root: Path, label: str, command: list[str]) -> None:
        commands.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(check_release, "run_check", fail)
    with pytest.raises(subprocess.CalledProcessError):
        check_release.check_release(tmp_path)
    assert len(commands) == 1


def test_cache_symlink_cannot_redirect_output_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (external / "keep.txt").write_text("keep")
    (root / "dist").symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="inside the checkout"):
        check_release.check_release(root)
    assert (external / "keep.txt").read_text() == "keep"


@pytest.mark.parametrize("stage", ["quality", "tests", "build", "packages", "audit"])
def test_stages_run_only_their_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    artifacts = tmp_path / check_release.ARTIFACTS
    # The packages stage checks archives an earlier build left.
    make_archives(tmp_path, artifacts)
    existing = artifacts / "existing.txt"
    existing.write_text("keep")
    labels: list[str] = []
    commands: list[list[str]] = []

    def fake_run(root: Path, label: str, command: list[str]) -> None:
        labels.append(label)
        commands.append(command)
        if command[:2] == ["uv", "build"]:
            make_archives(tmp_path, artifacts)

    monkeypatch.setattr(check_release, "run_check", fake_run)
    check_release.check_release(tmp_path, stage)
    expected = {
        "quality": [
            "Whitespace",
            "Lint",
            "Formatting",
            "Types",
            "Duplication",
            "Spelling",
        ],
        "tests": ["Tests and coverage"],
        "build": ["Python distributions"],
        "packages": ["Clean pip installations", "Tests from the source archive"],
        "audit": ["Export locked runtime dependencies", "Dependency vulnerabilities"],
    }
    assert labels == ["Locked dependencies", *expected[stage]]
    assert commands[0] == ["uv", "sync", "--locked"] + (
        ["--group", "release"] if stage == "audit" else []
    )
    # Only a build replaces the archive directory.
    assert existing.exists() == (stage != "build")
    assert (tmp_path / ".cache/release-check").exists() == (stage == "audit")
    by_label = dict(zip(labels, commands, strict=True))
    if stage == "build":
        assert by_label["Python distributions"] == list(check_release.BUILD)
    if stage == "quality":
        # pylint is handed the Python files only.
        assert by_label["Duplication"] == [*check_release.UV_RUN, "pylint", "module.py"]
        # codespell is handed every file Git does not ignore.
        spelling = by_label["Spelling"]
        assert spelling[: len(check_release.UV_RUN) + 1] == [
            *check_release.UV_RUN,
            "codespell",
        ]
        assert "pyproject.toml" in spelling
        # The working tree against the empty tree: every tracked line.
        assert commands[1] == [
            "git",
            "--no-pager",
            "diff",
            "--check",
            check_release.EMPTY_TREE,
        ]


@pytest.mark.parametrize(
    ("content", "refused"),
    [("clean\n", False), ("trailing  \n", True), ("blank at end\n\n", True)],
    ids=["clean", "trailing-space", "blank-line-at-end"],
)
def test_untracked_files_are_checked_for_whitespace(
    tmp_path: Path, content: str, refused: bool
) -> None:
    make_project(tmp_path)
    (tmp_path / "new.py").write_text(content)
    if refused:
        with pytest.raises(ValueError, match=r"new\.py"):
            check_release.check_untracked_whitespace(tmp_path)
    else:
        check_release.check_untracked_whitespace(tmp_path)


def test_the_duplication_and_spelling_checks_read_every_file_git_does_not_ignore(
    tmp_path: Path,
) -> None:
    make_project(tmp_path)
    for name in ("src/tracked.py", "tests/new.py", "build/ignored.py", "notes.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    (tmp_path / ".gitignore").write_text("build/\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "src/tracked.py"], check=True)
    unignored = check_release.unignored_files(tmp_path)
    assert {"src/tracked.py", "tests/new.py", "notes.txt", ".gitignore"} <= set(
        unignored
    )
    assert "build/ignored.py" not in unignored


def test_a_tool_is_never_run_without_files_to_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(tmp_path)
    (tmp_path / "module.py").unlink()
    subprocess.run(["git", "-C", str(tmp_path), "add", "--all"], check=True)
    labels: list[str] = []
    monkeypatch.setattr(
        check_release, "run_check", lambda root, label, command: labels.append(label)
    )
    # Handed no Python files, pylint would check nothing and pass.
    with pytest.raises(ValueError, match="no files for the duplication check"):
        check_release.check_release(tmp_path, "quality")
    assert "Duplication" not in labels


def test_the_whitespace_step_covers_staged_and_unstaged_edits(tmp_path: Path) -> None:
    make_project(tmp_path)
    command = ["git", "--no-pager", "diff", "--check", check_release.EMPTY_TREE]
    assert subprocess.run(command, cwd=tmp_path, check=False).returncode == 0
    (tmp_path / "README.md").write_text("staged  \n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "README.md"], check=True)
    assert subprocess.run(command, cwd=tmp_path, check=False).returncode != 0


def test_unknown_stage_is_rejected_before_running_tools(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unknown release-check stage"):
        check_release.check_release(tmp_path, "unknown")
    assert list(tmp_path.iterdir()) == []


def test_a_system_without_process_groups_is_refused_before_running_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(check_release.os, "killpg")
    monkeypatch.setattr(check_release, "run_check", _never_run)
    with pytest.raises(ValueError, match="POSIX process groups"):
        check_release.check_release(tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("projects", [0, 2])
def test_source_tests_need_exactly_one_unpacked_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, projects: int
) -> None:
    source = tmp_path / "scorch.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        for index in range(projects):
            member = tarfile.TarInfo(f"scorch-{index}/PKG-INFO")
            archive.addfile(member, io.BytesIO())
    monkeypatch.setattr(check_release, "run_check", _never_run)
    with pytest.raises(ValueError, match="one project"):
        check_release.check_source_tests(source)


def test_command_execution_is_bounded_and_uses_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = MagicMock(spec=subprocess.Popen)
    process.__enter__.return_value = process
    process.wait.return_value = 0

    def fake_popen(command, *, cwd, start_new_session):
        assert command == ["uv", "sync", "--locked"]
        assert cwd == tmp_path
        assert start_new_session
        return process

    monkeypatch.setattr(check_release.subprocess, "Popen", fake_popen)
    check_release.run_check(tmp_path, "dependencies", ["uv", "sync", "--locked"])
    process.wait.assert_called_once_with(timeout=600)


def test_nonzero_command_status_is_propagated(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        check_release.run_check(tmp_path, "failure", [sys.executable, "-c", "exit(7)"])
    assert error.value.returncode == 7


@pytest.mark.parametrize("failure", ["timeout", "interrupt", "exit"])
def test_failed_command_kills_descendants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    ready = tmp_path / "ready"
    go = tmp_path / "go"
    leaked = tmp_path / "leaked"
    child = (
        "import time; from pathlib import Path; "
        f"Path({str(ready)!r}).touch(); "
        f"go = Path({str(go)!r}); "
        "deadline = time.monotonic() + 5\n"
        "while not go.exists() and time.monotonic() < deadline: time.sleep(0.01)\n"
        f"if go.exists(): Path({str(leaked)!r}).touch()\n"
    )
    parent = (
        "import subprocess, sys; "
        f"child = subprocess.Popen([sys.executable, '-c', {child!r}]); "
        + ("sys.exit(7)" if failure == "exit" else "child.wait()")
    )
    original_popen = subprocess.Popen
    processes: list[subprocess.Popen[bytes]] = []

    def start_process(
        command: list[str], *, cwd: Path, start_new_session: bool
    ) -> subprocess.Popen[bytes]:
        process = original_popen(command, cwd=cwd, start_new_session=start_new_session)
        processes.append(process)
        original_wait = process.wait

        def wait(timeout: float | None = None) -> int:
            if timeout is None:
                return original_wait()
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert ready.exists(), "Descendant did not start"
            if failure == "exit":
                return original_wait(timeout)
            if failure == "interrupt":
                raise KeyboardInterrupt
            raise subprocess.TimeoutExpired(command, timeout)

        monkeypatch.setattr(process, "wait", wait)
        return process

    monkeypatch.setattr(check_release.subprocess, "Popen", start_process)
    try:
        expected_error = {
            "timeout": subprocess.TimeoutExpired,
            "interrupt": KeyboardInterrupt,
            "exit": subprocess.CalledProcessError,
        }[failure]
        with pytest.raises(expected_error):
            check_release.run_check(tmp_path, "failed", [sys.executable, "-c", parent])
        assert processes[0].returncode == (7 if failure == "exit" else -signal.SIGKILL)
        go.touch()
        time.sleep(0.3)
        assert not leaked.exists(), "Descendant survived process-group cleanup"
    finally:
        for process in processes:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def test_main_returns_interrupted_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(root: Path, stage: str) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(check_release, "check_release", interrupt)
    assert check_release.main([]) == 130
    assert "interrupted" in capsys.readouterr().err


def test_main_returns_failure_for_a_failed_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(root: Path, stage: str) -> None:
        raise ValueError("invalid archive")

    monkeypatch.setattr(check_release, "check_release", fail)
    assert check_release.main([]) == 1
    assert "Release check failed" in capsys.readouterr().err


@pytest.mark.parametrize("stage", check_release.STAGES)
def test_main_selects_stage(monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    calls: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        check_release, "check_release", lambda root, stage: calls.append((root, stage))
    )
    assert check_release.main([] if stage == "all" else ["--stage", stage]) == 0
    assert calls == [(check_release.ROOT, stage)]
