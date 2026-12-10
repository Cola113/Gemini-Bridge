"""Windows user-level autostart management (HKCU Run registry) + Named Tunnel persistence."""
import os
import subprocess
import sys
from pathlib import Path

from .settings import read_json, validate_origin, write_json

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "GeminiBridge"


def _resolve_pythonw(python_exe=None) -> str:
    base = Path(python_exe or sys.executable)
    if base.name.lower() == "python.exe":
        candidate = base.with_name("pythonw.exe")
        if candidate.is_file():
            return str(candidate)
    return str(base)


def build_autostart_command(
    python_exe=None,
    *,
    mode: str = "app",
    auth: str | None = None,
    port: int | None = None,
    origin: str | None = None,
    approval_wait: str | float | None = "auto",
) -> str:
    """Build the HKCU Run command string without embedding secret tunnel tokens."""
    if mode not in ("app", "tunnel", "serve"):
        raise ValueError(f"Unsupported autostart mode: {mode!r}")
    exe = _resolve_pythonw(python_exe)
    argv = [exe, "-m", "gemini_bridge.cli", mode]
    if mode == "app":
        argv.append("--start-hidden")
    if auth in ("oauth", "secret-url"):
        argv.extend(["--auth", auth])
    if port is not None:
        argv.extend(["--port", str(int(port))])
    if origin and mode != "app":
        argv.extend(["--origin", str(origin).strip()])
    if approval_wait is not None and str(approval_wait).strip():
        argv.extend(["--approval-wait", str(approval_wait).strip()])
    return subprocess.list2cmdline(argv)


def _persist_tunnel_prefs(directory: Path, *, mode: str, auth: str | None, origin: str | None,
                          tunnel_token: str | None, port: int | None) -> None:
    if not any(v is not None for v in (origin, tunnel_token, auth, port)) and mode == "app":
        return
    prefs_path = directory / "desktop_prefs.json"
    current = read_json(prefs_path, {})
    if not isinstance(current, dict):
        current = {}
    updated = dict(current)
    updated["mode"] = "serve" if mode == "serve" else "tunnel"
    if auth in ("oauth", "secret-url"):
        updated["authMode"] = auth
    if port is not None:
        updated["port"] = int(port)
    if origin is not None:
        cleaned_origin = origin.strip()
        if cleaned_origin:
            validate_origin(cleaned_origin, int(port) if port is not None else 47645)
        updated["origin"] = cleaned_origin
    if tunnel_token is not None:
        updated["tunnelToken"] = tunnel_token.strip()
    write_json(prefs_path, updated)


def install_autostart(
    directory: Path,
    *,
    mode: str = "app",
    auth: str | None = None,
    port: int | None = None,
    origin: str | None = None,
    tunnel_token: str | None = None,
    approval_wait: str | float | None = "auto",
    python_exe=None,
) -> dict:
    """Register Gemini Bridge to start silently on Windows user login."""
    if os.name != "nt" and "winreg" not in sys.modules:
        raise ValueError("Windows autostart is only supported on Windows.")
    import winreg

    if tunnel_token and not (origin or read_json(directory / "desktop_prefs.json", {}).get("origin")):
        raise ValueError("Named Tunnel requires --origin https://your-domain.example alongside --tunnel-token.")

    _persist_tunnel_prefs(
        directory,
        mode=mode,
        auth=auth,
        origin=origin,
        tunnel_token=tunnel_token,
        port=port,
    )
    command = build_autostart_command(
        python_exe,
        mode=mode,
        auth=auth,
        port=port,
        origin=origin,
        approval_wait=approval_wait,
    )
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
    return {
        "enabled": True,
        "mode": mode,
        "command": command,
        "key": f"HKCU\\{RUN_KEY}",
        "valueName": VALUE_NAME,
    }


def uninstall_autostart() -> dict:
    """Remove Gemini Bridge from Windows user login autostart."""
    if os.name != "nt" and "winreg" not in sys.modules:
        raise ValueError("Windows autostart is only supported on Windows.")
    import winreg

    removed = False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
                removed = True
            except FileNotFoundError:
                removed = False
    except FileNotFoundError:
        removed = False
    return {
        "enabled": False,
        "removed": removed,
        "key": f"HKCU\\{RUN_KEY}",
        "valueName": VALUE_NAME,
    }


def autostart_status() -> dict:
    """Query whether Gemini Bridge is registered for Windows user login autostart."""
    if os.name != "nt" and "winreg" not in sys.modules:
        return {
            "enabled": False,
            "supported": False,
            "command": None,
            "key": f"HKCU\\{RUN_KEY}",
            "valueName": VALUE_NAME,
        }
    import winreg

    command = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            if isinstance(value, str) and value.strip():
                command = value
    except FileNotFoundError:
        command = None
    return {
        "enabled": bool(command),
        "supported": True,
        "command": command,
        "key": f"HKCU\\{RUN_KEY}",
        "valueName": VALUE_NAME,
    }
