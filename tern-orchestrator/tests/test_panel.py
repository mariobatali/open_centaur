import json
import os
from pathlib import Path

from tern_orchestrator import cli, panel, providers, server


def test_panel_comes_from_the_shared_registry():
    path = panel.routes_path()
    assert path is not None and path.name == "routes.toml"
    for name, p in providers.PROVIDERS.items():
        slot = panel.SLOTS[panel.DEFAULT_SLOTS[name]]
        assert slot["provider"] == name
        assert p.default_model == slot["model"]
        assert slot["model"] in p.recommended_models


def test_nested_inside_open_centaur_finds_routes_and_keeps_workspace_outside_git(tmp_path, monkeypatch):
    outer = tmp_path / "workspace" / "open_centaur"
    routes = outer / "core" / "routes.toml"
    routes.parent.mkdir(parents=True)
    routes.write_text("", encoding="utf-8")
    limits = outer / "tern-plugins" / "limits"
    limits.mkdir(parents=True)
    pkg_root = outer / "tern-orchestrator"
    module = pkg_root / "src" / "tern_orchestrator" / "panel.py"
    module.parent.mkdir(parents=True)
    monkeypatch.delenv("CENTAUR_ROUTES", raising=False)
    monkeypatch.setattr(panel, "__file__", str(module))
    assert panel.routes_path() == routes
    # Worktrees and handoffs must live beside open_centaur, never inside it.
    assert panel.workspace_root(pkg_root) == tmp_path / "workspace"
    # Standalone checkout (no ../core/routes.toml) keeps its direct parent.
    standalone = tmp_path / "other" / "tern_orchestrator"
    standalone.mkdir(parents=True)
    assert panel.workspace_root(standalone) == tmp_path / "other"
    monkeypatch.setattr(cli, "_REPO_ROOT", pkg_root)
    targets = {pid: path for pid, _, path in cli._plugin_targets()}
    assert targets["orchestrator"] == pkg_root / "plugin"
    assert targets["quota"] == limits


def test_a_worktree_far_from_the_registry_finds_it_through_the_main_checkout(tmp_path, monkeypatch):
    routes = tmp_path / "ws" / "centaur_style" / "core" / "routes.toml"
    routes.parent.mkdir(parents=True)
    routes.write_text("", encoding="utf-8")
    tree = tmp_path / "t3" / "worktrees" / "tern_orchestrator" / "x"
    module = tree / "src" / "tern_orchestrator" / "panel.py"
    module.parent.mkdir(parents=True)
    monkeypatch.delenv("CENTAUR_ROUTES", raising=False)
    monkeypatch.setattr(panel, "__file__", str(module))
    assert panel.routes_path() is None
    git_dir = tmp_path / "ws" / "tern_orchestrator" / ".git" / "worktrees" / "x"
    for recorded in (git_dir.as_posix(), Path(os.path.relpath(git_dir, tree)).as_posix()):
        (tree / ".git").write_text(f"gitdir: {recorded}\n", encoding="utf-8")
        assert panel.routes_path() == routes


def test_a_changed_registry_moves_every_default(tmp_path):
    routes = tmp_path / "routes.toml"
    routes.write_text('[slots.opus]\nprovider = "claude"\nmodel = "claude-next"\n', encoding="utf-8")
    slots = panel.load_slots(routes)
    assert panel.default_model("claude", slots) == "claude-next"
    assert panel.models("claude", slots) == ("claude-next",)
    # A slot that moved to another provider is not used as this provider's default.
    slots["opus"]["provider"] = "codex"
    assert panel.default_model("claude", slots) == "opus"


def test_missing_or_broken_registry_still_leaves_working_defaults(tmp_path):
    broken = tmp_path / "routes.toml"
    broken.write_text("[slots.opus\n", encoding="utf-8")
    for path in (tmp_path / "absent.toml", broken):
        slots = panel.load_slots(path)
        assert slots == {}
        assert panel.default_model("claude", slots) == "opus"
        assert panel.default_model("codex", slots) is None  # the CLI's own default
        assert panel.models("agy", slots) == ()


def test_quota_report_keeps_the_probe_contract(monkeypatch, capsys):
    def described(p):
        if p.name == "codex":
            return {"available": False, "problem": "quota exhausted: 5h 100% used"}
        windows = [
            {"label": "5h", "used_percent": 91.0, "expired": p.name == "agy"},
            {"label": "7d", "used_percent": 12.5},
            {"label": "7d Sonnet", "used_percent": 99.0},
        ]
        return {"available": True, "quota": {"windows": windows}}

    monkeypatch.setattr(server, "_describe", described)
    assert cli.main(["quota", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["claude"] == {"available": True, "session_used": 91.0, "week_used": 12.5, "problem": None}
    assert out["agy"]["session_used"] == 0.0  # that window has already reset
    assert out["codex"]["available"] is False
    assert out["codex"]["session_used"] is None
    assert cli.main(["quota"]) == 0
    assert "OUT: quota exhausted" in capsys.readouterr().out


def test_capabilities_carry_the_tern_lane_rules(monkeypatch):
    monkeypatch.setattr(server, "_describe", lambda p: {"available": True})
    monkeypatch.setattr(server.tern, "find_blocks", lambda _: [])
    monkeypatch.setattr(server.tern, "version", lambda: "test")
    rules = " ".join(server.orchestrator_capabilities()["lane_rules"])
    assert "compact=true" in rules and "round N:" in rules
    assert "wait_command" in rules
