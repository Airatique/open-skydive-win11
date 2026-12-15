import subprocess
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from open_skydive import signing

FOUND = (
    '  1) 3F2A0B "Apple Development: someone"\n'
    '  2) 9C11D4 "OpenSkydive Local Signing"\n'
    "     2 valid identities found\n"
)
NOT_FOUND = '  1) 3F2A0B "Apple Development: someone"\n     1 valid identities found\n'


def finding(output: str):
    def run(command, **kwargs):
        assert command == ["security", "find-identity", "-v", "-p", "codesigning"]
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")

    return run


@pytest.mark.parametrize(("output", "expected"), [(FOUND, True), (NOT_FOUND, False)])
def test_the_identity_counts_only_when_codesign_can_use_it(
    monkeypatch: pytest.MonkeyPatch, output: str, *, expected: bool
) -> None:
    monkeypatch.setattr(signing.subprocess, "run", finding(output))

    assert signing.has_identity() is expected


def test_a_missing_identity_names_the_command_that_creates_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signing, "has_identity", lambda: False)

    with pytest.raises(click.ClickException, match="uv run python -m open_skydive.signing"):
        signing.require_identity()


def test_creating_an_identity_imports_a_code_signing_certificate_and_trusts_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands = []
    kept = tmp_path / "cert.pem"

    def run(command: list[str]) -> None:
        commands.append(command)
        if command[0] == signing.OPENSSL:
            subprocess.run(command, check=True, capture_output=True)
            if command[1] == "req":
                kept.write_bytes(Path(command[command.index("-out") + 1]).read_bytes())

    monkeypatch.setattr(signing, "run_tool", run)

    signing.create_identity()

    text = subprocess.run(
        [signing.OPENSSL, "x509", "-in", str(kept), "-noout", "-text"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "CN=OpenSkydive Local Signing" in text
    assert "Code Signing" in text
    assert "CA:FALSE" in text
    keychain = str(Path("~/Library/Keychains/login.keychain-db").expanduser())
    imported, trusted = commands[2], commands[3]
    assert imported[:2] == ["security", "import"]
    assert imported[imported.index("-k") + 1] == keychain
    assert imported[imported.index("-T") + 1] == "/usr/bin/codesign"
    assert trusted[:2] == ["security", "add-trusted-cert"]
    assert trusted[trusted.index("-p") + 1] == "codeSign"
    assert not Path(imported[2]).exists()


def test_the_command_leaves_an_existing_identity_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signing, "has_identity", lambda: True)
    monkeypatch.setattr(signing, "create_identity", lambda: pytest.fail("created a second one"))

    result = CliRunner().invoke(signing.main)

    assert result.exit_code == 0
    assert "already in the login keychain" in result.output


def test_the_command_creates_a_missing_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    created = []
    monkeypatch.setattr(signing, "has_identity", lambda: False)
    monkeypatch.setattr(signing, "create_identity", lambda: created.append(True))

    result = CliRunner().invoke(signing.main)

    assert result.exit_code == 0
    assert created == [True]
