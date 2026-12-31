"""Read-only verification for an already populated, explicitly pinned acceptance input."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote


def request(argv):
    """Only the ordinary GitHub clone form. Never waive additional clone semantics."""
    if argv[:3] != ["gh", "repo", "clone"] or argv[5:6] != ["--"]:
        return None
    repo, dest = argv[3:5]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo) or repo.split("/")[1] in (".", ".."):
        return None
    options = argv[6:]
    if len(options) not in (2, 4) or set(options[::2]) != ({"--branch"} if len(options) == 2 else {"--branch", "--depth"}):
        return None
    flags = dict(zip(options[::2], options[1::2]))
    ref = flags["--branch"]
    if not re.fullmatch(r"[1-9][0-9]*", flags.get("--depth", "1")) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./+-]*", ref):
        return None
    if ".." in ref or ref.endswith(("/", ".")) or "//" in ref or dest.startswith("-"):
        return None
    return repo, dest, ref


def validation_argv(argv, exe, cwd):
    """Run the verifier under the same timeout, credentials and cleanup as the original command."""
    spec = request(argv)
    if spec and os.environ.get("GH_HOST", "github.com").lower() == "github.com":
        dest = Path(spec[1])
        if not dest.anchor and ".." not in dest.parts and (Path(cwd) / dest / ".git").is_dir():
            return [sys.executable, "-I", str(Path(__file__).resolve()), exe, *spec]
    return [exe, *argv[1:]]


def check(gh, repo, dest, ref):
    root = Path.cwd().resolve()
    path = root / dest
    if path == root or path.resolve() != path or (path / ".git").resolve() != path / ".git":
        raise ValueError("expected an independent clone inside the worktree")

    def read(args, what):
        result = subprocess.run(args, cwd=path, capture_output=True, timeout=60)
        if result.returncode != 0:
            raise ValueError(f"cannot verify {what}")
        return result.stdout.decode("utf-8").rstrip("\r\n")

    def git(*args):
        return read([shutil.which("git") or "git", "--no-optional-locks", "--no-replace-objects",
                     "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args], args[0])

    if Path(git("rev-parse", "--show-toplevel")) != path:
        raise ValueError("unexpected worktree root")
    origin = git("config", "--local", "--get-all", "remote.origin.url")
    if not re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                        + re.escape(repo) + r"(?:\.git)?/?", origin, re.I):
        raise ValueError("different origin")
    head = git("rev-parse", "--verify", "HEAD^{commit}")
    if not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError("invalid HEAD")
    # Local branch names and tags can move independently of the granted repository.
    endpoint = f"repos/{repo}/commits/{quote(ref, safe='')}"
    remote = read([gh, "api", "--hostname", "github.com", endpoint, "--jq", ".sha"], "remote ref")
    if head != remote:
        raise ValueError("HEAD differs from the requested remote ref")
    if any(row.startswith("S ") or row[:1].islower() for row in git("ls-files", "-v", "-z").split("\0")):
        raise ValueError("hidden index entries")
    if git("status", "--porcelain", "-z", "--untracked-files=all", "--ignored", "--ignore-submodules=none"):
        raise ValueError("dirty checkout")
    print(f"verified clean clone {dest}: origin github.com/{repo}, {ref} at {head}")


if __name__ == "__main__":
    try:
        check(*sys.argv[1:])
    except (ValueError, OSError, subprocess.TimeoutExpired) as ex:
        sys.exit(f"cannot reuse pinned clone: {ex}")
