import json
import subprocess
import sys

from tern_orchestrator import cli, server


def _fake_caps(monkeypatch, *, available=True):
    def caps():
        return {
            "providers": {
                "claude": {
                    "available": available,
                    "login": "claude.ai (max)" if available else None,
                    "default_model": "opus",
                    "default_effort": "medium",
                    "problem": None if available else "not logged in",
                },
                "codex": {
                    "available": available,
                    "login": "Logged in using ChatGPT" if available else None,
                    "default_model": "gpt-6.3-astra",
                    "default_effort": "medium",
                    "problem": None if available else "not logged in",
                },
                "agy": {
                    "available": available,
                    "login": "signed in" if available else None,
                    "default_model": "gemini-helium",
                    "default_effort": "medium",
                    "problem": None if available else "not logged in",
                },
            }
        }

    monkeypatch.setattr(server, "orchestrator_capabilities", caps)


def _patch_cli_binaries(monkeypatch, *, node_ver="v22.15.0", tern_inspect_ok=True, plugins=None):
    plugins = plugins or []

    def fake_which(name):
        if name in ("tern", "node", "uv"):
            return sys.executable
        return None

    def fake_run(cmd, *, timeout=10.0):
        joined = " ".join(cmd)
        if "plugin list --json" in joined:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"plugins": plugins, "problems": []}), stderr=""
            )
        if "--version" in cmd and cmd[0] == sys.executable:
            # Distinguish tern vs node by checking order? Use dedicated _check_* or inspect args:
            return subprocess.CompletedProcess(cmd, 0, stdout=node_ver, stderr="")
        if "inspect" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0 if tern_inspect_ok else 1, stdout="{}" if tern_inspect_ok else "", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.shutil, "which", fake_which)
    monkeypatch.setattr(cli, "_run", fake_run)


def test_setup_dry_run_does_not_write(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "Tern" / "settings.json"
    _patch_cli_binaries(monkeypatch)
    rc = cli.main(["setup", "--dry-run", "--settings", str(settings)])
    assert rc == 0
    assert not settings.exists()
    out = capsys.readouterr().out
    assert "Dry run" in out or "dry-run" in out
    assert "tern-orchestrator" in out


def test_setup_merges_idempotently_and_preserves_existing_keys(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "theme": "Dark",
                "keybinds": {"ctrl+t": "new_tab"},
                "agents": {
                    "mcp": [
                        {"name": "other-mcp", "transport": "stdio", "command": "other", "args": []},
                        {"name": "tern-orchestrator", "transport": "stdio", "command": "old"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    _patch_cli_binaries(monkeypatch)

    assert cli.main(["setup", "--settings", str(settings)]) == 0
    first = json.loads(settings.read_text(encoding="utf-8"))
    assert first["theme"] == "Dark"
    assert first["keybinds"] == {"ctrl+t": "new_tab"}
    assert first["agent_command"] == "tern acp agy --model gemini-4-neon --effort high --mode auto"
    assert first["agents"]["auto_acp"] is True
    mcps = first["agents"]["mcp"]
    assert [m["name"] for m in mcps] == ["other-mcp", "tern-orchestrator"]
    orch = mcps[1]
    assert orch["enabled"] is True
    assert "\\" not in orch["command"]
    assert "\\\\" not in " ".join(orch["args"])
    assert "--directory" in orch["args"]

    # Running a second time is idempotent.
    assert cli.main(["setup", "--settings", str(settings)]) == 0
    second = json.loads(settings.read_text(encoding="utf-8"))
    assert second == first


def test_setup_no_pin_lead_and_empty_mode(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"agent_command": "custom-cmd"}), encoding="utf-8")
    _patch_cli_binaries(monkeypatch)

    assert cli.main(["setup", "--settings", str(settings), "--no-pin-lead"]) == 0
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["agent_command"] == "custom-cmd"

    assert cli.main(["setup", "--settings", str(settings), "--mode", ""]) == 0
    data2 = json.loads(settings.read_text(encoding="utf-8"))
    assert data2["agent_command"] == "tern acp agy --model gemini-4-neon --effort high"


def test_setup_refuses_malformed_json(tmp_path, capsys):
    settings = tmp_path / "settings.json"
    raw = '{"theme": "Dark"}{"extra": true}'
    settings.write_text(raw, encoding="utf-8")

    rc = cli.main(["setup", "--settings", str(settings)])
    assert rc == 1
    assert settings.read_text(encoding="utf-8") == raw
    err = capsys.readouterr().err
    assert "[FAIL]" in err


def test_doctor_catches_malformed_agy_json(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "settings.json"
    agy_settings = tmp_path / "agy.json"
    agy_settings.write_text('{"modelProvider": ""}{"extra": 1}', encoding="utf-8")
    _patch_cli_binaries(monkeypatch)
    _fake_caps(monkeypatch)
    cli.main(["setup", "--settings", str(settings)])
    capsys.readouterr()

    rc = cli.main(
        ["doctor", "--json", "--settings", str(settings), "--agy-settings", str(agy_settings)]
    )
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    agy_check = next(c for c in report["checks"] if c["name"] == "agy-settings")
    assert agy_check["status"] == "FAIL"
    assert "malformed JSON" in agy_check["detail"]


def test_doctor_warns_on_model_provider_and_old_node(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "settings.json"
    agy_settings = tmp_path / "agy.json"
    agy_settings.write_text('{"modelProvider": "gemini"}', encoding="utf-8")
    _patch_cli_binaries(monkeypatch, node_ver="v20.20.2", plugins=[{"id": "orchestrator"}])
    _fake_caps(monkeypatch)
    cli.main(["setup", "--settings", str(settings)])
    capsys.readouterr()

    rc = cli.main(
        ["doctor", "--json", "--settings", str(settings), "--agy-settings", str(agy_settings)]
    )
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in report["checks"]}
    assert checks["agy-settings"]["status"] == "WARN"
    assert "API billing" in checks["agy-settings"]["detail"]
    assert checks["node"]["status"] == "WARN"
    assert "22.15.0" in checks["node"]["detail"]
    assert checks["plugin:orchestrator"]["status"] == "OK"
    assert checks["tern-mcp"]["status"] == "OK"
    assert checks["tern-agent-cmd"]["status"] == "OK"


def test_doctor_human_output_is_ascii_and_reports_api_key_stripping(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "settings.json"
    agy_settings = tmp_path / "agy.json"
    agy_settings.write_text('{"modelProvider": ""}', encoding="utf-8")
    _patch_cli_binaries(monkeypatch, node_ver="v22.15.0")

    # Verify doctor calls server.orchestrator_capabilities (which uses _ask stripping API_KEY_VARS).
    seen = {}

    def fake_caps():
        seen["called"] = True
        return {
            "providers": {
                "claude": {"available": True, "login": "ok", "default_model": "opus", "default_effort": "medium"},
                "codex": {"available": True, "login": "ok", "default_model": "gpt-6.3-astra", "default_effort": "medium"},
                "agy": {"available": True, "login": "ok", "default_model": "gemini-helium", "default_effort": "medium"},
            }
        }

    monkeypatch.setattr(server, "orchestrator_capabilities", fake_caps)
    cli.main(["setup", "--settings", str(settings)])
    capsys.readouterr()

    rc = cli.main(["doctor", "--settings", str(settings), "--agy-settings", str(agy_settings)])
    assert rc == 0
    assert seen.get("called") is True
    out = capsys.readouterr().out
    out.encode("cp1252")  # must be safe on Windows cp1252 consoles
    assert "[OK]" in out
    assert "Summary:" in out


def test_utf16_settings_fail_cleanly_without_traceback(tmp_path, monkeypatch, capsys):
    utf16_tern = tmp_path / "tern-utf16.json"
    utf16_tern.write_bytes('{"theme": "Dark"}'.encode("utf-16"))
    utf16_agy = tmp_path / "agy-utf16.json"
    utf16_agy.write_bytes('{"modelProvider": ""}'.encode("utf-16"))
    _patch_cli_binaries(monkeypatch)
    _fake_caps(monkeypatch)

    assert cli.main(["setup", "--settings", str(utf16_tern)]) == 1
    assert "[FAIL]" in capsys.readouterr().err

    assert (
        cli.main(
            ["doctor", "--json", "--settings", str(utf16_tern), "--agy-settings", str(utf16_agy)]
        )
        == 1
    )
    report = json.loads(capsys.readouterr().out)
    checks = {c["name"]: c for c in report["checks"]}
    assert checks["tern-settings"]["status"] == "FAIL"
    assert checks["agy-settings"]["status"] == "FAIL"
