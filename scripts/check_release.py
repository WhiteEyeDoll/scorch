"""Run automated release checks from a checkout; never publish artifacts."""

import argparse
import email.parser
import os
import posixpath
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Iterator, Sequence
from contextlib import suppress
from itertools import pairwise
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.token import Token

ROOT = Path(__file__).resolve().parents[1]
STAGES = ("all", "quality", "tests", "build", "packages", "audit")
# Git's well-known empty tree: diffing the working tree against it checks
# every line of every tracked file, committed, staged, or not.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
UV_RUN = ("uv", "run", "--no-sync")
# Where the release archives are built, relative to the checkout, and the one
# command that builds them. CI's build job runs this command itself, without
# the project's environment (.github/workflows/ci.yml); change both together.
ARTIFACTS = "dist/release-check"
BUILD = ("uv", "build", "--no-sources", "--out-dir", ARTIFACTS)


# Files the build writes into the source archive; everything else must be a
# file Git tracks, so a cache or a local report next to the sources cannot ship.
_GENERATED = frozenset({"PKG-INFO", "pyproject.toml.orig"})
# The source archive builds and tests Scorch; pyproject.toml chooses the rest.
_SOURCE_REQUIRED = ("README.md", "LICENSE", "SECURITY.md", "pyproject.toml", "uv.lock")
# What tells a type checker the wheel's package carries its own types (PEP 561).
_TYPED_MARKER = "scorch/py.typed"


def _git_files(root: Path, *flags: str) -> tuple[str, ...]:
    """The files ``git ls-files`` lists with ``flags``, sorted, relative to ``root``."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", *flags],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout.decode()
    return tuple(sorted({name for name in listed.split("\0") if name}))


def tracked_files(root: Path) -> frozenset[str]:
    """Every path Git tracks in the checkout, relative to it."""
    return frozenset(_git_files(root))


def unignored_files(root: Path) -> tuple[str, ...]:
    """Every file Git does not ignore, tracked or new, relative to ``root``.

    pylint and codespell are handed these, so they never read the virtual
    environment or build output; ``[tool.codespell]`` skips what is generated.
    """
    return _git_files(root, "--cached", "--others", "--exclude-standard")


def check_artifacts(
    root: Path, directory: Path, tracked: frozenset[str]
) -> tuple[Path, Path]:
    """The built wheel and source archive, once both pass every check.

    ``tracked`` is what Git tracks: the source archive may hold nothing else.
    """
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    wheels = list(directory.glob("*.whl"))
    sources = list(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sources) != 1:
        raise ValueError(
            f"Expected exactly one wheel and one source archive in {directory}; "
            "the build stage writes them"
        )
    wheel, source = wheels[0], sources[0]
    _check_wheel(wheel, project)
    _check_source(source, project, tracked)
    return wheel, source


def _unsafe(path: PurePosixPath) -> bool:
    return path.is_absolute() or ".." in path.parts


def _check_wheel(wheel: Path, project: dict) -> None:
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        if any(_unsafe(PurePosixPath(name)) for name in names):
            raise ValueError("Wheel contains an unsafe path")
        metadata_files = [
            name for name in names if name.endswith(".dist-info/METADATA")
        ]
        if len(metadata_files) != 1:
            raise ValueError("Wheel must contain one distribution metadata file")
        metadata_path = metadata_files[0]
        metadata = email.parser.BytesParser().parsebytes(archive.read(metadata_path))
        dist_info = metadata_path.split("/")[0]
        if not all(name.startswith(("scorch/", dist_info + "/")) for name in names):
            raise ValueError(
                "Wheel contains files outside runtime modules and metadata"
            )
        if dist_info + "/licenses/LICENSE" not in names:
            raise ValueError("Wheel is missing its license")
        # The classifiers say the package is typed; the marker makes it so.
        if _TYPED_MARKER not in names:
            raise ValueError(f"Wheel is missing {_TYPED_MARKER}")
    if (metadata["Name"], metadata["Version"], metadata["Requires-Python"]) != (
        project["name"],
        project["version"],
        project["requires-python"],
    ):
        raise ValueError("Wheel metadata does not match pyproject.toml")


def _check_source_member(
    member: tarfile.TarInfo, prefix: str, tracked: frozenset[str]
) -> None:
    path = PurePosixPath(member.name)
    if _unsafe(path) or member.issym() or member.islnk():
        raise ValueError("Source archive contains an unsafe path")
    if member.isdir():
        return
    relative = member.name.removeprefix(prefix)
    if relative not in tracked and relative not in _GENERATED:
        raise ValueError(f"Source archive contains an untracked file: {relative}")


def _check_source(source: Path, project: dict, tracked: frozenset[str]) -> None:
    with tarfile.open(source) as archive:
        members = archive.getmembers()
        metadata_names = [
            member.name for member in members if member.name.endswith("/PKG-INFO")
        ]
        if len(metadata_names) != 1:
            raise ValueError("Source archive must contain one PKG-INFO file")
        metadata_stream = archive.extractfile(metadata_names[0])
        if metadata_stream is None:
            raise ValueError("Source metadata is not a regular file")
        metadata = email.parser.BytesParser().parsebytes(metadata_stream.read())
        prefix = metadata_names[0].removesuffix("PKG-INFO")
        for member in members:
            _check_source_member(member, prefix, tracked)
        for required in _SOURCE_REQUIRED:
            if prefix + required not in archive.getnames():
                raise ValueError(f"Source archive is missing {required}")
    if (metadata["Name"], metadata["Version"]) != (
        project["name"],
        project["version"],
    ):
        raise ValueError("Source metadata does not match pyproject.toml")


# CommonMark with GitHub's tables. Code spans and blocks hold no links, as in
# `class Step[Item](BaseModel)`, and reference links resolve to their targets.
_MARKDOWN = MarkdownIt("commonmark").enable("table")


def _inline(tokens: Sequence[Token]) -> Iterator[Token]:
    """The inline tokens of a parsed document: text, code spans, links, images."""
    for token in tokens:
        yield from token.children or ()


def _target(token: Token) -> str:
    """Where a link or an image points, as written: the parser percent-encodes it."""
    return unquote(str(token.attrGet("href" if token.type == "link_open" else "src")))


def _relative_links(tokens: Sequence[Token]) -> list[str]:
    """The link and image targets of a document that point into the repository."""
    targets = [
        _target(token)
        for token in _inline(tokens)
        if token.type in {"link_open", "image"}
    ]
    return [
        target
        for target in targets
        if ":" not in (path := target.split("#", 1)[0]) and not path.startswith("/")
    ]


def _heading_text(inline: Token) -> str:
    """A heading as GitHub reads it for its anchor: text and code, no markup."""
    return "".join(
        child.content
        for child in inline.children or ()
        if child.type in {"text", "code_inline"}
    )


def _anchors(tokens: Sequence[Token]) -> frozenset[str]:
    """The anchors GitHub gives a document's headings, repeats numbered."""
    seen: dict[str, int] = {}
    anchors: set[str] = set()
    for opening, inline in pairwise(tokens):
        if opening.type != "heading_open":
            continue
        slug = re.sub(r"[^\w\- ]", "", _heading_text(inline).lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    return frozenset(anchors)


def check_links(root: Path, tracked: frozenset[str]) -> None:
    """Relative links in tracked Markdown documents must reach tracked files,
    and a link's ``#anchor`` into a document must name one of its headings.

    Checked on the checkout, not in the source archive, so a document may link
    to a repository file that does not ship.
    """
    print("\n== Documentation links ==", flush=True)
    directories = {
        str(parent) for name in tracked for parent in PurePosixPath(name).parents
    }
    documents = sorted(name for name in tracked if name.endswith(".md"))
    parsed = {
        name: _MARKDOWN.parse(
            (root / name).read_text(encoding="utf-8", errors="replace")
        )
        for name in documents
    }
    anchors = {name: _anchors(tokens) for name, tokens in parsed.items()}
    dangling: list[str] = []
    for name in documents:
        base = PurePosixPath(name).parent
        for target in _relative_links(parsed[name]):
            path, _, fragment = target.partition("#")
            resolved = posixpath.normpath(str(base / path)) if path else name
            exists = resolved in tracked or resolved in directories
            # Only a document's headings are known; other files take any anchor.
            anchored = not fragment or fragment in anchors.get(resolved, {fragment})
            if not (exists and anchored):
                dangling.append(f"{name} -> {target}")
    if dangling:
        raise ValueError(
            "Documents link to missing files or anchors: " + ", ".join(dangling)
        )


def check_untracked_whitespace(root: Path) -> None:
    """New files are in no diff yet, so each is compared with an empty file."""
    print("\n== Untracked whitespace ==", flush=True)
    for name in _git_files(root, "--others", "--exclude-standard"):
        result = subprocess.run(
            [
                "git",
                "--no-pager",
                "diff",
                "--no-index",
                "--check",
                "--",
                "/dev/null",
                name,
            ],
            cwd=root,
            check=False,
            timeout=60,
        )
        # Any difference sets bit 1; a whitespace error sets bit 2.
        if result.returncode & 2:
            raise ValueError(f"Whitespace errors in untracked file {name}")


def run_check(root: Path, label: str, command: list[str]) -> None:
    """Run ``command`` in ``root`` in its own process group, with a deadline."""
    print(f"\n== {label} ==", flush=True)
    with subprocess.Popen(command, cwd=root, start_new_session=True) as process:
        try:
            returncode = process.wait(timeout=600)
        except subprocess.TimeoutExpired, KeyboardInterrupt:
            # uv and pip can spawn children that must not outlive a failed phase.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise
    if returncode:
        # An inner timeout may fail the check before our deadline, leaving children.
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        raise subprocess.CalledProcessError(returncode, command)


def check_source_tests(source: Path) -> None:
    """Run the test suite from the unpacked source archive, outside the checkout.

    uv builds the archive's own locked environment, so a test that needs a file
    the archive lacks fails here.
    """
    with tempfile.TemporaryDirectory(prefix="scorch-source-check-") as temporary:
        with tarfile.open(source) as archive:
            archive.extractall(temporary, filter="data")
        projects = [path.parent for path in Path(temporary).glob("*/PKG-INFO")]
        if len(projects) != 1:
            raise ValueError("Source archive must unpack into one project")
        run_check(
            projects[0],
            "Tests from the source archive",
            ["uv", "run", "--locked", "pytest"],
        )


def _handed(label: str, files: Sequence[str]) -> Sequence[str]:
    """The files a tool is handed; never none, or it would choose its own."""
    if not files:
        raise ValueError(f"Git lists no files for the {label.lower()} check")
    return files


def _quality(root: Path) -> None:
    run_check(root, "Whitespace", ["git", "--no-pager", "diff", "--check", EMPTY_TREE])
    check_untracked_whitespace(root)
    check_links(root, tracked_files(root))
    # Ruff and ty find their own files: every Python file Git does not ignore.
    run_check(root, "Lint", [*UV_RUN, "ruff", "check"])
    run_check(root, "Formatting", [*UV_RUN, "ruff", "format", "--check"])
    run_check(root, "Types", [*UV_RUN, "ty", "check"])
    # pylint and codespell find none, so they are handed the same files.
    files = unignored_files(root)
    python = [name for name in files if name.endswith(".py")]
    run_check(root, "Duplication", [*UV_RUN, "pylint", *_handed("Duplication", python)])
    run_check(root, "Spelling", [*UV_RUN, "codespell", *_handed("Spelling", files)])


def _tests(root: Path) -> None:
    run_check(
        root,
        "Tests and coverage",
        [*UV_RUN, "pytest", "--cov", "--cov-report=term-missing", "--cov-report=xml"],
    )


def _build(root: Path, artifacts: Path) -> None:
    if artifacts.exists():
        shutil.rmtree(artifacts)
    artifacts.mkdir(parents=True)
    run_check(root, "Python distributions", list(BUILD))


def _packages(root: Path, artifacts: Path) -> None:
    """Check the archives the build stage left, without building them again.

    CI builds them in a job that runs no project code and checks them in
    another, so the archives a release ships are exactly the ones built there.
    """
    print("\n== Archive contents and metadata ==", flush=True)
    wheel, source = check_artifacts(root, artifacts, tracked_files(root))
    run_check(
        root,
        "Clean pip installations",
        [*UV_RUN, "python", "scripts/check_install.py", str(wheel), str(source)],
    )
    check_source_tests(source)
    print(f"\nPython artifacts: {artifacts}")


def _audit(root: Path, work: Path) -> None:
    work.mkdir(parents=True, exist_ok=True)
    requirements = work / "runtime-requirements.txt"
    run_check(
        root,
        "Export locked runtime dependencies",
        [
            "uv",
            "export",
            "--locked",
            "--no-default-groups",
            "--no-emit-project",
            "--no-header",
            "--no-annotate",
            "--quiet",
            "--output-file",
            str(requirements),
        ],
    )
    run_check(
        root,
        "Dependency vulnerabilities",
        [
            *UV_RUN,
            "pip-audit",
            "--requirement",
            str(requirements),
            "--require-hashes",
            "--strict",
            "--progress-spinner",
            "off",
            "--cache-dir",
            str(work / "audit-cache"),
            "--format",
            "json",
            "--output",
            str(work / "dependency-audit.json"),
        ],
    )


def check_release(root: Path, stage: str = "all") -> None:
    if stage not in STAGES:
        raise ValueError(f"Unknown release-check stage: {stage}")
    if not hasattr(os, "killpg"):
        raise ValueError("Release checks require POSIX process groups")
    work = root / ".cache/release-check"
    artifacts = root / ARTIFACTS
    if not all(
        path.resolve().is_relative_to(root.resolve()) for path in (work, artifacts)
    ):
        raise ValueError("Release output directories must be inside the checkout")

    sync = ["uv", "sync", "--locked"]
    if stage in ("all", "audit"):
        sync.extend(["--group", "release"])
    run_check(root, "Locked dependencies", sync)
    if stage in ("all", "quality"):
        _quality(root)
    if stage in ("all", "tests"):
        _tests(root)
    if stage in ("all", "build"):
        _build(root, artifacts)
    if stage in ("all", "packages"):
        _packages(root, artifacts)
    if stage in ("all", "audit"):
        _audit(root, work)
    print(f"\nAutomated checks passed ({stage}).")
    print(
        "Manual security, history/secrets, licensing, and publishing review is "
        "still required."
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=STAGES, default="all")
    args = parser.parse_args(argv)
    try:
        check_release(ROOT, args.stage)
    except KeyboardInterrupt:
        print("Release check interrupted", file=sys.stderr)
        return 130
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
        ValueError,
    ) as error:
        print(f"Release check failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
