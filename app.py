"""One-command launcher with windowless pythonw support, auto free-port, & single-instance reuse."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from backend.config import DATA_DIR, DEFAULT_LOCAL_PORT, HOST, compute_code_version

RUNTIME_FILE = DATA_DIR / "runtime.json"
LOG_FILE = DATA_DIR / "server.log"


def _ensure_streams_for_pythonw() -> None:
    """When launched via pythonw.exe, stdout/stderr are None; redirect to data/server.log."""
    if sys.stdout is None or sys.stderr is None:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        log_fh = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fh
        if sys.stderr is None:
            sys.stderr = log_fh


def is_port_free(host: str, port: int) -> bool:
    check_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.15)
        if probe.connect_ex((check_host, port)) == 0:
            return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((check_host, port))
            return True
        except OSError:
            return False


def pick_available_port(
    preferred: int = DEFAULT_LOCAL_PORT,
    host: str = "127.0.0.1",
    max_tries: int = 100,
) -> int:
    """Return `preferred` if free, otherwise scan upward and fall back to an OS ephemeral port."""
    for p in range(preferred, preferred + max_tries):
        if is_port_free(host, p):
            return p
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def find_running_instance() -> tuple[str, str | None] | None:
    """If an instance of XSTK Lô Tô Lab is already running locally, return (url, code_version)."""
    if not RUNTIME_FILE.exists():
        return None
    try:
        info = json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
        url = str(info.get("url", "")).rstrip("/")
        if not url:
            return None
        with urllib.request.urlopen(f"{url}/api/health", timeout=0.6) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8"))
                if payload.get("status") == "ok" and "rules" in payload.get("meta", {}):
                    return url, payload.get("code_version")
    except Exception:
        return None
    return None


def stop_instance(url: str, timeout: float = 8.0) -> bool:
    """Ask an outdated local instance to shut down and wait until it stops responding."""
    try:
        req = urllib.request.Request(f"{url}/api/shutdown", data=b"{}", method="POST")
        urllib.request.urlopen(req, timeout=1.5).close()
    except Exception:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"{url}/api/health", timeout=0.4).close()
            time.sleep(0.2)
        except Exception:
            return True
    return False


def _open_browser_when_ready(url: str, timeout: float = 20.0) -> None:
    """Wait until /api/health responds 200 before opening browser (prevents connection-refused flash)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=0.5) as resp:
                if resp.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.2)
    webbrowser.open(url)


def main() -> None:
    _ensure_streams_for_pythonw()

    parser = argparse.ArgumentParser(description="XSTK Lô Tô Lab Server")
    parser.add_argument("--port", type=int, default=None, help="Preferred port")
    parser.add_argument("--host", type=str, default=None, help="Bind host")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    parser.add_argument("--new-instance", action="store_true", help="Force start a new server instance")
    args = parser.parse_args()

    env_port = os.environ.get("PORT")

    # Reuse already-running local instance when launched via Desktop shortcut
    if not env_port and args.port is None and not args.new_instance:
        existing = find_running_instance()
        if existing:
            existing_url, running_version = existing
            if running_version == compute_code_version():
                print(f"[INFO] XSTK Lô Tô Lab đang chạy sẵn tại {existing_url} -> mở trình duyệt...")
                if not args.no_browser:
                    webbrowser.open(existing_url)
                return
            # Code was updated since that server started: restart so the shortcut shows the new version.
            print(f"[INFO] Server tại {existing_url} đang chạy code cũ -> khởi động lại bản mới...")
            stop_instance(existing_url)

    host = args.host or HOST
    if env_port and args.port is None:
        port = int(env_port)
    else:
        preferred = args.port or DEFAULT_LOCAL_PORT
        port = pick_available_port(preferred=preferred, host=host)
        if port != preferred:
            print(f"[INFO] Port {preferred} đang bị chiếm dụng -> tự động chuyển sang port trống {port}.")

    url = f"http://127.0.0.1:{port}"
    try:
        RUNTIME_FILE.write_text(
            json.dumps({"url": url, "port": port, "pid": os.getpid()}),
            encoding="utf-8",
        )
    except Exception:
        pass

    print("=" * 60)
    print(f"  XSTK Lô Tô Lab đang chạy tại: {url}")
    print("=" * 60)

    if not args.no_browser and not env_port:
        threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()

    try:
        uvicorn.run(
            "backend.server:app",
            host=host,
            port=port,
            reload=False,
            use_colors=False,
        )
    finally:
        try:
            if RUNTIME_FILE.exists():
                cur = json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
                if cur.get("pid") == os.getpid():
                    RUNTIME_FILE.unlink(missing_ok=True)
        except Exception:
            pass


if __name__ == "__main__":
    main()
