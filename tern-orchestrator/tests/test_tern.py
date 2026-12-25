import json
import subprocess

import pytest

from tern_orchestrator import DelegateError, tern, worker

WORKER = [
    "python.exe",
    "-I",
    "-m",
    "tern_orchestrator.worker",
    "C:\\work\\.state\\jobs\\claude-1a2b3c\\turn-1",
]


def _inspect(monkeypatch, doc):
    out = doc if isinstance(doc, str) else json.dumps(doc)
    monkeypatch.setattr(tern, "_tern", lambda *a: out)


def _tree(*panes):
    return {"sessions": [{"tabs": [{"panes": [{"id": i, "args": a} for i, a in panes]}]}]}


def test_find_blocks_matches_only_the_exact_worker(monkeypatch):
    _inspect(
        monkeypatch,
        _tree(
            (1, ["cat", ".state/jobs/claude-1a2b3c/turn-1/stdout.log"]),
            (2, WORKER),
            (3, ["grep", "-r", "claude-1a2b3c", "."]),
            (4, ["python.exe", "-I", "-m", "tern_orchestrator.worker", "/s/jobs/claude-1a2b3cd/turn-1"]),
            (5, ["python.exe", "-m", "tern_orchestrator.worker", "/s/jobs/claude-1a2b3c/turn-2"]),
            (6, ["vim", "/s/jobs/claude-1a2b3c/turn-1"]),
            (
                7,
                [
                    "-NoExit",
                    "-Command",
                    "C:\\py\\python.exe -I -m tern_orchestrator.worker C:\\s\\jobs\\claude-1a2b3c\\turn-1",
                ],
            ),
            (
                8,
                [
                    "-NoExit",
                    "-Command",
                    "C:\\py\\python.exe -I -m tern_orchestrator.worker C:\\s\\jobs\\claude-1a2b3c\\turn-1; exit $LASTEXITCODE",
                ],
            ),
            (9, ["-NoExit", "-Command", "rg tern_orchestrator.worker C:\\s\\jobs\\claude-1a2b3c\\turn-1"]),
        ),
    )
    assert tern.find_blocks("claude-1a2b3c") == [2, 5, 7, 8]


def test_find_blocks_empty_marker_is_a_liveness_ping(monkeypatch):
    _inspect(monkeypatch, _tree((1, ["pwsh"]), (2, WORKER)))
    assert tern.find_blocks("") == [1, 2]
    _inspect(monkeypatch, {"sessions": []})
    assert tern.find_blocks("") == []


def test_find_blocks_rejects_malformed_json(monkeypatch):
    _inspect(monkeypatch, "not json{")
    with pytest.raises(DelegateError, match="invalid JSON"):
        tern.find_blocks("claude-1a2b3c")


def test_tern_oserror_becomes_delegate_error(monkeypatch):
    monkeypatch.setattr(tern, "_exe", lambda: "tern")

    def boom(*a, **k):
        raise PermissionError("access denied")

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(DelegateError, match="could not be started"):
        tern.version()


def test_tern_timeout_becomes_delegate_error(monkeypatch):
    monkeypatch.setattr(tern, "_exe", lambda: "tern")

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("tern", 30)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(DelegateError, match="within 30s"):
        tern.close(3)


@pytest.mark.parametrize(
    "out",
    ["garbage", "{}", "[1, 2]", '{"block": "7"}', '{"block": true}', '{"block": null}', '{"block": 1.5}'],
)
def test_new_tab_rejects_bad_answers(monkeypatch, tmp_path, out):
    monkeypatch.setattr(tern, "_tern", lambda *a: out)
    with pytest.raises(DelegateError):
        tern.new_tab(tmp_path, ["python.exe", "-m", "x"])


def test_new_tab_returns_int_block(monkeypatch, tmp_path):
    monkeypatch.setattr(tern, "_tern", lambda *a: '{"block": 12}')
    assert tern.new_tab(tmp_path, ["python.exe", "-m", "x"]) == 12


def test_a_parked_worker_is_found(monkeypatch):
    """Tern lists every block in `panes`, by `pane`; one in no tab is only there."""
    doc = {
        "sessions": [{"tabs": [{"blocks": [{"id": 1, "args": ["pwsh"]}]}]}],
        "panes": [{"pane": 1, "args": ["pwsh"]}, {"pane": 2, "args": WORKER}],
    }
    _inspect(monkeypatch, doc)
    assert tern.find_blocks("claude-1a2b3c") == [2]
    assert tern.find_blocks("") == [1, 2]


def test_only_a_block_alone_in_its_tab_has_its_own_name(monkeypatch):
    tabs = [{"blocks": [{"id": 1}]}, {"blocks": [{"id": 2}, {"id": 3}]}]
    _inspect(monkeypatch, {"sessions": [{"tabs": tabs}], "panes": [{"pane": n} for n in (1, 2, 3, 4)]})
    assert [tern.has_own_tab(n) for n in (1, 2, 3, 4)] == [True, False, False, False]


def test_a_worker_names_only_its_own_tab(monkeypatch):
    names = []
    monkeypatch.setattr(tern, "rename", lambda pane, name: names.append(pane))
    monkeypatch.setattr(tern, "has_own_tab", lambda block: block == 1)
    for pane in ("1", "2"):
        monkeypatch.setenv("TERN_PANE", pane)
        worker.name_tab("done")
    assert names == ["1"]
