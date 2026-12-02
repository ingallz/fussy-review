import os
import stat
import tempfile
import unittest
from unittest import mock

from services.providers.antigravity_provider import AntigravityProvider


class LocateCliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def _install_agy(self, directory):
        os.makedirs(directory, exist_ok=True)
        binary = os.path.join(directory, "agy")
        with open(binary, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(binary, os.stat(binary).st_mode | stat.S_IXUSR)
        return binary

    def test_should_find_cli_in_user_local_bin_when_path_lacks_it(self):
        binary = self._install_agy(os.path.join(self.home, ".local", "bin"))
        with mock.patch.dict(os.environ, {"HOME": self.home, "PATH": "/usr/bin:/bin"}):
            self.assertEqual(AntigravityProvider("agy").api_key, binary)

    def test_should_report_missing_cli_when_installed_nowhere(self):
        with mock.patch.dict(os.environ, {"HOME": self.home, "PATH": "/usr/bin:/bin"}):
            self.assertEqual(AntigravityProvider("agy").api_key, "")


if __name__ == "__main__":
    unittest.main()
