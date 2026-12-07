"""Exercise real local Git merges; no GitHub request, push, or production file."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("sync_upstream.py")


class UpstreamSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.upstream = self.root / "upstream"
        self.work = self.root / "maintained"
        self.upstream.mkdir()
        self.git(self.upstream, "init", "-b", "main")
        self.identity(self.upstream)
        (self.upstream / "shared.txt").write_text("base\n", encoding="utf-8")
        self.commit(self.upstream, "upstream base")
        self.git(self.root, "clone", str(self.upstream), str(self.work))
        self.identity(self.work)
        maintenance = self.work / ".maintenance"
        maintenance.mkdir()
        shutil.copyfile(SCRIPT, maintenance / "sync_upstream.py")
        (maintenance / "upstream.json").write_text(json.dumps({
            "repository": "fixture/upstream", "branch": "main", "maintained_branch": "main"
        }), encoding="utf-8")
        (maintenance / "check.py").write_text(
            'from pathlib import Path\nassert Path("personal.txt").read_text()=="keep"\n'
            'assert not Path("fail-check").exists(), "fixture check failure"\n', encoding="utf-8")
        (self.work / "personal.txt").write_text("keep", encoding="utf-8")
        self.commit(self.work, "personal patch")

    def git(self, cwd, *args, check=True):
        return subprocess.run(["git", *args], cwd=cwd, check=check,
                              capture_output=True, text=True)

    def identity(self, cwd):
        self.git(cwd, "config", "user.name", "Maintenance test")
        self.git(cwd, "config", "user.email", "maintenance@example.invalid")

    def commit(self, cwd, message):
        self.git(cwd, "add", ".")
        self.git(cwd, "commit", "-m", message)

    def invoke(self, extra_env=None):
        env = {key: value for key, value in os.environ.items()
               if key not in {"GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"}}
        env.update(extra_env or {})
        return subprocess.run([sys.executable, "-B", ".maintenance/sync_upstream.py",
                               "--local-only", "--upstream-url", str(self.upstream)],
                              cwd=self.work, env=env, capture_output=True, text=True)

    def test_no_upstream_changes_preserves_maintained_head(self):
        before = self.git(self.work, "rev-parse", "HEAD").stdout
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Already contains upstream", result.stdout)
        self.assertEqual(before, self.git(self.work, "rev-parse", "HEAD").stdout)

    def test_successful_merge_preserves_personal_patch_and_never_pushes(self):
        (self.upstream / "upstream.txt").write_text("new", encoding="utf-8")
        self.commit(self.upstream, "upstream addition")
        upstream_head = self.git(self.upstream, "rev-parse", "HEAD").stdout
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Local-only merge verified", result.stdout)
        self.assertEqual((self.work / "personal.txt").read_text(), "keep")
        self.assertEqual((self.work / "upstream.txt").read_text(), "new")
        self.assertEqual(upstream_head, self.git(self.upstream, "rev-parse", "HEAD").stdout)
        self.assertEqual(self.git(self.upstream, "branch", "--list", "sync/*").stdout.strip(), "")

    def test_conflict_is_aborted_without_changing_head_or_pushing(self):
        (self.work / "shared.txt").write_text("personal\n", encoding="utf-8")
        self.commit(self.work, "personal shared change")
        (self.upstream / "shared.txt").write_text("upstream\n", encoding="utf-8")
        self.commit(self.upstream, "upstream shared change")
        before = self.git(self.work, "rev-parse", "HEAD").stdout
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No branch was pushed", result.stderr)
        self.assertIn("shared.txt", result.stderr)
        self.assertEqual(before, self.git(self.work, "rev-parse", "HEAD").stdout)
        self.assertEqual(self.git(self.work, "status", "--porcelain").stdout.strip(), "")
        self.assertEqual((self.work / "shared.txt").read_text(), "personal\n")

    def test_failing_checks_do_not_push(self):
        (self.upstream / "fail-check").write_text("fixture", encoding="utf-8")
        self.commit(self.upstream, "upstream check failure")
        upstream_head = self.git(self.upstream, "rev-parse", "HEAD").stdout
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture check failure", result.stderr)
        self.assertEqual(upstream_head, self.git(self.upstream, "rev-parse", "HEAD").stdout)
        self.assertEqual(self.git(self.upstream, "branch", "--list", "sync/*").stdout.strip(), "")


    def test_every_configured_interpreter_runs_candidate_checks(self):
        check = self.work / ".maintenance/check.py"
        check.write_text('from pathlib import Path\nwith Path(".git/checked-interpreters.log").open("a") as f: f.write("checked\\n")\n', encoding="utf-8")
        self.commit(self.work, "count candidate check passes")
        (self.upstream / "new.txt").write_text("new", encoding="utf-8")
        self.commit(self.upstream, "upstream addition")
        result = self.invoke({"MAINTENANCE_PYTHONS": sys.executable + "\n" + sys.executable})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.work / ".git/checked-interpreters.log").read_text().splitlines(), ["checked", "checked"])

    def test_committed_candidate_whitespace_is_rejected(self):
        config_path = self.work / ".maintenance/upstream.json"
        config = json.loads(config_path.read_text())
        config.update(initial_base_commit=self.git(self.work, "rev-parse", "HEAD").stdout.strip(), regression_directory="tests")
        config_path.write_text(json.dumps(config), encoding="utf-8")
        shutil.copyfile(Path(__file__).with_name("check.py"), self.work / ".maintenance/check.py")
        (self.work / "tests").mkdir()
        (self.work / "tests/.gitkeep").write_text("")
        (self.work / "bad.txt").write_text("trailing whitespace  \n", encoding="utf-8")
        self.commit(self.work, "candidate with committed whitespace error")
        self.assertEqual(self.git(self.work, "status", "--porcelain").stdout.strip(), "")
        result = subprocess.run([sys.executable, "-B", ".maintenance/check.py"], cwd=self.work, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("trailing whitespace", result.stdout + result.stderr)

    def test_empty_interpreter_list_cannot_claim_local_validation(self):
        (self.upstream / "new.txt").write_text("new", encoding="utf-8")
        self.commit(self.upstream, "upstream addition")
        result = self.invoke({"MAINTENANCE_PYTHONS": "  "})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must contain at least one Python interpreter", result.stderr)
        self.assertNotIn("Local-only merge verified", result.stdout)
        self.assertEqual(self.git(self.upstream, "branch", "--list", "sync/*").stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
