import secrets
import subprocess
import tempfile
from pathlib import Path

import click

IDENTITY_NAME = "OpenSkydive Local Signing"
OPENSSL = "/usr/bin/openssl"
CERTIFICATE_DAYS = 3650
LOGIN_KEYCHAIN = Path("~/Library/Keychains/login.keychain-db")
CERTIFICATE_EXTENSIONS = (
    "keyUsage=critical,digitalSignature",
    "extendedKeyUsage=critical,codeSigning",
    "basicConstraints=critical,CA:false",
)
MISSING_IDENTITY = (
    f"The signing identity {IDENTITY_NAME!r} is missing. "
    "Run `uv run python -m open_skydive.signing` once, then build again."
)


@click.command()
def main() -> None:
    if has_identity():
        click.echo(f"{IDENTITY_NAME} is already in the login keychain.")
        return
    create_identity()
    click.echo(f"{IDENTITY_NAME} is now in the login keychain.")


def has_identity() -> bool:
    result = subprocess.run(
        ["security", "find-identity", "-v", "-p", "codesigning"],
        check=True,
        capture_output=True,
        text=True,
    )
    return f'"{IDENTITY_NAME}"' in result.stdout


def require_identity() -> None:
    if not has_identity():
        raise click.ClickException(MISSING_IDENTITY)


def create_identity() -> None:
    keychain = str(LOGIN_KEYCHAIN.expanduser())
    password = secrets.token_hex(16)
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        key, certificate, bundle = work / "key.pem", work / "cert.pem", work / "identity.p12"
        extensions = [arg for extension in CERTIFICATE_EXTENSIONS for arg in ("-addext", extension)]
        run_tool(
            [OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes"]
            + ["-keyout", str(key), "-out", str(certificate)]
            + ["-days", str(CERTIFICATE_DAYS), "-subj", f"/CN={IDENTITY_NAME}", *extensions]
        )
        run_tool(
            [OPENSSL, "pkcs12", "-export", "-inkey", str(key), "-in", str(certificate)]
            + ["-name", IDENTITY_NAME, "-out", str(bundle), "-passout", f"pass:{password}"]
        )
        run_tool(
            ["security", "import", str(bundle), "-k", keychain, "-P", password]
            + ["-T", "/usr/bin/codesign"]
        )
        run_tool(
            ["security", "add-trusted-cert", "-r", "trustRoot", "-p", "codeSign"]
            + ["-k", keychain, str(certificate)]
        )


def sign(bundle: Path, identity: str) -> None:
    run_tool(["codesign", "--force", "--deep", "-s", identity, str(bundle)])


def run_tool(command: list[str]) -> None:
    subprocess.run(command, check=True, capture_output=True, text=True)


if __name__ == "__main__":
    main()
