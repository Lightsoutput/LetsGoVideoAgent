from __future__ import annotations

import asyncio
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from pytest import MonkeyPatch

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def load_script(name: str, filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / "scripts" / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_start_all_rejects_stale_backend_contract_without_admin_only_port_probe() -> None:
    script = (PROJECT_ROOT / "scripts" / "start-all.ps1").read_text(encoding="utf-8")

    assert "function Test-Backend" in script
    assert "ScriptTitleSuggestionRequest" in script
    assert "properties.project_id" in script
    assert "properties.references" in script
    assert "outline/revise" in script
    assert "function Stop-StaleProjectBackend" in script
    assert "function Get-ListeningProcessId" in script
    backend_repair = script.split("function Stop-StaleProjectBackend", 1)[1].split(
        "function Invoke-WithRetry", 1
    )[0]
    assert "Get-NetTCPConnection" not in backend_repair
    assert "Get-ListeningProcessId -Port 8000" in backend_repair


def test_search_mcp_background_flags_do_not_disable_no_window() -> None:
    launcher = load_script("start_search_mcp", "start-search-mcp.py")

    flags = launcher.background_creation_flags()

    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        assert flags & subprocess.CREATE_NO_WINDOW
        assert not flags & subprocess.DETACHED_PROCESS
        assert not flags & subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert flags == 0


def test_search_mcp_uses_pythonw_on_windows(monkeypatch: MonkeyPatch) -> None:
    launcher = load_script("start_search_mcp_pythonw", "start-search-mcp.py")
    venv_python = PROJECT_ROOT / "backend" / ".venv" / "Scripts" / "python.exe"
    monkeypatch.setattr(launcher.os, "name", "nt")
    monkeypatch.setattr(launcher.sys, "executable", str(venv_python))

    executable = launcher.background_python_executable()

    assert executable.name == "pythonw.exe"
    assert executable.is_file()


def test_occupied_non_mcp_port_is_not_treated_as_ready(monkeypatch: MonkeyPatch) -> None:
    stack = load_script("ensure_search_stack_occupied", "ensure-search-stack.py")
    monkeypatch.setattr(stack, "_port_open", lambda *_args, **_kwargs: True)

    started, message = stack._start_mcp()

    assert started is False
    assert "8090" in message
    assert "MCP 协议检查失败" in message


def test_healthy_services_do_not_require_docker_probe(monkeypatch: MonkeyPatch) -> None:
    stack = load_script("ensure_search_stack_healthy", "ensure-search-stack.py")
    monkeypatch.setattr(stack, "_docker_ready", lambda: False)
    monkeypatch.setattr(stack, "_searxng_ready", lambda: True)

    async def mcp_ready() -> bool:
        return True

    monkeypatch.setattr(stack, "_mcp_ready", mcp_ready)

    layers = asyncio.run(stack.ensure(repair_services=False, verify_search=False))
    payload = stack._payload(layers)

    assert payload["status"] == "ready"
    assert layers[0].name == "docker_engine"
    assert layers[0].status == "not_required"


def test_unhealthy_searxng_still_requires_docker(monkeypatch: MonkeyPatch) -> None:
    stack = load_script("ensure_search_stack_no_docker", "ensure-search-stack.py")
    monkeypatch.setattr(stack, "_docker_ready", lambda: False)
    monkeypatch.setattr(stack, "_searxng_ready", lambda: False)

    layers = asyncio.run(stack.ensure(repair_services=True, verify_search=False))

    assert len(layers) == 1
    assert stack._payload(layers)["status"] == "unavailable"
    assert layers[0].status == "unavailable"
