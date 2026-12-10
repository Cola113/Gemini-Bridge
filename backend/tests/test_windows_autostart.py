import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from gemini_bridge.windows_autostart import (
    RUN_KEY,
    VALUE_NAME,
    autostart_status,
    build_autostart_command,
    install_autostart,
    uninstall_autostart,
)


class WindowsAutostartTests(unittest.TestCase):
    def test_build_command_for_app_and_tunnel_without_token_leak(self):
        cmd_app = build_autostart_command(r"C:\Python311\python.exe", mode="app")
        self.assertIn("-m gemini_bridge.cli app --start-hidden", cmd_app)
        self.assertIn("--approval-wait auto", cmd_app)

        cmd_tunnel = build_autostart_command(
            r"C:\Python311\python.exe",
            mode="tunnel",
            auth="secret-url",
            origin="https://bridge.example.com",
            port=47645,
        )
        self.assertIn("-m gemini_bridge.cli tunnel", cmd_tunnel)
        self.assertIn("--auth secret-url", cmd_tunnel)
        self.assertIn("--origin https://bridge.example.com", cmd_tunnel)

    def test_install_status_and_uninstall_registry_flow(self):
        store = {}

        class _FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        registry = MagicMock()
        registry.HKEY_CURRENT_USER = 1
        registry.KEY_SET_VALUE = 2
        registry.KEY_QUERY_VALUE = 3
        registry.REG_SZ = 1
        registry.CreateKeyEx.side_effect = lambda root, path, res, access: _FakeKey()
        registry.OpenKey.side_effect = lambda root, path, res, access: _FakeKey()
        registry.SetValueEx.side_effect = lambda key, name, res, kind, val: store.__setitem__(name, val)

        def _query(key, name):
            if name not in store:
                raise FileNotFoundError(name)
            return store[name], 1

        def _delete(key, name):
            if name not in store:
                raise FileNotFoundError(name)
            del store[name]

        registry.QueryValueEx.side_effect = _query
        registry.DeleteValue.side_effect = _delete

        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, winreg=registry):
            state = Path(tmp)
            res = install_autostart(
                state,
                mode="app",
                origin="https://bridge.example.com",
                tunnel_token="super-secret-cf-token",
                python_exe=r"C:\Bridge\python.exe",
            )
            self.assertTrue(res["enabled"])
            self.assertEqual(res["key"], f"HKCU\\{RUN_KEY}")
            self.assertEqual(res["valueName"], VALUE_NAME)
            # Token must NEVER appear in the Windows Run registry command
            self.assertNotIn("super-secret-cf-token", store[VALUE_NAME])
            # Token and origin must be persisted in desktop_prefs.json
            prefs = json.loads((state / "desktop_prefs.json").read_text(encoding="utf-8"))
            self.assertEqual(prefs["origin"], "https://bridge.example.com")
            self.assertEqual(prefs["tunnelToken"], "super-secret-cf-token")

            st = autostart_status()
            self.assertTrue(st["enabled"])
            self.assertEqual(st["command"], store[VALUE_NAME])

            un = uninstall_autostart()
            self.assertFalse(un["enabled"])
            self.assertTrue(un["removed"])
            self.assertFalse(autostart_status()["enabled"])


if __name__ == "__main__":
    unittest.main()
