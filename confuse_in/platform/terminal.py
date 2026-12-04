# Role: Launches Confuse in a new terminal window for the host OS and closes only windows the daemon spawned.
# Inputs: The Confuse command line, current working directory, environment marker CONFUSE_DAEMON_SPAWNED.
# Output: (ok, detail) from launch_confuse; best-effort window close for a daemon-spawned session.
# Threats: Launching into an App Execution Alias that opens the Store, quoting bugs with spaces in the interpreter path, closing a user-owned terminal, orphaned windows when the app exits.
# Stack: os, sys, shutil, subprocess, shlex, pathlib
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

SPAWN_MARKER = "CONFUSE_DAEMON_SPAWNED"
WINDOW_TITLE = "confuse-ear"


def _python() -> str:
    return sys.executable or "python"


def app_command() -> str:
    """The shell-ready command the terminal should run (cmd does not understand POSIX quotes)."""
    python = _python()
    quoted = f'"{python}"' if sys.platform.startswith("win") else shlex.quote(python)
    return f"{quoted} -m confuse_in"


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    env[SPAWN_MARKER] = "1"
    module_root = str(Path(__file__).resolve().parents[2])
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = module_root + (os.pathsep + existing if existing else "")
    return env


def spawned_by_daemon() -> bool:
    return os.environ.get(SPAWN_MARKER) == "1"


def _windows_wt() -> str | None:
    wt = shutil.which("wt")
    if not wt:
        return None
    try:
        # WindowsApps aliases for uninstalled Store apps are 0-byte stubs.
        if os.path.getsize(wt) == 0:
            return None
    except OSError:
        return None
    return wt


def _launch_windows(command: str) -> tuple[bool, str]:
    env = child_env()
    wt = _windows_wt()
    # cmd strips one layer of quotes from a /c payload, so one extra pair around the
    # whole command is required for a quoted interpreter path followed by arguments.
    payload = f'"{command}"'
    if wt:
        cmdline = f'"{wt}" cmd.exe /c {payload}'
        detail = f"Windows Terminal ({wt})"
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    else:
        cmdline = f'"{os.environ.get("COMSPEC", "cmd.exe")}" /c {payload}'
        detail = "cmd.exe"
        flags = 0x00000010  # CREATE_NEW_CONSOLE
    try:
        # A single command-line string keeps Windows' quoting rules under our control.
        subprocess.Popen(
            cmdline,
            env=env,
            close_fds=True,
            creationflags=flags,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        return False, f"{detail}: {exc}"
    return True, detail


def _applescript_literal(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _launch_macos(command: str) -> tuple[bool, str]:
    full = (
        f"printf '\\033]0;{WINDOW_TITLE}\\007'; "
        f"cd {shlex.quote(os.getcwd())} && {command}; exit"
    )
    script = (
        'tell application "Terminal"\n'
        "activate\n"
        f'do script "{_applescript_literal(full)}"\n'
        "end tell"
    )
    try:
        subprocess.Popen(
            ["osascript", "-e", script],
            env=child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        return False, f"osascript: {exc}"
    return True, "Terminal.app"


# (executable, argv prefix before `sh -c <command>`)
_LINUX_TERMINALS: list[tuple[str, list[str]]] = [
    ("x-terminal-emulator", ["-e"]),
    ("gnome-terminal", ["--window", "--"]),
    ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]),
    ("kitty", []),
    ("alacritty", ["-e"]),
    ("wezterm", ["start", "--"]),
    ("xterm", ["-e"]),
]


def _launch_linux(command: str) -> tuple[bool, str]:
    for name, prefix in _LINUX_TERMINALS:
        exe = shutil.which(name)
        if not exe:
            continue
        args = [exe, *prefix, "sh", "-c", command]
        try:
            subprocess.Popen(
                args,
                env=child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return False, f"{name}: {exc}"
        return True, name
    return False, "no terminal emulator found (tried: " + ", ".join(n for n, _ in _LINUX_TERMINALS) + ")"


def launch_confuse() -> tuple[bool, str]:
    command = app_command()
    if sys.platform.startswith("win"):
        return _launch_windows(command)
    if sys.platform == "darwin":
        return _launch_macos(command)
    return _launch_linux(command)


def close_own_window() -> str:
    """Best effort: end the window this daemon-spawned session is running in. Never called for user windows."""
    if not spawned_by_daemon():
        return "not daemon-spawned; window left open"
    if sys.platform == "darwin":
        script = (
            'tell application "Terminal"\n'
            f'close (every window whose name contains "{WINDOW_TITLE}")\n'
            "end tell"
        )
        try:
            subprocess.Popen(
                ["osascript", "-e", script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return f"Terminal.app close failed: {exc}"
        return "asked Terminal.app to close the spawned window"
    if sys.platform.startswith("win"):
        # wt / cmd run `cmd /c`, so the console ends with this process.
        return "window closes when this process exits"
    return "window closes with the emulator process"
