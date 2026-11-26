"""kiosk.services.updater 托管升级相关测试（不触碰真实 dpkg / systemd）。"""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from kiosk.services import updater  # noqa: E402


class UpgradeScriptTest(unittest.TestCase):
    def test_contains_dpkg_and_restarts(self):
        script = updater.upgrade_script("/var/cache/kiosk/kiosk_3.0.0.deb", "3.0.0",
                                        result_file="/run/kiosk/upgrade.result")
        self.assertIn("dpkg", script)
        self.assertIn("--force-confdef", script)
        self.assertIn("--force-confold", script)
        self.assertIn("kiosk_3.0.0.deb", script)
        self.assertIn("try-restart kiosk-server", script)
        self.assertIn("restart lightdm", script)
        self.assertIn("state=%s", script)
        self.assertIn("/run/kiosk/upgrade.result", script)

    def test_path_is_quoted(self):
        script = updater.upgrade_script("/tmp/a b/kiosk.deb", "3.0.0")
        self.assertIn("'/tmp/a b/kiosk.deb'", script)


class RootCheckTest(unittest.TestCase):
    def test_non_root_rejected(self):
        with self.assertRaises(updater.UpdateError):
            updater._require_root(lambda: 1000)

    def test_root_allowed(self):
        updater._require_root(lambda: 0)      # 不应抛异常


class InstallViaSystemdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kiosk-upd-")
        self.deb = os.path.join(self.tmp, "kiosk-suite_3.0.0_amd64.deb")
        with open(self.deb, "wb") as fh:
            fh.write(b"stub")
        self.script = os.path.join(self.tmp, "run", "upgrade.sh")
        self.result = os.path.join(self.tmp, "run", "upgrade.result")

    def _call(self, runner, systemd_run="/usr/bin/systemd-run", root=True):
        with mock.patch.object(updater, "_require_root",
                               side_effect=None if root else updater.UpdateError("安装更新需要 root 权限")):
            with mock.patch.object(updater, "_find_systemd_run", return_value=systemd_run):
                return updater.install_via_systemd(
                    self.deb, "3.0.0", runner=runner,
                    script_path=self.script, result_file=self.result)

    def test_requires_root(self):
        with self.assertRaises(updater.UpdateError) as ctx:
            self._call(mock.Mock(), root=False)
        self.assertIn("root", str(ctx.exception))

    def test_missing_deb(self):
        os.unlink(self.deb)
        with self.assertRaises(updater.UpdateError) as ctx:
            self._call(mock.Mock())
        self.assertIn("更新包不存在", str(ctx.exception))

    def test_missing_systemd_run(self):
        with self.assertRaises(updater.UpdateError) as ctx:
            self._call(mock.Mock(), systemd_run="")
        self.assertIn("systemd-run", str(ctx.exception))

    def test_submits_transient_unit(self):
        runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout="", stderr=""))
        path = self._call(runner)
        self.assertEqual(path, self.script)
        args = runner.call_args[0][0]
        self.assertEqual(args[0], "/usr/bin/systemd-run")
        self.assertIn("--unit=kiosk-update", args)
        self.assertIn("--no-block", args)
        self.assertIn("--collect", args)
        self.assertEqual(args[-2:], ["/bin/sh", self.script])
        # 脚本真正落盘且可执行
        self.assertTrue(os.path.isfile(self.script))
        if os.name != "nt":
            self.assertEqual(os.stat(self.script).st_mode & 0o777, 0o700)

    def test_systemd_run_failure(self):
        runner = mock.Mock(return_value=mock.Mock(returncode=1, stdout="",
                                                  stderr="Failed to connect"))
        with self.assertRaises(updater.UpdateError) as ctx:
            self._call(runner)
        self.assertIn("systemd-run", str(ctx.exception))

    def test_script_content_written(self):
        runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout="", stderr=""))
        self._call(runner)
        with open(self.script, "r", encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("kiosk-suite_3.0.0_amd64.deb", body)
        self.assertIn("restart lightdm", body)


class UpgradeResultTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(prefix="kiosk-res-"), "upgrade.result")

    def test_missing_file(self):
        self.assertEqual(updater.read_upgrade_result(self.path), {})

    def test_parse_and_clear(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("state=done\nversion=3.0.0\nrc=0\n")
        data = updater.read_upgrade_result(self.path)
        self.assertEqual(data, {"state": "done", "version": "3.0.0", "rc": "0"})
        updater.clear_upgrade_result(self.path)
        self.assertFalse(os.path.exists(self.path))

    def test_clear_missing_is_noop(self):
        updater.clear_upgrade_result(self.path)   # 不应抛异常


class DisplayNameStillValidTest(unittest.TestCase):
    """旧的 install() 已移除，避免有人再走"进程内 dpkg"的危险路径。"""

    def test_install_removed(self):
        self.assertFalse(hasattr(updater, "install"))


if __name__ == "__main__":
    unittest.main()
