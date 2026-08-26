"""幂等、无控制台窗口地后台启动 Search MCP。"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from lets_go_video_agent.infrastructure.search.mcp_search_client import McpSearchClient

MAX_LOG_BYTES = 2 * 1024 * 1024


def rotate_log(path: Path) -> None:
    """启动前限制开发日志体积，避免 MCP 健康检查长期堆积数十万行。"""

    if not path.exists() or path.stat().st_size <= MAX_LOG_BYTES:
        return
    backup = path.with_suffix(path.suffix + ".1")
    backup.unlink(missing_ok=True)
    path.replace(backup)


def port_is_open(host: str = "127.0.0.1", port: int = 8090) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.8):
            return True
    except OSError:
        return False


def mcp_is_ready() -> bool:
    """端口开放不等于 MCP 可用；必须完成一次真实协议握手。"""

    return asyncio.run(McpSearchClient(url="http://127.0.0.1:8090/mcp").health())


@contextmanager
def startup_lock(path: Path, timeout_seconds: float = 20.0) -> Iterator[None]:
    """串行化重复点击产生的启动器，避免同时派生多个 MCP 进程。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    if handle.seek(0, os.SEEK_END) == 0:
        handle.write(b"0")
        handle.flush()
    deadline = time.monotonic() + timeout_seconds
    locked = False
    try:
        while not locked:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:  # pragma: no cover - Windows 是主运行环境，保留 CI 兼容
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待另一个 Search MCP 启动器超时") from None
                time.sleep(0.2)
        yield
    finally:
        if locked:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def background_creation_flags() -> int:
    """Windows 上只用 CREATE_NO_WINDOW；DETACHED_PROCESS 会让它被忽略。"""

    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def background_python_executable() -> Path:
    """优先使用无控制台子系统的 pythonw，避免 venv 启动器创建 conhost。"""

    executable = Path(sys.executable)
    if os.name == "nt":
        pythonw = executable.with_name("pythonw.exe")
        if pythonw.is_file():
            return pythonw
    return executable


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    log_directory = project_root / "var" / "logs" / "search-mcp"
    log_directory.mkdir(parents=True, exist_ok=True)
    output_path = log_directory / "server.out.log"
    error_path = log_directory / "server.err.log"
    lock_path = project_root / "var" / "run" / "search-mcp-start.lock"

    try:
        with startup_lock(lock_path):
            if mcp_is_ready():
                print("Search MCP protocol is already ready on 127.0.0.1:8090")
                return 0
            if port_is_open():
                print(
                    "Port 8090 is occupied, but the listener is not a healthy Search MCP service.",
                    file=sys.stderr,
                )
                return 2

            rotate_log(output_path)
            rotate_log(error_path)
            with (
                output_path.open("ab", buffering=0) as output,
                error_path.open("ab", buffering=0) as error,
            ):
                process = subprocess.Popen(
                    [
                        str(background_python_executable()),
                        "-m",
                        "lets_go_video_agent.mcp.search_server",
                    ],
                    cwd=project_root,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=error,
                    creationflags=background_creation_flags(),
                    close_fds=True,
                )

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if mcp_is_ready():
                    print(f"Search MCP started in background, pid={process.pid}")
                    return 0
                if process.poll() is not None:
                    print(
                        f"Search MCP exited during startup with code {process.returncode}; "
                        f"see {error_path}",
                        file=sys.stderr,
                    )
                    return 1
                time.sleep(0.5)
            print(f"Search MCP did not become ready; see {error_path}", file=sys.stderr)
            return 1
    except TimeoutError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
