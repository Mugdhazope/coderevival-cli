"""App-level revival oracle (step 8): start framework apps and HTTP-probe them.

Self-contained enough to copy into a revived repo as `.coderevival_app_check.py`
so VersionClimber `run:` works inside conda env `vclimb` without CodeRevival installed.
"""

from __future__ import annotations

import argparse
import http.client
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def _http_ok(host: str, port: int, path: str = "/", timeout: float = 3.0) -> tuple[bool, str]:
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read(200)
        conn.close()
        # 2xx/3xx = up; streamlit may 200 on /
        ok = 200 <= resp.status < 500
        return ok, f"HTTP {resp.status} body={body[:80]!r}"
    except Exception as e:
        return False, f"http error: {e}"


def _wait_port(host: str, port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_open(host, port):
            return True
        time.sleep(0.4)
    return False


def _kill_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if sys.platform != "win32":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
    except (ProcessLookupError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def run_server_probe(
    cmd: list[str],
    *,
    host: str = "127.0.0.1",
    port: int,
    path: str = "/",
    boot_timeout: float = 45.0,
    hold_seconds: float = 2.0,
    cwd: str | None = None,
    env: dict | None = None,
) -> tuple[bool, str]:
    """Start server, wait for port, HTTP GET, then tear down."""
    popen_env = os.environ.copy()
    if env:
        popen_env.update(env)
    # Avoid browser open / GPU noise
    popen_env.setdefault("BROWSER", "none")
    popen_env.setdefault("STREAMLIT_BROWSER_GATHER_USAGE_STATS", "false")

    kwargs: dict = {
        "args": cmd,
        "cwd": cwd,
        "env": popen_env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
    }
    if sys.platform != "win32":
        kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(**kwargs)
    except FileNotFoundError as e:
        return False, f"cannot start: {e}"

    try:
        if not _wait_port(host, port, boot_timeout):
            out = ""
            try:
                out = proc.stdout.read() if proc.stdout else ""
            except Exception:
                pass
            return False, f"port {port} not open within {boot_timeout}s; output={out[-500:]}"

        time.sleep(hold_seconds)
        ok, detail = _http_ok(host, port, path)
        if not ok:
            return False, detail
        return True, detail
    finally:
        _kill_proc(proc)


def _file_uses_streamlit(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:6000]
    except OSError:
        return False
    return "import streamlit" in text or "from streamlit" in text


def find_streamlit_entry(root: Path) -> str | None:
    preferred = [
        "Hello.py",
        "streamlit_app.py",
        "app.py",
        "Home.py",
        "main.py",
    ]
    for name in preferred:
        p = root / name
        if p.is_file() and _file_uses_streamlit(p):
            return name
    for p in sorted(root.glob("*.py")):
        if p.name.startswith(".") or p.name.startswith("coderevival") or "app_check" in p.name:
            continue
        if _file_uses_streamlit(p):
            return p.name
    return None


def find_flask_app(root: Path) -> tuple[str, str] | None:
    """Return (module_or_file, factory_hint)."""
    for name in ("app.py", "wsgi.py", "application.py", "run.py"):
        p = root / name
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "Flask(" in text or "create_app" in text:
            return name, "flask"
    return None


def find_fastapi_app(root: Path) -> str | None:
    for name in ("main.py", "app.py", "api.py"):
        p = root / name
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "FastAPI(" in text:
            return name
    return None


def check_streamlit(root: Path, port: int = 8501) -> tuple[bool, str]:
    entry = find_streamlit_entry(root)
    if not entry:
        return False, "no streamlit entrypoint found"
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        entry,
        f"--server.port={port}",
        "--server.headless=true",
        "--server.address=127.0.0.1",
        "--browser.gatherUsageStats=false",
    ]
    return run_server_probe(cmd, port=port, path="/", cwd=str(root), boot_timeout=60.0)


def check_flask(root: Path, port: int = 5000) -> tuple[bool, str]:
    found = find_flask_app(root)
    if not found:
        return False, "no flask app.py found"
    entry, _ = found
    stem = Path(entry).stem
    env = {
        "FLASK_APP": entry,
        "FLASK_ENV": "development",
        "PORT": str(port),
    }
    # Fallback first: many boilerplates use `python app.py` → app.run() on 5000
    cmd2 = [sys.executable, entry]
    ok, detail = run_server_probe(
        cmd2, port=port, path="/", cwd=str(root), env=env, boot_timeout=40.0
    )
    if ok:
        return ok, detail
    cmd = [
        sys.executable,
        "-m",
        "flask",
        "--app",
        stem if (root / f"{stem}.py").is_file() else entry,
        "run",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--no-reload",
    ]
    return run_server_probe(
        cmd, port=port, path="/", cwd=str(root), env=env, boot_timeout=40.0
    )


def check_fastapi(root: Path, port: int = 8000) -> tuple[bool, str]:
    entry = find_fastapi_app(root)
    if not entry:
        return False, "no FastAPI entry found"
    module = Path(entry).stem
    # Assume `app = FastAPI()` in module
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        f"{module}:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    ok, detail = run_server_probe(cmd, port=port, path="/docs", cwd=str(root), boot_timeout=40.0)
    if ok:
        return ok, detail
    return run_server_probe(cmd, port=port, path="/", cwd=str(root), boot_timeout=20.0)


def detect_and_check(root: Path) -> tuple[str, bool, str]:
    """Auto-detect framework and run app check. Returns (kind, ok, detail)."""
    root = Path(root).resolve()
    # Prefer explicit markers
    pkgs_hint = ""
    req = root / "requirements.txt"
    if req.is_file():
        try:
            pkgs_hint = req.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            pass

    if "streamlit" in pkgs_hint or find_streamlit_entry(root):
        if find_streamlit_entry(root) and (
            "streamlit" in pkgs_hint or any(
                "streamlit" in (root / f).read_text(encoding="utf-8", errors="replace")[:500]
                for f in [find_streamlit_entry(root)]
                if f and (root / f).is_file()
            )
        ):
            ok, detail = check_streamlit(root)
            return "streamlit", ok, detail

    if find_fastapi_app(root) and ("fastapi" in pkgs_hint or True):
        # Only if FastAPI symbol present
        entry = find_fastapi_app(root)
        if entry:
            text = (root / entry).read_text(encoding="utf-8", errors="replace")
            if "FastAPI(" in text:
                ok, detail = check_fastapi(root)
                return "fastapi", ok, detail

    if find_flask_app(root):
        ok, detail = check_flask(root)
        return "flask", ok, detail

    return "none", False, "no supported app framework detected"


def write_check_script(repo_dir: Path) -> Path:
    """Copy this module's runnable CLI into the repo for VersionClimber run:."""
    repo_dir = Path(repo_dir)
    dest = repo_dir / ".coderevival_app_check.py"
    # Minimal driver that imports from embedded copy — write standalone driver
    # that duplicates probe logic by exec'ing this file's main when available,
    # else inline. Simplest: point run: at `python -c` calling copied script.
    src = Path(__file__).resolve()
    dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return dest


def vc_run_command(kind: str, entry: str | None = None, port: int | None = None) -> str:
    """Shell command for VersionClimber config run: line."""
    args = ["python", ".coderevival_app_check.py", "--kind", kind]
    if entry:
        args.extend(["--entry", entry])
    if port:
        args.extend(["--port", str(port)])
    return " ".join(args)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="CodeRevival app-level oracle")
    p.add_argument("--kind", choices=["auto", "streamlit", "flask", "fastapi"], default="auto")
    p.add_argument("--entry", default=None, help="Entrypoint file override")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--root", default=".", help="App root (default cwd)")
    args = p.parse_args(argv)
    root = Path(args.root).resolve()

    if args.kind == "auto":
        kind, ok, detail = detect_and_check(root)
    elif args.kind == "streamlit":
        if args.entry:
            # monkey: temporarily prefer entry by renaming logic via env
            os.environ["CR_STREAMLIT_ENTRY"] = args.entry
        port = args.port or 8501
        if args.entry:
            cmd = [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                args.entry,
                f"--server.port={port}",
                "--server.headless=true",
                "--server.address=127.0.0.1",
                "--browser.gatherUsageStats=false",
            ]
            ok, detail = run_server_probe(cmd, port=port, cwd=str(root), boot_timeout=60.0)
            kind = "streamlit"
        else:
            ok, detail = check_streamlit(root, port=port)
            kind = "streamlit"
    elif args.kind == "flask":
        ok, detail = check_flask(root, port=args.port or 5050)
        kind = "flask"
    else:
        ok, detail = check_fastapi(root, port=args.port or 8000)
        kind = "fastapi"

    print(f"APP_CHECK kind={kind} ok={ok} detail={detail}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
