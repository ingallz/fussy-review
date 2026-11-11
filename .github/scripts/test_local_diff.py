import os
import subprocess
import tempfile
import unittest

from local_diff import GitError, build_diff, checkout_ref, resolve_commit


def _git(cwd, *args):
    subprocess.run(("git", *args), cwd=cwd, check=True, capture_output=True)


def _commit(cwd, name, content, message):
    with open(os.path.join(cwd, name), "w", encoding="utf-8") as handle:
        handle.write(content)
    _git(cwd, "add", name)
    _git(cwd, "commit", "-q", "-m", message)


class BranchDiffTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = self._tmp.name
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "t@example.com")
        _git(self.repo, "config", "user.name", "t")
        _commit(self.repo, "base.py", "x = 1\n", "base")
        _git(self.repo, "checkout", "-q", "-b", "feature")
        _commit(self.repo, "feature.py", "y = 2\n", "feature work")
        _git(self.repo, "checkout", "-q", "main")
        _commit(self.repo, "later.py", "z = 3\n", "main moves on")

    def tearDown(self):
        self._tmp.cleanup()

    def test_should_diff_source_against_target_when_source_is_not_checked_out(self):
        diff = build_diff("branch", self.repo, base_ref="main", head_ref="feature")
        self.assertIn("+++ b/feature.py", diff)
        self.assertNotIn("later.py", diff)

    def test_should_raise_when_source_branch_does_not_exist(self):
        with self.assertRaises(GitError):
            build_diff("branch", self.repo, base_ref="main", head_ref="nope")

    def test_should_reject_ref_that_looks_like_an_option(self):
        with self.assertRaises(GitError):
            build_diff("branch", self.repo, base_ref="--output=/tmp/x", head_ref="feature")

    def test_should_check_out_source_in_temp_worktree_and_remove_it_after(self):
        with checkout_ref(self.repo, "feature") as root:
            self.assertTrue(os.path.exists(os.path.join(root, "feature.py")))
            self.assertFalse(os.path.exists(os.path.join(root, "later.py")))
        self.assertFalse(os.path.exists(root))

    def test_should_restore_cwd_when_review_ran_inside_the_worktree(self):
        cwd = os.getcwd()
        with checkout_ref(self.repo, "feature") as root:
            os.chdir(root)
        self.assertEqual(os.getcwd(), cwd)

    def test_should_not_leave_temp_dir_when_worktree_add_fails(self):
        before = set(os.listdir(tempfile.gettempdir()))
        # A file where git keeps its worktree metadata makes `worktree add` itself fail.
        open(os.path.join(self.repo, ".git", "worktrees"), "w").close()
        with self.assertRaises(GitError):
            with checkout_ref(self.repo, "feature"):
                pass
        leaked = [d for d in set(os.listdir(tempfile.gettempdir())) - before if d.startswith("fussy-review-")]
        self.assertEqual(leaked, [])

    def test_should_resolve_ref_to_one_commit(self):
        sha = subprocess.run(("git", "rev-parse", "feature"), cwd=self.repo, capture_output=True, text=True).stdout.strip()
        self.assertEqual(resolve_commit(self.repo, "feature"), sha)

    def test_should_use_repo_root_when_no_source_given(self):
        with checkout_ref(self.repo, "") as root:
            self.assertEqual(root, self.repo)


if __name__ == "__main__":
    unittest.main()
