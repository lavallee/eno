import subprocess
import sys

from eno import __version__


def test_cli_version():
    proc = subprocess.run(
        [sys.executable, "-m", "eno.cli", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == f"eno {__version__}"
