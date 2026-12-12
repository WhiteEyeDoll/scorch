import os

import pytest

from scorch.application.config import config_file
from tests.support.cli_harness import ConfigDirCli, json_output

PRIVATE_ARGUMENT = "synthetic_private_argument"


@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize(
    "args",
    [
        ["--timeout", PRIVATE_ARGUMENT, "messages", "delete", "--preview"],
        ["config", "set", "timeout", PRIVATE_ARGUMENT],
        ["auth", "check", PRIVATE_ARGUMENT],
        [PRIVATE_ARGUMENT],
        [f"--{PRIVATE_ARGUMENT}"],
        ["messages", f"--{PRIVATE_ARGUMENT}"],
        ["messages", "delete", "--preview", f"--{PRIVATE_ARGUMENT}"],
        ["messages", "delete", "--preview", "--before", PRIVATE_ARGUMENT],
        ["messages", "delete", "--preview", "--after", PRIVATE_ARGUMENT],
        ["messages", "delete", "--preview", "--older-than", PRIVATE_ARGUMENT],
        ["auth", "--token", PRIVATE_ARGUMENT],
        ["config", "--include"],
        ["--provider", PRIVATE_ARGUMENT],
    ],
)
def test_usage_failures_do_not_echo_private_arguments(
    *, tmp_path, monkeypatch, output_format, args
):
    # Loading this configuration would fail differently: invalid arguments
    # are refused before any configuration is read.
    config_file(tmp_path).write_text("- not a mapping\n", encoding="utf-8")
    cli = ConfigDirCli(monkeypatch, config_dir=tmp_path)
    result = cli.invoke(["--output-format", output_format, *args])
    assert result.exit_code == 2, result.output
    assert PRIVATE_ARGUMENT not in result.output
    assert "Traceback" not in result.output
    assert "mapping" not in result.output
    if output_format == "json":
        error = json_output(result)["error"]
        assert error["code"] == "usage_error"
        assert error["message"]
    else:
        assert result.stdout == ""
        assert result.stderr


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (
            ["messages", "delete", "--preview", "--workspace", PRIVATE_ARGUMENT],
            "--workspace is an option for scorch itself; put it before the command",
        ),
        (
            ["auth", "login", "--no-colour"],
            "--no-colour is an option for scorch itself; put it before the command",
        ),
        (
            ["messages", "delete", "--preview", f"--{PRIVATE_ARGUMENT}"],
            "Unknown option.",
        ),
        (
            ["messages", f"--{PRIVATE_ARGUMENT}"],
            (
                "messages names what to do with a subcommand, delete or redact, and "
                "takes its options after it."
            ),
        ),
        # A group's subcommands come first: they change what the option
        # meant, as config add include changes the inclusions.
        (
            ["config", "--include", PRIVATE_ARGUMENT],
            (
                "config names what to do with a subcommand, list, show, get, add, "
                "remove, clear, set, or unset, and takes its options after it. "
                "--include is an option of messages delete"
            ),
        ),
        (
            ["config", "--timeout", "45"],
            (
                "set, or unset, and takes its options after it. --timeout is an "
                "option for scorch itself"
            ),
        ),
        (["messages", PRIVATE_ARGUMENT], "Unknown command."),
        ([PRIVATE_ARGUMENT], "Unknown command."),
        ([], "Missing command."),
        # An option Scorch takes elsewhere is named with where it belongs.
        (
            ["messages", "--max-messages", PRIVATE_ARGUMENT],
            (
                "--max-messages is an option of messages delete and messages "
                "redact, not of messages."
            ),
        ),
        (
            ["config", "add", "include", "--whole-files"],
            "--whole-files is an option of files delete, not of config add.",
        ),
        (
            ["--scan", "reactions", "remove"],
            "--scan is an option of reactions remove, not of scorch itself.",
        ),
        # A missing argument or option value is named.
        (["config", "add"], "Missing include|exclude."),
        (["config", "add", "include"], "Missing REFERENCE."),
        (["config", "set"], "Missing KEY. Use 'scorch config set --help'"),
        (["messages", "delete", "--before"], "--before needs a value."),
        (["--timeout"], "--timeout needs a value."),
    ],
)
def test_usage_failures_name_their_kind_but_only_scorch_defined_names(
    *, tmp_path, monkeypatch, args, expected
):
    cli = ConfigDirCli(monkeypatch, config_dir=tmp_path)
    result = cli.invoke(["--output-format", "json", *args])
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "usage_error"
    assert expected in error["message"]
    assert PRIVATE_ARGUMENT not in result.output


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root can read a directory without permissions"
)
def test_an_unreadable_config_dir_says_so_without_naming_it(tmp_path, monkeypatch):
    directory = tmp_path / f"{PRIVATE_ARGUMENT}-config"
    directory.mkdir(mode=0o000)
    cli = ConfigDirCli(monkeypatch, config_dir=directory)
    try:
        result = cli.invoke(
            ["--output-format", "json", "messages", "delete", "--preview"]
        )
    finally:
        directory.chmod(0o700)
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "usage_error"
    assert error["message"].startswith("--config-dir must be a directory you can read")
    assert PRIVATE_ARGUMENT not in result.output
