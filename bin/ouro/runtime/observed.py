"""Claude native Bash hooks: wrap only an exact, already approved BUILD command; refuse a CHECKPOINT command that is
neither an exact granted command nor a read-only gh call on the bound repository."""
import json
import shlex
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ouro import execution, sh, validation
from ouro.runtime import process
from ouro.runtime.gh_reads import gh_refusal


def invocation(mode, policy, *args):
    return shlex.join([sys.executable, str(Path(__file__).resolve()), mode, str(policy), *map(str, args)])


def gh_hook(location):
    """A CHECKPOINT PreToolUse decision: deny, with the reason, every Bash call that is neither an exact granted command
    nor a call gh_refusal admits; a call it cannot read is denied too, since the allow globs alone would admit it."""
    try:
        policy = json.loads(Path(location).read_text(encoding="utf-8"))
        command = json.load(sys.stdin)["tool_input"]["command"]
        why = None if command in policy["commands"] else gh_refusal(command, policy["gh"])
    except Exception as ex:  # the recovery is the denial
        why = f"the hook could not read the call ({ex})"
    if why:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": f"CHECKPOINT runs its granted commands exactly as written and the listed "
                                        f"read-only gh calls: {why}"}}))
    return 0


def observe(command, root, limit):
    """Run one granted command: its evidence row, and what holds the `out` and `err` it wrote (None when it never ran)."""
    argv, env = validation.command(command)
    if env:
        raise sh.DriverError("BUILD observation does not admit environment prefixes")
    before = execution.fingerprint(root)
    result = written = error = None
    try:
        result = written = process.run(sh.argv_for(*argv), cwd=root, timeout=limit)
    except process.TimedOut as ex:
        written, error = ex, f"{ex}. {process.LIMIT_NOTE}"
    except (sh.DriverError, OSError) as ex:
        error = str(ex)
    after = execution.fingerprint(root) if result else None
    return {"tool": "run", "command": command, "exit": result.code if result else None,
            "inputs": before if before == after else None, "error": error,
            "timed_out": isinstance(written, process.TimedOut)}, written


def main():
    mode, location = sys.argv[1:3]
    if mode == "gh":
        return gh_hook(location)
    policy = json.loads(Path(location).read_text(encoding="utf-8"))
    if mode == "hook":
        event = json.load(sys.stdin)
        command = (event.get("tool_input") or {}).get("command")
        if event.get("tool_name") == "Bash" and command in policy["commands"]:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "allow",
                "updatedInput": {**event["tool_input"], "command": invocation(
                    "run", location, policy["commands"].index(command))}}}))
        return 0
    command, evidence = policy["commands"][int(sys.argv[3])], Path(policy["evidence"])
    earlier = [json.loads(line) for line in evidence.read_text(encoding="utf-8").splitlines()] if evidence.exists() else []
    if any(row["command"] == command and row["timed_out"] for row in earlier):
        row, written = {"tool": "run", "command": command, "exit": None, "inputs": None,
                        "error": process.LIMIT_REFUSAL, "timed_out": False}, None
    else:
        row, written = observe(command, Path(policy["root"]), process.COMMAND_LIMIT)
    with open(evidence, "a", encoding="utf-8") as output:
        output.write(json.dumps(row) + "\n")
    if row["error"]:
        sys.stderr.write(row["error"] + "\n")
        sys.stderr.flush()
    if written:
        sys.stdout.write(written.out)
        sys.stderr.write(written.err)
    return row["exit"] if type(row["exit"]) is int else 1


if __name__ == "__main__":
    sys.exit(main())
