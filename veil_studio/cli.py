"""Veil Studio app and daemon launchers."""
import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import webbrowser

from .settings import KNOWN_SECRET_KEYS, read_env


def browser_binary():
    names = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
             "microsoft-edge", "microsoft-edge-stable", "chrome", "msedge")
    for name in names:
        if binary := shutil.which(name):
            return binary
    for folder in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        if folder in os.environ:
            for rel in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                path = Path(os.environ[folder]) / rel
                if path.is_file():
                    return str(path)
    for app in ("Google Chrome", "Chromium", "Microsoft Edge"):
        path = Path("/Applications") / f"{app}.app/Contents/MacOS" / app
        if path.is_file():
            return str(path)


def configure(args):
    env_file = args.env_file or os.getenv("VEIL_STUDIO_ENV_FILE")
    if env_file:
        path = Path(env_file).expanduser().resolve()
        os.environ["VEIL_STUDIO_ENV_FILE"] = str(path)
        for key, value in read_env(path).items():
            if key not in (*KNOWN_SECRET_KEYS, "GOOGLE_API_KEY") and ":" not in key:
                os.environ.setdefault(key, value)
    for key, value in (("WORKSPACE", args.workspace), ("CONFIG_DIR", args.config_dir)):
        if value:
            os.environ["VEIL_STUDIO_" + key] = str(value.expanduser().absolute())
    from .config import get_settings
    settings = get_settings()
    settings.get_all()
    return settings


def main(*, default_server=False):
    if sys.argv[1:2] == ["mcp"]:
        from .mcp_server import main as run_mcp
        return run_mcp(sys.argv[2:])
    parser = argparse.ArgumentParser(description="Launch Veil Studio.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4329)
    parser.add_argument("--pack-dir", type=Path, action="append", default=[])
    parser.add_argument("--allow-pack-root", type=Path, action="append", default=[],
                        help="trust absolute pack mounts under this folder (repeatable)")
    for name in ("workspace", "config-dir", "env-file"):
        parser.add_argument("--" + name, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--app", dest="server", action="store_false")
    mode.add_argument("--server", action="store_true")
    parser.set_defaults(server=default_server)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Invalid port")
    configure(args)
    # Defer imports until script integrations can read the configured environment.
    from .server import create_server
    server = create_server(args.host, args.port,
                           extra_pack_dirs=args.pack_dir, allowed_roots=args.allow_pack_root)
    host = f"[{args.host}]" if ":" in args.host else args.host
    url = f"http://{host}:{server.server_port}/viewer/"
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(url, flush=True)
    try:
        binary = None if args.server else browser_binary()
        if binary:
            # An isolated profile prevents handoff to an unrelated running browser.
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
                proc = subprocess.Popen([binary, "--no-first-run", "--no-default-browser-check",
                                         "--disable-background-mode", f"--user-data-dir={profile}",
                                         f"--app={url}"])
                while proc.poll() is None:
                    if stopped.wait(.25):
                        proc.terminate()
                        try:
                            proc.wait(timeout=4)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                        return
                if proc.returncode == 0:
                    return
        if not args.server:
            webbrowser.open(url)
            print("Default browser opened. Press Ctrl+C to stop the server.", file=sys.stderr)
        while not stopped.wait(.5):
            if not thread.is_alive():
                break
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
