from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import publish_git


class PublishGitTests(unittest.TestCase):
    @mock.patch("publish_git.subprocess.run")
    def test_uses_orphan_live_force_push_and_deploy_key(self, run: mock.Mock) -> None:
        run.return_value = subprocess.CompletedProcess([], 0, "", "")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            status = root / "pz-status.json"
            status.write_text("{}", encoding="utf-8")
            cfg = {
                "work_dir": str(root / "work"),
                "repo": "ssh://git@ssh.github.com:443/aMotaure/SpanishWorld-PZ-Status.git",
                "branch": "live",
                "deploy_key": str(root / "github_deploy"),
            }
            publish_git.publish(status, cfg)
        calls = [call.args[0] for call in run.call_args_list]
        self.assertIn(["git", "checkout", "--orphan", "__swapi_live"], calls)
        self.assertIn(["git", "branch", "-M", "live"], calls)
        self.assertIn(["git", "push", "--force", "origin", "live:live"], calls)
        env = run.call_args_list[-1].kwargs["env"]
        self.assertEqual(env["GIT_SSH_COMMAND"],
                         "ssh -i " + cfg["deploy_key"] +
                         " -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new")


if __name__ == "__main__":
    unittest.main()
