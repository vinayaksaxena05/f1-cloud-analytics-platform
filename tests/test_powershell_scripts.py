"""Static checks for the Windows launcher scripts (no AWS, no processes started).

Windows PowerShell 5.1 reads BOM-less .ps1 files as the ANSI code page, so any
non-ASCII character can silently corrupt a script: they must be pure ASCII.
Syntax is checked with PowerShell's own parser when powershell.exe is available.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = sorted((Path(__file__).resolve().parents[1] / "scripts").rglob("*.ps1"))


def test_launcher_scripts_exist():
    names = {p.name for p in SCRIPTS}
    assert {"run-apex.ps1", "check-apex.ps1", "deploy-apex.ps1", "stop-apex.ps1", "ApexCommon.ps1"} <= names


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_ascii_only(script: Path):
    data = script.read_bytes()
    bad = [i for i, b in enumerate(data) if b > 127]
    assert not bad, f"{script.name}: non-ASCII byte at offset {bad[0]}"


@pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell not available")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_powershell_parses(script: Path):
    command = (
        "$errors = $null; $tokens = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$tokens, [ref]$errors) | Out-Null; "
        "if ($errors) { $errors | ForEach-Object { $_.ToString() }; exit 1 }"
    )
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("script", [p for p in SCRIPTS if p.name != "ApexCommon.ps1"], ids=lambda p: p.name)
def test_no_secrets_or_credential_flags(script: Path):
    text = script.read_text(encoding="ascii").lower()
    for needle in ("aws_secret_access_key", "aws_access_key_id", "--secret", "akia"):
        assert needle not in text, f"{script.name} references {needle}"
