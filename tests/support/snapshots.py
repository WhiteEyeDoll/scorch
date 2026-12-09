"""Golden files of what a command shows its user, kept by syrupy.

A snapshot is not a freeze: it makes every visible change show up in review.
Rerun with ``pytest --snapshot-update`` to rewrite the files and delete the
ones no test uses any more, then read the diff and say in the commit message
why the output changed. A run without it fails on a changed, missing, or
unused snapshot.
"""

import json
import re

from syrupy.extensions.single_file import SingleFileSnapshotExtension, WriteMode
from typer.testing import Result


class TextSnapshot(SingleFileSnapshotExtension):
    """One snapshot per file, as UTF-8 text, such as a command's output."""

    _write_mode = WriteMode.TEXT
    file_extension = "txt"


class YamlSnapshot(TextSnapshot):
    """A YAML file a command wrote, such as pins.yaml, beside its output."""

    file_extension = "yaml"


def _readable(stream: str) -> str:
    # JSON documents are one line each; indent them so a diff shows the field.
    # Trailing spaces are dropped so the files pass `git diff --check`; Rich
    # pads table cells with them, and they carry nothing a user sees.
    lines = []
    for line in stream.splitlines():
        try:
            document = json.loads(line)
        except ValueError:
            lines.append(line.rstrip())
        else:
            lines.append(json.dumps(document, indent=2, ensure_ascii=False))
    return "\n".join(lines).rstrip("\n")


def render_result(result: Result, *, replacements: dict[str, str] | None = None) -> str:
    """The exit code, stdout, and stderr of one invocation as snapshot text.

    Empty streams leave no blank line, so files pass ``git diff --check``.
    """
    sections = [
        f"exit code: {result.exit_code}",
        "--- stdout ---",
        _readable(result.stdout),
        "--- stderr ---",
        _readable(result.stderr),
    ]
    text = "\n".join(section for section in sections if section) + "\n"
    for old, new in (replacements or {}).items():
        text = text.replace(old, new)
    return text


def steady_duration(rendered: str) -> str:
    """``rendered`` with every run's duration, and each phase's, as zero,
    its only varying values."""
    rendered = re.sub(
        r'"duration_seconds": [0-9.]+', '"duration_seconds": 0.0', rendered
    )
    rendered = re.sub(
        r"^Time by phase: .*$",
        lambda line: re.sub(r"[0-9.]+ s\b", "0.0 s", line.group()),
        rendered,
        flags=re.MULTILINE,
    )
    return re.sub(r"Time taken: [0-9.]+ seconds( ─+)?", _zero_time_taken, rendered)


def _zero_time_taken(match: re.Match[str]) -> str:
    """The time taken as zero; in a panel's bottom edge, the edge keeps its
    length."""
    zero = "Time taken: 0.00 seconds"
    if match.group(1) is None:
        return zero
    return f"{zero} {'─' * (len(match.group()) - len(zero) - 1)}"
