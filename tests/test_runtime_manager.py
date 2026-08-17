import locale
import subprocess
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from selp_agent.runtime_manager import SharedRuntimeManager


class RuntimeVerificationTests(TestCase):
    def test_node_verification_bypasses_cmd_for_paths_with_spaces(self) -> None:
        node_dir = Path(r"C:\Users\Test User\.selp-agent\runtime\node")

        commands = SharedRuntimeManager._node_verification_commands(node_dir)

        self.assertEqual(
            commands[1],
            (
                "npm.cmd",
                [
                    str(node_dir / "node.exe"),
                    str(node_dir / "node_modules" / "npm" / "bin" / "npm-cli.js"),
                    "--version",
                ],
            ),
        )
        self.assertEqual(commands[2][1][0], str(node_dir / "node.exe"))
        self.assertNotIn("cmd.exe", " ".join(commands[1][1]).lower())

        completed = subprocess.CompletedProcess(commands[1][1], 0, stdout=b"10.9.2", stderr=b"")
        with patch(
            "selp_agent.runtime_manager.subprocess.run", return_value=completed
        ) as run:
            SharedRuntimeManager._verify_commands([commands[1]])

        run.assert_called_once_with(commands[1][1], capture_output=True, timeout=30)

    def test_verification_decodes_windows_local_error_output(self) -> None:
        encoding = locale.getpreferredencoding(False)
        if encoding.lower().replace("-", "") == "utf8":
            self.skipTest("The current locale does not provide a non-UTF-8 fallback")
        error = "系统找不到指定的路径"
        completed = subprocess.CompletedProcess(
            [], 1, stdout=b"", stderr=error.encode(encoding)
        )

        with patch("selp_agent.runtime_manager.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(RuntimeError, error):
                SharedRuntimeManager._verify_commands(
                    [("npm.cmd", [r"C:\Users\Test User\runtime\node.exe", "npm-cli.js"])]
                )
