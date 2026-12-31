"""The Claude CHECKPOINT node's read-only gh grant: the argv check its PreToolUse hook makes, and the launch that wires it."""
import json
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ouro import developer, sh
from ouro.runtime import Capabilities, claude
from ouro.runtime.gh_reads import gh_refusal

SLUG = "o/n"
ADMITTED = ("gh run view 7 -R o/n --log", "gh run list -R o/n --json=status,conclusion --limit=5", "gh run view 7 -R O/N",
            "gh pr checks 3 -R o/n", "gh pr checks -R o/n --required", "gh pr view 3 -R o/n --comments",
            "gh issue view 12 -R o/n --json=title,body")
REFUSED = {
    "gh api": "gh api repos/o/n/issues -R o/n",
    "a writing verb": "gh issue comment 12 -R o/n --body=x",
    "another repository": "gh run view 7 -R other/repo --log",
    "--repo": "gh run view 7 --repo o/n",
    "--repo=": "gh run view 7 -R o/n --repo=other/repo",
    "a second -R": "gh run view 7 -R o/n -R o/n",
    "a second -R naming another repository": "gh run view 7 -R o/n -R other/repo",
    "a bundled short flag carrying R": "gh pr view 1 -R o/n -cR other/repo",
    "an attached -R value": "gh pr view 1 -Ro/n",
    "-R=": "gh pr view 1 -R=o/n",
    "no -R": "gh run view 7 --log",
    "-R with no value": "gh run view 7 -R",
    "a URL argument": "gh pr view https://github.com/other/repo/pull/1 -R o/n",
    "a branch argument": "gh pr view other/branch -R o/n",
    "a second number": "gh pr view 1 2 -R o/n",
    "a run list argument": "gh run list 3 -R o/n",
    "a run view without its id": "gh run view -R o/n --log",
    "--web": "gh pr view 1 -R o/n --web",
    "--watch": "gh pr checks 1 -R o/n --watch",
    "--hostname": "gh run list -R o/n --hostname=example.com",
    "end of options": "gh pr view -R o/n -- 1",
    "a flag value given apart": "gh run list -R o/n --json status",
    "a chained command": "gh run view 7 -R o/n --log; rm -rf x",
    "an and-list": "gh run view 7 -R o/n --log && gh api x",
    "a pipe": "gh run view 7 -R o/n --log | sh",
    "a substitution": "gh run view $(id) -R o/n",
    "a backtick": "gh run view `id` -R o/n",
    "a redirection": "gh run view 7 -R o/n --log > out.txt",
    "a newline": "gh run view 7 -R o/n\ngh api x",
    "a quote": "gh run view '7' -R o/n",
    "an environment prefix": "GH_REPO=other/repo gh run view 7 -R o/n",
    "a path to gh": "/usr/bin/gh run view 7 -R o/n",
    "another program": "python3 gh.py run view 7 -R o/n",
    "an empty command": "",
}


class CheckpointGhTests(unittest.TestCase):
    def test_the_hook_admits_each_read_only_call_on_the_bound_repository(self):
        for command in ADMITTED:
            self.assertIsNone(gh_refusal(command, SLUG), command)

    def test_the_hook_refuses_every_other_shape(self):
        for label, command in REFUSED.items():
            self.assertIsNotNone(gh_refusal(command, SLUG), label)

    def test_only_a_backend_whose_interface_declares_it_serves_the_reads(self):
        from ouro.runtime.backends import BACKENDS
        self.assertEqual({name for name, b in BACKENDS.items() if b.interface.gh_reads}, {"claude"})

    def test_the_grant_is_claude_bash_globs_beside_the_hook(self):
        tools, _ = claude.tools_for(Capabilities(commands=("python3 check.py",), gh=SLUG))
        self.assertEqual(tools, ["Read", "Grep", "Glob", "Bash(python3 check.py)", "Bash(gh run list *)", "Bash(gh run view *)",
                                 "Bash(gh pr checks *)", "Bash(gh pr view *)", "Bash(gh issue view *)"])
        self.assertFalse([t for t in claude.tools_for(Capabilities(commands=("python3 check.py",)))[0] if "gh" in t])

    def test_a_claude_checkpoint_launch_runs_the_hook_that_denies(self):
        hooks = []

        def run(argv, **kwargs):
            settings = json.loads(argv[argv.index("--settings") + 1])
            command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            for event in ({"tool_name": "Bash", "tool_input": {"command": "gh run view 7 -R o/n --log"}},
                          {"tool_name": "Bash", "tool_input": {"command": "python3 check.py"}},
                          {"tool_name": "Bash", "tool_input": {"command": "gh run view 7 -R other/repo --log"}},
                          {"tool_name": "Bash", "tool_input": {"command": "python3 check.py --more"}},
                          {"tool_name": "Bash"}):
                hooks.append(subprocess.run(shlex.split(command), input=json.dumps(event), capture_output=True, text=True,
                                            encoding="utf-8"))
            return sh.R(0, json.dumps({"session_id": "s", "structured_output": {"finding": "x"}}), "", argv)
        with tempfile.TemporaryDirectory() as d, patch.object(sh, "argv_for", side_effect=lambda *a: list(a)), \
                patch.object(sh, "run", side_effect=run):
            claude.execute("CHECKPOINT", "p", "opus", Capabilities(commands=("python3 check.py",), gh=SLUG), d, 5, None, {},
                           developer.Settings())
        admitted, granted, other, unlisted, malformed = hooks
        self.assertEqual((admitted.returncode, admitted.stdout, granted.returncode, granted.stdout), (0, "", 0, ""),
                         "an admitted gh call and an exact granted command pass to the allow rules")
        for label, result in (("another repository", other), ("an unlisted command", unlisted), ("a malformed event", malformed)):
            decision = json.loads(result.stdout)["hookSpecificOutput"]
            self.assertEqual(decision["permissionDecision"], "deny", label)
            self.assertIn("CHECKPOINT runs its granted commands", decision["permissionDecisionReason"], label)


if __name__ == "__main__":
    unittest.main()
