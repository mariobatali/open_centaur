"""Runs the Tern window plugin itself in the `luau` runner, against a made-up window."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).parent


def _luau() -> str | None:
    if found := os.environ.get("LUAU") or shutil.which("luau"):
        return found
    tools = (parent / "_toolchains" / "luau" / "luau.exe" for parent in HERE.parents)
    return next((str(exe) for exe in tools if exe.is_file()), None)


def test_plugin(tmp_path):
    if not (luau := _luau()):
        pytest.skip("needs the `luau` runner on PATH, or its path in LUAU")
    plugin = (HERE.parent / "plugin" / "window.luau").read_text(encoding="utf-8")
    test = (HERE / "plugin_test.luau").read_text(encoding="utf-8")
    bundle = tmp_path / "bundle.luau"
    bundle.write_text(test.replace("--[[PLUGIN]]", f"\n{plugin}\n"), encoding="utf-8")
    done = subprocess.run([luau, str(bundle)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.stdout.strip() == "ok", done.stdout + done.stderr
