from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import webbrowser


UI_PORT = 8766


def port_is_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.15)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def start_ui_process(session_token: str) -> subprocess.Popen | None:
    """Start the checked-in UI without disturbing an existing listener."""
    if port_is_open(UI_PORT):
        return None
    root = Path(__file__).resolve().parents[2]
    ui = root / "ui"
    npm = "npm.cmd" if os.name == "nt" else "npm"
    if not (ui / "package.json").exists() or not (ui / "node_modules").exists():
        return None
    environment = os.environ.copy()
    environment.update({
        "FRESHAPPLY_SESSION_TOKEN": session_token,
        "FRESHAPPLY_API_BASE_URL": "http://127.0.0.1:8765",
        "HOST": "127.0.0.1",
        "PORT": str(UI_PORT),
    })
    ui_mode = os.environ.get("FRESHAPPLY_UI_MODE", "start").strip().casefold()
    npm_script = "dev" if ui_mode == "dev" else "start"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.Popen(
        [npm, "run", npm_script, "--", "--hostname", "127.0.0.1", "--port", str(UI_PORT)],
        cwd=ui,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def open_ui(config_path: str) -> int:
    """Ensure the daily runtime is alive, then open the local command centre."""
    if not port_is_open(UI_PORT) or not port_is_open(8765):
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        subprocess.Popen(
            [sys.executable, "-m", "freshapply", "daemon", "--config", config_path],
            cwd=Path(config_path).resolve().parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            start_new_session=os.name != "nt",
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not port_is_open(UI_PORT):
            time.sleep(0.2)
    if not port_is_open(UI_PORT):
        raise RuntimeError("FreshApply UI did not start. Run `npm run build` in ui/ once.")
    url = f"http://127.0.0.1:{UI_PORT}"
    chrome_candidates = [
        os.environ.get("FRESHAPPLY_CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    chrome = next((Path(value) for value in chrome_candidates if value and Path(value).exists()), None)
    if chrome:
        subprocess.Popen([str(chrome), f"--app={url}", "--new-window"])
    else:
        webbrowser.open(url)
    return 0
