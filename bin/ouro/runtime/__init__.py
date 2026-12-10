"""Harness implementations share capabilities; they do not own workflow transitions."""
import re
import shlex
from dataclasses import dataclass


@dataclass(frozen=True)
class Capabilities:
    edit: bool = False
    commands: tuple = ()
    probe: bool = False
    sandbox: bool = False  # ship.review_sandbox: the backend's sandbox route confines the probe commands
    gh: str = ""  # the bound slug GH_READS may read with `-R`; only the Claude CHECKPOINT node is granted it

# The read-only gh calls a granted node may make: {verb: (its number argument: none, optional or required, its long
# flags, one ending in `=` taking its value after it)}. Anything else, `--repo` and every short flag but `-R` included, is refused.
GH_READS = {
    "run list": ("none", ("all", "branch=", "commit=", "event=", "json=", "limit=", "status=", "workflow=")),
    "run view": ("required", ("attempt=", "exit-status", "job=", "json=", "log", "log-failed", "verbose")),
    "pr checks": ("optional", ("json=", "required")),
    "pr view": ("optional", ("comments", "json=")),
    "issue view": ("required", ("comments", "json=")),
}
# A refused call, as every adapter returns it in answer["_denied"]: tool_name write, edit, delete or run
# (another tool keeps its own name), and tool_input with file_path, content (write), old and new (edit)
# or command (run). run.Run.manual_steps and acceptance_answer read only this shape.

READ = Capabilities()
PROBE = Capabilities(probe=True)
SANDBOXED_PROBE = Capabilities(probe=True, sandbox=True)


def builder(commands):
    return Capabilities(True, tuple(f"git {c} *" for c in ("rm", "mv", "status", "diff", "log", "ls-files")) + tuple(commands))


def gh_refusal(command, slug):
    """Why `command` is not a read-only gh call GH_READS admits on `slug`, or None when it is one."""
    if not re.fullmatch(r"[A-Za-z0-9 ._,/=-]+", command):
        return "it holds a character other than a letter, digit, space or . _ , / = -: no shell operator, quote or expansion"
    words = shlex.split(command)
    if words[:1] != ["gh"]:
        return "it is not a plain gh call"
    verb = " ".join(words[1:3])
    if verb not in GH_READS:
        return f"`gh {verb}` is not granted; only " + ", ".join(f"`gh {v}`" for v in GH_READS)
    number, flags = GH_READS[verb]
    repository = argument = None
    rest = iter(words[3:])
    for word in rest:
        if word == "-R":
            if repository is not None:
                return "it names -R twice"
            repository = next(rest, "")
            if repository.casefold() != slug.casefold():
                return f"-R names {repository or 'nothing'}, not {slug}"
        elif word.startswith("--"):
            name, eq, _ = word[2:].partition("=")
            if name == "repo":
                return f"--repo is refused: the repository is `-R {slug}`"
            if name + eq not in flags:
                return f"`--{name + eq}` is not admitted on `gh {verb}`"
        elif word.startswith("-"):
            return f"`{word}`: the one short flag is a separate `-R {slug}`; spell other flags long"
        elif re.fullmatch(r"[1-9][0-9]*", word) and number != "none" and argument is None:
            argument = word
        else:  # a URL or branch argument would name its own repository past -R
            return f"`{word}` is not admitted: `gh {verb}` takes " + ("no argument" if number == "none" else "one number")
    if repository is None:
        return f"it carries no `-R {slug}`"
    if number == "required" and argument is None:
        return f"`gh {verb}` needs its number"
    return None
