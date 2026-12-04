# Role: Registers and removes the ear daemon's login autostart (Windows Task Scheduler, macOS launchd, Linux systemd/XDG).
# Inputs: The current interpreter path, the platform, the user's home/config directories.
# Output: (ok, detail) tuples; writes task/unit/plist/desktop files and toggles their enablement.
# Threats: Duplicate autostart entries after repeated `on`, leaving a stale entry after `off`, launching with a console window on Windows, elevation prompts from schtasks.
# Stack: os, sys, subprocess, pathlib, plistlib, confuse_in.paths
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

TASK_NAME = "ConfuseEarDaemon"
LAUNCH_AGENT = "com.confuse.ear.plist"
SYSTEMD_UNIT = "confuse-ear.service"
DESKTOP_FILE = "confuse-ear.desktop"


def _python_console_free() -> str:
    exe = sys.executable or "python"
    if sys.platform.startswith("win"):
        pythonw = Path(exe).with_name("pythonw.exe")
        if pythonw.exists():
            return str(pythonw)
    return exe


def daemon_command() -> str:
    return f'"{_python_console_free()}" -m confuse_in.ear.daemon'


def _run(args: list[str]) -> tuple[bool, str]:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if result.returncode != 0:
        return False, (result.stderr or result.stdout).strip() or f"exit {result.returncode}"
    return True, ""


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _enable_windows() -> tuple[bool, str]:
    ok, detail = _run(
        ["schtasks", "/create", "/f", "/tn", TASK_NAME, "/sc", "onlogon", "/tr", daemon_command()]
    )
    if ok:
        return True, "Task Scheduler"
    # onlogon tasks need elevation; per-user Run key works without it.
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, TASK_NAME, 0, winreg.REG_SZ, daemon_command())
    except OSError as exc:
        return False, f"schtasks: {detail}; Run key: {exc}"
    return True, "HKCU Run key (Task Scheduler needs elevation)"


def _disable_windows() -> tuple[bool, str]:
    ok, detail = _run(["schtasks", "/delete", "/f", "/tn", TASK_NAME])
    if not ok and "cannot find" not in detail.lower():
        detail = detail or "task delete failed"
    else:
        detail = ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, TASK_NAME)
        return True, "task and Run key removed" if not detail else "Run key removed"
    except FileNotFoundError:
        return True, "no Run key entry"
    except OSError as exc:
        return False, str(exc)


def _installed_windows() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, TASK_NAME)
        return True
    except OSError:
        pass
    try:
        result = subprocess.run(["schtasks", "/query", "/tn", TASK_NAME], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def enable() -> tuple[bool, str]:
    if sys.platform.startswith("win"):
        return _enable_windows()
    if sys.platform == "darwin":
        agent_dir = Path.home() / "Library" / "LaunchAgents"
        agent_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "Label": "com.confuse.ear",
            "ProgramArguments": [_python_console_free(), "-m", "confuse_in.ear.daemon"],
            "RunAtLoad": True,
            "KeepAlive": False,
        }
        try:
            with open(agent_dir / LAUNCH_AGENT, "wb") as handle:
                plistlib.dump(payload, handle)
        except OSError as exc:
            return False, str(exc)
        return True, str(agent_dir / LAUNCH_AGENT)
    # Linux: systemd user unit first, XDG autostart as fallback.
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    systemctl = _which("systemctl")
    if systemctl:
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit = unit_dir / SYSTEMD_UNIT
        unit.write_text(
            "[Unit]\n"
            "Description=Confuse ear daemon (clap listener)\n"
            "\n"
            "[Service]\n"
            f"ExecStart={daemon_command()}\n"
            "Restart=on-failure\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n",
            encoding="utf-8",
        )
        ok, _detail = _run([systemctl, "--user", "enable", SYSTEMD_UNIT])
        if ok:
            return True, str(unit)
        # fall through to XDG autostart when the unit cannot be enabled
    autostart_dir = Path.home() / ".config" / "autostart"
    autostart_dir.mkdir(parents=True, exist_ok=True)
    desktop = autostart_dir / DESKTOP_FILE
    desktop.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Confuse ear daemon\n"
        f"Exec={daemon_command()}\n"
        "X-GNOME-Autostart-enabled=true\n"
        "NoDisplay=true\n",
        encoding="utf-8",
    )
    return True, str(desktop)


def disable() -> tuple[bool, str]:
    if sys.platform.startswith("win"):
        return _disable_windows()
    if sys.platform == "darwin":
        agent = Path.home() / "Library" / "LaunchAgents" / LAUNCH_AGENT
        try:
            agent.unlink()
        except FileNotFoundError:
            return True, "no launch agent registered"
        except OSError as exc:
            return False, str(exc)
        return True, "launch agent removed"
    systemctl = _which("systemctl")
    if systemctl:
        _run([systemctl, "--user", "disable", SYSTEMD_UNIT])
    for path in (
        Path.home() / ".config" / "systemd" / "user" / SYSTEMD_UNIT,
        Path.home() / ".config" / "autostart" / DESKTOP_FILE,
    ):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            return False, str(exc)
    return True, "autostart removed"


def installed() -> bool:
    if sys.platform.startswith("win"):
        return _installed_windows()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "LaunchAgents" / LAUNCH_AGENT).exists()
    return (
        (Path.home() / ".config" / "systemd" / "user" / SYSTEMD_UNIT).exists()
        or (Path.home() / ".config" / "autostart" / DESKTOP_FILE).exists()
    )


def _which(name: str) -> str | None:
    import shutil

    return shutil.which(name)
