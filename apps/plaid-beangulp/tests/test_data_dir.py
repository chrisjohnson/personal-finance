"""BEANGULP_DATA_DIR relocates every private path (config/, state/, out/, .env) in one place."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent


def _paths(env_extra):
    env = {k: v for k, v in os.environ.items() if k != "BEANGULP_DATA_DIR"}
    env.update(env_extra)
    code = (
        "from beangulp_plaid import config as c;"
        "print(c.DATA_DIR);print(c.ENV_FILE);print(c.CONFIG_DIR);print(c.STATE_DIR);print(c.OUT_DIR)"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=APP, env=env, check=True,
                         capture_output=True, text=True).stdout.split()
    return [Path(p) for p in out]


class DataDirTests(unittest.TestCase):
    def test_default_is_next_to_the_app(self):
        data, env_file, config, state, out = _paths({})
        self.assertEqual(data, APP)
        self.assertEqual((env_file, config, state, out),
                         (APP / ".env", APP / "config", APP / "state", APP / "out"))

    def test_env_var_relocates_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data, env_file, config, state, out = _paths({"BEANGULP_DATA_DIR": str(root)})
            self.assertEqual(data, root)
            self.assertEqual((env_file, config, state, out),
                             (root / ".env", root / "config", root / "state", root / "out"))


if __name__ == "__main__":
    unittest.main()
