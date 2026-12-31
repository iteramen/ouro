"""`run N`: the fixed sequence from the verified issue to the landed change, resumable from the tracker.

Every transition reads the tracker, the branch and the pull request first and continues from the
first state not yet reached; optional board metadata caches only claim correlation. The model is
asked only at the CHECKPOINT, BUILD, REVIEW and FOLLOWUP nodes (TRIAGE is `triage N`'s); everything else is a call to
a script under bin/ or to git/gh.
"""
import fnmatch
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import briefs, clone_input, developer, execution, node, progress, sh, validation, worktrees
from .acceptance import (acceptance_commands, acceptance_declarations, acceptance_problems, acceptance_text, declared_source,
                         empty_list, part_body, runners)
from .coordination import Claim
from .records import (
    BUILD_LINE, FIX_CAP, FOLLOW_UP_MARK, MIN_TIME, ORDER, PENDING_MARK, RELEASE_NOTES, RESOLVED_HEADS, body_line, derive_flow, derive_size,
    drawn_body, failed_gates, failure_extract, filed_follow_ups, filing_route, finding_key, fix_now, is_copilot, later_generation, live_anchors, may_merge, needs_fix, newest_trusted_triage,
    outside, parse_direct, parse_parts, part_named, part_pr_line, part_pr_text, pending_follow_ups, pending_json, pinned_residue, read_record, reader_findings, reason,
    REPO_POLICY, release_notes, residue_route, resolved_follow_ups, restamped, review_comment, review_line, review_plan, review_records, routed_residue, sev, ship_policy, slugify,
    stands, tighter, unchanged_findings, untied_routes, usage_rows, when, with_part_ticked, with_usage, without_build_lines, ruling_by)
from .records import LIMITS_HEAD, RULED_HEADS, UNTIED_HEAD
from .records import route as given_route
from .ledger import is_ledger
from .runtime import SANDBOXED_PROBE, review_sandbox
from .runtime.gh_reads import GH_READS
from .runtime.process import worker_env
from .runtime.tools import caller_source_writable
from .sh import DriverError, Refused, Stopped, argv_for, say, script

MODE = {"express": "light", "standard": "sized", "full": "probe"}
CI_EVIDENCE_LINE = ("\nEvery check in the record's *Repository CI validation evidence* list below concluded with success at "
                    "the head under review. `gh` is unavailable to this node, so that list is the evidence to check a CI claim against.")
STOP_REASONS = ("review cap", "open decision", "dead anchor", "gate uncovered", "acceptance unrunnable")
DOCS_EXT = (".md", ".txt", ".rst", ".adoc", ".png", ".jpg", ".jpeg", ".gif", ".svg")  # what a docs-only diff may hold: nothing a reader probes
BAD_RUN = re.compile(r"(\d+):(failure|cancelled|timed_out|action_required|startup_failure|stale)")
# What a fetch prints when it loses a ref to another process: older git, then newer (2.51 has it).
LOST_REF = re.compile(r"cannot lock ref|fetching ref \S+ failed: (incorrect old value provided|reference already exists)")
EDITS_QUERY = ("query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){issue(number:$n){"
               "userContentEdits(first:100,after:$c){nodes{editedAt editor{login}}pageInfo{hasNextPage endCursor}}}}}")
COPILOT_STATE_QUERY = ("query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){id "
                       "reviewRequests(first:20){nodes{requestedReviewer{__typename ... on Bot{login}}}} "
                       "reviews(first:100){nodes{author{login} commit{oid}}}}}}")
THREADS_QUERY = ("query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){pullRequest(number:$n){"
                 "reviewThreads(first:100,after:$c){nodes{id isResolved comments(first:50){totalCount "
                 "nodes{databaseId author{login} body path line}}}pageInfo{hasNextPage endCursor}}}}}")
NO_REPLY = "No reply came from the build for this thread; nothing was changed for it."
ONE_ROUND = "Copilot's one review round on this pull request is spent; this thread is left for the merger."


def watch_limit():
    return int(os.environ.get("OURO_WATCH_LIMIT", "900"))


def poll_seconds():
    return int(os.environ.get("OURO_POLL_SECONDS", "15"))


def mixed(cfg):
    """Whether `cfg` is developer settings in which some role selects a backend other than runtime.backend."""
    return isinstance(cfg, developer.Settings) and cfg.mixed()


def runtime_for(run, role=None):
    """The settings `role` (BUILD's by default) executes with; the runtime itself while every role selects runtime.backend."""
    cfg = run.env.runtime
    return cfg.of(role or run.build_role()) if mixed(cfg) else cfg


def refuse_unsandboxed(env):
    """Under ship.review_sandbox = true, refuse before any tracker call a host that cannot confine REVIEW's PROBE commands."""
    why = review_sandbox.refusal(env.runtime) if env.lookup("ship.review_sandbox") is True else None
    if why:
        raise Refused(why)


def reviewer(env):
    """({ship key: value} for the review and its reader, whose reviewer): the developer binding's [review] over [ship], key by
    key, and adversarial-review when neither names one. Refuses a reviewer the repository cannot serve."""
    mine = getattr(env.runtime, "review", None) or {}
    keys = {k: mine.get(k, env.lookup(f"ship.{k}")) for k in ("review", "external_cli", "external_model", "external_effort")}
    keys["review"] = keys["review"] or "adversarial-review"
    shown = ("review", "external_cli") if keys["review"] == "external-audit" else ("review",)  # the keys reviewer_label names
    whose = "the developer binding" if any(k in mine for k in shown) else REPO_POLICY if env.lookup("ship.review") else "the default"
    if keys["review"] == "copilot" and not env.lookup("ship.copilot_bot_id"):
        raise Refused(f"{whose} selects reviewer copilot, which needs ship.copilot_bot_id in the repository binding")
    if keys["review"] == "external-audit" and not keys["external_cli"]:
        raise Refused(f"{whose} selects reviewer external-audit with no reader: set review.external_cli in the developer binding or ship.external_cli")
    return keys, whose


def reviewer_label(keys):
    return f"{keys['review']} ({keys['external_cli']})" if keys["review"] == "external-audit" else keys["review"]


def own_body(run):
    """The issue body as the run reads its acceptance: a checklist part's run without the other parts' sections and fields."""
    return part_body(run.body, getattr(run, "k", None))


def acceptance_source(run):
    """Only explicit fields in approved spec comments extend the body's grants; a checklist part reads its own and the shared ones alone."""
    comments, part = getattr(run, "spec_amendments", lambda: [])(), getattr(run, "k", None)
    return declared_source(own_body(run),
                           [command for comment in comments for command in acceptance_declarations(str(comment.get("body") or ""), part)])


def granted_acceptance(run):
    """The acceptance commands BUILD is granted: the acceptance source's spans that start like a runner the binding admits."""
    return acceptance_commands(acceptance_source(run), runners(run.env))


def gh_reads_brief(slug):
    """The CHECKPOINT brief's GitHub reads: each GH_READS call on `slug`, or why none is granted."""
    if not slug:
        return "(none: on this backend the node's commands have no network, so it is granted no `gh` command)"
    shapes = {"none": "", "optional": " [<number>]", "required": " <number>"}
    lines = [f"- `gh {verb}{shapes[number]} -R {slug}`; flags: " + ", ".join(f"`--{f}<value>`" if f.endswith("=") else f"`--{f}`" for f in flags)
             for verb, (number, flags) in GH_READS.items()]
    return ("\n".join(lines) + f"\n\nEach call takes exactly one `-R {slug}`, written as shown; a number as its only argument (no URL or "
            "branch); only its listed flags, spelled long, a value after `=`; and no shell operator, quote or redirection. A hook "
            "refuses any other call, `--repo`, `--web`, `--watch` and `gh api` included.")


def copy_git_dir(copy):
    """A scratch copy's git directory: its sibling under scratch, outside the copy, so a sandbox that grants the copy
    writable misses it."""
    return copy.with_name(copy.name + ".git")


def new_copy(copy):
    """Create a scratch copy and its git directory, neither existing before: `remove_copy` deletes what this created."""
    copy.mkdir()
    try:
        copy_git_dir(copy).mkdir()
    except OSError:
        copy.rmdir()
        raise


def remove_copy(copy, what):
    """Delete a scratch copy and its git directory, saying which was not removed."""
    for path in (copy, copy_git_dir(copy)):
        try:
            # Git writes its objects read-only, which Windows will not delete.
            shutil.rmtree(path, onexc=lambda remove, p, _: (os.chmod(p, stat.S_IWRITE), remove(p)))
        except OSError as ex:
            say(f"  the {what} {path} was not removed: {ex}")


def finding_line(f):
    """A finding, or a residue item the review routed, as a fix brief lists it, a `fix-now` one marked so."""
    head = (f"- residue: {f.get('item')}" if "item" in f
            else f"- {sev(f)} {f.get('file')}:{f.get('line')} {f.get('claim')} ({f.get('evidence')})")
    return head + (" [fix-now]" if fix_now(f) else "")


FIX_NOW_BRIEF = ("A fix-now round, outside the five fix rounds: the review read the change CLEAN, and these L findings and "
                 "residue items are defects or gaps in the change, or trivial bugs next to it, that need no decision. Fix "
                 "each, in a file the change does not touch too when that is where it is. A fix-now commit that raises "
                 "the change's Flow class (contract section 4) is not pushed, and its items are filed instead.\n")


# ---- the run ----------------------------------------------------------------------------------

PRINTS = re.compile(r"\s*(?:echo|pwsh -NoProfile -Command [\"']Write-Host)\b", re.I)
SKIPS = re.compile(r"\s*(?:echo|pwsh -NoProfile -Command [\"']Write-Host)\s+(?:-\w+\s+\S+\s+)*[\"']?skip", re.I)


def pending_without_failure(checks):
    buckets = {c.get("bucket") for c in checks}
    return "pending" in buckets and buckets <= {"pass", "skipping", "pending"}


@dataclass
class RunOptions:
    validate: bool = False
    override_claim: bool = False
    adopt_pr: int | None = None


class Run:
    fix_now_refused = None  # this invocation's fix-now round whose commit raised the flow class: the branch holds no trailer for it
    HELD = "ouro-usage-before-draft.json"  # in the worktree's git directory: usage rows no record holds yet

    def __init__(self, env, n, part_arg, options):
        self.env, self.n, self.part_arg, self.options = env, n, part_arg, options
        self.gated = set()
        self.committed_here = set()
        self.pending = []  # review comments held until the express draft opens
        self.sync_tried = False
        self.sync_lease = None  # a rebase sync's lease, held until the push it is for
        self.synced = set()
        self.ready_failure = None  # a ship.ready_checks failure check_ci read, for the fix round it starts
        self.fresh = False
        self.followup_only = False  # a merged pull request: this pass dispatches FOLLOWUP alone
        self.notes = []  # sentences the record carries: a tightening, a reader that was unavailable
        self.in_lane, self.reader_skipped = False, False
        self.execution_grants, self.skipped = None, None  # None: not read from history yet, no gate ran in this invocation
        self.execution_results, self.caller_execution_results, self.gate_log = [], [], []
        self.ci_execution_head, self.ci_execution_commands, self.ci_execution_checks = None, set(), []
        self.lane_build, self.lane_build_record = ("parent", None), None
        self.messages, self.ancestry = {}, {}  # facts about full commit ids, which never change
        self.claim = Claim(self)

    # ---- reading the tracker
    def read_issue(self):
        i = self.env.gh_json("issue", "view", str(self.n), "--json", "number,title,body,labels,comments,state")
        self.issue = i
        self.title, self.body = i["title"], i.get("body") or ""
        self.labels = [l["name"] for l in i.get("labels", [])]
        return i

    def plan_part(self):
        ps = parse_parts(self.body)
        self.parts_n = len(ps)
        self.k = None
        flow = body_line(self.body, "Flow") or "standard"
        if ps:
            if self.part_arg is not None:
                hit = [p for p in ps if p[0] == self.part_arg]
                if not hit:
                    raise Refused(f"#{self.n} has no part {self.part_arg}")
                self.k = self.part_arg
            else:
                open_ = [p for p in ps if not p[1]]
                if not open_:
                    raise Refused(f"every part of #{self.n} is ticked")
                self.k = open_[0][0]
            m = re.search(r"\(Flow: (\w+)\)", [p for p in ps if p[0] == self.k][0][2])
            flow = m.group(1) if m else flow
        elif self.part_arg is not None:
            raise Refused(f"#{self.n} is not a checklist deliverable: no --part")
        self.flow = flow if flow in ORDER else "standard"
        self.size = body_line(self.body, "Size") or "M"
        self.review_keys, self.review_whose = reviewer(self.env)
        self.primary, self.copilot = review_plan(self.review_keys["review"], self.size)
        suffix = f"-p{self.k}" if self.k else ""
        areas = self.env.lookup("labels.area", []) or []
        types = self.env.lookup("labels.type", []) or []
        low = {str(a).lower(): str(a) for a in areas}
        self.areas = [low[l.lower()] for l in self.labels if l.lower() in low]  # the issue's order, the binding's spelling: the branch prefix depends on it
        prefix = self.env.lookup("repo.branch_prefix") or (self.areas + [l for l in self.labels if l in types] + ["ouro"])[0]
        self.dirname = f"{self.n}-{slugify(self.title)}{suffix}"
        self.branch = f"{prefix}/{self.dirname}"
        self.tree = self.issue_tree()
        self.fixes = self.k is None or self.k == self.parts_n

    def issue_tree(self):
        return worktrees.Tree(self.env, self.env.main / ".claude" / "worktrees" / self.dirname, self.branch)

    def part_scope(self, node):
        """The brief text that pins a checklist part's node to that part; empty on a deliverable with no checklist."""
        if not self.k:
            return ""
        line = [p for p in parse_parts(self.body) if p[0] == self.k][0][2]
        head = f"## Part {self.k}/{self.parts_n}\n\nThis run is part {self.k}/{self.parts_n}: {line}\n\n"
        if node == "build":
            return head + ("Build this part only. Every other part is out of scope: each lands in its own pull request. "
                           "The issue's other parts are not residue: each one's checklist box already records it.\n\n")
        return head + "A gap that another part's acceptance covers is not a finding against this change.\n\n"

    def own_residue(self, residue):
        """BUILD's residue less each item that opens with another part of this issue: its checklist box holds that work."""
        if not self.k:
            return residue
        other = re.compile(rf"Part (\d+)/{self.parts_n} of #{self.n}(?!\d)")
        kept = []
        for x in residue:
            m = other.match(str(x).lstrip())
            if m and int(m[1]) != self.k and 1 <= int(m[1]) <= self.parts_n:
                say(f"  dropped residue {' '.join(str(x).split())[:120]!r}: part {m[1]}/{self.parts_n} of #{self.n} is its own checklist part, not a leftover")
            else:
                kept.append(x)
        return kept

    def fixes_line(self):
        """A pull request body's own line that fixes the issue, or carries the part this run takes."""
        part = "|" + part_pr_text(self.n, self.k) if self.k else ""
        return re.compile(rf"(?m)^(Fixes #{self.n}{part})\s*$")

    def adopt(self, number):
        """Take over an existing pull request's branch, by explicit request only, so the run resumes it instead of building anew."""
        e = self.env
        p = e.gh_json("pr", "view", str(number), "--json", "number,state,headRefName,baseRefName,isCrossRepository,body")
        # a part short of the last must not carry Fixes: GitHub would close the whole issue at the merge
        line = self.fixes_line() if self.fixes else part_pr_line(self.n, self.k)
        if (p.get("state") not in ("OPEN", "MERGED") or p.get("isCrossRepository") or p.get("baseRefName") != e.default
                or not line.search(p.get("body") or "")):
            raise Refused(f"--pr {number}: only an open or merged pull request from this repository into {e.default} "
                          f"whose body has its own `{'Fixes' if self.fixes else f'Part {self.k}/{self.parts_n} of'} #{self.n}` line can be adopted")
        self.branch = p["headRefName"]
        # its own worktree: the derived one may hold an earlier run's tree on another branch
        self.dirname = f"{self.n}-pr{number}"
        self.tree = self.issue_tree()
        say(f"  adopting pull request #{number} from {self.branch}")

    def refuse_other_pr(self):
        """An open pull request from another branch whose body fixes the issue, or carries the part this run takes, on its own line: the run would duplicate it."""
        e = self.env
        mine = self.fixes_line()
        for p in e.gh_json("pr", "list", "--state", "open", "--search", f"{self.n} in:body", "--limit", "50", "--json", "number,headRefName,body,url,state"):
            if p.get("state", "OPEN") == "OPEN" and p.get("headRefName") != self.branch and mine.search(p.get("body") or ""):
                raise Refused(f"#{self.n} is already being fixed by pull request #{p['number']} from {p['headRefName']} ({p.get('url') or ''}): "
                              f"nothing to build; to land it, run with `--pr {p['number']}`")

    def manual_paths(self):
        """The `Manual: <path>` lines triage wrote, those its own part names when the run takes a checklist part."""
        paths = re.findall(r"(?m)^Manual: (\S+)\s*$", self.body)
        if self.k:
            text = [p for p in parse_parts(self.body) if p[0] == self.k][0][2]
            paths = [p for p in paths if f"`{p}`" in text]
        return paths

    def manual_known(self):
        """The manual paths so far: the planned ones a hook refuses here, then those the branch's commits already carry."""
        known = [p for p in map(self.protected_path, self.manual_paths()) if p]
        if self.commits_past_base():
            facts = self.build_facts(evidence=False)
            known += [m["path"] for m in facts["manual"] + facts["manual_applied"] if m["path"] not in known]
        return known

    def manual_block(self):
        paths = self.manual_known()
        if not paths:
            return "(none)"
        return ("\n".join(f"- `{p}`" for p in paths) + "\n\nThese configuration paths require manual edits. Build everything else, "
                "and answer `manual` with one entry per path holding the exact edit a person makes there, as a unified diff or the whole new content.")

    def protected_path(self, fp):
        """A harness configuration path in this worktree, normalized for the record."""
        if not fp:
            return None
        try:
            root = self.tree.path.resolve()
            raw = root / Path(str(fp))
            resolved = Path(os.path.abspath(raw.resolve())).relative_to(root)
            lexical = Path(os.path.abspath(raw))
            try:
                lexical = lexical.relative_to(root)
            except ValueError:
                # Expand an alternate worktree spelling without resolving links below it.
                anchor = lexical.parent
                while anchor != anchor.parent and anchor.resolve() != root:
                    anchor = anchor.parent
                lexical = lexical.relative_to(anchor) if anchor.resolve() == root else resolved
            paths = [lexical, resolved]
        except (ValueError, OSError):
            return None
        relatives = [posixpath.normpath(p.as_posix()) for p in paths]
        if any(rel.lower().startswith(".claude/worktrees/") for rel in relatives):
            return None
        prefixes = (".claude/", ".codex/", ".agents/", ".aws/")
        for rel in relatives:
            first, separator, rest = rel.partition("/")
            rel = first.lower() + separator + rest
            # .qwen/ is refused only by the Qwen Code hook, so it is a manual step only when BUILD runs there
            if rel.startswith(prefixes) or (rel.startswith(".qwen/") and runtime_for(self).backend == "qwen"):
                return rel
        return None

    def manual_steps(self, ans):
        """Manual configuration edits, then planned or denied paths the node gave no edit for."""
        steps = []
        for m in ans.get("manual") or []:
            rel = self.protected_path(m.get("path")) if isinstance(m, dict) else None
            if rel and rel not in [s["path"] for s in steps]:
                steps.append({"path": rel, "edit": str(m.get("edit") or "")})
        denied = []
        for d in ans.get("_denied") or []:
            rel = self.protected_path((d.get("tool_input") or {}).get("file_path")) if isinstance(d, dict) else None
            if rel and rel not in denied:
                denied.append(rel)
                inp = d.get("tool_input") or {}
                proposed = inp.get("content") if d.get("tool_name") == "write" else (
                    json.dumps({"old": inp["old"], "new": inp["new"]}, ensure_ascii=False)
                    if d.get("tool_name") == "edit" and "old" in inp and "new" in inp else
                    "Delete this file." if d.get("tool_name") == "delete" else "")
                if proposed is not None and rel not in [s["path"] for s in steps]:
                    steps.append({"path": rel, "edit": proposed})
        if denied:
            say(f"  denied configuration paths: {', '.join(denied)}: manual steps")
        for p in self.manual_paths() + denied:
            p = self.protected_path(p)  # a planned path no hook refuses here is the builder's to edit, not a step
            if p and p not in [s["path"] for s in steps]:
                steps.append({"path": p, "edit": ""})
        return steps

    def step_applied(self, step):
        """Whether a manual step's edit is already in HEAD, read from the form `manual_steps` gave its edit text: a denied
        edit's {"old", "new"} JSON, `Delete this file.`, a unified diff, else a denied write's whole content. No edit is never applied."""
        edit = step["edit"]
        if not edit:
            return False
        at_head = self.tree.git("show", f"HEAD:{step['path']}", check=False)
        try:
            pair = json.loads(edit)
        except ValueError:
            pair = None
        if isinstance(pair, dict) and isinstance(pair.get("old"), str) and isinstance(pair.get("new"), str):
            return at_head.code == 0 and pair["new"] in at_head.out and pair["old"] not in at_head.out
        if edit == "Delete this file.":
            return at_head.code != 0
        return self.diff_applied(step["path"], edit) or (at_head.code == 0 and at_head.out == edit)

    def diff_applied(self, path, edit):
        """A unified diff of `path` alone is in HEAD when it applies there in reverse and not forward; text that is no patch
        applies neither way, and a diff that names any other file is never applied."""
        patch = self.env.scratch / f"manual-{uuid.uuid4().hex}.patch"
        index = patch.with_suffix(".index")  # HEAD's own index, so neither the worktree nor its index is read
        sh.write_bytes(patch, edit if edit.endswith("\n") else edit + "\n")
        def git(*a):
            return self.env.run([sh.which("git"), *a], cwd=self.tree.path, env={"GIT_INDEX_FILE": str(index)})
        def ok(*a):
            return git(*a).code == 0
        try:
            names = git("apply", "--numstat", "-z", str(patch))
            return (names.code == 0 and names.out.split("\t", 2)[2:] == [f"{path}\0"] and ok("read-tree", "HEAD")
                    and ok("apply", "--cached", "--check", "--reverse", str(patch)) and not ok("apply", "--cached", "--check", str(patch)))
        finally:
            patch.unlink(missing_ok=True)
            index.unlink(missing_ok=True)

    def spec_amendments(self):
        """Preserve approved comment boundaries as well as their author/triage cutoff."""
        trusted = self.env.trusted()
        cs = [c for c in self.issue.get("comments") or [] if str((c.get("author") or {}).get("login") or "").lower() in trusted]
        since = newest_trusted_triage(cs, trusted)
        return [c for c in cs if since is not None and (when(c.get("createdAt")) or MIN_TIME) >= since]

    def spec_comments(self):
        """The newest trusted triage and later trusted amendments, rendered only for briefs."""
        return "\n\n".join(f"{(c.get('author') or {}).get('login')} at {c.get('createdAt')}:\n{str(c.get('body') or '').strip()}" for c in self.spec_amendments()) or "(none)"

    def find_pr(self, branch=None, states=("OPEN", "MERGED", "CLOSED")):
        prs = self.env.gh_json("pr", "list", "--head", branch or self.branch, "--state", "all", "--limit", "20", "--json",
                               "number,state,isDraft,headRefOid,mergeCommit,title,body,url,baseRefName")
        for state in states:
            hit = [p for p in prs if p["state"] == state]
            if hit:
                return hit[0]
        return None

    def pr_comments(self, pr):
        return self.env.gh_json("pr", "view", str(pr["number"]), "--json", "comments")["comments"]

    def records(self, pr):
        recs = review_records(self.pr_comments(pr), self.env.trusted(), self.env.approvers()) if pr else []
        return recs + [r for r in self.pending]

    # ---- failures
    def stop_issue(self, reason, content, code):
        assert reason in STOP_REASONS
        self.env.comment_issue(self.n, f"**Stop:** {reason}\n\n{content}\n")
        remove = [l for l in ("agent-ready", "trivial", "checkpoint") if l in self.labels]
        argv = argv_for("gh", "issue", "edit", str(self.n), "-R", self.env.slug)
        for l in remove:
            argv += ["--remove-label", l]
        self.env.write("swap agent-ready -> needs-ruling", argv + ["--add-label", "needs-ruling"])
        self.claim.update(f"stopped: {reason}", close=True)
        say(f"stopped: {reason}")
        raise Stopped(code)

    def _note(self, **fields):
        """A progress-file fact. Absent on an in-process caller that did not attach one, and never raises."""
        note = getattr(self, "progress", None)
        if note is not None:
            note.revise(**fields)

    # ---- transitions
    def go(self):
        e = self.env
        refuse_unsandboxed(e)
        self.read_issue()
        coordination = self.claim.config and bool(os.environ.get(self.claim.config.credential_env)) and not e.dry
        if coordination and self.issue.get("state") == "CLOSED" and self.part_arg is None:
            parts = parse_parts(self.body)
            if parts and all(done for _, done, _ in parts):
                self.part_arg = parts[-1][0]
        self.plan_part()
        self._note(part=getattr(self, "k", None))
        if self.options.adopt_pr:
            self.adopt(self.options.adopt_pr)
        say(f"#{self.n} {self.title}")
        say(f"  class {self.flow}, size {self.size}, branch {self.branch}")
        if not coordination:
            e.git("fetch", "origin", check=False)
        pr = self.find_pr()
        if not pr and coordination:
            pr = self.find_pr(states=("CLOSED",))
        branch_known = self.branch_exists()
        lane_pr = self.find_pr(f"direct/{self.n}", states=("OPEN",)) if self.flow == "direct" and pr is None else None
        published = None
        if self.flow == "direct" and pr is None and lane_pr is None and not e.dry:
            e.git("fetch", "origin", check=False)
            # A merge message need not repeat the direct commit or PR body.
            # Order publications by Git, so an old PR cannot supersede a fix/revert.
            merged = self.lane_merged_direct()
            marked = e.git("log", "--first-parent", "--format=%H", "--fixed-strings",
                           f"--grep=Fixes #{self.n}", f"--grep=Revert the direct commits for #{self.n}",
                           f"origin/{e.default}").out.splitlines()
            candidates = set(merged) | {h for h in marked if self.lane_fixes(h) or self.lane_is_revert(h)}
            heads = e.git("log", "--first-parent", "--format=%H", f"origin/{e.default}").out.splitlines()
            head = next((h for h in heads if h in candidates), None)
            if head:
                message = e.git("log", "-1", "--format=%B", head).out
                reconcile = (coordination or head in merged) and self.issue.get("state") == "CLOSED"
                trace = self.lane_provenance(head) if head in merged else None
                if ((trace and trace["stage"] == "revert")
                        or self.lane_is_revert(head) and re.search(r"(?m)^Ouro-Direct:", message)):
                    self.lane_provenance(head)  # validate even a completed stop's chain
                    # A trusted developer's final write acknowledges this execution.
                    reconcile = not self.lane_stop_complete(head) or "agent-ready" not in self.labels
                if reconcile:
                    trace = self.lane_provenance(head)
                    published = (head, trace["parent"], trace["stage"])
                    self.lane_prepare(e.git("rev-parse", f"{head}^").out.strip(), head,
                                      trace["stage"], check=False)
        if published:
            why = worktrees.hold_main(e)
            if why:
                raise Refused(f"the direct publication {published[0][:7]} is left as it is: {why}; invoke `run {self.n}` again once that run ends")
            local = e.git("rev-parse", "HEAD").out.strip()
            if (local != e.git("rev-parse", f"origin/{e.default}").out.strip()
                    and e.git("merge-base", "--is-ancestor", local, f"origin/{e.default}", check=False).code != 0):
                record = self.lane_provenance(local)
                expected = {"parent": "fix", "fix": "revert"}.get(published[2])
                if record["parent"] != published[0] or record["stage"] != expected or not self.lane_commits_ahead():
                    raise DriverError("the unpushed direct stage cannot be reconciled; claim retained")
        self.claim.enter(create=self.issue.get("state") != "CLOSED" and "agent-ready" in self.labels
                         and not (pr and pr["state"] in ("MERGED", "CLOSED")))
        if coordination and not published and not lane_pr and (self.issue.get("state") == "CLOSED" and not (pr and pr["state"] == "MERGED")
                                 or pr and pr["state"] == "CLOSED"):
            self.claim.update("closed externally without merge", close=True)
            worktrees.sweep(e, only=self.tree.path)
            say("[2] work closed externally; claim reconciled")
            return 0
        if pr and pr["state"] == "CLOSED":
            worktrees.sweep(e, only=self.tree.path)
            say("[2] pull request closed externally: nothing to do")
            return 0
        if coordination:
            e.git("fetch", "origin", check=False)
        policy, _, whose = ship_policy(e)
        say(f"[1] bind: {e.slug}, default branch {e.default}, policy {policy} from {whose}, review {reviewer_label(self.review_keys)} from {self.review_whose}")
        if self.review_whose == "the developer binding":
            self.notes.append(f"Reviewer: {reviewer_label(self.review_keys)}, selected by the developer binding's [review].")
        if published and published[2] == "revert":
            self.in_lane, self.tree = True, worktrees.Tree(e, e.main, self.branch)
            return self.lane_revert_stop(published[0], published[1])
        if pr is None and not branch_known and lane_pr is None and not published:
            if self.issue.get("state") == "CLOSED":
                self.claim.update("closed externally", close=True)
                say(f"[2] verify: #{self.n} is closed: nothing to do")
                return 0
            self.preflight()
            if "checkpoint" in self.labels:
                return self.checkpoint()
            self.verify()
            self.refuse_other_pr()
            if self.flow == "direct" and self.direct_eligible():
                why = (None if e.dry else worktrees.hold_main(e)) or self.direct_blocked()
                if why is None:
                    return self.direct()
                worktrees.release_main(e)
                say(f"[2a] direct: not taken, {why}; the run continues as express from a worktree")
                self.flow = "express"
                self._note(lane="pr")
            self.require_acceptance()
            if not self.build_commands()[1] and not self.ci_commands(selected=False):
                self.stop_uncovered()
        else:
            say("[2] verify: skipped, the run already has a branch or a pull request")
            if not (pr and pr["state"] == "MERGED"):
                why = self.label_problem()
                if why:
                    say(f"stopped: {why}")
                    raise Stopped(3)
            self.followup_only = bool(pr and pr["state"] == "MERGED" and not published)
            self.preflight()
            if not (pr and pr["state"] == "MERGED"):
                self.check_spec_trust()  # the body the nodes read on this pass, not the one the fresh run checked
        if published:
            self.in_lane, self.tree = True, worktrees.Tree(e, e.main, self.branch)
            return self.lane_after(*published)
        if lane_pr:
            say(f"[2a] direct: pull request #{lane_pr['number']} is open on direct/{self.n}: merge or close it, "
                f"then invoke `run {self.n}` again")
            return 0
        if pr and pr["state"] == "MERGED":
            return self.after_merge(pr)
        if e.dry:
            return self.plan(pr, branch_known)
        self.ensure_worktree()
        return self.drive(pr)

    def preflight(self):
        """The node runtime's check, where a node can follow and before anything this run writes; a dry run asks no node."""
        if not self.env.dry:  # a runtime fault is a driver error, never a stop or a spent fix round
            cfg = self.env.runtime
            if isinstance(cfg, developer.Settings):
                node.preflight(cfg, needs=self.contracts(self.followup_only))
            else:
                node.preflight(cfg)

    def contracts(self, merged=False):
        """{role: the widest contract it can need} for the nodes this command can dispatch (None: full readiness).

        A merged pull request dispatches FOLLOWUP alone; a checkpoint, CHECKPOINT with every command its brief grants."""
        if merged:
            return {"triager": node.READ}
        if "checkpoint" in self.labels:
            commands = self.build_commands()[1]
            return {"checkpointer": node.Capabilities(commands=tuple(commands)) if commands else node.READ}
        return {"triager": node.READ, self.build_role(): None, "reviewer": self.review_contract()}

    def review_contract(self):
        if self.flow not in ("standard", "full"):
            return node.READ
        return SANDBOXED_PROBE if self.env.lookup("ship.review_sandbox") is True else node.PROBE

    def branch_exists(self):
        e = self.env
        local = e.git("rev-parse", "--verify", "--quiet", f"refs/heads/{self.branch}", check=False).code == 0
        remote = bool(e.git("ls-remote", "--heads", "origin", f"refs/heads/{self.branch}", check=False).out.strip())
        return local or remote

    def label_problem(self, checkpoint_ok=False):
        """Why the labels forbid a run, or None: agent-ready present, needs-ruling absent, checkpoint absent unless a finding is wanted."""
        if "agent-ready" not in self.labels:
            return f"#{self.n} is not agent-ready; run `python3 bin/ouro triage {self.n}` first"
        if "needs-ruling" in self.labels:
            return f"#{self.n} is waiting on a ruling (needs-ruling)"
        if "checkpoint" in self.labels and not checkpoint_ok:
            return f"#{self.n} is a checkpoint: its deliverable is a finding comment, and the driver builds only changes"
        return None

    @staticmethod
    def stop_text(stop):
        """The question of a node's stop answer, an object's `question` or a bare string; a stop with no question is a driver error, never
        an owner's stop: no one can rule on an empty question, and a runtime fault surfaces as one."""
        q = stop.get("question") if isinstance(stop, dict) else stop if isinstance(stop, str) else None
        if not str(q or "").strip():
            raise DriverError(f"a node answered a stop with no question: {json.dumps(stop)[:400]}")
        return str(q)

    def checkpoint(self):
        """Post a finding with read tools and BUILD's issue commands; commands use a disposable default-branch worktree, never a commit."""
        e = self.env
        trusted = e.trusted()
        comments = self.issue.get("comments") or []
        found = newest_trusted_triage(comments, trusted, "**Checkpoint finding**")
        if found is not None and found > (newest_trusted_triage(comments, trusted) or MIN_TIME):
            raise Refused(f"#{self.n} already has a `**Checkpoint finding**` newer than its newest `**Triage**`: "
                          "triage converts the issue, or a new `**Triage**` comment reopens the checkpoint")
        self.verify(checkpoint=True)
        cmds, commands = self.build_commands()
        # A Codex or Qwen command node has no network, so only Claude Code reads GitHub.
        gh = e.slug if node.BACKENDS[e.runtime.backend_of("checkpointer")].interface.gh_reads else ""
        grant = ("read tools" + (", read-only gh" if gh else "")
                 + (" and issue commands in a fresh worktree" if commands else " in the main checkout"))
        if e.dry:
            say(f"[4] CHECKPOINT: would run node CHECKPOINT ({grant}) and post its finding as a `**Checkpoint finding**` comment")
            return 0
        copy = e.scratch / "checkpoint" if commands else None
        cwd = copy or e.main
        if copy:
            node.worktree_readiness(runtime_for(self, "checkpointer"), e.main, copy, None, f"origin/{e.default}", scratch=e.scratch)
            e.git("worktree", "add", "--detach", str(copy), f"origin/{e.default}")
        try:
            if copy:
                self.setup_tree(copy)
            prompt = briefs.render("checkpoint", number=self.n, title=self.title, body=self.body,
                                   commands=cmds if commands else "(none)", gh=gh_reads_brief(gh),
                                   anchors=briefs.anchors_block(cwd, self.body), contract=briefs.contract_sections(e, (3,)))
            model = node.model(e, "checkpointer", node.DEFAULT_BUILDER)
            say(f"[4] CHECKPOINT node ({model})")
            tools = node.Capabilities(commands=tuple(commands), gh=gh)
            ans = node.run_node("CHECKPOINT", prompt, model, tools, str(cwd), node.TIMEOUTS["CHECKPOINT"], runtime=e.runtime)
            if ans.get("stop"):
                self.stop_issue("open decision", self.stop_text(ans["stop"]), 3)
            finding = str(ans.get("finding") or "").strip()
            if not finding:
                raise DriverError("node CHECKPOINT answered no finding")
            if copy:
                left = e.git("status", "--porcelain", "-z", "--untracked-files=all", cwd=copy).out
                if left:
                    finding += "\n\nThe checkpoint left worktree changes; none were committed:\n" + "\n".join(
                        f"- {json.dumps(p, ensure_ascii=False)}" for p in left.split("\0") if p)
            e.comment_issue(self.n, f"**Checkpoint finding**\n\n{finding}\n")
            self.claim.update("checkpoint finding posted", close=True)
            say(f"[4] finding posted on #{self.n}")
            return 0
        finally:
            if copy:
                r = e.git("worktree", "remove", "--force", str(copy), check=False)
                if r.code != 0:
                    say(f"  the checkpoint worktree {copy} was not removed: {r.text}")

    def verify(self, checkpoint=False):
        e = self.env
        why = self.label_problem(checkpoint)
        if why:
            raise Refused(why)
        self.check_spec_trust()
        args =["-Issue", str(self.n)] + ([] if e.dry else ["-Demote"])
        r = self.env.run(script("Test-AgentReadyShape.ps1", *args), cwd=e.main)
        if r.code != 0:
            if "SHAPE:" not in r.out:
                raise DriverError(f"the shape gate failed: {sh.cmdline(r.argv)}: {r.text}")
            say("[2] verify: shape finding")
            say(r.out.strip())
            raise Refused(f"#{self.n} fails the shape gate" + ("" if e.dry else ": demoted to needs-triage, comment posted"))
        r = self.env.run(script("Test-AgentReadyAnchors.ps1", "-Ref", f"origin/{e.default}"), cwd=e.main)
        if r.code != 0:
            raise DriverError(f"the anchor gate failed: {sh.cmdline(r.argv)}: {r.text}")
        found = self.anchor_findings(r.out)
        if found and live_anchors(self.body) != self.body:  # the gate reads a landed part's own anchor lines too
            found = e.dead_anchors(self.body, f"origin/{e.default}")
        if found:
            body = restamped(e, self.body, found)
            if body == self.body or e.dead_anchors(body, f"origin/{e.default}"):
                self.stop_issue("dead anchor", "\n".join(f"- {f}" for f in part_named(self.body, found)), 2)
            e.write("re-stamp the moved anchors", argv_for("gh", "issue", "edit", str(self.n), "-R", e.slug, "--body-file", e.body_file("issue-body.md", body)))
            self.body = body
            say("[2] verify: anchors re-pointed at the file their fragments moved to, the body re-stamped")
        say("[2] verify: agent-ready, shape green, anchors resolve")

    def check_spec_trust(self):
        """The spec is the body as the newest trusted Triage comment left it: a later edit by anyone else stops the run."""
        e = self.env
        trusted = e.trusted()
        approved = newest_trusted_triage(self.issue.get("comments") or [], trusted)
        if approved is None:
            self.stop_issue("open decision", f"#{self.n} has no `**Triage**` comment from a trusted author, so it has no approved spec.", 2)
        owner, repo = e.slug.split("/", 1)
        cursor = None
        while True:
            args = ["api", "graphql", "-f", f"query={EDITS_QUERY}", "-f", f"o={owner}", "-f", f"r={repo}", "-F", f"n={self.n}"]
            page = json.loads(e.gh(*args, *(["-f", f"c={cursor}"] if cursor else [])).out)["data"]["repository"]["issue"]["userContentEdits"]
            for edit in page["nodes"]:
                who = str((edit.get("editor") or {}).get("login") or "")
                at = when(edit.get("editedAt"))
                if (at is None or at > approved) and who.lower() not in trusted:
                    self.stop_issue("open decision", f"The body was edited by {who or 'no account (a deleted one)'} at {edit.get('editedAt')}, "
                                    "after the newest trusted `**Triage**` comment: the spec is not the approved one.", 2)
            if not page["pageInfo"]["hasNextPage"]:
                return
            cursor = page["pageInfo"]["endCursor"]

    def anchor_findings(self, text):
        out, mine = [], False
        for line in text.splitlines():
            m = re.match(r"#(\d+) ", line)
            if m:
                mine = int(m.group(1)) == self.n
            elif mine and line.strip().startswith("STALE-ANCHOR:"):
                out.append(line.strip()[len("STALE-ANCHOR:"):].strip())
        return out

    def ensure_worktree(self):
        e = self.env
        worktrees.use(e, self.tree.path)
        def readiness(base):
            node.worktree_readiness(runtime_for(self), e.main, self.tree.path, self.branch, base)
        if (self.tree.path / ".git").exists():
            readiness("HEAD")
            say(f"[3] worktree: {self.tree.path} exists")
            if self.catch_up("HEAD", self.tree.path, before_move=readiness):
                readiness("HEAD")  # Check the final actual inputs before setup, without replacing an occupied tree.
            self.setup_tree(self.tree.path, fresh=False)  # a tree an older driver or an interrupted setup left is set up once, and kept
            return
        # git check-ignore refuses a path beyond a symlink, so a symlinked .claude/worktrees is checked at its target
        real = self.tree.path.resolve()
        if not real.is_relative_to(e.main.resolve()):
            raise DriverError(f"{self.tree.path} resolves to {real}, outside the repository: point .claude/worktrees at a directory inside it")
        rel = real.relative_to(e.main.resolve()).as_posix()
        if self.tree.path.exists() or self.tree.path.is_symlink():
            raise DriverError(f"worktree path already exists without Git metadata: {self.tree.path}")
        r = e.git("check-ignore", "-q", "--no-index", rel + "/", check=False)
        if r.code != 0:
            raise DriverError(f"{rel} is not ignored (git check-ignore exit {r.code}): add {rel.rsplit('/', 1)[0]}/ to the repo's .gitignore")
        local = e.git("rev-parse", "--verify", "--quiet", f"refs/heads/{self.branch}", check=False).code == 0
        remote = False if local else self.fetch_branch()
        if local:
            self.catch_up(f"refs/heads/{self.branch}", before_move=readiness)
            argv = ["worktree", "add", rel, self.branch]
        else:
            start = self.branch if remote else e.default
            readiness(f"refs/remotes/origin/{start}" if remote else f"origin/{start}")
            # --no-track: writing an upstream needs the lock on the shared .git/config, which another run's add can hold.
            argv = ["worktree", "add", "--no-track", rel, "-b", self.branch, f"origin/{start}"]
        say(f"[3] worktree: git {' '.join(argv)}")
        e.git(*argv)
        worktrees.created(e, self.tree.path, self.branch, self.n, self.k)
        self.setup_tree(self.tree.path)

    def fetch_branch(self):
        """Whether origin has the branch, its tip fetched to origin/<branch>; a failed read is a driver error, never a stale ref."""
        e = self.env
        r = e.git("ls-remote", "--heads", "origin", f"refs/heads/{self.branch}", check=False)
        if r.code != 0:
            raise DriverError(f"git ls-remote origin {self.branch} failed (exit {r.code}), so whether origin moved the branch is unknown: {r.text}")
        if not r.out.strip():
            return False
        for _ in range(2):  # once more when another run's fetch moved the same tracking ref meanwhile
            f = e.git("fetch", "origin", f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}", check=False)
            if f.code == 0 or not LOST_REF.search(f.text):
                break
        if f.code != 0:
            raise DriverError(f"git fetch origin {self.branch} failed (exit {f.code}); the run does not compare against a stale origin/{self.branch}: {f.text}")
        return True

    def catch_up(self, head, tree=None, before_move=None):
        """Bring a reused worktree's head, or a local branch, to origin/<branch> when origin is ahead: a fast-forward is the only way
        the head moves. A local head ahead of origin is kept (an express run reviews its commits before it pushes them, unless a host that cannot
        validate pushed them at its validation wait); one that has
        diverged from origin stops the run naming its commits, which may be work, and nothing is reset.
        Prove the selected tip through before_move before changing a ref; return True only after a fast-forward."""
        e = self.env
        def prove(commit):
            if before_move:
                before_move(commit)
        if not self.fetch_branch():
            prove(head)
            return  # never pushed: the local head is the branch
        local = e.git("rev-parse", head, cwd=tree).out.strip()
        remote = e.git("rev-parse", f"refs/remotes/origin/{self.branch}").out.strip()
        if local == remote:
            prove(local)
            return

        def ancestor(a, b):
            code = e.git("merge-base", "--is-ancestor", a, b, check=False).code
            if code not in (0, 1):
                raise DriverError(f"git merge-base --is-ancestor {a[:7]} {b[:7]} failed (exit {code})")
            return code == 0
        if ancestor(local, remote):
            prove(remote)
            say(f"[3] origin/{self.branch} is ahead: fast-forward {local[:7]}..{remote[:7]}")
            if tree:
                e.git("merge", "--ff-only", "--quiet", remote, cwd=tree)
            else:  # branch -f, not update-ref: it refuses a branch checked out elsewhere, whose files would then undo the commits
                e.git("branch", "-f", self.branch, remote)
            return True
        if ancestor(remote, local):
            prove(local)
            say(f"[3] the local head {local[:7]} is ahead of origin/{self.branch}: kept")
            return
        mine = e.git("log", "--format=- %h %s", f"{remote}..{local}").out.strip()
        self.stop_issue("open decision", f"The local branch `{self.branch}` ({local[:7]}) and `origin/{self.branch}` ({remote[:7]}) have diverged: "
                        f"each holds commits the other lacks. The local ones:\n\n{mine}\n\nNothing was reset. Push them onto the branch, "
                        f"or drop them from the local branch, then run again.", 3)

    def setup_tree(self, tree, fresh=True):
        """The binding's repo.setup, once per worktree (a marker in its git directory says it ran), before any gate or node runs there.
        What it leaves that the repository does not ignore would land in the build's commit, so that stops the run; a tree the driver
        did not just create keeps what it held, and only the entries setup added count."""
        e = self.env
        setup = e.lookup("repo.setup")
        if not setup:
            return
        marker = tree / e.git("rev-parse", "--git-path", "ouro-setup-done", cwd=tree).out.strip()
        if marker.exists():
            return
        argv = shlex.split(str(setup).replace(e.ob.OURO_TOKEN, Path(e.ob.plugin_root() or sh.PLUGIN).as_posix()))
        exe = shutil.which(argv[0]) if argv else None
        if not exe:
            self.stop_issue("gate uncovered", f"The driver cannot run the binding's `repo.setup` `{setup}`: `{argv[0] if argv else ''}` is not on PATH.", 3)
        def status():
            return [x for x in e.git("status", "--porcelain", "-z", "--untracked-files=all", cwd=tree).out.split("\0") if x]
        before = set(status()) if tree == self.tree.path else set()
        r = self.env.run([exe, *argv[1:]], cwd=tree)
        say(f"[3] setup `{setup}` in {tree.name}: exit {r.code}")
        left = [x for x in status() if x not in before] if tree == self.tree.path else []
        if r.code != 0 or left:
            if fresh and tree == self.tree.path:  # a tree set up by half is not resumed as done: the next run creates it anew
                e.git("worktree", "remove", "--force", str(tree), check=False)
            # the build commits with add -A: `??` is a file to ignore or write elsewhere, ` M` a tracked file setup rewrote
            listed = ("\n\nIt left entries in `" + tree.name + "` that the build would commit (`??` untracked and not ignored, ` M` a tracked file it rewrote):\n\n"
                      + "\n".join(f"- `{p}`" for p in left[:40]) + "\n\nIgnore what it writes in the repository's .gitignore, or have setup write elsewhere.") if left else ""
            if r.code == 0:
                self.stop_issue("gate uncovered", f"The binding's `repo.setup` `{setup}` ran, but what it wrote is not ignored.{listed}\n", 3)
            tail = "\n".join((r.out + r.err).strip().splitlines()[-40:])
            self.stop_issue("gate uncovered", f"The binding's `repo.setup` `{setup}` exited {r.code} in `{tree.name}`, so no gate can run there:\n\n```\n{tail}\n```{listed}\n", 3)
        marker.write_text("", encoding="utf-8")

    def commits_past_base(self):
        return int(self.tree.git("rev-list", "--count", f"origin/{self.env.default}..HEAD").out.strip() or 0)

    # ---- the drive loop (transitions 4-9)
    def held_path(self):
        return self.tree.path / self.tree.git("rev-parse", "--git-path", self.HELD).out.strip()

    def held_usage(self):
        """The usage rows of earlier invocations that ended before the draft opened, which no record holds yet."""
        p = self.held_path()
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []

    def drive(self, pr, *, resumed=True):
        """The drive loop; until a draft opens to record them, its usage rows are kept in the worktree's git directory."""
        self.drafted = pr is not None
        try:
            return self.drive_loop(pr, resumed=resumed)
        finally:
            if not self.drafted and self.tree.path.is_dir():
                self.held_path().write_text(json.dumps(usage_rows(node.USAGE, self.held_usage())), encoding="utf-8")

    def drive_loop(self, pr, *, resumed=True):
        e = self.env
        if pr:
            self._note(pr=pr["number"])
        if not e.pr_checks():
            self.add_note(f"No workflow at origin/{e.default} names pull_request, so the pull request's checks cannot run the gates: every selected gate ran here, and the run skipped the checks step.")
        # a [[gate]] change landed on the default branch leaves the branch's copy behind until the push step's sync
        if resumed and self.commits_past_base() and self.ci_mode() and self.gate_entries() != e.data.get("gate", []):
            say(f"[3] the branch's [[gate]] entries differ from the invoking binding's: sync with {e.default} before comparing them")
            self.sync()
        if self.commits_past_base():
            self.rederive()  # a resumed run re-reads the tightening from the diff; it is kept nowhere else
        self.caller_validation_head = self.tree.head() if resumed and self.commits_past_base() else None
        for _ in range(40):
            pr = self.find_pr() if pr is None or pr["state"] != "MERGED" else pr
            if pr and pr["state"] == "MERGED":
                return self.after_merge(pr)
            if self.commits_past_base() == 0:
                self.build()
                continue
            records = self.records(pr)
            pending = self.build_facts(evidence=False)["validation_pending"]
            covered = self.ci_commands(selected=False)  # selected: the checks prove it; unselected: nothing requires it
            pending = [p for p in pending if p["cmd"] not in covered]
            if pending:
                validation.requests(pending, self.validation_commands())
                if not self.options.validate:
                    results, failure = validation.validate(self.tree, pending, self.wait_hint, reuse=True, execute_missing=False)
                    if failure is not None:
                        return self.validation_wait(records, f"waiting for validation: invoke `ouro run {self.n}"
                                                    + (f" --part {self.k}" if self.k else "") + " --validate`")
                else:
                    results, failure = validation.validate(self.tree, pending, self.wait_hint, reuse=True)
                    if failure == 75:
                        return self.validation_wait(records, "waiting for validation: execution unavailable; no owner ruling or fix round")
                    if failure is not None:
                        failed = results[-1]
                        tail = failure_extract(Path(failed['log']).read_text(encoding="utf-8", errors="replace"))
                        self.fix_round(f"validation `{failed['cmd']}` exited {failure} @ {failed['sha']}; "
                                       f"evidence {failed['log']}:\n{tail}", records, red=True)
                        continue
            head = results[0]["sha"] if pending else self.tree.head()
            inputs = self.check_inputs(head)
            if inputs == 75:
                return self.validation_wait(records, "waiting for validation: execution requires a supported lifecycle boundary")
            if inputs is not None:
                raise Refused("execution evidence requires clean tracked/untracked inputs; preserve and resolve the worktree edits")
            at_head = [r for r in records if r["sha"] == head]
            self.caller_execution_results = results if pending else []
            if head not in self.gated:
                if finding := self.base_check(head):
                    self.fix_round(finding, records, red=True)
                    continue
                red = self.run_gates(head)
                if red == 75:
                    return self.validation_wait(records, f"waiting for validation: invoke `ouro run {self.n}"
                                                + (f" --part {self.k}" if self.k else "")
                                                + " --validate`; execution requires a supported lifecycle boundary")
                self.gated.add(head)
                if red:
                    self.fix_round(f"gate `{red[0]}` exited {red[1]}; evidence {red[3]}; the failure in its log:\n{red[2]}", records, red=True)
                    continue
            inputs = self.check_inputs(head)
            if inputs == 75:
                return self.validation_wait(records, "waiting for validation: execution requires a supported lifecycle boundary")
            if inputs is not None:
                raise Refused("execution evidence requires clean unchanged inputs after driver gates; preserve and resolve the worktree edits")
            if self.ci_mode():
                self.require_ci_acceptance()
                # CI cannot validate an unpublished head. This repository policy
                # deliberately opens a draft before express review, never Ready.
                if self.tree.origin_tip() != head:
                    self.sync_and_push(records)
                    continue
                if pr is None:
                    pr = self.open_pr(head)
                state = self.checks(pr, head)
                if state == "conflict":
                    self.sync_and_push(records)
                if state in ("fix", "conflict"):
                    continue
                if state != "green" or not self.check_ci(pr, head):
                    if self.ready_fix(records):
                        continue
                    return 0
                self.check_inputs(head)
            missing = self.missing_execution(results if pending else [])
            if missing:
                finding = "Missing successful execution evidence @ " + head + ": " + ", ".join(
                    f"`{cmd}`" for cmd in missing) + ". Grants, BUILD reports and CI notices are not proof."
                say(finding)
                e.comment_issue(self.n, "**Execution finding**\n\n" + finding + "\n")
                self.fix_round(finding, records, record_ok=True)
                continue
            if self.tree.origin_tip() != head and not (pr is None and self.fresh_review_needed(records, head)):
                if not self.sync_and_push(records):
                    continue
                # the sync may have merged the base: the next pass reads the new head, its gates and its review
                continue
            if pr is None and not self.fresh_review_needed(records, head):
                pr = self.open_pr(head)
            if self.primary:
                if not at_head:
                    self.review(pr, head, records)
                    pr = self.find_pr() if pr else None
                    continue
                last = at_head[-1]
                if needs_fix(last):
                    if same := unchanged_findings(records):  # the fix moved nothing of it: a third round would re-raise it again
                        self.stop_issue("open decision", f"Verification round {last['round']} re-raised unchanged what round {last['round'] - 1} raised, so the fix moved nothing of it:\n\n"
                                        + "\n".join(finding_line(f) for f in same)
                                        + f"\n\nRule on the finding: fix it by hand on the branch, or dismiss it with a ruling; then `agent-ready` back in place of `needs-ruling`, and `ouro run {self.n}` verify it as any fix round.", 3)
                    self.fix_round("\n".join(finding_line(f) for f in last["findings"] + [x for x in last.get("residue") or [] if fix_now(x)]),
                                   records, record_ok=True)
                    continue
                if self.fix_now_round(pr, head, records, last):
                    continue
            if pr is None:
                pr = self.open_pr(head)
                continue
            if pr["isDraft"]:
                e.write("mark the pull request ready", argv_for("gh", "pr", "ready", str(pr["number"]), "-R", e.slug))
                self.refresh_body(pr, records)
            if self.copilot:
                state = self.copilot_round(pr)
                if state == "running":
                    return 0
                if state == "fix":
                    continue
            state = "green" if self.ci_mode() else self.checks(pr, head)
            if state == "green" and self.checks_pending(pr):
                say(f"[8] #{pr['number']} has checks pending at {head[:7]} that the watch did not see, as a run its ready event starts: watching again")
                state = self.checks(pr, head)
            if state == "running":
                say(f"checks on #{pr['number']} are still running: invoke `run {self.n}` again")
                return 0
            if state == "fix":
                continue
            if state != "conflict":
                state = self.decide(pr, head, records)
            if state == "fix":
                continue
            if state != "conflict":
                return state
            self.sync_and_push(records)
        raise DriverError("the run did not converge in 40 passes")

    def fresh_review_needed(self, records, head):
        """Express reviews the range before the draft opens at convergence; only a host that cannot validate pushes earlier, at its
        validation wait, with no draft."""
        return self.flow == "express" and bool(self.primary) and not any(r["sha"] == head and not needs_fix(r) for r in records)

    def stop_uncovered(self):
        self.stop_issue("gate uncovered", empty_list(own_body(self), runners(self.env)), 3)

    def require_acceptance(self):
        problems =acceptance_problems(acceptance_source(self), self.validation_commands(), runners(self.env))
        if problems:
            self.stop_issue("acceptance unrunnable", "Required acceptance cannot be granted as written:\n\n"
                            + "\n".join("- " + problem for problem in problems)
                            + "\n\nName a single exact runner command without shell operators or environment prefixes. "
                              "A trusted triage/spec amendment may use the explicit Acceptance command field. "
                              "Approved commands blocked only by the environment still use validation_pending.", 3)

    def require_ci_acceptance(self):
        """Stop before the push when an acceptance command only the pull request's checks may run has no gate this diff selects:
        the BUILD node is not granted it, and CI skips a gate whose paths the change does not touch."""
        skipped = self.ci_commands(selected=False) - self.ci_commands()
        unproved = [cmd for cmd in granted_acceptance(self) if cmd in skipped]
        if unproved:
            paths = {run: g.get("paths") or [] for run, g in self.bound_gates(tree=False) if run in unproved}
            self.stop_issue("acceptance unrunnable", "Required acceptance is run only by the pull request's checks, and this change "
                            "selects none of its gates, so CI skips it and the BUILD node is not granted it:\n\n"
                            + "\n".join(f"- `{cmd}`: its gate runs when the change touches " + ", ".join(f"`{p}`" for p in paths[cmd])
                                        for cmd in unproved)
                            + "\n\nTouch one of those paths, give the gate no `paths`, or name an acceptance command the BUILD node runs.", 3)

    def acceptance_answer(self, ans, name):
        stop = ans.get("stop")
        if stop:
            reason = "acceptance unrunnable" if isinstance(stop, dict) and stop.get("reason") == "acceptance unrunnable" else "open decision"
            self.stop_issue(reason, self.stop_text(stop), 3)
        required = set(granted_acceptance(self)) - self.ci_commands(selected=False)
        refused = [str((denial.get("tool_input") or {}).get("command") or "")
                   for denial in ans.get("_denied") or [] if isinstance(denial, dict)]
        ran = set()
        if node.USAGE and node.USAGE[-1].get("node") == name:
            calls = [call for call in node.USAGE[-1].get("tool_calls", []) if call.get("tool") == "run"]
            refused += [call.get("command") for call in calls if call.get("error")]
            ran = {call.get("command") for call in calls if not call.get("error")}  # a retry that ran proves it runnable
        blocked = sorted(required.intersection(refused) - ran)
        if blocked:
            self.stop_issue("acceptance unrunnable", "The " + name + " capability boundary refused required acceptance: "
                            + ", ".join(f"`{cmd}`" for cmd in blocked)
                            + ". Supply an admitted exact acceptance command or a genuine approved validation handoff; "
                              "no empty fix round was started.", 3)

    def build_commands(self):
        """(the brief's command list, the commands the node may run): contract section 4's Gates bullet."""
        covered = self.ci_commands(selected=False)
        runnable = [cmd for cmd in granted_acceptance(self) if cmd not in covered]
        lines = [f"- `{c}` (acceptance)" for c in runnable]
        for run, g in self.bound_gates(tree=not self.in_lane):
            if self.in_lane and not (g.get("cheap") is True or g.get("direct_code_check") is True):
                continue  # Inline publication has the trusted minimal floor, not the full BUILD suite.
            if g.get("cheap") is True:  # whatever the checks run: it needs no toolchain, so every build runs it
                lines.append(f"- `{run}` (cheap: run it on every build)")
                runnable.append(run)
                continue
            if run in covered and not g.get("paths"):
                continue  # one with paths is granted by them, as in local mode; a notice is dropped below; the checks stay the proof
            paths, here = g.get("paths"), self.locally_run(run, g) or not self.env.pr_checks()
            if (self.notice(g) and self.env.pr_checks()) or not (here or paths):
                continue
            when = f" (run it when the change touches: {', '.join(paths)})" if paths and not here else ""
            lines.append(f"- `{run}`{when}")
            runnable.append(run)
        owned = sorted(covered - set(runnable))  # a granted gate stays covered: the checks remain its proof
        if owned:
            lines.append("CI-owned commands (do not run locally or report as gates_run; local toolchain absence or denial is expected, "
                         "not an owner ruling; successful configured CI is still required):\n"
                         + "\n".join(f"- `{cmd}`" for cmd in owned))
        return "\n".join(lines) or "(none: the pull request's checks are the run)", runnable

    def withhold(self, cmds, gates):
        """The brief's command list and the grants without the commands ouro's time limit stopped earlier in this invocation.
        The obligation stays: neither `required_execution` nor `validation_commands` reads this."""
        stopped = [cmd for cmd in node.time_limited() if cmd in gates]
        if not stopped:
            return cmds, gates
        covered, approved = self.ci_commands(selected=False), [] if self.in_lane else self.validation_commands()
        lines = [line for line in cmds.split("\n") if not line.startswith(tuple(f"- `{cmd}`" for cmd in stopped))]
        lines.append("Stopped by ouro's time limit earlier in this run, so not granted again: do not run these or list them under "
                     "`gates_run`. Their proof is still required:")
        lines += [f"- `{cmd}`" + (" (the pull request's checks prove it)" if cmd in covered else
                                  " (list it in `validation_pending`, with the time limit as the reason)" if cmd in approved else "")
                  for cmd in stopped]
        return "\n".join(lines), [cmd for cmd in gates if cmd not in stopped]

    def session_brief(self, cmds, gates, parts):
        """One BUILD session's prompt and grants, less what the time limit has stopped by now."""
        listed, granted = self.withhold(cmds, gates)
        return briefs.render("build", commands=listed, **parts), node.builder(granted)

    def required_execution(self):
        """Recompute obligations from trusted grants and final changed paths, including resumed heads."""
        commands = granted_acceptance(self)
        if self.ci_mode():
            commands += [cmd for cmd, gate in self.bound_gates(tree=False)
                         if gate.get("cheap") is True and self.locally_run(cmd, gate)
                         or not gate.get("paths") or self.tree.touches(gate["paths"])]
            return list(dict.fromkeys(commands))
        gates = execution.grants(self.tree) if self.execution_grants is None else self.execution_grants
        for cmd, gate in [*gates, *self.bound_gates()]:
            paths = gate.get("paths")
            if gate.get("cheap") is True or ((not self.notice(gate) or not self.env.pr_checks())
                    and (not paths or self.tree.touches(paths))
                    and (not self.env.pr_checks() or self.locally_run(cmd, gate) or paths)):
                commands.append(cmd)
        return list(dict.fromkeys(commands))

    def missing_execution(self, validated=()):
        head = self.tree.head()
        # Self-reports never establish completion. Repository-CI results stay
        # distinct from driver results and explicitly leased caller receipts.
        proven = {r["cmd"] for r in [*validated, *self.execution_results]
                  if r["sha"] == head and type(r["exit"]) is int and r["exit"] == 0}
        if self.ci_mode() and self.ci_execution_head == head:
            proven.update(self.ci_execution_commands)
        return [cmd for cmd in self.required_execution() if cmd not in proven]

    def validation_commands(self):
        """Approval comes from the invoking binding, never from a BUILD-edited branch binding."""
        here = not self.env.pr_checks()  # no workflow names pull_request: the BUILD brief grants every selected gate
        return granted_acceptance(self) + sorted(self.ci_commands(selected=False)) + [run for run, g in self.bound_gates(tree=False) if g.get("cheap") is True
                or (here or not self.notice(g)) and (here or self.locally_run(run, g) or g.get("paths"))]

    def build(self, findings=None, threads=None, track=True, record_ok=False, red=False, fix_now_record=None):
        """Ask the BUILD node and commit what it left; None when a Copilot round declined every thread and changed nothing.

        `record_ok`: a review's fix round may change no file, since its findings may be the record's sentences; any other build must change the tree.
        `red`: the fix round of a red validation command or gate, whose unchanged tree is an `open decision` stop, not a driver error.
        `fix_now_record`: the fix-now round's record, which the commit's trailer carries so the cap and a resume tell that commit apart."""
        e = self.env
        if not self.in_lane:
            self.require_acceptance()
        cmds, gates = self.build_commands()
        previous = self.execution_grants
        if previous is None and self.commits_past_base():
            previous = execution.grants(self.tree)
            if previous is None:
                previous = list(self.bound_gates(tree=False))
        self.execution_grants = list({json.dumps(row, sort_keys=True): row
                                      for row in [*(previous or []), *self.bound_gates()]}.values())
        if not self.in_lane and not gates and not self.ci_commands(selected=False):
            self.stop_uncovered()
        parts = dict(number=self.n, title=self.title, body=self.body, part=self.part_scope("build"),
                     comments=self.spec_comments(), manual=self.manual_block(), anchors=briefs.anchors_block(self.tree.path, self.body),
                     implement_docs=briefs.implement_docs(e, self.tree.path), flow=self.flow,
                     findings=findings or "(none)", contract=briefs.contract_sections(e, (4, 7)))
        prompt, tools = self.session_brief(cmds, gates, parts)
        model = self.build_model()
        say(f"[4] BUILD node ({model})" + (" fix-now round" if fix_now_record else " fix round" if findings else ""))
        ans = node.run_node("BUILD", prompt, model, tools, str(self.tree.path), node.TIMEOUTS["BUILD"], runtime=e.runtime,
                            role=self.build_role(), rebrief=lambda: self.session_brief(cmds, gates, parts))
        observations = (node.USAGE[-1].get("tool_calls", []) if node.USAGE
                        and node.USAGE[-1].get("node") == "BUILD" else [])
        self.acceptance_answer(ans, "BUILD")
        pending, gates_run = validation.fresh(ans, self.validation_commands())
        if not self.in_lane and self.commits_past_base():
            combined = {p["cmd"]: p for p in pending}
            for p in self.build_facts(evidence=False)["validation_pending"]:
                combined.setdefault(p["cmd"], p)
            pending = validation.requests(list(combined.values()), self.validation_commands())
        if pending and self.in_lane:
            raise DriverError("direct lane does not support pending validation; nothing committed or pushed")
        subject = str(ans.get("subject") or "").strip()
        if not subject:
            raise DriverError("node BUILD answered no subject")
        steps = self.manual_steps(ans)
        if not self.tree.git("status", "--porcelain", "-z").out:
            if threads and ans.get("replies"):
                self.last_build = ans
                return None
            if not (record_ok or steps):
                self.no_change(findings, red)
            say("  no file changed: the record rides an empty commit" + (", with the manual steps" if steps else ""))
        msg = subject + "\n\n" + without_build_lines(str(ans.get("body") or "")) + "\n" + (f"\nFixes #{self.n}\n" if self.in_lane else "")
        facts = {"door": ans.get("door") or "", "blast_radius": ans.get("blast_radius") or "", "residue": self.own_residue(ans.get("residue") or []),
                 "gates_run": gates_run,
                 "manual": steps, "replies": self.thread_replies(ans, threads) if threads else [],
                 **({"fix_now": fix_now_record} if fix_now_record else {}), **({"sync": True} if self.rebasing() else {}),
                 **({"manual_acceptance": ans["manual_acceptance"]} if ans.get("manual_acceptance") else {})}
        if pending:  # an answer without the field keeps the footer it always wrote
            facts["validation_pending"] = pending
        if self.in_lane:
            msg = re.sub(r"(?m)^Ouro-Direct: .*\n?", "", msg)
            msg += self.lane_build_record or self.lane_record(*self.lane_build)
        msg += f"\n{BUILD_LINE}{json.dumps(facts)}\n"
        f = e.body_file("commit-msg.txt", msg)
        inputs = execution.fingerprint(self.tree.path)
        latest = {call.get("command"): call for call in observations if call.get("tool") == "run"}
        recheck = [cmd for cmd, call in latest.items() if cmd in gates and inputs
                   and call.get("inputs") == inputs and not call.get("error")
                   and type(call.get("exit")) is int and call["exit"] == 0]
        self.stage()
        self.tree.git("commit", "-q", "--allow-empty", "-F", f)
        execution.retain(self.tree, self.execution_grants, recheck=recheck)
        self.committed_here.add(self.tree.head())
        self.last_build = ans
        say(f"  committed: {subject}")
        if findings is None and track:
            self.rederive()
        return self.tree.head()

    def stage(self):
        """`git add -A`. A sync's stopped rebase is then finished, each commit keeping its message and author, so the
        BUILD record rides a commit of its own (a replayed commit the resolution empties is dropped, as git's merge backend
        does on --continue); a rebase that stops again is the second conflict."""
        e = self.env
        self.tree.git("add", "-A")
        if self.rebasing():
            r = e.run(argv_for("git", "rebase", "--continue"), cwd=self.tree.path, env={"GIT_EDITOR": "true"})
            if self.rebasing():
                self.tree.git("rebase", "--abort", check=False)
                self.stop_issue("open decision", f"The rebase onto `origin/{e.default}` stopped again after the BUILD node resolved its first conflict.\n\n{r.text}", 3)

    def no_change(self, findings, red):
        """A BUILD that left no change: an `open decision` stop in a red command's fix round, a driver error otherwise."""
        if red:
            self.stop_issue("open decision", "The fix round for this red command left no change in the tree: the failure is one no file "
                            "change fixes, such as a missing host precondition.\n\n" + findings, 3)
        raise DriverError("node BUILD left no change in the tree")

    def rederive(self):
        e = self.env
        gate_files = set(e.ob.gate_paths({"gate": self.gate_entries()}))
        derived = derive_flow(self.tree.changed(), gate_files)
        new = tighter(self.flow, derived)
        if new != self.flow:
            old, proven = self.flow, self.review_contract()
            self.add_note(f"Flow tightened from {self.flow} to {new} by the diff's paths.")
            self.flow = new
            if new != "direct":
                self._note(lane="pr")
            # preflight proved REVIEW at the body's flow
            if isinstance(e.runtime, developer.Settings) and self.review_contract() != proven:
                try:
                    node.preflight(e.runtime, needs={"reviewer": self.review_contract()})
                except DriverError as err:
                    raise DriverError(f"the diff tightens Flow from {old} to {new}: {err}") from None
        if self.size == "S":
            numstat = self.tree.git("diff", "--numstat", "--no-renames", "-z", f"origin/{e.default}...HEAD").out
            lines = sum(int(a) + int(d) for a, d, _ in (x.split("\t", 2) for x in numstat.split("\0") if x) if a.isdigit() and d.isdigit())
            size, why = derive_size(self.tree.changed(), lines, e.lookup("repo.release_notes", RELEASE_NOTES))
            if size != "S":
                self.add_note(f"Size tightened from S to {size}: the diff has {why}.")
                self.size = size
                self.primary, self.copilot = review_plan(self.review_keys["review"], size)
            elif self.primary == "reader" and self.docs_only(derived):  # nothing a reader's probe could run
                self.add_note("The diff is docs-only (no path the driver reads as executable), so the external reader is skipped: Review: none.")
                self.primary, self.reader_skipped = None, True

    def docs_only(self, derived):
        """A diff the driver would grade express whose every path is a docs file: the external reader has nothing to probe in it."""
        paths = self.tree.changed()
        return derived == "express" and bool(paths) and all(p.lower().endswith(DOCS_EXT) for p in paths)

    def add_note(self, sentence):
        say(f"  {sentence}")
        self.notes.append(sentence)

    def fix_rounds_spent(self):
        """A fix is a commit past the first build's, so the rounds already taken are read from the branch; the fix-now commit is none,
        and neither is a rebase sync's resolution record, which a merge sync's uncounted merge commit stands for."""
        shas = self.tree.git("rev-list", "--no-merges", f"origin/{self.env.default}..HEAD").out.split()
        return max(0, len(shas) - 1 - sum(1 for s in shas if (f := self.commit_facts(s)).get("fix_now") or f.get("sync")))

    def fix_round(self, findings, records, record_ok=False, red=False):
        done = self.fix_rounds_spent()
        if done >= FIX_CAP:
            pr = self.find_pr()
            where = (f"the branch `{self.branch}` and pull request #{pr['number']} stay as they are, with the review record. A fix commit pushed to the branch"
                     if pr else f"the branch `{self.branch}` stays in its worktree. A fix commit on the branch")
            self.stop_issue("review cap", f"{FIX_CAP} fix rounds are spent and the change is not clean.\n\n" + findings +
                            f"\n\nThe hand-off: {where}, `agent-ready` back in place of `needs-ruling`, and `ouro run {self.n}` verify it as any fix round.", 3)
        if self.ci_mode() and self.env.lookup("ship.ready_checks"):
            pr = self.find_pr()  # a fix head is a draft head again: the ready checks run once, when the next pass marks it ready
            if pr and pr["state"] == "OPEN" and not pr["isDraft"]:
                self.env.write("return the pull request to draft", argv_for("gh", "pr", "ready", str(pr["number"]), "--undo", "-R", self.env.slug))
        self.build(findings=findings, record_ok=record_ok, red=red)
        if self.reader_skipped:  # a fix with no reviewer (a red gate or check) may add what a reader probes
            gate_files = set(self.env.ob.gate_paths({"gate": self.gate_entries()}))
            if not self.docs_only(derive_flow(self.tree.changed(), gate_files)):
                self.add_note("A fix added a path the driver reads as executable, so the external reader is back on.")
                self.primary, self.reader_skipped = "reader", False

    def fix_now_taken(self, pr):
        """The change's one fix-now round, once it ran: its commit's trailer on the branch, else a refusal this invocation
        or the pull request's record holds; {} before it."""
        return (self.build_facts(evidence=False).get("fix_now")
                or (read_record(pr.get("body") or "").get("fix_now") if pr else None) or {})

    def fix_now_round(self, pr, head, records, last):
        """The standing CLEAN record's `fix-now` findings and residue items to one BUILD before the merge decision (contract
        section 7); False when none is due. Only an item with a reason opens the round; one with none rides along. An item an
        H or M fix round was handed, or one a verification re-raises, opens no round."""
        if last.get("verdict") != "CLEAN" or self.fix_now_taken(pr):
            return False
        handed = {finding_key(f) for r in records if needs_fix(r) for f in r["findings"] + (r.get("residue") or []) if fix_now(f)}
        due = [f for f in last["findings"] + (last.get("residue") or []) if fix_now(f) and not stands(f) and finding_key(f) not in handed]
        if not any(reason(f) for f in due):
            return False
        lines = [finding_line(f) for f in due]
        say(f"[7] fix-now round: {len(due)} leftover(s) of review round {last['round']} to the BUILD node, outside the {FIX_CAP} fix rounds")
        grants, gate_files = self.execution_grants, set(self.env.ob.gate_paths({"gate": self.gate_entries()}))
        record = {"round": last["round"], "findings": lines}
        self.build(findings=FIX_NOW_BRIEF + "\n".join(lines), record_ok=True, fix_now_record=record)
        raised = tighter(self.flow, derive_flow(self.tree.changed(), gate_files))
        if raised == self.flow:
            say(f"  the fix-now commit keeps the flow class {self.flow}: the checks run on it and the REVIEW node verifies it")
            return True
        beyond = self.outside_paths(head, "HEAD")
        self.tree.git("reset", "-q", "--hard", head)
        self.execution_grants = grants
        self.fix_now_refused = {**record, "kept": False, "why": f"the commit raised the flow class from {self.flow} to {raised}", "outside": beyond}
        say(f"  the fix-now commit raises the flow class from {self.flow} to {raised}: not pushed; the branch stays at the "
            f"reviewed head {head[:7]}, and its findings go to the FOLLOW-UP node")
        if pr:
            self.refresh_body(pr, records)
        return True

    def outside_paths(self, before, after):
        """The paths `after` changed past `before` that the change's own diff at `before` does not touch."""
        own, touched = ({p for p in self.tree.git("diff", "--name-only", "-z", *a).out.split("\0") if p}
                        for a in ((f"origin/{self.env.default}...{before}",), (before, after)))
        return sorted(touched - own)

    # ---- gates
    def ci_mode(self):
        """Repository-owned PR validation; independent of the selected worker backend."""
        return (not getattr(self, "in_lane", False) and "checkpoint" not in getattr(self, "labels", [])
                and self.env.lookup("ship.validation") == "ci")

    def ci_commands(self, *, selected=True):
        """The owner's aggregate checks cover these exact gate runs, never new branch policy."""
        if not self.ci_mode():
            return set()
        if not self.env.pr_checks():
            raise DriverError("CI validation requires a pull_request workflow on the default branch")
        if self.gate_entries() != self.env.data.get("gate", []):
            base = f"origin/{self.env.default}"
            if self.gate_entries(rev=base) != self.env.data.get("gate", []):
                raise DriverError(f"CI gate coverage changed: the invoking checkout's [[gate]] entries differ from {base}'s; "
                                  "update the owner's invoking binding before resuming")
            raise DriverError(f"CI gate coverage changed: the branch's HEAD ({self.tree.head()[:7]}) holds [[gate]] entries other than "
                              f"{base}'s and the invoking binding's; CI covers no gate a branch adds or changes")
        return {cmd for cmd, gate in self.ci_covered(self.bound_gates(tree=False))
                if not selected or not gate.get("paths") or self.tree.touches(gate["paths"])}

    @staticmethod
    def ci_covered(gates):
        """The (run, gate) pairs declared CI validation covers before a diff selects among them: every gate the checks run.
        Triage reads it too, so its empty-list note fires only where the run stops with `gate uncovered`."""
        return [(cmd, gate) for cmd, gate in gates if not Run.locally_run(cmd, gate)]

    def check_ci(self, pr, head, commands=None):
        """Whether the PR's fresh checks cover `commands` (default: the CI-covered gates) at `head`; the run keeps that evidence."""
        self.ci_execution_head, self.ci_execution_commands, self.ci_execution_checks = None, set(), []
        self.ready_failure = None
        commands = self.ci_commands() if commands is None else commands
        try:
            evidence = execution.ci_checks(self.env, pr, head)
        except execution.ReadyFailed as failed:
            self.ready_failure = f"ship.ready_checks failed at {head} in a run started after #{pr['number']} was marked ready: {failed}"
            say(self.ready_failure)
            return False
        if evidence is not None:
            self.ci_execution_head, self.ci_execution_commands, self.ci_execution_checks = head, commands, evidence
        return evidence is not None

    def ready_fix(self, records):
        """The fix round a failed ready check takes once check_ci read it; fix_round returns the pull request to draft first."""
        failure, self.ready_failure = self.ready_failure, None
        if failure:
            self.fix_round(failure, records)
        return bool(failure)

    def wait_hint(self, commands=None):
        return validation.wait_hint(self.env, self.n, self.k, self.required_execution() if commands is None else commands)

    def gate_entries(self, tree=True, rev="HEAD"):
        """The [[gate]] entries of the binding at the tree's HEAD (or `rev`), as CI reads them; the main checkout's when `tree` is off, or there is no worktree yet (a dry run), or the commit has none. `tree` may name another Tree.

        During a sync's conflict HEAD is the pre-sync tip (a merge) or the base plus the commits replayed so far (a rebase), so the sync's index entry stands for the result; a binding that is itself conflicted has none, and the check waits for the sync's commit. A rebase's index lacks the gates of the commits it has not replayed yet, so the gates the branch adds are added: those of the pre-rebase tip (git's `orig-head`) whose run neither the index nor the tip's merge-base with the rebase's `onto` holds, which leaves out a gate the base has since removed or renamed."""
        tree = self.tree if tree is True else tree
        live = tree and tree.path.is_dir()
        state = self.rebasing(tree) if live and rev == "HEAD" else None
        if live and rev == "HEAD" and (tree.git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).code == 0 or state):
            rev = ""  # `:path` is the index's stage-0 entry
        r = tree.git("show", f"{rev}:.claude/ouro.toml", check=False) if live else None  # the commit's, not the file's: a sync conflict leaves markers in the file
        if r is None or r.code != 0:
            return list(self.env.data.get("gate", []))
        try:
            gates = self.env.ob.tomllib.loads(r.out).get("gate", [])
        except ValueError as x:
            raise DriverError(f"the .claude/ouro.toml at {rev or 'the sync index'} cannot be read: {x}")
        if state:
            tip = (state / "orig-head").read_text(encoding="utf-8").strip()
            fork = tree.git("merge-base", tip, (state / "onto").read_text(encoding="utf-8").strip()).out.strip()
            runs = {g.get("run") for g in gates + self.gate_entries(tree, rev=fork)}
            gates += [g for g in self.gate_entries(tree, rev=tip) if g.get("run") not in runs]
        return gates

    def bound_gates(self, tree=True):
        """Every [[gate]], `<ouro>` replaced by the plugin root: its paths, never the issue's labels, decide whether a change runs it."""
        e = self.env
        root = Path(e.ob.plugin_root() or sh.PLUGIN).as_posix()
        for g in self.gate_entries(tree):
            yield str(g.get("run", "")).replace(e.ob.OURO_TOKEN, root), g

    @staticmethod
    def locally_run(run, g):
        """A gate the pull request's checks cannot run, so it runs here in every class: the token scan (CI has no list and prints
        a skip), or a `ci` whose printed text starts with skip. A `ci` that only prints anything else is a notice that another
        workflow runs the gate in CI: the checks cover it, and neither the driver nor the builder runs it."""
        return "forbidden-tokens.py" in run or bool(SKIPS.match(str(g.get("ci") or "")))

    @staticmethod
    def notice(g):
        """A `ci` that only prints and does not print a skip: another workflow runs the gate in CI. One that prints and then runs
        a command is the checks' own run."""
        ci = str(g.get("ci") or "")
        return bool(PRINTS.match(ci)) and not SKIPS.match(ci) and not re.search(r"&&|;|\|", ci)

    def runs_here(self, run, g, flow):
        """Whether the driver runs a selected gate itself: one the checks only skip, or every one in the direct lane, which has no pull request,
        or where no workflow gives a pull request any check."""
        return self.locally_run(run, g) or flow == "direct" or not self.env.pr_checks()

    def select_gates(self, flow):
        """(gates to run here, gates skipped for their paths): contract section 4's rule per class."""
        chosen, skipped = [], []
        for run, g in self.bound_gates():
            gp = g.get("paths")
            if gp and not self.tree.touches(gp) and not (self.ci_mode()
                    and g.get("cheap") is True and self.locally_run(run, g)):
                skipped.append(run)
            elif self.runs_here(run, g, flow):
                chosen.append((run, g))
        return chosen, skipped

    def checked_gates(self):
        """The selected gates the pull request's checks run, each as CI runs it (`ci` where declared, else `run` as bound): what the record names where the driver ran none."""
        return [str(g.get("ci") or g.get("run") or "") for run, g in self.bound_gates()
                if not self.runs_here(run, g, self.flow) and not (g.get("paths") and not self.tree.touches(g["paths"]))]

    def run_gates(self, head):
        chosen, skipped = self.select_gates(self.flow)
        ci = self.ci_mode()
        if not self.in_lane and not ci:
            return self.settled_gates(head, chosen, skipped)
        if ci:  # an acceptance command no CI-owned gate runs is required, so the driver proves it here like its own gates
            owned = self.ci_commands(selected=False) | {run for run, _ in chosen}
            chosen += [(cmd, {}) for cmd in granted_acceptance(self) if cmd not in owned]
        return self.portable_gates(head, chosen, skipped, ci=ci, tree=self.tree)

    def base_check(self, head):
        """Contract section 4's bug-fix base check: a fix-round finding when every gate whose paths hold a changed test file
        is green on a copy of `head` with every other changed file put back to origin/<default>; None when one goes red or
        the check does not apply. It runs gates the checks run too, and its results prove nothing about the head."""
        e = self.env
        if e.lookup("ship.test_first_for_bugs") is not True or "bug" not in self.labels:
            return None
        base, globs = f"origin/{e.default}", e.lookup("ship.test_paths") or []
        def diff(paths):
            return {p for p in self.tree.git(*e.ob.changed_diff(base, "HEAD", paths)).out.split("\0") if p}
        changed = diff([])
        tests = {p for p in changed if any(fnmatch.fnmatchcase(p, g) for g in globs)}
        if not tests or tests == changed:
            self.note_once("Base check skipped: the diff changes no file " + ("outside" if tests else "under") + " `ship.test_paths`.")
            return None
        gates = [run for run, g in self.bound_gates() if g.get("paths") and tests & diff(g["paths"])]
        copy = e.scratch / f"base-{uuid.uuid4().hex[:12]}"
        new_copy(copy)
        try:
            self.review_clone(copy, head)
            for p in sorted(changed - tests):
                if e.git("cat-file", "-e", f"{base}:{p}", cwd=copy, check=False).code == 0:
                    e.git("checkout", base, "--", p, cwd=copy)
                else:
                    e.git("rm", "-q", "-f", "--ignore-unmatch", "--", p, cwd=copy)
            self.setup_tree(copy)
            for run in gates:
                argv = shlex.split(run)
                exe = shutil.which(argv[0]) if argv else None
                if not exe:
                    self.stop_issue("gate uncovered", f"The driver cannot run the gate `{run}` on the base copy: `{argv[0] if argv else ''}` is not on PATH.", 3)
                r = e.run([exe, *argv[1:]], cwd=copy, timeout=validation.TIMEOUT)
                say(f"[5] base check: gate `{run}` with the fix reverted: exit {r.code}")
                if r.code not in (0, None):  # a timeout is no red: the row did not fail
                    self.note_once(f"Base check: with every changed file outside `ship.test_paths` put back to {base}, the gate `{run}` went red (exit {r.code}).")
                    return None
        finally:
            remove_copy(copy, "base copy")
        ran = ", ".join(f"`{run}`" for run in gates) or "none: no gate's paths hold a changed test file"
        return (f"Base check @ {head}: with every changed file outside `ship.test_paths` put back to {base}, no gate went red, so the "
                f"change's tests pass without the fix and do not prove it. Gates run on that copy: {ran}. Make a test row fail on the "
                f"code before the fix, under a gate whose paths hold it.")

    def note_once(self, sentence):
        if sentence not in self.notes:
            self.add_note(sentence)

    def portable_gates(self, head, chosen, skipped, *, ci, tree):
        """Run existing driver-owned gates, including the local part of a direct PR."""
        self._note(gates_total=len(chosen))
        # Binding-selected local checks use the existing portable driver runner.
        # They confer no caller-validation receipt or worker admission authority.
        rec_gates = []
        for i, (run, _) in enumerate(chosen):
            if ci:
                execution.ci_inputs(tree, head)
            argv = shlex.split(run)
            if not argv or not (exe := shutil.which(argv[0])):
                self.stop_issue("gate uncovered", f"The driver cannot run the gate `{run}`: `{argv[0] if argv else ''}` is not on PATH.", 3)
            argv = clone_input.validation_argv(argv, exe, tree.path) if ci else [exe, *argv[1:]]
            r = self.env.run(argv, cwd=tree.path, **({"timeout": validation.TIMEOUT} if ci else {}))
            log = tree.admin() / "ouro-gates" / f"gate-{i}.log"  # Git-private: a stop names it after the run's scratch is gone
            log.parent.mkdir(exist_ok=True)
            sh.write_bytes(log, r.out + r.err)
            say(f"[5] gate `{run}`: exit {r.code}")
            rec_gates.append({"cmd": run, "exit": r.code, "sha": head})
            if ci:
                execution.ci_inputs(tree, head)
            if r.code != 0:
                self.gate_log = rec_gates
                return (run, r.code, failure_extract(r.out + r.err), log)
        self.gate_log = rec_gates
        self.skipped = skipped
        if ci:
            self.execution_results = rec_gates
        return None

    def check_inputs(self, head):
        if self.ci_mode():
            execution.ci_inputs(self.tree, head)
            return None
        return validation.check_inputs(self.tree, head, self.wait_hint)

    def settled_gates(self, head, chosen, skipped):
        """Use the existing bounded validator for every final BUILD execution proof.

        Binding-selected driver gates retain their existing authority. Worker-only
        candidates and resumed missing proof require caller consent and the invoking allowlist;
        observing a worker command never widens caller permissions.
        """
        self.execution_results, self.gate_log, self.skipped = [], [], skipped
        caller = {r["cmd"]: r for r in self.caller_execution_results
                  if r["sha"] == head and type(r["exit"]) is int and r["exit"] == 0}
        selected = list(dict.fromkeys(cmd for cmd, _ in chosen))
        self._note(gates_total=len(selected))
        automatic = [cmd for cmd in selected if cmd not in caller]
        for command in automatic:
            argv = shlex.split(command)
            if not argv or not shutil.which(argv[0]):
                self.stop_issue("gate uncovered", f"The driver cannot run the gate `{command}`: `{argv[0] if argv else ''}` is not on PATH.", 3)
        if chosen or self.required_execution():
            try:
                validation.check_platform()
            except DriverError as error:
                say(f"{error}; {self.wait_hint()}")
                return 75
        for cmd in selected:
            if cmd in caller:
                self.gate_log.append(caller[cmd])
                say(f"[5] gate `{cmd}`: exact-head validation receipt, evidence {caller[cmd]['log']}")

        def batch(commands, *, execute_missing):
            pending = [{"cmd": cmd, "reason": "final committed-input execution evidence"} for cmd in commands]
            validation.requests(pending, commands)
            results, failure = validation.validate(self.tree, pending, self.wait_hint, reuse=True, execute_missing=execute_missing)
            self.execution_results.extend(results)
            self.gate_log.extend(results)
            for result in results:
                say(f"[5] gate `{result['cmd']}`: exit {result['exit']}")
            if failure in (None, 75):
                return failure
            failed = results[-1]
            tail = failure_extract(Path(failed["log"]).read_text(encoding="utf-8", errors="replace"))
            return failed["cmd"], failure, tail, failed["log"]

        # These are exactly the gates the normal driver already chose to execute.
        if automatic:
            failed = batch(automatic, execute_missing=True)
            if failed is not None:
                return failed
        proven = {*caller, *(r["cmd"] for r in self.execution_results if r["exit"] == 0)}
        missing = [cmd for cmd in self.required_execution() if cmd not in proven]
        candidates = set(execution.candidates(self.tree))
        allowed = set(self.validation_commands())
        # Unobserved/malformed/failed commands still take the bounded finding path.
        # A complete set of observed candidates can instead reuse genuine proof,
        # or wait for the explicit --validate consent to execute them as caller.
        if missing and all(cmd in allowed for cmd in missing):
            observed = all(cmd in candidates for cmd in missing)
            self._note(gates_add=len(missing))
            resumed = head == getattr(self, "caller_validation_head", None) and self.options.validate
            if resumed:
                reports = self.build_facts(evidence=False)["build_gates"]
                resumed = not any(r["cmd"] in missing and (type(r.get("exit")) is not int or r["exit"] != 0)
                                  for r in reports)
            failed = batch(missing, execute_missing=(observed or resumed) and self.options.validate)
            # Existing genuine proof survives loss of worker-candidate metadata.
            # Explicit consent at the invoking head can request missing trusted proof;
            # it grants nothing to a fresh BUILD or a later fix in this invocation.
            return None if failed == 75 and not (observed or resumed) else failed
        return None

    # ---- push and the pull request
    def validation_wait(self, records, message):
        """Exit 4 for a validation wait. A host that cannot validate publishes the prepared head first, so a native Linux host's
        `--validate` resume makes its worktree from origin/<branch> and validates that head instead of building again."""
        try:
            validation.check_platform()
        except DriverError:
            while self.tree.origin_tip() != self.tree.head() and not self.sync_and_push(records):
                pass  # a sync conflict went to the BUILD node once; the next pass pushes its resolution, a second conflict stops
        say(message)
        return 4

    def sync_and_push(self, records):
        if not self.sync():
            return False
        args = ["-Lease", self.sync_lease] if self.sync_lease else []
        p = self.env.run(script("Push-Branch.ps1", *args), cwd=self.tree.path)
        if p.code != 0:
            raise DriverError(f"{sh.cmdline(p.argv)} failed (exit {p.code}): {p.text}")
        self.sync_lease = None
        say("[6] pushed " + self.branch)
        return True

    def sync(self):
        """Sync-Branch.ps1 in the tree. A conflict goes to the BUILD node as a finding once, and returns False; a second one stops."""
        e = self.env
        r = self.env.run(script("Sync-Branch.ps1"), cwd=self.tree.path)
        if r.code != 0:
            rebasing = self.rebasing()
            merging = self.tree.git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).code == 0
            if not (merging or rebasing):
                raise DriverError(f"{sh.cmdline(r.argv)} failed (exit {r.code}): {r.text}")
            if self.sync_tried:
                self.tree.git("rebase" if rebasing else "merge", "--abort", check=False)
                self.stop_issue("open decision", f"The branch conflicts with `{e.default}` and the second attempt did not resolve it.\n\n{r.text}", 3)
            self.sync_tried = True
            lease = re.search(r"(?m)The lease for Push-Branch\.ps1 is (\S+)\s*$", r.out)  # the resolved rebase's next sync finds nothing to rebase and prints none
            if lease:
                self.sync_lease = lease.group(1)
            say("[6] sync conflict: the BUILD node gets it as a finding, once")
            conflicted = [x for x in self.tree.git("diff", "--name-only", "--diff-filter=U", "-z").out.split("\0") if x]
            kind = ("rebase stopped on a conflict" if rebasing else "merge conflict")
            self.build(findings=f"Resolve this {kind} with `origin/{e.default}` in the tree and leave no markers"
                       + (" (the driver stages the resolution and runs `git rebase --continue`)" if rebasing else "") + f":\n{r.text}")
            left = [x for x in conflicted if re.search(r"(?m)^<{7} ", (self.tree.path / x).read_text(encoding="utf-8", errors="replace"))]
            if left:
                self.stop_issue("open decision", "The resolution still holds conflict markers in: " + ", ".join(left), 3)
            return False
        lease = re.search(r"(?m)^lease: (\S+)\s*$", r.out)  # Sync-Branch's own line, not a merged commit subject
        if lease:
            self.sync_lease = lease.group(1)
        return True

    def rebasing(self, tree=None):
        """A rebase stopped in the tree (the run's, or `tree`): git's state directory, which a rebase writes in place of MERGE_HEAD; None without one."""
        tree = tree or self.tree
        return next((p for d in ("rebase-merge", "rebase-apply") if (p := tree.path / tree.git("rev-parse", "--git-path", d).out.strip()).is_dir()), None)

    def open_pr(self, head):
        e = self.env
        subject = self.tree.git("log", "-1", "--format=%s", self.first_commit()).out.strip()
        rec = {"subject": subject, "flow": self.flow, "part_line": f"Part {self.k}/{self.parts_n} of #{self.n}" if self.k else "",
               "fixes_line": f"Fixes #{self.n}" if self.fixes else "", **self.build_facts(),
               "changes": self.tree.git("log", "--reverse", "--format=%s", f"origin/{e.default}..HEAD").out.strip().splitlines(),
               "gates": self.gate_log, "skipped": self.skipped or [], "checked": self.checked_gates(),
               "note": " ".join(self.notes), "usage": usage_rows(node.USAGE, self.held_usage())}
        review = review_line(self.pending, bool(self.primary))
        f = e.body_file("pr-body.md", drawn_body(rec, review))
        argv = argv_for("gh", "pr", "create", "-R", e.slug, "--base", e.default, "--head", self.branch, "--draft",
                        "--title", subject, "--body-file", f)
        for a in self.areas:
            argv += ["--label", a]
        r = e.write("open the draft pull request", argv)
        pr = self.find_pr()
        if pr is None:
            raise DriverError(f"gh pr create printed {r.out.strip()!r} but no pull request reads back for {self.branch}")
        self.drafted = True
        self.held_path().unlink(missing_ok=True)
        say(f"[6] draft pull request #{pr['number']}")
        for body in self.pending:
            e.comment_pr(pr["number"], body["body"])
        self.pending = []
        return pr

    def commit_facts(self, sha):
        """What the BUILD node answered that a later invocation needs, from the `Ouro-Build:` line of one commit, checked
        once here: a person can reword a commit, and what reads these lists trusts their shape."""
        for line in reversed(self.tree.git("log", "-1", "--format=%B", sha).out.splitlines()):
            if line.startswith(BUILD_LINE):
                try:
                    facts = json.loads(line[len(BUILD_LINE):])
                except ValueError as ex:
                    raise DriverError(f"the Ouro-Build line of {sha[:7]} is not JSON: {ex}")
                if not isinstance(facts, dict):
                    raise DriverError(f"the Ouro-Build line of {sha[:7]} is not a JSON object: reword that commit's message")
                for key, need in (("gates_run", "cmd"), ("manual", "path"), ("replies", "comment_id"), ("residue", None), ("manual_acceptance", None)):
                    v = facts.get(key) or []
                    if not isinstance(v, list) or (need and not all(isinstance(x, dict) and x.get(need) for x in v)):
                        raise DriverError(f"the Ouro-Build line of {sha[:7]} holds a malformed `{key}`"
                                          + (f", whose every entry is an object with `{need}`" if need else ", which is a list")
                                          + ": reword that commit's message")
                return facts
        return {}

    def require_granted(self, sha, pending, allowed):
        """A committed caller obligation the invoking binding does not grant is the owner's to clear, not a driver error.
        `pending` is a list `validation.requests` has already accepted, grant aside."""
        for p in pending:
            if p["cmd"] not in allowed:
                self.stop_issue("open decision", f"The BUILD commit {sha[:7]} requested caller validation of `{p['cmd']}`, "
                                "which the invoking binding does not grant: a `[[gate]]` or acceptance change since that BUILD can remove it. "
                                "The request lives in that commit's record, so a sync does not clear it. Grant the command again in the "
                                f"binding, or discard the branch and rebuild; then `agent-ready` back in place of `needs-ruling`, and `ouro run {self.n}`.", 3)

    def build_facts(self, *, evidence=True):
        """The record's door, blast, summary, residue and build_gates: the newest BUILD answer on the branch, which describes the whole branch; its manual steps,
        the union over the branch's answers, less those whose edit is already in HEAD, which `manual_applied` holds."""
        # Metadata-only callers must not collect receipt/state evidence before validation holds its lock.
        shas = self.tree.git("rev-list", f"origin/{self.env.default}..HEAD").out.split()
        facts = [(s, self.commit_facts(s)) for s in shas]
        sha, f = next(((s, x) for s, x in facts if x), (shas[-1], {}))  # no facts anywhere: the first commit's body
        manual = {}
        pending = {}
        allowed = self.validation_commands()
        for s, x in reversed(facts):  # oldest first: a later answer's edit replaces an earlier one, a later silence keeps it
            # Grant aside: every error a grant would not clear is raised for the whole branch before an ungranted stop.
            newest = {p["cmd"]: p for p in validation.requests(x.get("validation_pending", []), None,
                                                               x.get("gates_run") or [], inherited=pending)}
            pending = {**newest, **{cmd: p for cmd, p in pending.items() if cmd not in newest}}
            for m in x.get("manual") or []:
                manual[m["path"]] = {"path": m["path"], "edit": str(m.get("edit") or "") or manual.get(m["path"], {}).get("edit", "")}
        for s, x in reversed(facts):
            self.require_granted(s, x.get("validation_pending", []), allowed)
        applied = [m for m in manual.values() if self.step_applied(m)]
        requested = list(pending.values())
        covered = self.ci_commands()
        unselected = self.ci_commands(selected=False) - covered
        caller = [p for p in requested if p["cmd"] not in covered | unselected]
        shown, met = self.presented_requests(requested, covered, unselected) if evidence else (requested, [])
        fixed = next(({**x["fix_now"], "kept": True, "outside": self.outside_paths(f"{s}^", s)}
                      for s, x in facts if isinstance(x.get("fix_now"), dict)), None)
        return {"fix_now": fixed or self.fix_now_refused or {},
                "door": str(f.get("door") or "") or "unstated", "blast": str(f.get("blast_radius") or "") or "unstated",
                "summary": without_build_lines(self.tree.git("log", "-1", "--format=%b", sha).out),
                "residue": [str(x) for x in f.get("residue") or []], "build_gates": f.get("gates_run") or [],
                "manual_acceptance": [str(x) for x in f.get("manual_acceptance") or []],
                "manual": [m for m in manual.values() if m not in applied], "manual_applied": applied,
                "validation_pending": shown, "validation_met": met,
                "validation_results": validation.receipt(self.tree, caller) if caller and evidence else [],
                "validation_attempts": validation.attempts(self.tree) if caller and evidence else []}

    def presented_requests(self, requested, covered, unselected=frozenset()):
        """The record's view of the branch's requests: a CI-covered one the declared checks proved at this head is met, with
        that evidence; one they have not proved yet awaits them; one for a CI-covered gate this diff does not select awaits
        nothing, since nothing requires it; a caller request stays as BUILD wrote it."""
        head = self.tree.head()
        proven = covered & set(self.ci_execution_commands) if self.ci_execution_head == head else set()
        checks = [{"name": g.get("name"), "url": g.get("url")} for g in self.ci_execution_checks]
        met = [{"cmd": p["cmd"], "head": head, "checks": checks} for p in requested if p["cmd"] in proven]
        shown = [{**p, "awaiting": "the declared CI checks at this head"} if p["cmd"] in covered
                 else {**p, "awaiting": "nothing: this diff selects none of its gate's paths"} if p["cmd"] in unselected else p
                 for p in requested if p["cmd"] not in proven]
        return shown, met

    def evidence_lines(self):
        """The validation and CI evidence a reviewer reads, from one fingerprint."""
        facts = self.build_facts()
        return ("\nCI-covered validation requests the declared checks proved at this head (met: a commit's `Ouro-Build` "
                "trailer that still lists one records the request, not an outstanding obligation): " + json.dumps(facts["validation_met"])
                + "\nDriver validation evidence: " + json.dumps(facts["validation_results"])
                + "\nHistorical validation attempts (each at its own head): " + json.dumps(facts["validation_attempts"])
                + "\nRepository CI validation evidence: " + json.dumps(self.ci_execution_checks))

    def first_commit(self):
        return self.tree.git("rev-list", "--reverse", f"origin/{self.env.default}..HEAD").out.split()[0]

    def refresh_body(self, pr, records):
        e = self.env
        body = self.redrawn_body(pr, records)
        if body is None:
            return
        f = e.body_file("pr-body.md", body)
        e.write("update the pull request body", argv_for("gh", "pr", "edit", str(pr["number"]), "-R", e.slug, "--body-file", f))
        if not e.dry:  # a draft that opened but did not read back leaves the held rows to this redraw
            self.held_path().unlink(missing_ok=True)

    def redrawn_body(self, pr, records):
        """The pull request body with its record drawn from the branch and the evidence at this head; None when it holds no record."""
        e = self.env
        body = e.gh_json("pr", "view", str(pr["number"]), "--json", "body")["body"]
        rec = read_record(body)
        if not rec:
            return None
        refused = rec.get("fix_now")  # a refused round leaves no commit, so a resume reads it from the record
        rec.update(self.build_facts())
        rec["fix_now"] = rec.get("fix_now") or refused or {}
        rec["gates"] = self.gate_log or rec.get("gates", [])
        rec["skipped"], rec["checked"] = rec.get("skipped", []) if self.skipped is None else self.skipped, self.checked_gates()
        rec["changes"] = self.tree.git("log", "--reverse", "--format=%s", f"origin/{e.default}..HEAD").out.strip().splitlines()
        rec["flow"] = self.flow
        rec["ci_validation"] = self.ci_execution_checks
        rec["usage"] = usage_rows(node.USAGE, usage_rows(self.held_usage(), rec.get("usage")))
        rec["note"] = " ".join([rec.get("note", "")] + [s for s in self.notes if s not in rec.get("note", "")]).strip()
        later = later_generation(self.title, self.body)
        rec["known_limits"] = [" ".join(t.split()) for residue, found in [self.leftovers(rec, records)]
                               for t, item in residue + found if filing_route(item, later)[0] == "limit"]
        return drawn_body(rec, review_line(records, bool(self.primary)), body)

    # ---- review
    def review(self, pr, head, records):
        e = self.env
        rnd = max([r["round"] for r in records], default=0) + 1
        ans = self.reader_round(rnd, head, records) if self.primary == "reader" else None
        rulings = []
        if ans is None:
            rulings = self.rulings()
            ans = self.node_review(pr, head, records, rnd, rulings)
        ans["rulings"] = [r["url"] for r in rulings]  # the driver's, never the answer's: a `ruled-out` route may name only these
        refused = [(d.get("tool_name"), d.get("tool_input") or {}) for d in ans.get("_denied") or [] if isinstance(d, dict)]
        refused = [" ".join(f"{tool} {inp.get('command') or inp.get('file_path') or ''}".split())[:160] for tool, inp in refused]
        if refused:  # a review that could not probe shows outside its findings
            say(f"  REVIEW round {rnd} was refused {len(refused)} call(s): " + "; ".join(refused))
        self.acceptance_answer(ans, "REVIEW")
        facts = self.build_facts()
        ans["validation_results"], ans["validation_attempts"] = facts["validation_results"], facts["validation_attempts"]
        if "residue" in ans:  # the record the brief drew holds these same facts, so its Follow-up list is facts["residue"]
            ans["residue"] = pinned_residue(ans["residue"], [str(x) for x in facts["residue"]])
        body = review_comment(rnd, ans, head)
        rec = {"round": rnd, "verdict": body.split("\n", 1)[0].split(": ")[1].split(" ")[0], "sha": head, "body": body,
               "findings": ans.get("findings") or [], "residue": routed_residue(ans), "false": ans.get("false_record_sentences"), "reader": ans.get("reader"),
               "rulings": ans["rulings"]}
        if pr:
            e.comment_pr(pr["number"], body)
            self.refresh_body(pr, records + [rec])
        else:
            self.pending.append(rec)

    def verification(self, records, head):
        """The REVIEW brief's verification block: the fix's range and whole diff, or no scope when the diff cannot be shown whole."""
        if not records:
            return ""
        since, prior = records[-1]["sha"], records[-1]["body"]
        ruled = records[-1].get("ruled")  # an approver ruled those findings: the brief shows the range, not the findings
        fixed = self.commit_facts(head).get("fix_now")
        if isinstance(fixed, dict) and fixed.get("round") == records[-1]["round"]:  # a fix-now commit answers only the items it was handed
            prior = "\n".join(fixed.get("findings") or [])
        r = self.tree.git("diff", f"{since}..{head}", check=False)
        if r.code != 0 or len(r.out) > 60000:
            if ruled:
                return f"The diff `{since}..{head}` cannot be shown whole, so leave `scope` empty on every finding."
            return (f"This verifies a fix against the findings it answers. Its diff `{since}..{head}` cannot be shown whole, "
                    f"so leave `scope` empty on every finding. The findings it answers:\n\n{prior}")
        if ruled:
            return (f"A fix `{since}..{head}` follows. New findings introduced by the original PR are IN-FIX when this "
                    f"diff changed their lines, otherwise IN-PR. OUTSIDE means unrelated to the original PR. "
                    f"Its diff:\n\n```diff\n{r.out}\n```")
        return (f"This verifies a fix against the findings it answers. The fix is `{since}..{head}`. A finding below that "
                f"still stands is STANDS wherever its lines are; a new defect introduced by the original PR is IN-FIX "
                f"in a line this diff changed and IN-PR elsewhere. OUTSIDE means unrelated to the original PR, "
                f"not merely outside this fix. Use the whole PR diff to establish attribution. Its diff:\n\n```diff\n{r.out}\n```\n\nThe findings it answers:\n\n{prior}")

    def rulings(self):
        """The `**Ruling**` comments an approver posted on the issue, on its `Part of` umbrella and on the cleanup ledger of
        each of the run's areas (`Cleanup` with none), each with its URL: what a `ruled-out` route may name (contract
        section 3). A source that cannot be read carries none, and the run says so."""
        e, approvers = self.env, self.env.approvers()
        sources = {self.n: self.issue.get("comments") or []}
        m = re.search(r"(?m)^Part of #(\d+)", self.body)
        nums = [int(m.group(1))] if m else []
        titles = {f"cleanup: {a}".lower() for a in self.areas} or {"cleanup"}
        try:
            nums += [int(h["number"]) for h in e.gh_json("issue", "list", "--search", "Cleanup in:title", "--state", "open", "--limit", "200",
                                                          "--json", "number,title,state,labels")
                     if is_ledger(h) and str(h.get("title")).lower() in titles]
        except DriverError as x:
            say(f"  the cleanup ledgers cannot be listed, so the REVIEW brief carries none of their rulings: {x}")
        for k in dict.fromkeys(nums):
            if k in sources:
                continue
            try:
                sources[k] = e.gh_json("issue", "view", str(k), "--json", "comments")["comments"] or []
            except DriverError as x:
                say(f"  #{k}'s comments cannot be read, so the REVIEW brief carries none of its rulings: {x}")
        return [{"url": str(c["url"]), "on": k, "author": who, "body": str(c.get("body") or "").strip()}
                for k, cs in sources.items() for c in cs if c.get("url") and (who := ruling_by(c, approvers))]

    def node_review(self, pr, head, records, rnd, rulings=()):
        e = self.env
        diff = self.tree.git("diff", f"origin/{e.default}...HEAD").out
        if len(diff) > 150000:
            diff = diff[:150000] + "\n(diff cut at 150000 characters; read the rest from the worktree)"
        rp = briefs.PROMPTS / "REVIEWER-PROMPT.md"
        # The body as fetched was drawn before this head's checks ran: the brief reads its record redrawn at this head.
        record = ((self.redrawn_body(pr, records) or e.gh_json("pr", "view", str(pr["number"]), "--json", "body")["body"])
                  if pr else "(no pull request yet)")
        record += self.evidence_lines()
        prior = self.verification(records, head)
        prompt = briefs.render("review", mode=MODE.get(self.flow, "sized"), number=self.n, head=head, title=self.title, part=self.part_scope("review"),
                               range=f"origin/{e.default}...{head}", diff=diff, body=self.body, comments=self.spec_comments(), record=record,
                               verification=prior, ci_evidence=CI_EVIDENCE_LINE if self.ci_mode() else "",
                               rulings="\n\n".join(f"### {r['url']} ({r['author']} on #{r['on']})\n\n{r['body']}" for r in rulings) or "(none)",
                               release_notes=", ".join(f"`{p}`" for p in release_notes(self.tree.changed(), e.lookup("repo.release_notes", RELEASE_NOTES))) or "none",
                               reviewer_prompt=rp.read_text(encoding="utf-8") if rp.is_file() else "(REVIEWER-PROMPT.md is not in this tree)",
                               contract=briefs.contract_sections(e, (7,)))
        model = node.model(e, "reviewer", "opus")
        say(f"[7] REVIEW node round {rnd} ({model}, {MODE.get(self.flow, 'sized')})")
        tools, denied, cwd, copy = node.READ, None, self.tree.path, None
        if self.flow in ("standard", "full"):
            copy = e.scratch / f"review-{rnd}"
            node.worktree_readiness(runtime_for(self, "reviewer"), e.main, copy, None, head, scratch=e.scratch)
            new_copy(copy)
            tools = self.review_contract()
            denied, cwd = None, copy
        try:
            if copy:
                self.review_clone(copy, head)
                self.setup_tree(copy)
            return node.run_node("REVIEW", prompt, model, tools, str(cwd), node.TIMEOUTS["REVIEW"], denied, runtime=e.runtime)
        finally:
            if copy:
                remove_copy(copy, "review copy")

    def review_clone(self, copy, head):
        """The review copy as a standalone repository with no remote, so no push URL or credential config reaches it:
        a linked worktree would share the main checkout's config, `origin` included. `origin/<default>` stays a ref.
        Its git directory is `copy_git_dir(copy)`, outside the copy, which holds only a gitfile pointing there."""
        e = self.env
        commit = e.git("rev-parse", "--verify", f"{head}^{{commit}}").out.strip()
        base = e.git("rev-parse", "--verify", f"refs/remotes/origin/{e.default}^{{commit}}").out.strip()
        e.git("init", "--quiet", "--template=", "--separate-git-dir", str(copy_git_dir(copy)), str(copy))
        # A fetch copies objects into a pack; a local clone would hard-link them, which Codex PROBE admission refuses.
        e.git("fetch", "--quiet", "--no-tags", str(e.main), commit, base, cwd=copy)
        e.git("update-ref", f"refs/remotes/origin/{e.default}", base, cwd=copy)
        e.git("checkout", "--quiet", "--detach", commit, cwd=copy)

    def reader_round(self, rnd, head, records):
        """One `bin/external-audit.py` round as a review answer; None, with the record saying so, when the reader is unavailable."""
        e = self.env
        cli = self.review_keys["external_cli"]
        spent = [r for r in records if r.get("reader")]
        if len(spent) >= 2:
            self.add_note("The external reader's two rounds are spent, so the REVIEW node verified the later fixes.")
            return None
        args = ["--cli", cli, "--range", f"origin/{e.default}...{head}", "--goal", self.reader_goal() + self.evidence_lines()]
        if self.review_keys["external_model"]:
            args += ["--model", self.review_keys["external_model"]]
        if self.review_keys["external_effort"]:
            args += ["--effort", self.review_keys["external_effort"]]
        if spent:
            fix_sha, fix_subject = self.tree.git("log", "-1", "--no-merges", "--format=%H%n%s", head).out.strip().split("\n", 1)
            digest = "\n\n".join(f"{f.get('claim')}\n  the fix commit {fix_sha[:7]}: {fix_subject}" for f in spent[-1]["findings"]) or "no findings"
            args += ["--resume", spent[-1]["reader"]["session"], "--digest", e.body_file("reader-digest.md", digest)]
        say(f"[7] external reader round {len(spent) + 1} ({cli})")
        for _ in range(2):
            r = self.env.run(script("external-audit.py", *args), cwd=self.tree.path, timeout=700, env=worker_env(e.runtime))
            if r.code != 3:
                break
        out = re.search(r"external-audit: session (\S+) round (\d+) -> (.+)", r.out)
        sess = re.search(r"--resume (\S+) --digest", r.out)
        verdict = Path(out.group(3).strip()) / "verdict.json" if out else None
        found = json.loads(verdict.read_text(encoding="utf-8")) if verdict and verdict.is_file() else None
        stop = found.get("stop") if isinstance(found, dict) else None
        if stop is not None and (not isinstance(stop, dict) or stop.get("reason") != "acceptance unrunnable"
                                 or not isinstance(stop.get("question"), str) or not stop["question"].strip()):
            raise DriverError("the configured external reader returned a malformed acceptance stop; no fix round or replacement review was started"
                              f" (its verdict.json and stdout.txt are in {verdict.parent})")
        if r.code not in (0, 2) or not (found and sess):
            why = next((line.strip() for line in reversed(r.err.splitlines()) if line.strip()), "")
            self.add_note(f"The external reader ({cli}) was unavailable (exit {r.code}" + (f": {why[:200]}" if why else "")
                          + "), so the REVIEW node reviewed in its place.")
            return None
        answer = {"verdict": "CLEAN" if r.code == 0 else "FINDINGS", "findings": reader_findings(found),
                  "files_read": found.get("files_read") or [], "reader": {"cli": cli, "session": sess.group(1), "round": len(spent) + 1}}
        if stop is not None:
            answer["stop"] = stop
        return answer

    def reader_goal(self):
        """What the change must do, for the external reader: the title, the Deliverable section and the newest comments that amend it, each cut on its own so a long one cannot push the others out."""
        want = re.search(r"(?ms)^## Deliverable\s*\n(.*?)(?=^## |\Z)", self.body)
        comments = self.spec_comments()
        cut = " (earlier ones cut)" if len(comments) > 3000 else ""
        acceptance = acceptance_text(own_body(self))
        commands = "\n".join(f"- `{cmd}`" for cmd in granted_acceptance(self))
        return (f"{self.title}. {(want.group(1).strip() if want else '')[:3000]}"
                f"\n\nRequired acceptance (up to 3000 characters): {acceptance[:3000] or '(none)'}"
                f"\n\nApproved acceptance commands (up to 3000 characters): {commands[:3000] or '(none)'}"
                f"\n\nComments that amend it, the newest last{cut}: {comments[-3000:]}")

    # ---- Copilot
    def graphql(self, query, **variables):
        args = ["api", "graphql", "-f", f"query={query}"] + [x for k, v in variables.items() for x in ("-F" if isinstance(v, int) else "-f", f"{k}={v}")]
        return json.loads(self.env.gh(*args).out)["data"]

    def pull_read(self, pr):
        owner, repo = self.env.slug.split("/", 1)
        return self.graphql(COPILOT_STATE_QUERY, o=owner, r=repo, n=pr["number"])["repository"]["pullRequest"]

    def copilot_threads(self, pr):
        """(Copilot's review threads still open and unanswered by a trusted author, as findings; how many a trusted author answered, the mark of a round taken)."""
        owner, repo = self.env.slug.split("/", 1)
        trusted, cursor, out, answered_n = self.env.trusted(), None, [], 0
        while True:
            page = self.graphql(THREADS_QUERY, o=owner, r=repo, n=pr["number"], **({"c": cursor} if cursor else {}))["repository"]["pullRequest"]["reviewThreads"]
            for t in page["nodes"]:
                cs = t["comments"]["nodes"]
                answered = any(str((c.get("author") or {}).get("login") or "").lower() in trusted for c in cs[1:])
                if not (cs and is_copilot((cs[0].get("author") or {}).get("login"))):
                    continue
                if answered:
                    answered_n += 1
                elif not t["isResolved"]:
                    out.append({"id": cs[0]["databaseId"], "path": cs[0].get("path"), "line": cs[0].get("line"), "body": cs[0].get("body")})
            if not page["pageInfo"]["hasNextPage"]:
                return out, answered_n
            cursor = page["pageInfo"]["endCursor"]

    def request_copilot(self, node_id):
        bot = str(self.env.lookup("ship.copilot_bot_id") or "")
        if not (re.fullmatch(r"[\w=-]+", node_id) and re.fullmatch(r"[\w=-]+", bot)):
            raise DriverError(f"cannot request Copilot: the pull request id {node_id!r} or ship.copilot_bot_id {bot!r} is not an id")
        query = ('mutation { requestReviews(input: {pullRequestId: "%s", botIds: ["%s"], union: true}) { pullRequest { reviewRequests(first: 10) '
                 '{ nodes { requestedReviewer { __typename ... on Bot { login } } } } } } }' % (node_id, bot))
        nodes = self.graphql(query)["requestReviews"]["pullRequest"]["reviewRequests"]["nodes"]
        if not any((n.get("requestedReviewer") or {}).get("__typename") == "Bot" and is_copilot(n["requestedReviewer"].get("login")) for n in nodes):
            raise DriverError(f"the Copilot request named no Bot reviewer in its own response ({json.dumps(nodes)}): ship.copilot_bot_id {bot!r} is probably not Copilot's")
        say("[7] Copilot requested through requestReviews")

    def copilot_round(self, pr):
        """'done', 'running' (no review yet at the limit) or 'fix' (one round of Copilot's threads is committed)."""
        e = self.env
        deadline = time.time() + watch_limit()
        while True:
            st = self.pull_read(pr)
            reviews = [r for r in st["reviews"]["nodes"] if is_copilot((r.get("author") or {}).get("login"))]
            if reviews:
                break
            if not any(is_copilot(((n.get("requestedReviewer") or {}).get("login"))) for n in st["reviewRequests"]["nodes"]):
                self.request_copilot(st["id"])
            elif time.time() >= deadline:
                say(f"Copilot's review of #{pr['number']} is still pending: invoke `run {self.n}` again")
                return "running"
            else:
                time.sleep(poll_seconds())
        threads, answered = self.copilot_threads(pr)
        if not threads:
            return "done"
        text = ("Copilot's review threads on the pull request, one round only. Fix a valid one in scope, or decline it with the reason; "
                "answer `replies` with one entry per comment_id (\"Fixed in <sha>. ...\" or the reason).\n"
                + "\n".join(f"- comment_id {t['id']} {t['path']}:{t['line']}: {t['body']}" for t in threads))
        said = self.committed_replies()
        if all(t["id"] in said for t in threads):
            say(f"[7] Copilot round: the commits since its review already answer {len(threads)} open thread(s)")
            self.post_replies(pr, [(t["id"], said[t["id"]]) for t in threads])
            return "done"
        if said or answered:  # one round per pull request: a thread Copilot opens after it, or left after a round that declined, gets a reply, not a build
            say(f"[7] Copilot round: spent; {len(threads)} later thread(s) answered in a reply")
            self.post_replies(pr, [(t["id"], said.get(t["id"], ONE_ROUND)) for t in threads])
            return "done"
        say(f"[7] Copilot round: {len(threads)} open thread(s)")
        if self.build(findings=text, threads=threads) is None:
            self.post_replies(pr, [(r["comment_id"], r["reply"]) for r in self.thread_replies(self.last_build, threads)])
            return "done"
        return "fix"

    @staticmethod
    def thread_replies(ans, threads):
        """One reply per thread: the build's own, else a line saying it gave none."""
        said = {int(r.get("comment_id")): str(r.get("reply") or "") for r in (ans.get("replies") or []) if str(r.get("comment_id")).isdigit()}
        return [{"comment_id": t["id"], "reply": said.get(t["id"]) or NO_REPLY} for t in threads]

    def committed_replies(self):
        """{comment id: reply} from the `Ouro-Build:` lines of the branch's commits, `<sha>` filled with that commit's; the newest wins."""
        said = {}
        for sha in self.tree.git("rev-list", "--reverse", f"origin/{self.env.default}..HEAD").out.split():
            for item in self.commit_facts(sha).get("replies") or []:
                said[int(item["comment_id"])] = str(item["reply"]).replace("<sha>", sha[:7])
        return said

    def post_replies(self, pr, pairs):
        e = self.env
        for cid, reply in pairs:
            f = e.body_file(f"reply-{cid}.md", reply)
            e.write(f"reply in thread {cid}", argv_for("gh", "api", f"repos/{e.slug}/pulls/{pr['number']}/comments/{cid}/replies", "-X", "POST", "-F", f"body=@{f}"))

    # ---- checks
    def watch_pr(self, n, head, cwd):
        """The watcher on #n, run again past the limit while the head's pull_request runs, the ones the watcher
        waits for, still move (one appeared, changed status or concluded): a limit in which they did not, or
        four re-watches, ends it with the watcher's timed-out result."""
        snap = lambda: self.env.ghr("run", "list", "--commit", head, "--event", "pull_request", "--json", "databaseId,status,conclusion", check=False).out
        seen = snap()
        for k in range(5):
            r = self.env.run(script("Watch-PullRequestChecks.ps1", "-Pr", str(n)), cwd=cwd, timeout=watch_limit())
            if r.code is not None or k == 4:
                return r
            now = snap()
            if now == seen:
                return r
            seen = now
            say(f"  the runs on #{n} moved within the watch limit and still run: watching on ({k + 1} of 4 more)")

    def checks(self, pr, head):
        e = self.env
        n = pr["number"]
        if not e.pr_checks():
            say(f"[8] checks: skipped, no workflow at origin/{e.default} names pull_request")
            return "none"
        deadline = time.time() + watch_limit()  # GitHub can serve the old head minutes after a push, and the watcher reads its head there
        while (now := e.gh_json("pr", "view", str(n), "--json", "headRefOid").get("headRefOid")) != head:
            if time.time() >= deadline:
                say(f"[8] #{n}'s head on GitHub still reads {now}, not the pushed head {head}")
                return "running"
            time.sleep(poll_seconds())
        r = self.watch_pr(n, head, self.tree.path)
        if r.code is None:
            return "running"
        if r.code == 0:
            say(f"[8] checks on #{n} are green")
            return "green"
        if re.search(r"is still \w+, with no conclusion yet", r.text):
            return "running"
        if "conflicts with" in r.text:
            return self.conflicted(head, 8, "the checks")
        bad = re.findall(r"(\d+):(failure|cancelled|timed_out|action_required|startup_failure|stale)", r.text)
        if not bad:
            raise DriverError(f"{sh.cmdline(r.argv)} failed (exit {r.code}): {r.text}")
        firsts = []  # (run id, its first attempt's jobs): the runs a re-run would retry
        for run_id, _ in bad:
            attempt = e.gh_json("run", "view", run_id, "--json", "attempt").get("attempt", 1)
            jobs = self.ci_ran(run_id, attempt)
            if attempt == 1:
                firsts.append((run_id, jobs))
        for run_id, jobs in firsts:
            if log := self.same_gate_failed(run_id, jobs):
                self.fix_round(f"check run {run_id} failed; the failure in its log:\n" + failure_extract(log), self.records(pr))
                return "fix"
        retried = {}  # run id -> the attempt its re-run starts
        for run_id, _ in firsts:
            e.write(f"re-run failed jobs of run {run_id} (a flake is a failure whose re-run succeeds)",
                    argv_for("gh", "run", "rerun", run_id, "-R", e.slug, "--failed"))
            retried[run_id] = 2
        if retried and not e.dry:
            r2 = self.watch_pr(n, head, self.tree.path)
            if r2.code is None:
                return "running"
            # a flake only when each re-run attempt itself concluded success, read by its number: the watcher reads the
            # run list's record, which can lag the attempt it names
            got = {run_id: self.attempt_of(run_id, k) for run_id, k in retried.items()}
            if any(a.get("status") != "completed" for a in got.values()):
                return "running"
            for run_id, k in retried.items():
                self.ci_ran(run_id, k)
            if r2.code == 0 and all(a.get("conclusion") == "success" for a in got.values()):
                say("[8] the failed check passed on re-run: a flake")
                return "green"
            if r2.code == 0:
                say("[8] the watcher read the re-run green, but its attempt concluded "
                    + ", ".join(f"{a.get('conclusion')} (run {i}, attempt {retried[i]})" for i, a in got.items() if a.get("conclusion") != "success")
                    + ": no flake")
        log = e.gh("run", "view", bad[0][0], "-R", e.slug, "--log-failed", check=False).text
        self.fix_round(f"check run {bad[0][0]} failed; the failure in its log:\n" + failure_extract(log), self.records(pr))
        return "fix"

    def checks_pending(self, pr):
        """Whether #pr's checks read pending, none failed: a run its ready event started at the same head. A green state
        here means a pull_request workflow exists (CI validation requires one)."""
        return pending_without_failure(self.env.gh_json("pr", "checks", str(pr["number"]), "--json", "name,bucket"))

    def attempt_of(self, run_id, k):
        """Attempt k of a workflow run, as the API records it: its status and conclusion."""
        try:
            return json.loads(self.env.gh("api", f"repos/{self.env.slug}/actions/runs/{run_id}/attempts/{k}").out)
        except ValueError:
            raise DriverError(f"the API answered no JSON for attempt {k} of run {run_id}")

    def ci_ran(self, run_id, k):
        """Stop as infrastructure, `gate uncovered`, when attempt k of a run failed without running: a startup failure, or a
        failed job that never started (an Actions budget, a runner never acquired). A re-run and a fix round would both
        wait on CI that cannot run."""
        e = self.env
        attempt = self.attempt_of(run_id, k)
        try:
            jobs = json.loads(e.gh("api", f"repos/{e.slug}/actions/runs/{run_id}/attempts/{k}/jobs?per_page=100").out).get("jobs", [])
        except ValueError:
            raise DriverError(f"the API answered no JSON for the jobs of attempt {k} of run {run_id}")
        # a failure, not a cancel: a matrix's fail-fast cancels the legs still queued behind a real failure, and those
        # have no steps and no runner either
        never = [j.get("name") for j in jobs if j.get("conclusion") == "failure" and not j.get("steps") and not j.get("runner_name")]
        if attempt.get("conclusion") == "startup_failure" or never:
            what = f"its job(s) {', '.join(map(str, never))} never started" if never else "the run failed to start"
            self.stop_issue("gate uncovered", f"CI could not run: attempt {k} of run {run_id} on #{self.n}'s pull request failed without "
                            f"running, {what} (an Actions budget, a runner never acquired, or a workflow that cannot start). This is no "
                            f"flake and no fix round: restore CI, then run again.", 3)
        return jobs

    def same_gate_failed(self, run_id, jobs):
        """The `--log-failed` text of run `run_id` when two or more of its jobs failed and every one names a same failing
        gate command, a failure no re-run turns green; else None, and the re-run happens. Says which case it took."""
        failed = [j.get("name") for j in jobs if j.get("conclusion") == "failure"]
        if len(failed) < 2:
            say(f"[8] run {run_id}: {len(failed)} job failed, a re-run can show a flake")
            return None
        log = self.env.gh("run", "view", run_id, "-R", self.env.slug, "--log-failed", check=False).text
        named = failed_gates(log)
        cmds = [named.get(j, set()) for j in failed]
        if not all(cmds):
            say(f"[8] run {run_id}: {len(failed)} jobs failed, no failing gate command read from "
                + ", ".join(str(j) for j, c in zip(failed, cmds) if not c) + ": a re-run can show a flake")
            return None
        if not (same := set.intersection(*cmds)):
            say(f"[8] run {run_id}: {len(failed)} jobs failed different gate commands: a re-run can show a flake")
            return None
        say(f"[8] run {run_id}: jobs {', '.join(map(str, failed))} all failed `{sorted(same)[0]}`: no flake, no re-run, a fix round")
        return log

    def conflicted(self, head, step, where):
        """The branch conflicts with the base at `head`, says `where`: the caller syncs once, as a person would; the same head again is an error."""
        if head in self.synced:
            raise DriverError(f"#{self.n}'s branch conflicts with {self.env.default} at {head[:7]} and the sync changed nothing ({where})")
        self.synced.add(head)
        say(f"[{step}] the branch conflicts with {self.env.default} ({where}): syncing, then the pass repeats")
        return "conflict"

    def mergeability(self, n):
        """#n's (mergeable, mergeStateStatus), read again while GitHub still computes it (UNKNOWN), five reads at most."""
        for k in range(5):
            v = self.env.gh_json("pr", "view", str(n), "--json", "mergeable,mergeStateStatus")
            got = (v.get("mergeable"), v.get("mergeStateStatus"))
            if "UNKNOWN" not in got or k == 4:
                return got
            time.sleep(poll_seconds())

    # ---- merge decision
    def decide(self, pr, head, records):
        e = self.env
        n = pr["number"]
        if self.ci_mode() and not self.check_ci(pr, head):
            return "fix" if self.ready_fix(records) else 0
        policy, classes, whose = ship_policy(e)
        view = e.gh_json("pr", "view", str(n), "--json", "reviewDecision,headRefOid")
        last = [r for r in records if r["sha"] == head]
        clean = (not self.primary) or (bool(last) and not needs_fix(last[-1]))
        cs = e.gh_json("pr", "checks", str(n), "--json", "name,bucket") if e.pr_checks() else []
        n_green = len([c for c in cs if c.get("bucket") == "pass"]) if e.pr_checks() else None
        red = [f"{c.get('name')} ({c.get('bucket')})" for c in cs if c.get("bucket") not in ("pass", "skipping")]
        if pending_without_failure(cs):  # A ready_for_review run can register after the last watch.
            say(f"checks on #{n} are still running at {head[:7]}: {', '.join(red)}: invoke `run {self.n}` again")
            return 0
        if red:
            raise DriverError(f"#{n} has checks that are not green at {head}: {', '.join(red)}; nothing posted or merged")
        line = review_line(records, bool(self.primary))
        checks = f"{n_green} green" if e.pr_checks() else "none, no workflow names pull_request"
        facts = f"Head: {head}\nChecks: {checks}\n{line}\nClass: {self.flow}\nPolicy: {policy}, from {whose}"
        if last and last[-1].get("ruled"):
            facts += f"\nRuled: {last[-1]['ruled']}, round {last[-1]['round']}"
        if view.get("reviewDecision") == "CHANGES_REQUESTED":
            say(f"waiting: a review on #{n} requests changes")
            return 0
        if view.get("headRefOid") != head:
            say(f"waiting: #{n}'s head on GitHub reads {view.get('headRefOid')}, not the reviewed head {head}: invoke `run {self.n}` again")
            return 0
        if not clean:
            raise DriverError(f"the last verdict at {head} is not clean")
        rec = read_record(e.gh_json("pr", "view", str(n), "--json", "body")["body"]) or {}
        steps, applied = rec.get("manual") or [], rec.get("manual_applied") or []
        if steps or applied or not e.pr_checks() or not may_merge(policy, classes, self.labels, self.flow):
            mergeable, status = self.mergeability(n)  # the merge script reads it on the other path
            if mergeable == "CONFLICTING" or status == "DIRTY":
                return self.conflicted(head, 9, "the pull request")
            if "UNKNOWN" in (mergeable, status):
                say(f"waiting: GitHub still reads #{n} as {mergeable} {status} against {e.default}: nothing posted; invoke `run {self.n}` again")
                return 0
            if not any(c.get("body", "").startswith("**Ready for merge**") and head in c.get("body", "") for c in self.pr_comments(pr)):
                manual = ("Manual steps, applied on the branch before the merge:\n" + "\n".join(f"- `{m.get('path')}`" for m in steps) + "\n\n") if steps else ""
                manual += ("Harness configuration the branch already changes, so a person merges it:\n"
                           + "\n".join(f"- `{m.get('path')}`" for m in applied) + "\n\n") if applied else ""
                e.comment_pr(n, f"**Ready for merge**\n\n{manual}{facts}\n")
            say(f"[9] ready for merge: #{n} waits for the owner's merge on GitHub" + (", after the manual steps" if steps else "")
                + (", since the branch changes harness configuration" if applied and not steps else "")
                + ("" if e.pr_checks() else ", since no check ran on it"))
            return 0
        subject = re.sub(r"\s*\(#\d+\)\s*$", "", pr["title"]) + f" (#{n})"
        tail = f"Fixes #{self.n}" if self.fixes else f"Part {self.k}/{self.parts_n} of #{self.n}"
        bf = e.body_file("merge-body.md", (rec.get("summary", "") + "\n\n" + "\n".join(f"- {c}" for c in rec.get("changes", [])) + f"\n\n{tail}\n"))
        sha = self.merge_pr(n, subject, bf, self.tree.path, head)
        if sha is None:
            return self.conflicted(head, 9, "the merge")
        e.comment_pr(n, f"**Landed unattended** by ouro run at {sha}: checks {n_green} green, {line}, class {self.flow}, policy {policy} from {whose}" + (f"\n{facts.splitlines()[-1]}" if "\nRuled: " in facts else "") + "\n")
        say(f"[9] merged #{n} as {sha}")
        return self.after_merge(self.find_pr(), green=head if n_green else "")

    def merge_pr(self, n, subject, body_file, cwd, head):
        """The merge commit; None when the script refuses a CONFLICTING pull request, which the caller syncs. A merge
        the script attempted after which the pull request still read OPEN (the base moved under it, or the platform
        refused it) is tried once more, the head re-read first: the script re-reads everything else before every
        attempt. A second failure quotes both."""
        first = ""
        for attempt in (1, 2):
            r = self.env.run(script("Merge-PullRequest.ps1", "-Pr", str(n), "-Subject", subject, "-BodyFile", body_file, "-Linear", "no", "-ExpectedHead", head), cwd=cwd)
            if r.code == 0:
                break
            if "'CONFLICTING " in r.text:
                return None
            if attempt == 1 and "reads 'OPEN " in r.text and "not MERGED with a merge commit" in r.text:
                now = self.env.gh_json("pr", "view", str(n), "--json", "headRefOid").get("headRefOid")
                if now != head:
                    raise DriverError(f"#{n}'s head moved during the merge attempt: {now} now, the reviewed head was {head}")
                first = r.text
                say(f"  the merge of #{n} was attempted and did not land: retried once")
                continue
            raise DriverError(f"{sh.cmdline(r.argv)} failed (exit {r.code}): {r.text}" + (f"\nthe first attempt: {first}" if first else ""))
        m = re.search(r"merged as ([0-9a-f]{7,40})", r.out)
        return m.group(1) if m else "unknown"

    # ---- after the merge (transitions 10-12)
    def merged_as_green(self, sha, head):
        """The merge commit's tree is the green head's and its first parent an ancestor of that head; False when either is
        unknown (no head, a git call that fails), so the caller watches."""
        if not head:
            return False
        trees = self.env.git("rev-parse", sha + "^{tree}", head + "^{tree}", check=False)
        pair = trees.out.split()
        return (trees.code == 0 and len(pair) == 2 and pair[0] == pair[1]
                and self.env.git("merge-base", "--is-ancestor", sha + "^1", head, check=False).code == 0)

    def green_head(self, pr):
        """The merged pull request's `headRefOid` when its checks read green there (one passed, none outside pass or
        skipping); "" when no check ran, the read fails or does not parse, or one is not green, so the caller watches."""
        head, n = pr.get("headRefOid") or "", pr["number"]
        if not (head and self.env.pr_checks()):
            return ""
        try:
            cs = self.env.gh_json("pr", "checks", str(n), "--json", "name,bucket")
        except DriverError as x:  # watching is the recovery
            say(f"[10] #{n}'s checks cannot be read at {head[:7]}, so the default branch is watched: {x}")
            return ""
        buckets = {c.get("bucket") for c in cs} if isinstance(cs, list) and all(isinstance(c, dict) for c in cs) else set()
        return head if "pass" in buckets and buckets <= {"pass", "skipping"} else ""

    def after_merge(self, pr, green=""):
        """`green` is the head this run merged at once its checks passed; a merge read on a resume carries none, and in
        full flow its head is taken as `green` once `green_head` re-reads its checks green there, else it is watched."""
        e = self.env
        n = pr["number"]
        sha = (pr.get("mergeCommit") or {}).get("oid") or ""
        say(f"[10] #{n} is merged as {sha}")
        recorded = read_record(pr.get("body") or "").get("flow")
        if recorded in ORDER:
            self.flow = tighter(self.flow, recorded)
        if e.dry:
            say("  would: watch the default branch's runs (full, unless the merge commit's tree is a green head's on an unmoved base), delete the branch and worktree, refresh the queue's anchors, file follow-ups and triage each filed issue, tick the part, "
                "triage the blocked issues whose trigger names the closed issue")
            return 0
        e.git("fetch", "origin", check=False)
        claim_ready = True
        if self.flow == "full" and sha and not green:
            green = self.green_head(pr)
        if self.flow == "full" and sha and self.merged_as_green(sha, green):
            say(f"[10] the default branch's watch is skipped: the merge commit's tree is the green head {green[:7]}'s, and its base did not move")
        elif self.flow == "full" and sha:
            r = self.env.run(script("Watch-PullRequestChecks.ps1", "-Sha", sha), cwd=e.main, timeout=watch_limit())
            if r.code not in (0, None):
                raise DriverError(f"the default branch's run on {sha} is not green: {r.text}")
            say("[10] the default branch's runs are green" if r.code == 0 else
                f"[10] the default branch's runs are still running: invoke `run {self.n}` again once they end")
            claim_ready = r.code == 0
        if not claim_ready:
            if self.claim.config and os.environ.get(self.claim.config.credential_env):
                self.claim.update(f"merged: {sha}; waiting on default-branch checks")
            return 0  # keep the worktree and the current checklist part for the resume
        self.claim.update(f"landed: {sha}", close=True)
        if self.branch_exists() or self.tree.path.exists():
            r = self.env.run(script("Remove-LandedBranch.ps1", "-Pr", str(n)), cwd=e.main)
            if r.code != 0:
                raise DriverError(f"{sh.cmdline(r.argv)} failed (exit {r.code}): {r.text}")
            say("[10] branch and worktree removed")
        r = self.env.run(script("Test-AgentReadyAnchors.ps1", "-Ref", f"origin/{e.default}"), cwd=e.main)
        say("[10] queue anchors refreshed" + ("" if r.code == 0 else f" (the gate exited {r.code})"))
        for line in r.out.splitlines():
            if line.startswith("#") or "STALE-ANCHOR" in line:
                say("  " + line.strip())
        self.post_manual_acceptance(pr)
        self.triage_each(self.follow_up(pr, sha), "[11] follow-up")
        self.tick_part()
        if self.fixes:
            self.triage_successors()
        say(f"done: #{self.n} landed" + (f" (part {self.k}/{self.parts_n})" if self.k else ""))
        return 0

    def triage_successors(self):
        """Triage each open `blocked` issue whose first line's `**Unblocks when:**` trigger names #n by triage's reference rule, in
        number order, one line each with its verdict."""
        from . import triage  # triage imports this module
        try:
            blocked = self.env.gh_json("issue", "list", "--label", "blocked", "--state", "open", "--limit", "1000", "--json", "number,body")
        except DriverError as x:
            say(f"[10] the blocked issues cannot be listed, so no successor of #{self.n} is triaged: {x}")
            return
        self.triage_each([int(i["number"]) for i in blocked if self.n in triage.trigger_refs(i.get("body") or "")], "[10] successor")

    def triage_each(self, numbers, what):
        """Triage each issue in number order, one `<what> #<m>` line each with its verdict; a triage that fails is reported on its
        line and never fails the landing."""
        from . import triage  # triage imports this module
        for m in sorted(numbers):
            try:
                code, verdict = triage.graded(self.env, m, False)
                say(f"{what} #{m}: triage verdict {verdict}" + (f" (exit {code})" if code else ""))
            except (DriverError, Refused, Stopped) as x:
                say(f"{what} #{m}: triage failed, the landing stands: {x}")

    def post_manual_acceptance(self, pr):
        """The record's manual acceptance lines and the residue items the review routed `manual`, posted once on the issue for
        the person who runs them; nothing files them."""
        rec = read_record(pr.get("body") or "")
        recs = review_records(self.pr_comments(pr), self.env.trusted(), self.env.approvers())
        manual = [" ".join(x.split()) for x, r in self.leftovers(rec, recs)[0] if filing_route(r)[0] == "manual"]
        lines = list(dict.fromkeys((rec.get("manual_acceptance") or []) + manual))
        text = f"**Manual acceptance**\n\n#{pr['number']} landed; a person proves these by hand:\n" + "\n".join(f"- {x}" for x in lines) + "\n"
        trusted = self.env.trusted()
        if lines and not any(str(c.get("body") or "").strip() == text.strip() and str((c.get("author") or {}).get("login") or "").lower() in trusted
                             for c in self.issue.get("comments") or []):
            self.env.comment_issue(self.n, text)
            say(f"[10] the manual acceptance posted on #{self.n}")

    def follow_up(self, pr, sha):
        """Files the landing's leftovers; the numbers of the issues this call filed with route `issue`."""
        e = self.env
        n = pr["number"]
        rec = read_record(pr.get("body") or "")
        recs = review_records(self.pr_comments(pr), e.trusted(), e.approvers())
        trusted = e.trusted()  # a comment any other account posts is data, never a list of issues to file
        posted = [str(c.get("body", "")) for c in self.pr_comments(pr) if str(c.get("body", "")).startswith("**Follow-ups filed**")
                  and str((c.get("author") or {}).get("login") or "").lower() in trusted]
        if posted and not pending_follow_ups(posted[-1]):  # read before any leftover line, which a resume would print again
            say("[11] follow-ups already filed")
            return []
        later = later_generation(self.title, self.body)
        routes, picked = self.leftovers(rec, recs)
        found = [self.leftover(x, f, later) for x, f in picked]
        residue = [self.leftover(x, r, later) for x, r in routes]
        untied = untied_routes(recs, rec.get("residue", []))
        for u in untied:
            say(f"  {u}")
        # the PR comment carries what the console says, so an unattended run's record shows it
        gaps = untied + [f"the review routes no item {' '.join(x.split())[:120]!r}, so it is filed as `{filing_route(r, later)[0]}`" for x, r in routes if not r]
        gaps = f"\n\n{UNTIED_HEAD}:\n" + "\n".join(f"- {g}" for g in gaps) if gaps else ""
        def short(x):
            return " ".join(x["text"].split())[:120]
        ruled = [f"{short(x)} (ruling: {x['ruling']})" for x in residue + found if x["route"] == "ruled-out"]
        gaps += "".join(f"\n\n{head}:\n" + "\n".join(f"- {x}" for x in xs) for head, xs in
                        zip(RULED_HEADS, (ruled, [f"{short(x)}: {x['refused']}" for x in residue + found if x.get("refused")]))
                        if xs)
        limits = [" ".join(x["text"].split()) for x in residue + found if x["route"] == "limit"]
        if limits:  # before the resolved sections, which a resume carries from the comment before it up to its pending mark
            gaps += f"\n\n{LIMITS_HEAD}:\n" + "\n".join(f"- {x}" for x in limits)
        residue, found = ([x for x in xs if x["route"] not in ("ruled-out", "limit", "manual")] for xs in (residue, found))
        if not residue and not found:
            if gaps and not posted:
                e.comment_pr(n, "**Follow-ups filed**\n\nnone" + gaps + "\n")
            return []
        areas, types = e.lookup("labels.area", []) or [], e.lookup("labels.type", []) or []
        if posted:  # the newest comment records what a failed late write left unfiled, with the items themselves
            items, filed = pending_follow_ups(posted[-1]), filed_follow_ups(posted[-1])
            gaps += resolved_follow_ups(posted[-1])
            say(f"[11] filing the {len(items)} follow-up(s) a failed write left unfiled")
        else:  # numbered in the brief's order, residue first: the node writes item k, the driver files it under item k's route
            bullets = lambda xs, k0: "\n".join(f"- {x['text']} [route: {x['route']}" + (f", reason: {x['reason']}" if x["reason"] else "")
                                               + f"] (item {k0 + i})" for i, x in enumerate(xs)) or "(none)"
            after = self.after_review(pr, recs)
            prompt = briefs.render("followup", merge=sha, residue=bullets(residue, 1), findings=bullets(found, len(residue) + 1),
                                   after="\n".join(f"- {c}" for c in after) or "(none: no item may be answered `resolved`)",
                                   contract=briefs.contract_sections(e, (3,)), labels=json.dumps({"area": areas, "type": types}))
            say("[11] FOLLOWUP node")
            ans = node.run_node("FOLLOWUP", prompt, node.model(e, "triager", node.DEFAULT_BUILDER), node.READ, str(e.main), node.TIMEOUTS["FOLLOWUP"], runtime=e.runtime)
            done, refused = self.resolved(ans.get("resolved") or [], residue + found, after, sha)
            (items, unmerged), filed = self.written(residue + found, ans.get("issues") or [], skip=done), []
            gaps += "".join(f"\n\n{head}:\n" + "\n".join(f"- {x}" for x in xs) for head, xs in
                            zip(RESOLVED_HEADS, (list(done.values()), refused, unmerged)) if xs)
        issues = []
        for i, it in enumerate(items):
            try:
                entry, number = self.file_follow_up(it, sha, areas, types, n)
            except DriverError as x:  # the comment names what was filed and carries what was not, for the resume that files it
                if filed:
                    rest = "\n".join(f"- {str(t['title']).strip()}" for t in items[i:])
                    e.comment_pr(n, "**Follow-ups filed**\n\n" + "\n".join(f"- {f}" for f in filed)
                                 + f"\n\nNot filed, a resume files them: {x}\n\n{rest}{gaps}\n\n{PENDING_MARK}{pending_json(items[i:])} -->\n")
                raise
            filed.append(entry)
            issues += [number] if number else []
        e.comment_pr(n, "**Follow-ups filed**\n\n" + ("\n".join(f"- {x}" for x in filed) or "none") + gaps + "\n")
        if not posted and read_record(pr.get("body") or ""):  # the FOLLOWUP node ran after the merge, and no redraw follows it
            f = e.body_file("pr-body.md", with_usage(pr["body"], node.USAGE))
            e.write("record the FOLLOWUP node's usage on the pull request", argv_for("gh", "pr", "edit", str(n), "-R", e.slug, "--body-file", f))
        return issues

    @staticmethod
    def leftovers(rec, recs):
        """([(residue item, its route)], [(finding line, finding)]): the leftovers a landing files, its record's residue not
        filed already and one finding per defect, as the latest round reported it: the newest record's L findings, the L
        findings not routed `fix-now` of the record a fix-now round answered (its `fix-now` ones drop out unless a later round
        re-raises them) and the later rounds' OUTSIDE ones."""
        fixed_now = rec.get("fix_now") if isinstance(rec.get("fix_now"), dict) else {}
        picked = {}
        for r in recs:
            for f in r["findings"]:
                if ((r is recs[-1] and sev(f) == "L") or (r["round"] > 1 and outside(f))
                        or (r["round"] == fixed_now.get("round") and sev(f) == "L" and not fix_now(f))):
                    picked[finding_key(f)] = {**f, "carried": r.get("rulings") or []}
        kept = [str(x) for x in rec.get("residue", []) if not re.search(r"(?i)\b(filed|tracked|see|opened)\b.*#\d+", str(x))]  # filed already
        return ([(x, residue_route(recs, x)) for x in kept],
                [(f"{sev(f)} {f.get('file')}:{f.get('line')} {f.get('claim')} (evidence: {f.get('evidence')})", f) for f in picked.values()])

    @staticmethod
    def leftover(text, item, later=False):
        """A leftover as the FOLLOW-UP node is handed it: its text and the route it is filed under, the run saying when
        that is not the route the review gave it."""
        to, why = filing_route(item, later)
        if why:
            say(f"  leftover {' '.join(text.split())[:120]!r}: {why}, so it is filed as `{to}`")
        if to == "ruled-out":
            url = str(item["ruling"]).strip()
            say(f"  leftover {' '.join(text.split())[:120]!r}: ruled out by {url}, so it is not filed")
            return {"text": text, "route": to, "reason": "", "ruling": url}
        return {"text": text, "route": to, "reason": reason(item), **({"refused": why} if given_route(item) == "ruled-out" and why else {})}

    def after_review(self, pr, recs):
        """The `sha subject` lines of the commits on the merged pull request's head after the head its last review record read;
        none when that head is the record's, or either is unknown."""
        head, last = pr.get("headRefOid") or "", recs[-1]["sha"] if recs else ""
        if not (head and last) or head == last:
            return []
        self.env.git("fetch", "origin", f"refs/pull/{pr['number']}/head", check=False)  # the branch is deleted by now; GitHub keeps this ref
        r = self.env.git("log", "--format=%H %s", f"{last}..{head}", check=False)
        if r.code != 0:
            say(f"[11] the commits after the last review ({last[:7]}..{head[:7]}) cannot be read, so no item may be answered resolved: {r.text}")
            return []
        return r.out.splitlines()

    def resolved(self, answers, handed, after, sha):
        """The handed items the node answered `resolved` that the driver admits, item number to its evidence line, and a line for
        each answer it refuses: one needs a moved head, a commit that landed after the last review, and a fragment that greps at
        the merge commit, or the node could drop a real finding unseen. The first answer naming an item decides it, as in `written`."""
        commits, done, refused, seen = [c.split(" ", 1)[0] for c in after], {}, [], set()
        for a in answers:
            a = a if isinstance(a, dict) else {}
            k, commit, frag = str(a.get("item", "")).strip(), str(a.get("commit") or "").strip().lower(), str(a.get("fragment") or "")
            if not (k.isdigit() and 1 <= int(k) <= len(handed)) or int(k) in seen:
                continue
            seen.add(int(k))
            hit = [c for c in commits if len(commit) >= 7 and c.startswith(commit)]
            why = ("no commit landed after the last review" if not after
                   else f"it names {commit or 'no commit'}, not one commit that landed after the last review" if len(hit) != 1
                   else "its fragment is empty or spans lines" if not frag.strip() or "\n" in frag
                   else f"its fragment {frag!r} does not grep at {sha[:7]}"
                   if self.env.git("grep", "-q", "-F", "-e", frag, sha, "--", check=False).code != 0 else "")
            text = " ".join(handed[int(k) - 1]["text"].split())[:120]
            if why:
                say(f"  leftover {k}: the FOLLOWUP node answered it resolved, refused ({why}), so it is filed")
                refused.append(f"{text}: {why}")
            else:
                done[int(k)] = f"{text}: resolved by {hit[0][:7]}, {frag!r} greps at {sha[:7]}"
        return done, refused

    @staticmethod
    def merges(handed, by, skip):
        """({entry's item: the other items it covers}, a line per merge refused): the items an entry's `merged` names, admitted
        only for an `issue` item into an `issue` entry, neither resolved nor merged already, so no leftover drops unseen. Each
        line ends with what became of the item once every merge is read: filed on its own, merged into another, or resolved."""
        into, held_back = {}, []
        for k, a in by.items():
            for m in a.get("merged") if isinstance(a.get("merged"), list) else []:
                m = str(m).strip()
                j = int(m) if m.isdigit() and 1 <= int(m) <= len(handed) else 0
                if j == k or j in into.get(k, ()):  # a number the entry repeats is the merge it made already
                    continue
                held = next((t for t, js in into.items() if k in js or j in js), None)
                why = ("it names no handed leftover" if not j
                       else "it was answered resolved" if j in skip
                       else f"item {k} was answered resolved and files no issue" if k in skip
                       else f"only `issue` items merge, and item {j} is `{handed[j - 1]['route']}` and item {k} `{handed[k - 1]['route']}`"
                       if handed[j - 1]["route"] != "issue" or handed[k - 1]["route"] != "issue"
                       else f"one of them is merged into item {held} already" if held
                       else f"item {j} covers other leftovers already" if j in into else "")
                if why:
                    held_back.append((m, j, k, why))
                else:
                    into.setdefault(k, []).append(j)
        refused = []
        for m, j, k, why in held_back:
            t = next((t for t, js in into.items() if j in js), None)
            fate = ("nothing merges" if not j else "it is resolved, not filed" if j in skip
                    else f"it is merged into item {t}" if t else "it is filed on its own")
            what = " ".join(handed[j - 1]["text"].split())[:120] if j else f"item {m!r}"
            say(f"  leftover {m}: the FOLLOWUP node merged it into item {k}, refused ({why}), so {fate}")
            refused.append(f"{what}: merged into item {k}, refused: {why}, so {fate}")
        return into, refused

    @staticmethod
    def written(handed, answers, skip=()):
        """(items, merges refused): one item to file per handed leftover not in `skip` nor merged into another, under the route
        the driver read: the node's title, body and labels for its number, the first entry naming it, or the leftover's own text
        where the node wrote none, its body naming each leftover a merge adds to it. No answer moves its route."""
        by = {}
        for a in answers:
            k = str(a.get("item") if isinstance(a, dict) else "").strip()
            if k.isdigit() and 1 <= int(k) <= len(handed) and str(a.get("title") or "").strip():
                by.setdefault(int(k), a)
        into, refused = Run.merges(handed, by, skip)
        merged = {j for js in into.values() for j in js}
        out = []
        for k, h in enumerate(handed, 1):
            if k in skip or k in merged:
                continue
            a, own = by.get(k), " ".join(h["text"].split())[:100]
            if a is None:
                say(f"  leftover {k}: the FOLLOWUP node wrote no issue for it, so it is filed with its own text")
                a = {"title": own, "body": h["text"] + "\n", "labels": []}
            title = str(a["title"]).strip()
            if h["route"] != "ledger" and (title.lower() == "cleanup" or title.lower().startswith("cleanup: ")):  # the ledger lookup would find it
                say(f"  leftover {k}: the FOLLOWUP node titled it {title!r}, a ledger's title, so it is titled with its own text")
                title = own
            it = {"title": title, "body": str(a.get("body") or ""), "labels": a.get("labels") or [], "route": h["route"]}
            if k in into:  # the covered texts ride in the item, so a resume's comment names them too
                covers = [" ".join(handed[j - 1]["text"].split()) for j in [k] + into[k]]
                say(f"  leftover(s) {', '.join(map(str, into[k]))}: merged into item {k}, filed as one issue")
                it["body"] = it["body"].rstrip("\n") + "\n\nThis issue covers these leftovers of the landing:\n\n" + "\n".join(f"- {c}" for c in covers) + "\n"
                it["covers"] = [c[:120] for c in covers]
            out.append(it)
        return out, refused

    def file_follow_up(self, it, sha, areas, types, pr):
        """Files one item under its route and returns its comment entry, with an indented line per leftover a merged item covers,
        and, for route `issue`, the filed issue's number; an item
        whose anchors do not resolve at the merge commit is filed with those findings in its body and its entry, for triage to
        re-point. An issue of its own opens with the `Filed by the follow-up of #<pr>` line that marks it a later generation."""
        e = self.env
        title, body = str(it.get("title") or "").strip(), str(it.get("body") or "")
        cleanup = title == "Cleanup" or title.startswith("Cleanup: ")
        route = it.get("route") or ("ledger" if cleanup else "issue")  # an unfiled item a comment from before routes carries
        ledger = route == "ledger"
        if ledger and not cleanup:  # the ledger of the area the node names, else the run's, else the one ledger
            low = {str(x).lower(): str(x) for x in areas}
            area = next((low[str(x).lower()] for x in it.get("labels") or [] if str(x).lower() in low), None) or next(iter(self.areas), None)
            title = f"Cleanup: {area}" if area else "Cleanup"
        body = re.sub(r"(?m)^(?:Size|Flow|Doc impact on close):[^\n]*\n?", "", body)  # triage stamps these lines
        if not ledger:
            body = f"{FOLLOW_UP_MARK}{pr}\n\n{body}"
        dead, note = self.env.dead_anchors(body, sha), ""
        if dead:
            note = f" — {title}, filed with anchors that do not resolve at {sha[:7]}: {'; '.join(dead)}"
            say(f"  follow-up {title!r} is filed with anchors that do not resolve at {sha[:7]}: {'; '.join(dead)}")
            body = body.rstrip("\n") + f"\n\nThese anchors did not resolve at the merge commit {sha[:7]}:\n\n" + "\n".join(f"- {x}" for x in dead) + "\n"
        f = e.body_file("followup.md", body)
        labels = ["idea" if route == "idea" else "needs-triage"]
        if not ledger:  # the node's area and type labels in the binding's spelling, one type at most; the run's areas when it names no area
            low, typed, kept = {str(x).lower(): str(x) for x in areas + types}, {str(x).lower() for x in types}, []
            for l in dict.fromkeys(str(x).lower() for x in it.get("labels") or []):
                if l in low and not (l in typed and any(k.lower() in typed for k in kept)):
                    kept.append(low[l])
            labels += kept + ([] if any(l.lower() not in typed for l in kept) else self.areas)
        if ledger:
            hits = [h for h in e.gh_json("issue", "list", "--search", f"{title} in:title", "--state", "all", "--limit", "200", "--json", "number,title,state")
                    if str(h.get("title")).lower() == title.lower()]
            hit = next((h for h in hits if h.get("state") != "CLOSED"), hits[0] if hits else None)
            if hit:
                num, how = str(hit["number"]), "appended"
                if hit.get("state") == "CLOSED":
                    how = "reopened"
                    e.write(f"reopen ledger #{num}", argv_for("gh", "issue", "reopen", num, "-R", e.slug, "--comment", body))
                else:
                    e.write(f"append to ledger #{num}", argv_for("gh", "issue", "comment", num, "-R", e.slug, "--body-file", f))
                return f"#{num} {hit['title']} ({how}) (route: ledger)" + note, None
            area = title[len("Cleanup: "):] if title != "Cleanup" else ""
            known = next((str(x) for x in areas if str(x).lower() == area.lower()), None) if area else None
            labels += ["umbrella"] + ([known] if known else [])
        r = e.create_issue(f"file follow-up {title!r}", title, body, labels, e.runtime.assignees)
        unlabelled = f", without the label {area!r}, which [labels].area does not declare" if ledger and area and not known else ""
        url = r.out.strip().splitlines()[-1] if r.out.strip() else title
        number = re.search(r"/issues/(\d+)$", url) if route == "issue" else None  # gh issue create prints the new issue's URL last
        if route == "issue" and not number:
            say(f"  follow-up {title!r}: gh printed no issue URL, so it is not triaged")
        covers = "".join(f"\n  - merges: {c}" for c in it.get("covers") or [])
        return (url + (f" (ledger filed{unlabelled})" if ledger else "") + f" (route: {route})" + note + covers), number and int(number.group(1))

    def tick_part(self):
        if not self.k:
            return
        e = self.env
        body = e.gh_json("issue", "view", str(self.n), "--json", "body")["body"] or ""
        new = with_part_ticked(body, self.k)
        if new != body:
            e.write(f"tick part {self.k}", argv_for("gh", "issue", "edit", str(self.n), "-R", e.slug, "--body-file", e.body_file("issue-body.md", new)))

    # ---- the direct lane (2a)
    def direct_eligible(self):
        paths = re.findall(r"`([^`\s]+/[^`\s]+|[^`\s]+\.\w+)`", self.body)
        if not paths:
            return False
        r = self.env.run(script("ouro-binding.py", "direct", *paths, "--binding", str(self.env.main / ".claude" / "ouro.toml")), cwd=self.env.main)
        return r.code == 0

    def direct_blocked(self):
        """Why the lane cannot use the main checkout, or None: it is on the default branch, clean, at origin's tip or holding only this issue's unpushed commits."""
        e = self.env
        branch = e.git("rev-parse", "--abbrev-ref", "HEAD").out.strip()
        if branch != e.default:
            return f"the main checkout is on {branch}, not {e.default}"
        if e.git("status", "--porcelain", "-z").out:
            return "the main checkout has uncommitted changes"
        if e.git("rev-parse", "HEAD").out.strip() != e.git("rev-parse", f"origin/{e.default}", check=False).out.strip() and not self.lane_commits_ahead():
            return f"the main checkout's HEAD is not origin/{e.default}"
        return None

    def lane_commits_ahead(self):
        """Accept this issue's unpushed commits or one explicitly linked prepared revert."""
        e = self.env
        base = f"origin/{e.default}"
        if e.git("merge-base", "--is-ancestor", base, "HEAD", check=False).code != 0:
            return False
        ahead = e.git("rev-list", f"{base}..HEAD").out.splitlines()
        if len(ahead) == 1 and self.lane_is_revert(ahead[0]):
            record = self.lane_provenance(ahead[0])
            return (record["stage"] == "revert" and record["base"] == e.git("rev-parse", base).out.strip()
                    and e.git("rev-parse", f"{ahead[0]}^").out.strip() == record["base"])
        msgs = [m for m in e.git("log", "--format=%B%x00", f"{base}..HEAD").out.split("\0") if m.strip()]
        return bool(msgs) and all(re.search(rf"(?m)^Fixes #{self.n}\s*$", m) for m in msgs)

    def direct(self):
        e = self.env
        self._note(lane="direct")
        say("[2a] direct: every path sits inside [ship].direct")
        ahead = e.git("rev-parse", "HEAD").out.strip() != e.git("rev-parse", f"origin/{e.default}").out.strip()
        overlap = caller_source_writable(e.main)
        if e.dry:
            if overlap:
                say(f"  would: use the ordinary PR flow before BUILD: {overlap}")
                return 0
            say(("  would: no BUILD, the main checkout already holds this issue's unpushed commit(s); gates the diff selects, "
                 if ahead else f"  would: BUILD node in the main checkout, gates the diff selects, commit with Fixes #{self.n} on {e.default}, ")
                + f"{sh.cmdline(script('Push-Direct.ps1', '-Issue', str(self.n)))}, watch the default branch's run")
            return 0
        self.in_lane, self.tree = True, worktrees.Tree(e, e.main, self.branch)
        before = e.git("rev-parse", f"origin/{e.default}").out.strip()
        if overlap:
            say(f"[2a] direct: {overlap}; using the ordinary PR flow before BUILD")
            return self.lane_fallback(self.tree.head())
        if ahead:
            say("[2a] direct: the main checkout holds this issue's unpushed commit(s): shipped without a build")
        else:
            try:
                validation.check_platform()
            except DriverError as error:
                say(f"[2a] direct: inline caller execution is unproved ({error}); using the ordinary PR flow before BUILD")
                return self.lane_fallback(before)
            self.lane_build_record = self.lane_record("parent", None)
            built = self.build(track=False)
            facts = self.build_facts(evidence=False)
            if facts["manual"] or facts["manual_applied"]:
                say("[2a] direct: the build has manual steps, which the lane cannot carry")
                return self.lane_fallback(built)
            if self.base_check(built):
                say("[2a] direct: the change's tests pass without the fix, and the lane has no fix round")
                return self.lane_fallback(built)
        trace = dict(stage="parent", parent=None)
        if ahead and (self.lane_coordinated() or self.lane_is_revert("HEAD")
                      or "Ouro-Direct: " in e.git("log", "-1", "--format=%B").out):
            trace = self.lane_provenance("HEAD")
        publication_head = self.tree.head()
        sha = self.lane_ship(before, stage=trace["stage"])
        if trace["stage"] == "revert":
            return self.lane_revert_stop(sha, trace["parent"])
        if sha is None:
            return self.lane_fallback(publication_head)
        return self.lane_after(sha, trace["parent"], trace["stage"])

    def lane_after(self, sha, parent=None, stage="parent"):
        """The default branch's run on the shipped `sha`: green ends the lane, a red run gets one fix commit, a second red is reverted."""
        e = self.env
        if stage == "revert":
            return self.lane_revert_stop(sha, parent)
        state, url, tail = self.lane_watch(sha)
        if state != "red":
            self.claim.update(f"landed: {sha}" if state == "green" else f"direct: {sha}; waiting on checks", close=state == "green")
            return 0
        if overlap := caller_source_writable(e.main):
            raise Refused(f"direct repair is unsafe: {overlap}; preserve the publication and execution chain for an isolated PR repair")
        self.claim.update(f"direct checks red: {sha}")
        head = e.git("rev-parse", "HEAD").out.strip()
        if (head != e.git("rev-parse", f"origin/{e.default}").out.strip()
                and e.git("merge-base", "--is-ancestor", f"origin/{e.default}", head, check=False).code == 0
                and self.lane_is_revert(head)):
            trace = self.lane_provenance(head)
            if trace["parent"] != sha or self.direct_blocked():
                raise DriverError("the unpushed direct revert cannot be reconciled; claim retained")
            pushed = self.lane_ship(e.git("rev-parse", f"{head}^").out.strip(), stage="revert")
            return self.lane_revert_stop(pushed, sha)
        # A published head can be watched from an older checkout. Repair alone needs
        # a clean default checkout at origin, after claim admission in go().
        if (head != e.git("rev-parse", f"origin/{e.default}").out.strip()
                and e.git("rev-parse", "--abbrev-ref", "HEAD").out.strip() == e.default
                and not e.git("status", "--porcelain", "-z").out
                and e.git("merge-base", "--is-ancestor", head, f"origin/{e.default}", check=False).code == 0):
            e.git("merge", "-q", "--ff-only", f"origin/{e.default}")
        why = self.direct_blocked()
        if why:
            self.stop_issue("open decision", f"The default branch's run on the direct commit {sha[:7]} is red ({url}), and the lane's "
                            f"fix cannot be built in the main checkout: {why}.", 3)
        if parent:
            # A resumed fix has already spent the lane's one fix, even across invocations.
            state1, url1, _ = self.lane_watch(parent)
            if state1 != "red":
                raise DriverError("the direct parent failure cannot be reconciled; claim retained")
            self.lane_revert([sha, parent], [url1, url])
            return 0
        say(f"[2a] direct: the default branch's run is red ({url}): one fix commit through the lane")
        head = e.git("rev-parse", "HEAD").out.strip()
        if head != e.git("rev-parse", f"origin/{e.default}").out.strip():
            # A scope refusal leaves the committed fix in place. Git identifies it;
            # board/cache metadata cannot authorize another fix or skip publication checks.
            if not self.lane_commits_ahead() or self.lane_parent(head) != sha:
                raise DriverError("the unpushed direct fix cannot be reconciled; claim retained")
            # The failed parent identifies this execution; the recorded base scopes its repair.
            publication_base = self.lane_provenance(head)["base"]
            say("[2a] direct: reusing this issue's unpushed fix without a build")
        else:
            publication_base = head
            self.lane_build = ("fix", sha)
            self.lane_build_record = self.lane_record("fix", sha)
            self.build(findings=f"the default branch's run {url} is red at {sha[:7]}; the failure in its log:\n{tail}", track=False)
        publication_head = self.tree.head()
        fix = self.lane_ship(publication_base, stage="fix")
        if fix is None:
            return self.lane_fallback(publication_head)
        state, url2, tail = self.lane_watch(fix)
        if state != "red":
            self.claim.update(f"landed: {fix}" if state == "green" else f"direct: {fix}; waiting on checks", close=state == "green")
            return 0
        say(f"[2a] direct: the fix's run is red too ({url2}): both commits are reverted through the lane")
        self.claim.update(f"direct checks red: {fix}")
        self.lane_revert([fix, sha], [url, url2])
        return 0

    def lane_fixes(self, head):
        return bool(re.search(rf"(?m)^Fixes #{self.n}\s*$",
                              self.env.git("log", "-1", "--format=%B", head).out))

    def lane_is_revert(self, head):
        return bool(re.fullmatch(rf"Revert the direct commits for #{self.n}(?: \(#\d+\))?",
                                 self.env.git("log", "-1", "--format=%s", head).out.strip()))

    def lane_coordinated(self):
        return bool(self.claim.config and not self.env.dry
                    and os.environ.get(self.claim.config.credential_env))

    def lane_record(self, stage, parent):
        """Only new driver commits receive provenance; never amend historical evidence."""
        e = self.env
        try:
            execution = self.lane_provenance(parent)["execution"] if parent else uuid.uuid4().hex
        except DriverError:
            if (self.lane_coordinated()
                    or "Ouro-Direct:" in e.git("log", "-1", "--format=%B", parent).out):
                raise
            # Legacy disabled-lane commits never required an execution record.
            return ""
        record = dict(issue=self.n, execution=execution, stage=stage, parent=parent,
                      base=e.git("rev-parse", "HEAD").out.strip())
        return "\nOuro-Direct: " + json.dumps(record, sort_keys=True) + "\n"

    def lane_merged_direct(self):
        """GitHub identifies the vehicle; Git proves its exact merged head and base."""
        e = self.env
        prs = e.gh_json("pr", "list", "--head", f"direct/{self.n}", "--state", "merged",
                        "--limit", "100", "--json", "state,headRefOid,mergeCommit,baseRefName")
        merged = {}
        first_parent = set(e.git("rev-list", "--first-parent", f"origin/{e.default}").out.splitlines())
        publications = {}
        for pr in prs:
            source, publication = pr.get("headRefOid"), (pr.get("mergeCommit") or {}).get("oid")
            if isinstance(source, str) and isinstance(publication, str):
                publications.setdefault(source, set()).add(publication)
        for pr in prs:
            sha = (pr.get("mergeCommit") or {}).get("oid")
            head = pr.get("headRefOid")
            if (pr.get("state") != "MERGED" or pr.get("baseRefName") != e.default
                    or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
                    or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
                    or sha == head or sha not in first_parent or len(publications[head]) != 1):
                continue
            parents = e.git("rev-list", "--parents", "-n", "1", sha, check=False).out.split()
            lines = re.findall(r"(?m)^Ouro-Direct: (.+)$", self.message(head, check=False))
            if len(lines) != 1 or len(parents) not in (2, 3):
                continue
            if len(parents) == 3:
                if parents[2] == head:
                    merged[sha] = head
                continue
            # A custom squash message carries no execution record. Require the
            # source's exact recorded delta at the publication's actual parent;
            # equal final trees alone would admit unrelated/reused branch heads.
            try:
                record = json.loads(lines[0])
                base = record["base"]
                if record["issue"] != self.n or not re.fullmatch(r"[0-9a-f]{40}", base):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            parent = parents[1]
            if (e.git("merge-base", parent, head, check=False).out.strip() != base
                    or self.is_ancestor(head, parent) == 0):
                continue
            # Compare the actual clean merge result, not patch/blob identities:
            # disjoint upstream edits in the same file change both blob IDs.
            # merge-tree writes objects only; it never touches an index/worktree.
            result = e.git("merge-tree", "--write-tree", parent, head, check=False)
            tree = result.out.strip()
            if (result.code == 0 and re.fullmatch(r"[0-9a-f]{40}", tree)
                    and tree == e.git("rev-parse", sha + "^{tree}").out.strip()
                    and tree != e.git("rev-parse", parent + "^{tree}").out.strip()):
                merged[sha] = head
        return merged

    def lane_provenance(self, head):
        """Git/merge-body evidence scopes the one fix to one execution, never a board cache."""
        e = self.env
        def read(sha):
            lines = re.findall(r"(?m)^Ouro-Direct: (.+)$", self.message(sha))
            if not lines:
                source = self.lane_merged_direct().get(e.git("rev-parse", sha).out.strip())
                if source:
                    return self.lane_provenance(source)
            try:
                record = json.loads(lines[0]) if len(lines) == 1 else {}
                if (record["issue"] != self.n or not re.fullmatch(r"[0-9a-f]{32}", record["execution"])
                        or record["stage"] not in ("parent", "fix", "revert")
                        or not re.fullmatch(r"[0-9a-f]{40}", record["base"])
                        or self.is_ancestor(record["base"], sha) != 0):
                    raise ValueError()
                return record
            except (KeyError, TypeError, ValueError):
                raise DriverError("direct execution provenance is missing or ambiguous; reconcile the Git execution chain manually before retrying; no BUILD or publication permitted") from None
        record = current = read(head)
        expected = {"revert": "fix", "fix": "parent", "parent": None}
        sha = head
        while expected[current["stage"]]:
            parent = current.get("parent")
            if not isinstance(parent, str) or not re.fullmatch(r"[0-9a-f]{40}", parent):
                raise DriverError("invalid direct parent provenance; claim retained")
            prior = read(parent)
            if (prior["stage"] != expected[current["stage"]] or prior["execution"] != record["execution"]
                    or self.is_ancestor(parent, sha) != 0):
                raise DriverError("direct execution chain cannot be reconciled; claim retained")
            sha, current = parent, prior
        if current.get("parent") is not None:
            raise DriverError("direct parent exceeds the one-fix limit; claim retained")
        return record

    def message(self, sha, check=True):
        """A commit's message, read once per full commit id."""
        if sha in self.messages:
            return self.messages[sha]
        r = self.env.git("log", "-1", "--format=%B", sha, check=check)
        if r.code == 0 and re.fullmatch(r"[0-9a-f]{40}", sha):
            self.messages[sha] = r.out
        return r.out

    def is_ancestor(self, a, b):
        """`merge-base --is-ancestor`'s exit; a definite answer for two full commit ids is kept."""
        if (a, b) in self.ancestry:
            return self.ancestry[(a, b)]
        code = self.env.git("merge-base", "--is-ancestor", a, b, check=False).code
        if code in (0, 1) and all(re.fullmatch(r"[0-9a-f]{40}", x) for x in (a, b)):
            self.ancestry[(a, b)] = code
        return code

    def lane_parent(self, head):
        return self.lane_provenance(head)["parent"]

    def lane_prepare(self, base, head, stage, *, check=True):
        """Reconstruct actual scope from Git and the issue's area labels for publication or a resumed wait."""
        e = self.env
        if not (self.claim.config and not e.dry and os.environ.get(self.claim.config.credential_env)):
            return
        paths = [x for x in e.git("diff", "--no-renames", "--name-only", "-z", f"{base}..{head}").out.split("\0") if x]
        self.claim.prepare(base, head, paths, self.areas, stage, check=check)

    def lane_ship(self, prev, stage="parent"):
        """The public publisher checks the whole range, then ships or selects the existing PR fallback."""
        if overlap := caller_source_writable(self.env.main):
            raise Refused(f"direct publication is unsafe: {overlap}; use an isolated PR flow")
        e = self.env
        if self.build_facts(evidence=False)["validation_pending"]:
            raise DriverError("direct lane does not support pending validation; nothing pushed")
        head = e.git("rev-parse", "HEAD").out.strip()
        required = set(granted_acceptance(self))
        expected_base = None
        if required:
            expected_base = e.git("rev-parse", f"origin/{e.default}").out.strip()
            planned = e.run(script("ouro-direct.py", "--repo", str(e.main), "--base", expected_base, "--head", head), cwd=e.main)
            try:
                plan = json.loads(planned.out)
                root = Path(e.ob.plugin_root() or sh.PLUGIN).as_posix()
                floor = {row["run"].replace(e.ob.OURO_TOKEN, root) for row in plan["commands"]}
                if (planned.code != 0 or plan["eligible"] is not True or plan["kind"] != "plan"
                        or plan["base"] != expected_base or plan["head"] != head or not required <= floor):
                    say("[2a] direct: explicit acceptance is outside the trusted mandatory floor; using the ordinary PR flow")
                    return None
            except (ValueError, KeyError, TypeError):
                raise DriverError("the direct policy returned no structural acceptance obligations; nothing pushed") from None
        # The public publisher owns the trusted whole-range policy and mandatory
        # local floor. A typed PR refusal reaches the ordinary worktree flow.
        self.lane_prepare(prev, head, stage)
        p = self.env.run(script("Push-Direct.ps1", "-Issue", str(self.n), "-ExpectedHead", head,
                               *(["-ExpectedBase", expected_base] if expected_base else [])), cwd=e.main)
        out = parse_direct(p.out)
        packets = re.findall(r"(?m)^direct-checks: (.+)$", p.out)
        if packets:
            try:
                rows = json.loads(packets[0]) if len(packets) == 1 else None
                if (not isinstance(rows, list) or not rows or any(not isinstance(row, dict)
                        or not isinstance(row.get("cmd"), str) or not row["cmd"]
                        or type(row.get("exit")) is not int or row["exit"] != 0 or row.get("sha") != head for row in rows)):
                    raise ValueError()
            except (ValueError, TypeError):
                raise DriverError("the direct publisher returned malformed current-head check results") from None
            self.gate_log, self.skipped = rows, []  # Ordinary direct results, never caller receipts.
            self._note(gates_total=len(rows))
            for row in rows:
                say(f"[5] gate `{row['cmd']}`: exit {row['exit']}")
        if p.code != 0 and not out["pushed"]:
            self.claim.update("direct push failed; nothing pushed")
            say(f"[2a] direct: Push-Direct.ps1 stopped before a push: {p.text.splitlines()[-1] if p.text else p.code}")
            return None
        if p.code != 0:
            e.git("fetch", "origin", check=False)
            say("[2a] direct: post-push follow-up failed; origin is fetched and local state is preserved")
        elif out["vehicle"] not in ("push", "pr"):
            raise DriverError(f"{sh.cmdline(p.argv)} exited 0 without a vehicle line: {p.text}")
        self.claim.update("direct pushed; waiting on merge/checks")
        return self.lane_pr(head) if out["vehicle"] == "pr" else head

    def lane_pr(self, head):
        """vehicle: pr. The commits are on direct/<N>: a pull request with the commit message as its body, then lane_finish; the merge commit's sha."""
        e = self.env
        branch = f"direct/{self.n}"
        msg = without_build_lines(e.git("log", "-1", "--format=%B", head).out)
        subject = msg.splitlines()[0]
        if f"Fixes #{self.n}" not in msg and not subject.startswith("Revert"):
            msg += f"\n\nFixes #{self.n}"
        body = e.body_file("direct-pr.md", msg + "\n")
        e.git("fetch", "origin", check=False)
        e.write("open the pull request", argv_for("gh", "pr", "create", "-R", e.slug, "--base", e.default, "--head", branch, "--title", subject, "--body-file", body))
        pr = self.find_pr(branch)
        if pr is None:
            raise DriverError(f"gh pr create ran but no pull request reads back for {branch}")
        return self.lane_finish(pr, subject, body)

    def lane_finish(self, pr, subject, body):
        """The open pull request's checks, then its merge: the merge commit's sha."""
        e = self.env
        branch = f"direct/{self.n}"
        n = pr["number"]
        head = e.gh_json("pr", "view", str(n), "--json", "headRefOid").get("headRefOid") or ""
        if not e.pr_checks():  # every selected gate ran here; the merge script refuses a pull request no check ran on
            say(f"[2a] direct: no workflow at origin/{e.default} names pull_request, so #{n} gets no check: it waits for the owner's merge on GitHub")
            raise Stopped(0)
        w = self.watch_pr(n, head, e.main)
        if w.code is None:
            say(f"[2a] direct: the checks on #{n} are still running: merge it once they are green, or close it")
            raise Stopped(0)
        if w.code != 0:
            raise DriverError(f"the checks on #{n} are not green: {w.text}")
        sha = self.merge_pr(n, f"{subject} (#{n})", body, e.main, head)
        if sha is None:
            raise DriverError(f"#{n} conflicts with {e.default}: sync the direct/{self.n} branch by hand, then invoke `run {self.n}` again")
        e.git("fetch", "origin", check=False)
        if e.git("rev-parse", "--abbrev-ref", "HEAD").out.strip() == e.default:
            e.git("merge", "-q", "--ff-only", f"origin/{e.default}", check=False)
        e.git("branch", "-d", branch, check=False)
        say(f"[2a] direct: #{n} merged as {sha}")
        return sha

    def lane_watch(self, sha):
        """(state, run url, the failure in its log): the default branch's run on `sha` is green, still running, or red."""
        e = self.env
        r = self.env.run(script("Watch-PullRequestChecks.ps1", "-Sha", sha), cwd=e.main, timeout=watch_limit())
        if r.code is None:
            say(f"[2a] direct: the run on {sha[:7]} is still running: invoke `run {self.n}` again")
            return "running", None, ""
        if r.code == 0:
            say(f"[2a] direct: {sha[:7]} is on {e.default} and its run is green")
            return "green", None, ""
        bad = BAD_RUN.findall(r.text)
        if not bad:
            raise DriverError(f"{sh.cmdline(r.argv)} failed (exit {r.code}): {r.text}")
        url = e.gh_json("run", "view", bad[0][0], "--json", "url")["url"]
        log = e.ghr("run", "view", bad[0][0], "--log-failed", check=False).text
        return "red", url, failure_extract(log)

    def lane_revert(self, shas, urls):
        """Two red runs: one revert commit of both, pushed the same way, the issue reopened if it closed, then the stop."""
        e = self.env
        record = self.lane_record("revert", shas[0])
        # Mainline 1 also accepts ordinary commits; keep one abortable sequence.
        r = e.git("revert", "--no-commit", "-m", "1", *shas, check=False)
        if r.code != 0:
            e.git("revert", "--abort", check=False)
            raise DriverError(f"cannot revert {' '.join(s[:7] for s in shas)}: {r.text}")
        tip = e.git("rev-parse", "HEAD").out.strip()
        e.git("commit", "-q", "-F", e.body_file("revert-msg.txt", f"Revert the direct commits for #{self.n}\n\nThe default branch's runs on both were red: {urls[0]} and {urls[1]}.\n" + record))
        pushed = self.lane_ship(tip, stage="revert")
        return self.lane_revert_stop(pushed, shas[0], urls, parent=shas[1])

    def lane_stop_complete(self, pushed):
        marker = f"<!-- ouro-direct-stop: {pushed} -->"
        if not any(marker in c.get("body", "").splitlines() for c in self.issue.get("comments") or []):
            return False
        trace = self.lane_provenance(pushed)
        if trace["stage"] != "revert":
            return False
        fix = trace["parent"]
        parent = self.lane_parent(fix)
        prefix = (f"**Stop:** open decision\n\nThe direct commit {parent[:7]} and its one fix {fix[:7]} "
                  "each left the default branch's run red: ")
        trusted = self.env.trusted()
        return any((c.get("author") or {}).get("login", "").lower() in trusted
                   and c.get("body", "").startswith(prefix)
                   and f"Both are reverted in {pushed[:7]}." in c.get("body", "").splitlines()
                   and marker in c.get("body", "").splitlines()
                   for c in self.issue.get("comments") or [])

    def lane_revert_stop(self, pushed, fix, urls=None, parent=None):
        e = self.env
        if parent is None:
            parent = self.lane_parent(fix)
        if urls is None:
            urls = [self.lane_watch(sha)[1] for sha in (parent, fix)]
        # The final comment acknowledges completion after labels and reopen.
        # Failed/ambiguous requests are safe to repeat using the published Git head.
        argv = argv_for("gh", "issue", "edit", str(self.n), "-R", e.slug)
        for label in ("agent-ready", "trivial", "checkpoint"):
            if label in self.labels:
                argv += ["--remove-label", label]
        e.write("swap agent-ready -> needs-ruling", argv + ["--add-label", "needs-ruling"])
        if e.gh_json("issue", "view", str(self.n), "--json", "state")["state"] == "CLOSED":
            e.write(f"reopen #{self.n}", argv_for("gh", "issue", "reopen", str(self.n), "-R", e.slug))
        content = (f"The direct commit {parent[:7]} and its one fix {fix[:7]} each left the default branch's run red: {urls[0]} and {urls[1]}.\n\n"
                   + (f"Both are reverted in {pushed[:7]}.\n\n<!-- ouro-direct-stop: {pushed} -->" if pushed else
                      "Both are reverted in a commit the lane could not push; it is in the main checkout, unpushed."))
        if not pushed or not self.lane_stop_complete(pushed):
            e.comment_issue(self.n, f"**Stop:** open decision\n\n{content}\n")
        self.claim.update("stopped: open decision", close=True)
        say("stopped: open decision")
        raise Stopped(3)

    def lane_fallback(self, expected_head=None):
        """Nothing was pushed: the commit moves to a worktree branch, the main checkout goes back to origin's tip, the run goes on as express or tighter."""
        e = self.env
        say("[2a] direct: the commit moves to a worktree and the run continues as express")
        target = e.main / ".claude" / "worktrees" / self.dirname
        node.worktree_readiness(runtime_for(self), e.main, target, self.branch, "HEAD")
        base = e.git("rev-parse", f"origin/{e.default}").out.strip()
        if (not expected_head or e.git("rev-parse", "HEAD").out.strip() != expected_head
                or e.git("status", "--porcelain", "-z", "--untracked-files=all").out):
            raise Refused("direct fallback inputs changed or are dirty; preserve and reconcile the main checkout before resuming")
        flags = e.git("ls-files", "-v", "-z").out.split("\0")
        restore = e.git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
                        expected_head, base).out.split("\0")
        ignored = e.git("ls-files", "--others", "--ignored", "--exclude-standard", "-z").out.split("\0")
        if (any(row[:1].islower() or row.startswith("S ") for row in flags)
                or any(a and b and (a == b or a.startswith(b + "/") or b.startswith(a + "/"))
                       for a in ignored for b in restore)):
            raise Refused("direct fallback has hidden or overlapping ignored inputs; preserve and reconcile the main checkout")
        # The existing issue branch preserves H before leaving the default
        # checkout. Ordinary checkouts preserve late edits/ignored collisions;
        # the expected-old update cannot erase a concurrent default-branch H2.
        e.git("branch", self.branch, expected_head)
        try:
            e.git("checkout", "-q", "--no-overwrite-ignore", self.branch)
            if f"branch refs/heads/{e.default}" in e.git("worktree", "list", "--porcelain", "-z").out.split("\0"):
                raise Refused("the default branch is now held by another worktree")
            e.git("update-ref", f"refs/heads/{e.default}", base, expected_head)
            e.git("checkout", "-q", "--no-overwrite-ignore", e.default)
            flags = e.git("ls-files", "-v", "-z").out.split("\0")
            if (e.git("rev-parse", self.branch).out.strip() != expected_head
                    or e.git("rev-parse", "HEAD").out.strip() != base
                    or e.git("rev-parse", f"origin/{e.default}").out.strip() != base
                    or e.git("symbolic-ref", "--short", "HEAD").out.strip() != e.default
                    or e.git("status", "--porcelain", "-z", "--untracked-files=all").out
                    or any(row[:1].islower() or row.startswith("S ") for row in flags)):
                raise Refused("the fallback issue branch or main checkout changed during handoff")
        except DriverError as error:
            raise Refused(f"direct fallback handoff is incomplete; preserve {self.branch} and the main checkout: {error}") from error
        finally:
            try:
                if e.git("symbolic-ref", "--quiet", "--short", "HEAD", check=False).out.strip() == self.branch:
                    e.git("checkout", "-q", "--no-overwrite-ignore", e.default, check=False)
            except (DriverError, OSError):
                pass  # No forced return/cleanup can discard the owner's late work.
        self.in_lane = False
        worktrees.release_main(e)
        self.claim.prepared = None  # direct trace remains on the board; subsequent PR records use their own head
        self.tree = self.issue_tree()
        self.ensure_worktree()
        execution.retain(self.tree, self.execution_grants)
        self.flow = "express"
        self._note(lane="pr")
        self.rederive()
        return self.drive(None, resumed=False)

    # ---- dry run
    def build_role(self):
        return "builder_trivial" if "trivial" in self.labels else "builder"

    def build_model(self):
        """The BUILD node's model: builder_trivial (sonnet) on a trivial issue, else models.builder with the shared default."""
        role = self.build_role()
        return node.model(self.env, role, "sonnet" if role == "builder_trivial" else node.DEFAULT_BUILDER)

    def plan(self, pr, branch_known):
        e = self.env
        say("[3] worktree and branch: " + (f"exists ({self.branch})" if branch_known else
            f"would: git worktree add --no-track .claude/worktrees/{self.dirname} -b {self.branch} origin/{e.default}")
            + (f", then repo.setup `{e.lookup('repo.setup')}` in it" if e.lookup("repo.setup") else ""))
        if pr:
            say(f"[4] BUILD: skipped, pull request #{pr['number']} exists")
        else:
            say(f"[4] BUILD: would run node BUILD ({self.build_model()}) in the worktree, then git add -A and git commit -F <message>")
        chosen = [r for r, g in self.bound_gates() if self.runs_here(r, g, self.flow)]
        self._note(gates_total=len(chosen))
        say("[5] gates: " + ("; ".join(chosen) if chosen else "none selected for the class beyond the pull request's checks") + " (a gate with paths runs only when the diff touches them)")
        say(f"[6] push: {sh.cmdline(script('Sync-Branch.ps1'))} then {sh.cmdline(script('Push-Branch.ps1'))}; "
            f"would open a draft pull request" + (" at convergence" if self.flow == "express" else " at the first push")
            + "; a host that cannot validate pushes the branch first, with no pull request, before it waits for native-Linux validation")
        say(f"[7] REVIEW: {reviewer_label(self.review_keys)} from {self.review_whose}, size {self.size}: first reader {self.primary or 'none'}"
            f"{', then Copilot on the pull request' if self.copilot else ''}; mode {MODE.get(self.flow, 'sized')}, up to {FIX_CAP} fix rounds")
        say(f"[8] checks: {sh.cmdline(script('Watch-PullRequestChecks.ps1', '-Pr', '<PR>'))}" if e.pr_checks() else
            f"[8] checks: skipped, no workflow at origin/{e.default} names pull_request: every selected gate runs at [5], and the owner merges")
        policy, classes, whose = ship_policy(e)
        ok = e.pr_checks() and may_merge(policy, classes, self.labels, self.flow) and not any(map(self.protected_path, self.manual_paths()))
        say(f"[9] merge: policy {policy} from {whose}, class {self.flow}: " + (f"would run {sh.cmdline(script('Merge-PullRequest.ps1', '-Pr', '<PR>', '-Subject', '<subject> (#<PR>)', '-BodyFile', '<file>', '-Linear', 'no'))}"
                                                           if ok else "would post **Ready for merge** and exit 0"))
        say(f"[10] after the merge: {sh.cmdline(script('Remove-LandedBranch.ps1', '-Pr', '<PR>'))}; "
            f"{sh.cmdline(script('Test-AgentReadyAnchors.ps1', '-Ref', 'origin/' + e.default))}")
        say("[11] FOLLOWUP: would run only when the record's Follow-up section, an L finding of the last review round "
            "or an OUTSIDE finding of a later round holds an item")
        say("[12] close: " + (f"the squash body's Fixes #{self.n}" if self.fixes else f"would tick part {self.k}; the issue stays open"))
        return 0


def main(env, n, part, options):
    run = Run(env, n, part, options)
    run.progress = progress.Progress(env, n, part)
    code, outcome = None, "interrupted"
    sh.after_say(run.progress.observe)
    try:
        try:
            code = run.go()
            if code in (0, 4):
                run.claim.update("waiting; resume reads GitHub/git")
                env._worktrees_settled = True
                outcome = "ok" if code == 0 else "waiting"
            else:
                outcome = "stopped"
            return code
        except Stopped as ex:
            code = ex.args[0]
            outcome = "waiting" if code == 0 else "stopped"
            if not run.claim.terminal:
                run.claim.update("waiting" if code == 0 else "stopped", close=code != 0)
            return code
        except Refused:
            code, outcome = 2, "refused"
            run.claim.update("refused", close=not run.in_lane)
            raise
        except BaseException as ex:
            if isinstance(ex, DriverError):
                code, outcome = 1, "error"
            run.claim.update("interrupted; outcome unknown, resume required")
            raise
    finally:
        sh.after_say(None)
        run.progress.finish(code, outcome)
