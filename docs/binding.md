# The binding — `.claude/ouro.toml`

Every `ouro` skill starts by reading `.claude/ouro.toml` at the repo root. It is the only
place repo-specific facts live: the contract states the protocol and the skills implement it;
the binding carries the bindings. **No binding, or a binding that fails validation, means the skill refuses to run** —
the same honesty as `/ouro:run` refusing an issue without `agent-ready`. `/ouro:init` is the
exception: with no binding it runs the installer, which writes one; a binding that fails
validation still makes it refuse.

Three consumers read it — a person, the coding agent, and the deterministic gates — so it is
typed and validated, not prose. `bin/ouro-binding.py check` (Python 3.12+, stdlib only) fails
closed on an unknown key. Comments are welcome; they are for the people. In a repo that has a
binding, the deterministic gates that read it need `python3` 3.12+ on PATH — a Windows dev box
needs a `python3` there too; the Store's `python3` alias and an msys2 `python3` both count; in a
repo with none, `bin/Test-AgentReadyShape.ps1` and `bin/Get-RollingIssue.ps1` (and the gates that
post through it) skip the read with an INFO line, and those and `bin/Test-AgentReadyAnchors.ps1`
address the repository `origin` names in place of `[repo].slug`.

## Driver temporary directories

Driver-owned scratch resolves the system temporary parent to its physical directory and
proves its directory prefixes before allocation. This supports macOS temporary paths whose
default spelling traverses the system's `/var` alias. Configured worktree parents still
refuse intermediate aliases; parent identity, alias retarget and bounded teardown checks apply.
An `unproved probe parent directory` refusal names the offending directory. For a task-scoped
remedy, create a private temporary directory under plain physical prefixes and set `TMPDIR`
to its canonical absolute path for the coordinator invocation only. Do not change shared
host settings or weaken the probe guards.

## Schema (v1)

`Vendor-Ouro.ps1` keeps the consumer's binding and copies the flat fixture suites except
`tests/driver/` and `tests/runtime/`, which require the plugin layout. Remove any flat-layout
gate entries naming those two suites; old copied files are retained, with removal optional.
Plugin installs and public plugin exports still include both roots.

One row per key the validator accepts, spelled dotted; `[[gate]]` is a list with one entry per
verify command, and `[docs.banned]` a table whose keys are data. Required means `check` refuses
the binding without it. `templates/ouro.toml.example` is the copy-paste example.

| Key | Values | Default | What it changes |
|---|---|---|---|
| `schema` | `1` | required | the schema version this document describes |
| `repo.slug` | `"owner/name"` | required | the GitHub repository every `gh` call names; never embedded in a skill |
| `repo.default_branch` | a branch name | required | the branch runs cut from, land on and watch |
| `repo.protected_branch_prefixes` | branch-name prefixes | `[]` | branches an agent never squash-lands, pushes to, branches from or sweeps; list a long-lived branch a merged PR once had as its head, which the sweep otherwise reads as finished, and read the sweep's report mode before any `-Delete` |
| `repo.branch_prefix` | text | none | the prefix of every task branch the driver cuts (`<prefix>/<N>-<slug>`), where the repository's branch policy requires one; absent, it is the first area label, then the first type label, then `ouro`; `check` refuses it empty, holding a slash, whitespace or `..`, or equal to or starting with a `protected_branch_prefixes` entry |
| `repo.checkout` | an absolute path | none | the canonical local checkout, which no ouro script reads (the driver finds the main checkout through git); per-machine, so it belongs in the overlay below, and `check` warns when the committed binding carries it |
| `repo.setup` | a command line | none | run once in each worktree the driver works in, the full flow's review copy included, before any gate or node runs there, so a repository whose gates need installed dependencies (`npm ci`, `uv sync`) gets them in a tree that carries only tracked files; checked as a gate's `run` is; a marker in the worktree's git directory says it ran, and a resumed run skips it where the marker is; a setup that fails, or leaves entries the build would commit (it commits with `add -A`), stops the run with `**Stop:** gate uncovered` naming them; the direct lane builds in the main checkout and does not run it, and the gates Action in CI does not read it |
| `repo.release_notes` | regexes | `["(^\|/)CHANGELOG\\.md$"]`, a `CHANGELOG.md` basename | the release-note paths, such as per-change fragment files or a localised twin: the driver leaves a changed path one matches out of the S shape's file count (contract §4), not its line count, and the REVIEW brief names those paths as the release-note entries to verify; each is searched in the repo-relative path with Python's `re`, case-sensitively, so `check` refuses exactly what the driver cannot compile; `[]` means none |
| `labels.scope` | label names | `[]` | scope or effort labels that may ride on any state |
| `labels.area` | label names | `[]` | the area labels triage, branch names and coordination read; they select no gate; the shape gate requires at least one on every agent-ready issue, an empty or undeclared set skipping that check |
| `labels.type` | label names | `[]` | the type labels; the shape gate requires exactly one on every agent-ready issue, an empty or undeclared set skipping that check; the issue's native GitHub type counts as one when its name is in the set (case-insensitive), and once beside a label of the same name; disjoint from `area` |
| `gate.run` | a command line | required per entry | the verify command, run from the repository root; `<ouro>` in it is the plugin root |
| `gate.ci` | a pwsh command line | `run` | what CI runs in place of `run`; one that only prints a skip makes the driver run `run` locally in every class |
| `gate.paths` | git pathspecs | none | the gate runs only when the diff changes one of them; without them it runs on every change |
| `gate.cheap` | `true`, `false` | `false` | the gate needs no toolchain and runs in seconds: the BUILD node is granted it on every build, whatever the checks run, so an issue with no acceptance command still gets a command (contract §4) |
| `gate.direct_code_check` | `true`, `false` | `false` | an explicit meaningful direct code check; requires nonempty `paths`, and need not be cheap |
| `ship.policy` | `stop-at-pr`, `trivial-merge`, `merge-on-green` | required | who merges; the effective policy is the stricter of the running login's (its `ship.person` entry, else this key) and the issue's |
| `ship.unattended_classes` | `express`, `standard`, `full` | `["express", "standard"]` | under `merge-on-green`, the Flow classes the driver merges unattended |
| `ship.person` | `[[ship.person]]` entries: `login`, with `policy`, `unattended_classes` or both | none | one developer's own `ship.policy` and `ship.unattended_classes`, keyed by the gh login without regard to case; a key the entry leaves out is the repository's; the review of the pull request that changes the binding is the grant; `check` validates each entry; the driver's merge decision, its dry run and triage's notes read the entry of the gh login running them |
| `ship.review` | `copilot`, `adversarial-review`, `external-audit`, `none` | `adversarial-review` | the reviewer, by what it can observe: Choosing `ship.review` below; the default for a developer whose developer binding names no `review.reviewer` |
| `ship.review_sandbox` | `true`, `false` | `false` | `true` confines the REVIEW node's PROBE commands to a harness sandbox: `ouro run` refuses before any tracker call, naming the backend, the platform and the missing piece, when the reviewer role's backend (the developer's `[runtime.roles.reviewer]`, else `runtime.backend`) has no sandbox route on the host, or the host is native Windows, WSL1 or another platform outside Linux, WSL2 and macOS, or the route's prerequisites are missing; Codex's route is its own write boundary, on Linux and macOS (its PROBE admission refuses WSL); Claude's route is Claude Code's sandbox (bubblewrap on Linux and WSL2, which needs `bwrap` and `socat` on PATH; Seatbelt on macOS): its PROBE review node launches with `sandbox.enabled`, `allowUnsandboxedCommands = false`, `failIfUnavailable` and an empty `sandbox.network.allowedDomains`, and with `CLAUDE_CODE_TMPDIR` and `TMPDIR` naming a temp directory private to that launch, which the driver deletes when the node returns, so its commands write only in the disposable review copy and that directory (never the `/tmp/claude-<uid>` every Claude session of the user shares) and reach no network; Qwen Code's route is its tool execution sandbox, on Linux alone (its macOS route is untested), which needs `/usr/bin/bwrap`, the one bwrap it runs: its PROBE review node launches with `tools.executionSandbox` (backend `bwrap`, `workspace-write` on the review copy, `network: closed`) and deny rules for `git push`, `git commit` and `gh`; Qwen Code runs no executable hook there, so ouro's allow-list hook never runs and its grant check does not discard that node's answer: the sandbox and the deny rules are that node's boundary, and every other Qwen Code node keeps the hook; a repository key, since the threat is the repository's: a repository that takes outside contributions sets it, and no developer binding unsets it |
| `ship.validation` | `local`, `ci` | `local` | final-input validation authority for PR flows; inline direct checks remain local |
| `ship.validation_checks` | exact GitHub check names | none; required under `ci` | nonempty unique names declaring aggregate CI coverage of selected nonlocal gates |
| `ship.ready_checks` | exact GitHub check names | none: every head waits for every `validation_checks` name | checks the workflow must skip on drafts and run on `ready_for_review` (see Validation authority below). `check` refuses it empty, naming a check outside `validation_checks`, naming all of them, or set without `validation = "ci"` |
| `ship.acceptance_runners` | command prefixes | none, the built-in runners alone | runner prefixes the driver treats as it treats its built-in ones (`python3 `, `python `, `pwsh `, `dotnet `, `npm `, `npx `, `pytest`, `bash `, `go test`): an acceptance command starting with one is granted to BUILD, in the body's acceptance sections and in an `Acceptance command:` field, by `run` and `triage` alike (contract §4, Explicit acceptance grants); matched as a plain string prefix exactly as written, so `"cargo "` with its trailing space admits `cargo test` and not `cargo-audit`; a prefix adds a runner, never shell grammar: the command still takes the single-command form; `check` refuses an entry that is empty, whitespace only, or holds a newline, CR, NUL or any of ``; & \| < > ` $`` |
| `ship.copilot_bot_id` | a Bot node id | none; required under `copilot` | the id the review request names; github.com-wide, not the repository's; a developer's `review.reviewer = "copilot"` needs it too |
| `ship.external_cli` | `grok`, `claude`, `codex`, `copilot`, `qwen` | none; required under `external-audit` | the CLI `bin/external-audit.py` runs as the reader; the default for a developer binding that names no `review.external_cli` |
| `ship.external_model` | a model name | the CLI's own default | the reader's model; one the CLI refuses counts as a round-1 failure; the default for a developer binding that names no `review.external_model` |
| `ship.external_effort` | an effort level, as the CLI names it | the adapter's own (grok `medium`, none passed on the others) | the reader's reasoning effort, passed as written; `default` or an empty value on the reader's command line is the adapter's own; one the CLI refuses counts as a round-1 failure; the default for a developer binding that names no `review.external_effort` |
| `ship.landing` | `merge-squash`, `rebase-squash`, `rebase-merge`, `merge-merge` | `merge-squash` | the sync and merge answers in one word: The landing policy below |
| `ship.sync` | `merge`, `rebase` | `merge` | how a branch is brought up to date before its pull request |
| `ship.merge` | `squash`, `merge` | `squash` | how a pull request lands |
| `ship.test_first_for_bugs` | `true`, `false` | none | `true`: the driver's base check runs on a `bug` issue's change; `check` refuses `true` without `ship.test_paths`: Rules the skills apply below |
| `ship.test_paths` | globs | none; required when `ship.test_first_for_bugs = true` | the repository's test files, each glob matched with `fnmatchcase` against the repository-relative path, so `*` crosses `/`; the base check reads it; `check` refuses an empty list, a blank entry or one that is not a string: Rules the skills apply below |
| `ship.direct` | globs | none, the lane off | the files the direct lane may push |
| `ship.direct_max_lines` | positive integer | `20` | direct policy's added-plus-deleted line limit over the whole linear commit range |
| `ship.direct_max_files` | positive integer | `3` | direct policy's changed-file union limit over that range |
| `models.builder` | `opus`, `sonnet`, `haiku`, `fable` | `opus` | the model of the BUILD, TRIAGE, CHECKPOINT and FOLLOWUP nodes |
| `models.builder_trivial` | the same | `sonnet` | the BUILD node's model on a `trivial` issue |
| `models.reviewer` | the same | `opus` | the REVIEW node's model |
| `rolling_issues.loop_runs` | an exact issue title | none | the issue `bin/loop-outcomes.py` appends one comment per run to |
| `rolling_issues.docs_freshness` | an exact issue title | none | the docs sweep's rolling issue; no ouro script reads it |
| `rolling_issues.comments_freshness` | an exact issue title | none | the rolling issue of a comments sweep the repository runs itself; no ouro script reads it |
| `docs.extensions` | file extensions | the gate's | what makes a code-span token path-shaped |
| `docs.exclude` | substrings of the slash-prefixed relative path | the gate's | scope exclusions; `[]` means none, so a vendored tree is scanned |
| `docs.suppress_prefixes` | path prefixes | the gate's | references never reported: another repository, build output |
| `docs.generated_pattern` | a regex | the gate's | a generated doc tree the gate skips |
| `docs.html_globs` | globs | the gate's | HTML pages whose relative hrefs and code paths must resolve; `exclude` still applies |
| `docs.index_path` | a path | the gate's | the doc index; with `indexed_trees`, arms both index checks |
| `docs.indexed_trees` | paths | the gate's | the trees whose docs must be indexed |
| `docs.index_exempt` | regexes | the gate's | paths exempt from the coverage check |
| `docs.planning_paths` | regexes | the gate's | docs where work-remaining content is allowed |
| `docs.report_only` | signal ids | the gate's | signals that never block |
| `docs.banned` | substring = reason | none | known-dead substrings, each with the reason the block names; the keys are data, so a typo in one is not caught |
| `authority.local` | paths | `[]` | repository documents that bind beyond the contract: cited, never restated |
| `overlays.implement` | paths | `[]` | checklists the builder reads before acting, inlined whole into every BUILD brief on every build and fix round with no path or area condition: a few unconditional hazards (a gate only CI runs, a write that corrupts state), never a standard or a path-scoped rule, which belongs under `.claude/rules` with a `paths:` header and reaches every `claude -p` node on its own |
| `overlays.review` | paths | `[]` | design and style standards for a reviewer; the driver's REVIEW brief does not carry them |
| `overlays.land` | paths | `[]` | landing checklists and tail-append hazards; no ouro script reads it |
| `owner.role` | text | none | the role the contract calls the owner |
| `owner.ruling_approvers` | logins | required | whose comment closes a needs-ruling and converts an architecture issue; every trust decision but two reads this set beside the job token's bot (the driver's `**Ruling**` and `bin/loop-outcomes.py`'s Assisted count read the set alone): the rolling-issue ledgers, the shape gate's `**Triage**` provenance, the body edits that stop a run, a checkpoint finding's author, and the `**Stop:**`, `**Triage**` and `**Checkpoint finding**` comments `bin/loop-outcomes.py` counts, so list every login that edits an agent-ready body or runs triage or run |

The eight states and two modifiers are the contract's and are not declared under `[labels]`;
`check` refuses a declared label that names one, or one both `area` and `type` hold, ignoring
case as GitHub does, and the installer creates the declared labels on the repository beside the
contract's, only the missing ones and never with `--force`, since they are the team's. A
`[rolling_issues]` title is matched exactly, never with `in:title`. Under `[docs]` an explicit
parameter on the gate's command line wins over what is declared, and an empty list means empty,
not the default; `docs.banned` carries a reason per entry because that signal blocks; reading
the table needs `ouro-binding.py` beside the gate and `python3` 3.12+ on PATH: without the tool
(a vendored tree) the gate says so and runs on its defaults, and a `python3` absent or below the
floor stops it with the floor message. An overlay adds a checklist to its step and never
replaces the protocol. `[models]` names an alias, never a pinned version, so a role follows the
current model.

### Choosing `ship.review`

Choose by what the reviewer can observe, not by its name. `adversarial-review` runs the driver's
REVIEW node (`bin/ouro/prompts/REVIEWER-PROMPT.md`), which reads the repository and executes probes
against what its brief names — the suite, a gate, a case the node sets. `external-audit` and
`copilot` read without running the suite: a repository-reading audit, run by the CLI
`ship.external_cli` names (`bin/external-audit.py`), and GitHub's review of the pull request, which gathers repository
context and may run configured static analysers. `ship.external_model` names the model the CLI
runs (`"default"`, the CLI's own default, when absent); a model the CLI refuses counts as a
round-1 failure, the same as an absent CLI. A reader and a prober are pointed at different
things and tend to find different defects, so the choice is a real one.

**The reader's contract**, whatever CLI runs it: read-only, editing nothing; it takes a goal and
a range, or a claim set; it answers with a JSON verdict that names the files it read; two rounds
at most, a third only for a new blocker, with the triage of round 1 given to round 2.

**Who reviews what**, by the value and the issue's `Size:` line (contract §4), is this table and
nowhere else. The value is the running developer's `review.reviewer` where their developer binding
names one, else `ship.review`, else `adversarial-review` (The developer binding below). The
driver's REVIEW step follows the table. The table picks which reviewer a cell gets; the
review's weight within the cell follows the issue's `Flow:` class (contract §4): the reading brief
for express, the sized review for standard, the probe format for full.

| | `adversarial-review` | `copilot` | `external-audit` | `none` |
|---|---|---|---|---|
| **S** | the REVIEW node | Copilot on the PR | the reader | no reviewer |
| **M** | the REVIEW node | the REVIEW node, then Copilot on the PR | the REVIEW node | the REVIEW node |

**The docs-only rule.** An `S` whose diff the driver would grade `express` (no gate file, no
path under a full-class prefix, no executable suffix) and whose every path is a docs file
(`.md`, `.txt`, `.rst`, `.adoc`, an image) skips the reader under `external-audit`: no reader
round is spent, its record reads `Review: none` with a note saying why, and the merge decision
runs as under `none`. A diff with one other path keeps the reader, and a fix round that adds one
(after a red gate or check, which no reviewer sees) brings the reader back for that fix.

**The availability rule.** An unavailable reader — the CLI the developer binding's
`review.external_cli` names, else `ship.external_cli`, is not found, round 1 exits 1, round 1 exits 3 twice, or the run may not call it (a policy or network
rule forbids it) — falls back to the REVIEW node in every cell that names the reader, and the
record says so. An `S` re-derived as `M` after the commit (contract §4) takes the `M` row. Under
`stop-at-pr` the owner sees every PR whatever the value. The binding names one value, and nothing
requires it to name a second; the REVIEW node every `M` takes is the loop's own.

### The landing policy

`ship.landing` names the pair below it in one word: how the driver brings a branch up to date before
the PR, and how the PR lands. It is what `/ouro:init` asks at onboarding, and what the installer
writes into a new binding. The driver's landing scripts read `sync` and `merge` through the two
dotted reads below, and land the way they answer. A range with more than one author lands by
merge commit under either merge answer, since a squash would reassign their work.

| `landing` | `sync` | `merge` | the default branch's history |
|---|---|---|---|
| `merge-squash` (the default) | `merge` | `squash` | linear, but for a merge commit per PR with more than one author |
| `rebase-squash` | `rebase` | `squash` | linear, but for a merge commit per PR with more than one author |
| `rebase-merge` | `rebase` | `merge` | a merge commit per PR |
| `merge-merge` | `merge` | `merge` | a merge commit per PR |

`sync` and `merge` stay declarable on their own, and each still defaults to today's behaviour, so
a binding that declares none of the three keys lands as `merge-squash` — the loop's original
shape, and what every binding written before the preset keeps. Beside a `landing`, each explicit
key must **agree** with it: a disagreement is a `check` error naming both, since neither reading
wins over the other. A reader asks for the key it needs, and `get ship.sync` and `get ship.merge`
answer from the preset where the binding declares only that — those two keys, not a read of the
whole `[ship]` table, which answers what the file holds; where it declares nothing, both are
absent, which is the reader's cue to take today's behaviour.

### Validation authority

`ship.validation` is `local` by default. A repository may opt its PR flows into CI validation:

```toml
[ship]
validation = "ci"
validation_checks = ["gates (windows)", "gates (linux)"]
```

The nonempty, unique check names are literal and case-sensitive, not globs. The owner declares
that together they execute all selected nonlocal gates, including gates delegated by a `ci`
notice. `gate.run`, `gate.ci` substitutions and `gate.paths` are the command and selection
declarations; there is no second command registry. The invoking gate list must equal
the committed gate list: a branch cannot silently change its own declared validation coverage.
A resume syncs a branch whose list lags a gate-list change on the default branch; update the
trusted invoking binding before resuming a gate-list change it lacks.

What CI mode requires before review, Ready or merge is [contract §4](contract.md), "Execution
evidence". macOS coordinators with admitted workers use this route; Windows needs an admitted
worker backend and does not gain native Windows Codex command/edit support. Local authority
and explicit caller-validation handoffs still require native Linux lifecycle accounting.
A Mac/Windows BUILD may prepare a commit for native-Linux validation. An unsupported
validation host syncs and pushes the branch to origin, then waits with its selected authority and
unresolved commands. `ouro run N [--part k] --validate` on a native Linux host makes its worktree
from `origin/<branch>` and validates that head without building again. The push opens no pull
request.

To migrate an existing PR, the repository owner declares the check names above in the trusted
invoking binding and the branch's binding. Verify that those checks execute every selected
nonlocal `gate.run`. An additional acceptance command needs an exact `gate.run` declaration
whose paths select it and whose CI job actually executes it; check names alone add no coverage.
Local-only gates still run on the coordinator. Inherited caller handoffs without that CI
coverage require native Linux and `--validate`. In local validation, a resumed invocation with
`--validate` can obtain missing required proof at its initial head even without BUILD candidates;
every missing command must be in the trusted invoking Acceptance/binding allowlist. Fresh BUILD
and later fix heads keep the candidate prerequisite. Exact command strings, including absolute
paths, remain distinct, and all native lifecycle, clean-input and receipt guards apply.
No binding or obligation is changed automatically.
Resume `run N` with its original `--part` and `--pr` flags, where used. The prepared source is
kept; successful exact-head checks precede independent review, Ready and merge. Missing, skipped,
pending, failed or stale-head checks remain unproven. When the rollup omits an Actions success,
the driver can reconcile actual jobs from the latest ordinary PR and explicitly dispatched runs
of an authenticated PR workflow. The PR head repository must equal the bound repository; the
workflow identity and path must agree and its definition must match the PR base. Only literal,
completed successful GitHub Actions jobs at the current head, branch and run attempt count.
An ordinary PR job that was skipped supplies no success, but can coexist with a successful
dispatch job. Conflicts, duplicate names, changed attempts, incomplete API inventories and
required rows from untrusted events remain pending with an explanation. Unrelated unsupported-event
inventory entries supply no authority and do not veto trusted evidence. Unique successful legacy
status rows retain ordinary authority only while the head and rollup remain unchanged.
No workflow is dispatched by the driver. `validation_checks` has no effect in local
mode. Update older Ouro pins before adding these keys, since older readers reject unknown keys.

`ship.ready_checks` lists the checks to defer until the pull request is Ready. In this example,
the workflow must run the Linux gates on drafts and defer the Windows gates until Ready.

```toml
[ship]
validation = "ci"
validation_checks = ["gates (windows)", "gates (linux)"]
ready_checks = ["gates (windows)"]
```

The workflow must skip the ready checks' work on every draft head (BUILD and each fix round)
and start those checks on `ready_for_review`. The driver omits their names when verifying
`validation_checks` on drafts, but it still waits for whole pull request workflow runs and
judges each by its conclusion. If the Windows gates run on a draft, the driver waits for them.
If they cause the run to fail and the failure persists on rerun, the driver opens a fix round.

Once the driver marks the pull request Ready, it reads the newest ready-for-review event's
time from GitHub's timeline. Each ready check must have a successful rollup row from a run
started at or after that time. A pass or skip from the same head's draft days does not count.
The Actions reconciliation above cannot supply this proof. A ready check failure returns the
pull request to draft (`gh pr ready --undo`) for a fix round and re-review before the driver
marks it Ready again. Any fix round on a Ready pull request returns it to draft first.

### Model tiers

`[models]` names the model tier per role, as an alias — `opus`, `sonnet`, `haiku` or `fable` —
never a pinned version, so a role follows whatever the alias currently means. Every key is
optional; absent means the reading skill's own default, named in the schema above.

`builder` is the driver's BUILD, TRIAGE, CHECKPOINT and FOLLOWUP nodes, and its fix-round build;
`builder_trivial` is the BUILD node when the issue carries `trivial`. `reviewer` is the REVIEW
node, the adversarial pass an M always takes whatever `ship.review` names.

## The developer binding

Worker execution is selected outside the repository in `~/.config/ouro/developer.toml`
(the ouro/developer.toml file under XDG_CONFIG_HOME when set). Precedence is the driver's
`--developer-config <path>`, then `OURO_DEVELOPER_CONFIG`, then that default file.
The flag precedes the subcommand. An absent default file preserves Claude behavior; an explicit
missing file, malformed TOML, unknown key or provider/model mismatch is a driver error.

| Scope | Location | Owns |
|---|---|---|
| Repository | `.claude/ouro.toml` | workflow, gates, shipping policy, the default reviewer, labels and approvers |
| Developer | `~/.config/ouro/developer.toml` or the XDG configuration directory | worker backend, models, reasoning effort, advisor, the developer's own reviewer and reader, optional board connection and follow-up assignees |
| Checkout on this machine | `.claude/ouro.local.toml` | the optional `repo.checkout` value |
| Launch environment | process or user environment | host variables such as `OURO_FORBIDDEN_TOKENS` |

```toml
[runtime]
backend = "codex"                 # claude | codex | qwen; absent means claude
effort = "high"                   # Claude or Codex: low | medium | high | xhigh | max; absent means the host's own settings
advisor = "up"                    # Claude: up | haiku | sonnet | opus | fable; absent means the host's own settings

[runtime.models]
builder = "default"
builder_trivial = "default"
reviewer = "default"
```

The runtime table admits only `runtime.backend`, `runtime.effort`, `runtime.advisor`,
`runtime.models` and `runtime.roles`. `runtime.advisor` gives a Claude node an advisor, a stronger
model it consults through a tool when it judges it needs help: the Claude backend passes it as
`advisorModel` in the node's `--settings`. `up` is one tier above the node's model in the order
`haiku`, `sonnet`, `opus`, `fable`; a node already on `fable` gets none, and the run prints that it
has none. A model alias is passed as written. Absent, no advisor is passed and the host's own
settings decide. Codex and Qwen Code refuse the key. The runtime attempt diagnostics record each
node's advisor and whether the envelope's `modelUsage` names a second model, which is how a call to
the advisor shows. Each node belongs to one worker role: `triager` (TRIAGE and FOLLOWUP),
`checkpointer` (CHECKPOINT), `builder` and `builder_trivial` (BUILD) and `reviewer` (REVIEW).
`runtime.models` takes any of them; `triager` and `checkpointer` take the `builder` role's model
when nothing names theirs.

```toml
[runtime]
backend = "claude"

[runtime.roles.triager]
backend = "qwen"                  # absent means runtime.backend
model = "deepseek-v4-pro"
```

A `[runtime.roles.<role>]` table holds only `backend`, `model`, `effort` and `advisor`, each checked
against that role's backend by the rules of `runtime.models`, `runtime.effort` and `runtime.advisor`; an unknown role
or key is a driver error. Each node dispatches through its role's backend, so one `ouro run` can
triage and file follow-ups on Qwen Code while it builds and reviews on Claude. A role's model is
its role table's `model`, then `runtime.models`, then the repository's `[models]`, then the usual
default; `triager` and `checkpointer` inherit the `builder` model only while they share its
backend. `runtime.models`, `runtime.effort` and `runtime.advisor` apply to the roles on `runtime.backend`: a
`runtime.models` entry for a role whose table selects another backend is refused, and its model
goes in that table.

Before any tracker write, a run works out the widest contract each role can need for the command:
TRIAGE and FOLLOWUP read (READ); CHECKPOINT reads, and runs commands whenever its brief grants
any: the issue's acceptance commands and every gate the checkpoint selects; REVIEW reads under
express and probes (PROBE) under standard and full; BUILD takes full readiness. A run resumed on
a merged pull request plans FOLLOWUP alone. Each backend's preflight runs once, with the contract
of each of its roles the command can dispatch: file-only when every such role only reads, full
readiness otherwise. The Claude preflight requires `claude --help` to list `--effort` when a role
it serves sets an effort, and only then. A role whose backend does not admit its
contract is refused there, naming the role, the backend and the contract; there is no fallback to
another backend. So a `builder` on native Windows Codex, which only reads, refuses a run before it
writes. A diff that tightens the flow from express or direct to standard or full after BUILD commits
preflights the reviewer's backend again at PROBE, scoped to the reviewer, before REVIEW, on that run
and on every resume: a backend that does not admit PROBE refuses the reviewer there, and Qwen Code
makes the PROBE live call on the reviewer's model.
`ouro triage` preflights the triager's backend alone, file-only. While every role selects
`runtime.backend`, each command makes one preflight, of that backend, scoped the same way, and a
run that such a diff tightens makes the second, reviewer-scoped one as well. The
attempt diagnostics, the usage table and the progress file's `reviewer` field name the backend
each node used, and the usage table the effort each was given, `unknown` where the host's own
settings decided it; a board claim's `platform` stays `runtime.backend`.

Codex PROBE admits only Darwin's exact system-layer `/etc/codex/config.toml` alias to
`/private/etc/codex/config.toml`: the fixed root-owned `/etc` link and physical chain are
attested before and after resolution, including absent inputs, and retained for drift checks.
Other configuration aliases remain refused; permission and sandbox checks still apply.

A PROBE review node launches without git or GitHub credentials on every backend, with or without
`ship.review_sandbox`. Its environment has no `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN`,
`GITHUB_ENTERPRISE_TOKEN`, `SSH_AUTH_SOCK`, `GIT_ASKPASS` or `SSH_ASKPASS`, and sets
`GIT_TERMINAL_PROMPT=0`. `GH_CONFIG_DIR` names an empty directory private to the launch, so `gh`
finds no stored login there. Two `GIT_CONFIG_COUNT` entries, appended after any inherited ones,
set `credential.helper` empty, which clears every credential helper git's config files name, and
`core.askPass` empty, so git asks neither a configured askpass program nor `SSH_ASKPASS`.
`GIT_SSH_COMMAND` is `ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -o
IdentityFile=none`, so git's ssh transport offers no agent and no `~/.ssh` key. Codex hands its
MCP bridge a filtered environment, so the bridge applies the same to every command it runs. The
review copy is a standalone repository fetched from the main checkout, with no remote:
`origin/<default>` is a ref there. A push or a `gh` call that keeps these overrides, through a
nested interpreter or a renamed git alike, finds no helper, askpass, agent, ssh key or `gh` login
to authenticate with, and the name-based refusals (Claude's deny patterns, the Qwen Code hook and
deny rules, the Codex bridge) remain the first layer. On Claude and Codex, `HOME`, `USERPROFILE`
and `XDG_CONFIG_HOME` name an empty directory private to the launch, a home of its own as Qwen
Code's node has, so git's curl finds no `~/.netrc` and the node's git reads no `~/.gitconfig`.
The harness's own state is found past that home. A declared `CLAUDE_CONFIG_DIR` is passed on.
With none declared, the variable stays unset, since Claude Code keeps its global `.claude.json`
under a set one: the home holds a link to the developer's `~/.claude`, on Windows a directory
junction, which needs no privilege, and a copy of their `~/.claude.json`, so the node starts with
their login and account state and its writes to that file stay in the launch's scratch
directory. `CODEX_HOME` is the declared value or `~/.codex`, on
the Codex launch and its MCP bridge alike. Their API variables, and Qwen Code's
`OPENAI_*` variables, are untouched. Claude Code's login survives the private home on Linux,
macOS (its keychain login) and Windows; Codex's is unproved on macOS and on Windows. The opt-in
`python3 tests/runtime/live.py --claude-probe-home` launches one Claude PROBE node with the
variable undeclared and prints the harness version, its answer and whether
`~/.claude/.claude.json` exists afterwards; no CI leg runs it.
READ, CHECKPOINT and BUILD nodes get none of these overrides.

The overrides point git and `gh` away from the stored credentials; they do not delete them, and
they do not confine the commands. A command can drop an override (`env -u GIT_CONFIG_COUNT`) or
name a credential source itself (`git -c credential.helper=store`), and then authenticates as the
developer would. The node's home of its own hides `~/.netrc`, `~/.git-credentials`,
`~/.config/gh` and `~/.gitconfig` from a command that keeps `HOME`, not from one that names their
path or drops `HOME`. A raw `ssh` ignores `HOME` and still reads the account's `~/.ssh`, its
config and default keys, from the password database. Outside a sandbox
(`ship.review_sandbox`, or Codex's own boundary), commands still write outside the copy and reach
the network. Nothing here covers a raw `ssh` given an explicit key, a credential a repository holds
in its own config (a persisted `http.<url>.extraheader`), or `git -C` against another checkout.

Every Claude Code node launches with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`: auto-memory is off, and
no key turns it back on. Claude Code keys that memory by repository and shares it across
worktrees, so a node would otherwise read the launching developer's private notes. A ruling about
a repository goes in its documents; a fact about one host goes in that host's global instructions
under `~/.claude`, which nodes still load. Interactive sessions keep their memory. Nodes also
launch with `crossSessionInbound: "refuse"` in `--settings` and with `SendMessage` and
`ListAgents` denied (Claude Code 2.1.332), so another local session cannot write into a running
node's context and the node cannot reach one. A node loads only the built-in tools it is granted
(`--tools`, by base name: a `Bash(git status *)` grant loads `Bash`) and no MCP server
(`--strict-mcp-config` with no `--mcp-config`), so the launching developer's plugin and connector
tools are neither loaded nor sent with each turn.

```toml
[review]
reviewer = "external-audit"       # adversarial-review | external-audit | copilot; absent means ship.review
external_cli = "codex"            # grok | claude | codex | copilot | qwen; absent means ship.external_cli
external_model = "default"        # absent means ship.external_model
external_effort = "high"          # absent means ship.external_effort
```

Each developer picks their own reviewer in the optional `[review]` table. Each key has the values and
rules of the `ship.*` key it stands for. A key the developer leaves unset keeps the repository's value.
With neither a `review.reviewer` nor a `ship.review`, the reviewer is `adversarial-review`: the
REVIEW node on the reviewer role's backend, in a fresh session, so one model is enough. A developer
cannot opt out of review: `reviewer = "none"` is refused with an error that says so, as are an unknown
reviewer, a reader CLI outside the adapters `bin/external-audit.py` ships, and an unknown key.
`copilot` stays gated by the repository: a run that selects it with no `ship.copilot_bot_id` is refused
before any tracker write, and so is an `external-audit` with no reader CLI in either binding. The
run's `[1] bind` line and the dry run's `[7] REVIEW` line name the reviewer and the binding that
selected it. When the developer binding selected it, the pull request record carries the
note `Reviewer: <reviewer>, selected by the developer binding's [review].`

The optional `coordination` and `followup` tables below are the only other developer tables.
Developer settings never merge into repository shipping policy, the merge rules tied to
`ship.review = "none"`, gates or approvers. A developer's own ship policy is a `[[ship.person]]`
entry in the repository binding, granted by the review of the pull request that adds it.
For Claude, developer role overrides precede the repository's model aliases and the usual role defaults. For Codex, roles use explicit
account-served model names or `default`, the CLI's built-in default; repository Claude aliases
are not passed to Codex or guessed into another provider's tiers. There is no provider fallback.
Choosing Codex workers does not change who reviews a change: only `[review]` does.

### Optional advisory board connection

The same developer file accepts a strict `[coordination]` table, independently of `[runtime]`.
Existing runtime-only files keep their defaults. Omitting coordination disables the client;
there is no default endpoint, person or forum. All three must be supplied when the table exists.

```toml
[coordination]
endpoint = "https://board.example.invalid/mcp"
person = "Your display name"
forum = "Your forum"
credential_env = "MOMENTUS_API_KEY"  # default; names a variable, never contains the key
```

| Key | Validation | Default |
|---|---|---|
| `coordination.endpoint` | HTTPS URL without userinfo, query, fragment or whitespace; HTTP only for loopback fixtures | required |
| `coordination.person` | non-empty text, no surrounding whitespace or control characters | required |
| `coordination.forum` | non-empty text, no surrounding whitespace or control characters | required |
| `coordination.credential_env` | environment-variable name: letters, digits and underscores, starting with a letter or underscore | `MOMENTUS_API_KEY` |

Unknown keys, inline keys/tokens and repository shipping tables are refused. Put the key only in
the invoking coordinator's environment. Claude and Codex preflight and worker subprocesses,
external Claude/Codex reader launches and their tool and bridge children run without the
configured variable, Windows case aliases included, as do caller validation, setup, gate and
Git-hook children; the coordinator keeps it. No repository configuration is required.

The client, `bin/ouro/coordination.py`, serves the
[optional issue claim lifecycle and prepared-change scope checks](contract.md#optional-issue-claims).
A timeout, authentication failure, malformed response or incomplete MCP tool discovery returns
unavailable evidence with a short notice naming its fixed cause, never proof that no claim exists;
errors expose no response bodies, headers, credentials or endpoint URLs. An unset `credential_env`
variable is said once, when the run binds its coordination config, as one line naming the
variable; the run then makes no board calls and prints no unavailable notice for it. Board text and self-announced identities
are data, with no verified identity or shipping authority.

### Follow-up assignees

`[followup].assignees` lists the GitHub logins a run assigns to each follow-up issue it files,
`@me` naming the signed-in `gh` account; absent or empty files them unassigned. An append to an
existing ledger issue only comments, and assigns no one. Anything but a list of non-empty
logins is refused.

```toml
[followup]
assignees = ["@me"]
```

### Git capability readiness

Codex checks the advertised status, log and diff reads in its configured command sandbox, with
filesystem monitoring, external diff/textconv helpers and output-file options disabled for probes
and worker reads. Configuration and excludes come from their intended sources; an unreadable one,
including a permission warning when Git returns zero, is an infrastructure failure. Ordinary Git
errors are command results, not owner rulings.

Before a workflow worktree is created or set up, Git evaluates the selected commit, branch and
target path, onbranch, gitdir and nested includes included, in a disposable checkout the driver
exclusively owns; the probe creates no branch ref and runs no Git hooks. Cleanup removes only the
identities it created; unknown or changed state is kept. One final configured parent symlink to a
plain admitted directory is supported; retargeted parents, chained or intermediate aliases,
junctions and unknown reparse kinds refuse.

An occupied worktree must prove its actual root and that a file-changing fast-forward cannot change
its configuration dependencies. Unprovable tracked, relative or aliased dependencies refuse with
files and branch kept; manually sync the inspected tree or recreate it from the selected branch
before retrying. No configuration, excludes, credential-directory permission or caller execution
override is applied to force success.

### Runtime capability boundary

Codex workers require CLI 0.163.0+ and saved authentication. Preflight checks the selected CLI,
authentication, flags, each selected model's availability, the bridge contract and a structured
file-read proof; full readiness also checks OS sandbox startup, the Git reads above and a network
capability proof, all before tracker writes or branch creation. The selected models are those of
the roles on Codex that the command can dispatch (the plan above), every role's under
`inspect --check`. Each distinct selected model gets a small file-only call on generated readiness data, reported as PREFLIGHT usage. TRIAGE takes the
file-only (READ) preflight; delivery runs and `inspect --check` take full readiness, unless the
roles that select Codex only read (the plan above). A READ result
never admits commands, probes or edits. Each file proof is classified on its attempt's diagnostics
row, printed after triage, run and `inspect --check` with the CLI version and the runtime file's SHA-256: the proof
(`accepted`, `content`, `missing_read`, `failed_read`, `wrong_read`), the content class, whether
the expected read and a stop were seen, the read path's class (`exact`, `alias`, `mismatch`,
`absent`) and the successful bridge operations, never a path or answer text. Only the exact content
from a read of the generated file's resolved path passes, a stop in the answer included (the stop is
reported, not judged); an alias stays refused. A failed preflight
writes nothing and is never retried: diagnose from that row, then rerun the same command. Process and guard failures are driver errors even when a
model returns an owner-stop answer. Root AGENTS.md and CLAUDE.md plus .claude/rules text are
supplied explicitly; path-scoped rules keep their declared scope. Instructions exceeding 128 KiB
are refused.

| Node | Codex tools |
|---|---|
| TRIAGE, FOLLOWUP and express/light REVIEW | worktree text read, glob listing and regex search; no command or write tools |
| CHECKPOINT | file tools plus the issue's listed acceptance/gate commands in a disposable default-branch worktree; no file edit tools or commits. With no command, reads the main checkout |
| BUILD | the file tools plus constrained write/edit/delete, the listed acceptance/gate commands and git exploration |
| Sized/full REVIEW | file tools plus probes in a separate standalone copy with no remote; no file edit tools, publishing or commits |

Codex's native shell, apps, plugins, hooks, browser/computer tools, image tools, subagents and
automatic skill catalogs are disabled for nodes; a private stdio MCP bridge exposes only the
node's granted operations, and the driver supplies the workflow and repository instructions.
The CLI itself runs read-only. Bridge edits are confined to the worktree and protect .git,
.claude, .codex, .agents and .aws paths at its root; symlink escapes and content writes through
hard-linked files are refused. Protected manual paths are classified both lexically and resolved,
junctions and Windows short names included, and a denial keeps its owner edit and merge barrier.
Peer worktrees are outside the node's scope. Edit-capable BUILD also receives the complete
installed run skill as outer-caller context: the worker edits only through its bridge and never
re-enters the driver, activates skills or publishes. Missing or invalid installed skill content
refuses BUILD before dispatch.

Approved commands run through a named Codex workspace sandbox with networking disabled and
managed requirements included. No shell chaining or environment assignments are admitted.
Literal `git rm` and `git mv` update worktree files through the bridge; the driver stages them.
A command blocked only by its environment uses the validation handoff; permissions are never
expanded. The network proof requires a generated loopback nonce to reach an unrestricted child
and the production sandbox to deny it; admission, timeout or an ambiguous result refuses readiness
before source or tracker mutation. It detects loopback admission, not every destination or
protocol.

Native Windows Codex refuses non-READ preflight before CLI, authentication or capability probes,
and rejects every command, probe or edit dispatch before worker launch: no Windows command-capable
worker is supported. READ still requires the outer read-only CLI and the file bridge to work.
Ouro runs no sandbox setup, creates no accounts and changes no global configuration, ACLs or
firewall policy. For a Windows driver, select a separate Claude developer profile via
`--developer-config` or `OURO_DEVELOPER_CONFIG` and use repository CI validation, or use native
Linux Codex. Execution evidence, caller validation and its lock are the driver's rules, in
[contract §4](contract.md).

Every node uses a fresh session. Final results are validated against complete node schemas;
missing results, error events or unusable file tools are driver errors. The CLI prints usage and
attempt tables on exit, including coordinator errors after successful nodes and interrupted
attempts; missing metadata and unreported cost are unknown. Attempt diagnostics keep no event
bodies, prompts, source, tool arguments, environment values or error messages. Node timeouts and
cancellation clean up owned descendants. On the main thread of POSIX callers, the CLI lifetime,
direct runtime subprocess calls and caller-validation execution temporarily translate default
SIGTERM into exit 143 through existing cleanup; SIGINT retains Python's interruption behavior.
Cleanup entry and body defer a first SIGTERM until owned cleanup finishes; an outer finally
still guarantees cleanup if cancellation interrupts the transition into that deferred phase.
Prior handlers are restored on every exit, and custom or ignored SIGTERM handlers remain under
the caller's control. Runtime descendants are selected by observed ownership and birth identity;
caller validation retains its separate process-group boundary. Cancellation is not a successful
node result or validation receipt. SIGKILL and uncontrolled host death cannot run this cleanup;
there is no restart or exactly-once guarantee. A monitor sharing the invoking turn's tool lifetime
does not provide durable continuation: the lead retains execution ownership through a terminal
result or explicit blocker unless a separately authorized durable mechanism owns the work.

Codex attempt metadata adds `incomplete_reason`:
`output_budget_exhausted` for the known output-limit reason, `missing_completion` for a
zero-exit transcript without completion, `terminated_transport` for a nonzero/terminated
transport, and `unknown` for other provider failures. A normal completion leaves it unknown
in the table (null internally). Provider text is discarded; failure remains sticky across later
completion events. A final answer or partial source never overrides a failed transport or turn.
Observed provider usage belongs only to diagnostics until the node is accepted.

`python3 bin/ouro-developer.py install` installs user-wide Codex skills and a launcher;
`inspect` prints the selection, each role's backend and model among it; `inspect --check` also
runs preflight, once per backend a role selects when roles select more than one, each at the widest
contract that backend admits for its roles; `uninstall` removes owned installation
files while preserving the developer binding. Re-running install updates only unchanged owned
files and never overwrites unrelated user settings. Invalid, redirected or hard-linked ownership
metadata is refused before writes. Installer options seed a new binding; they do not replace an
existing developer's runtime or model choices.

The installer imports no Claude settings or environment map. A private-token gate uses the
existing list selected by `OURO_FORBIDDEN_TOKENS` in the launching environment; it does not copy
the list into a repository. The [guide's Codex setup](guide.md#codex-install-once-per-developer) shows persistent Windows configuration and
the app restart needed to inherit it.

### Qwen Code workers

`backend = "qwen"` runs every node contract on Qwen Code 0.26.6+ (npm `@qwen-code/qwen-code`):
READ, CHECKPOINT's commands, PROBE and BUILD, as `runtime.backend` or per role. Its preflight
proves the model of each role it serves that the command can dispatch.

The model is reached through an OpenAI-compatible endpoint named in the launch environment:
`OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL` when a role's model is `default`. Any
other model value is passed as `--model`. Qwen Code's own user and project configuration is never
read: each node runs with a fresh temporary home and an ouro-written system settings file. Every
inherited `QWEN_*` variable is removed from the child, and ouro sets its own trusted-folders,
approvals and runtime paths inside the node's temporary directory.

- **Boundary:** a `PreToolUse` hook matches every tool and logs each call. For a node that only
  reads, it blocks all but `read_file`, `glob`, `grep_search` and the structured answer; a node
  that runs commands or edits also gets the shell or the write tools, as below. Denials and hook faults both exit
  2, Qwen Code's blocking outcome.
  - `permissions.deny` also removes the exec, monitor, web-fetch and subagent tools, the shell
    for a node that runs no command, and the write, edit and notebook-edit tools for a node that
    does not edit.
  - A node that only reads runs in approval mode `default`, so headless mode declines anything
    that needs approval.
  - A node that runs commands or edits runs in approval mode `yolo`, as headless `default`
    removes the shell, and the hook decides each `run_shell_command` call. CHECKPOINT runs
    only its brief's exact commands; BUILD runs those and `git rm`, `git mv`, `git status`,
    `git diff`, `git log` and `git ls-files` with any arguments; and PROBE any single command but `git push`, `git commit` (their dashed
    builtins `git-push` and `git-commit` included) and `gh`, with no `$` word, no glob or brace
    word whose basename, its brace sets expanded, can match `git`, `gh` or a `git-<sub>` name,
    no quote or backslash after an unquoted `[` in a word, or anywhere in a word with an unquoted `{`, no whitespace but space and tab, and, in a command that names git, no `-c`, `--config-env`, `alias.` or `GIT_CONFIG` word, so
    `ls *.py` runs. Either way the hook refuses a
    compound command, a pipe, a redirection, a substitution, a leading variable assignment, a
    background run and another directory, as bash parses the command line. It reads the names
    of the words bash runs: not what a nested interpreter (`python3 -c`) or a command that
    re-splits its argument (`env -S`) does with it, nor a git binary under another name (a
    symlink or copy), the reach of Claude's deny patterns. So PROBE's refusals stop a reviewer's
    slip, not a determined push. The commands run unconfined, as on Claude, so a granted command
    can write where the hook's path check would refuse a write tool. Behind the hook, the PROBE
    node's credential overrides ([The developer binding](#the-developer-binding)) stop a push that
    keeps its environment, not one that undoes them.
  - BUILD's edits: the hook decides each `write_file`, `edit` and `notebook_edit` call. Its path
    must lie inside the worktree as spelled and as resolved, symlinks followed, and its first
    component must be none of `.git`, `.claude`, `.codex`, `.agents`, `.aws` and `.qwen`, in any
    case. A refused write is logged with its input, and BUILD returns it in the shared denial
    shape; one under `.claude`, `.codex`, `.agents`, `.aws` or `.qwen` becomes a manual step
    carrying the proposed content or old and new text, as on Claude and Codex; a refused
    `notebook_edit` is listed with no proposed edit. `.qwen` is a manual-step path only while
    BUILD runs on Qwen Code. BUILD's prompt
    carries the installed run skill as Codex's does, and a missing or invalid skill refuses BUILD
    before dispatch.
  - A hook that never started would let calls through, so a node whose transcript shows a tool
    running more often than the hook granted it is a driver error, and its answer is discarded.
  - Under `ship.review_sandbox = true` the PROBE review node is the exception: it launches under
    Qwen Code's tool execution sandbox, which runs no executable hook, so its settings carry no
    hook and its answer is not discarded by the grant check. The sandbox (`workspace-write` on the
    review copy, `network: closed`) and the `git push`, `git commit` and `gh` deny rules are that
    node's boundary. The run plans the reviewer's contract as that sandboxed PROBE, so the
    preflight's PROBE live call launches with the same settings, and its transcript alone must
    show the listed command ran: this proves the sandboxed route can run a granted command, not
    that the sandbox confines it; the opt-in `python3 tests/runtime/live.py --qwen-sandbox`
    qualification ([contract](contract.md)) proves the confinement. A sandbox requested for any
    other node, beside that preflight call, is a driver error before launch.
- **Repository isolation:** folder trust is on, and ouro writes the trusted-folders file. For a
  node that only reads, and for the external reader, it trusts nothing, so the repository's Qwen
  Code workspace settings, hooks and environment files are ignored. A node that runs commands or
  edits needs a trusted folder, since Qwen Code overrides `yolo` to `default` in an untrusted
  one: its file trusts the resolved working directory and marks every ancestor of it untrusted,
  so no parent directory's `.env` loads. Such a node refuses before launch when its working
  directory's top level holds a `.qwen` or `.env` entry, in any case, and names the path, so
  nothing the trusted folder could load is there. The context file name is unguessable, so
  no `QWEN.md` or `AGENTS.md` loads. The driver supplies the repository instructions, as for
  Codex.
- **Telemetry:** usage statistics, telemetry, auto-memory and auto-update are off.
- **Preflight:** checks the CLI version and flags and the endpoint variables, then runs the hook
  on a denied and a granted tool, a listed command and an unlisted and a chained one, a
  probe's command and its `git push`, and a worktree write, a `.claude/` write and a write outside
  the worktree. It then makes one structured file-read call on generated
  data per model of a role it serves. That call must read the generated file through the hook and return its exact content.
  It then makes one live call per distinct (contract, model) pair among the roles it serves whose
  contract in the command is wider than READ, in that scratch directory, trusted as any command
  or edit node's working directory is: CHECKPOINT's commands (`checkpointer`) and PROBE
  (`reviewer`) each run a listed shell command, and BUILD (`builder`, `builder_trivial`) runs it
  and writes one file there. The roles are those the command can dispatch: a run resumed on a
  merged pull request proves the triager's model alone, a checkpoint the checkpointer's, any other
  run the triager's, its one build role's and the reviewer's, PROBE only under standard and full
  or once a diff tightens the flow to one of them (the plan above).
  `inspect --check` proves every role it serves at its widest contract. A transcript in which a live call is
  missing, failed or not granted by the hook refuses the backend, naming that call's contract;
  under `ship.review_sandbox = true` the PROBE call runs under the sandbox, with no hook, as above.
- **Answers:** a node's answer is the structured result. When Qwen Code fails a run because the
  model wrote its answer as plain text instead of calling the tool, that text is admitted only
  when it passes the same strict schema check.
- **Windows:** Qwen Code runs the hook under the `ComSpec` shell, cmd.exe, or under bash when its
  environment marks Git Bash, where the hook command is POSIX-quoted as on Linux. Qwen Code's
  cmd.exe launch leaves no quoting cmd.exe reads, so the command's arguments are joined unquoted:
  the Python interpreter, the plugin and the temporary directory need paths with no whitespace,
  double quote or `&|<>^%`. A path that holds one refuses the worker and the `--cli qwen` reader
  before launch, naming it, and so does a `ComSpec` naming PowerShell.
- **Cost:** reported as unknown.

## The machine-local overlay — `.claude/ouro.local.toml`

Optional, **gitignored**, beside the committed binding; every command merges it over
`ouro.toml` before validating, so `get repo.checkout` returns the merged value.

```toml
[repo]
checkout = "D:/src/name"                 # the only key a local file may set
```

**`repo.checkout` is the whole whitelist** — a machine may say where the repo lives, never what
the policy is. Any other table or key is a hard error, not a silent ignore. `check` warns (exit
code unchanged) when the *committed* binding carries `repo.checkout`: a per-machine path in
shared config, move it here or omit it. A checkout arriving only from the overlay is silent.

## What a consumer must gitignore

Two entries, beside whatever the repo already ignores: `.claude/ouro.local.toml` (the overlay
above) and `.claude/worktrees/`. The driver runs every issue in a worktree at
`.claude/worktrees/<N>-<slug>`, inside the repo; unignored, creating it leaves the tree dirty,
and the landing steps' clean-working-tree precondition then refuses the branch it just built.
ouro ships no `.gitignore` template; `<ouro>/bin/Install-Ouro.ps1` appends each entry that no
`.gitignore` in the work tree already ignores, and without it they are the repo's to add. It
asks git about `.claude/worktrees/` as an empty directory in a temp tree holding copies of the
repo's `.gitignore` files, so the question writes nothing into the work tree. Before it adds
that worktree, the driver creates its empty directory, runs
`git check-ignore -q --no-index .claude/worktrees/<N>-<slug>` on it, and when the path is not
ignored removes the directory, then stops with the line to
add — in that clone, by any exclude source; the `.gitignore` entry is what makes every clone
pass. The directory comes first because git applies a rule ending in a slash only to a path it
sees as a directory. The overlay entry is unchecked.

## Rules the validator enforces

- `schema`, `repo.slug`, `repo.default_branch`, `ship.policy` and `owner.ruling_approvers` are
  required.
- Unknown tables or keys fail. A typo is a silent misconfiguration otherwise.
- `ship.review = "none"` forbids `ship.policy = "trivial-merge"` and `"merge-on-green"` — no
  independent reviewer, no unattended merge.
- `ship.unattended_classes` is allowed only under `ship.policy = "merge-on-green"` and holds only
  `express`, `standard` and `full`. Absent, the driver reads `["express", "standard"]`; the owner
  adds `full` by hand, and the driver never changes the list.
- Each `[[ship.person]]` entry needs a non-empty `login` with no surrounding whitespace, unique without regard to case, and sets
  `policy`, `unattended_classes` or both, each under the rules of the `[ship]` key it stands for:
  `policy` is one of the three values and is refused merging under `ship.review = "none"`;
  `unattended_classes` is allowed only where the entry's `policy`, else `ship.policy`, is
  `merge-on-green`. An entry admits no other key.
- `ship.review = "copilot"` requires `ship.copilot_bot_id`.
- `ship.review = "external-audit"` requires `ship.external_cli`, one of the adapters
  `bin/external-audit.py` ships (`grok`, `claude`, `codex`, `copilot`, `qwen`); `external_cli` is allowed
  under any `ship.review` value, for a manual run. `claude` always uses the Claude model family,
  whatever model alias is named; when Claude also builds, the review has a fresh context and
  this reader's contract but shares the model family. `codex` refuses a model its account does not serve —
  the same round-1 failure as an absent CLI, but slower to surface, since a refusal can cost
  several reconnect retries first: name `ship.external_model` a model the account actually
  serves. `copilot` must be enabled by the organization's GitHub Copilot policy — a disabled
  account answers `Access denied by policy settings`, the same round-1 failure as an absent CLI —
  and it is a different thing from `ship.review = "copilot"`: this one is the Copilot **CLI**, a
  briefed repository reader, where `ship.review = "copilot"` names the Copilot PR-review bot,
  which takes no brief and runs only on an open PR. `qwen` is Qwen Code 0.26.6+ against an
  OpenAI-compatible endpoint: `OPENAI_API_KEY` and `OPENAI_BASE_URL` in the reader's launch
  environment, and `OPENAI_MODEL` when no `ship.external_model` names the model. It reads under
  the same allow-list hook and isolation as the Qwen Code worker, needs the `ouro` package beside
  `external-audit.py` (a vendored copy refuses it), and has no effort route: it accepts a
  `ship.external_effort` that is absent or `"default"`, and any other value passes the binding
  check and is refused by the reader at round 1, a round-1 failure. The reader takes the CLI's output from a file, not a pipe, because Qwen
  Code truncates a piped `-o json` stream. `ship.external_model` is optional and, when
  present, must be non-empty — absent, or `"default"`, means the CLI's own default model.
  `ship.external_effort` is optional and, when present, must be non-empty; absent means the
  adapter's own effort, which `"default"` and an empty value on the reader's command line name too.
- Every `[models]` key is optional, and each must be one of `opus`, `sonnet`, `haiku`, `fable` —
  see "Model tiers".
- `ship.landing` must name one of the four pairs above, and an explicit `ship.sync` or
  `ship.merge` beside it must agree with the pair it names — the error names both keys. All three
  are optional; absent means today's behaviour, which is what `merge-squash` names.
- `ship.direct` is optional: a list of globs, empty when absent, and the direct lane (contract §4,
  `Flow: direct`) is off while it is empty. A glob is matched with `fnmatch.fnmatchcase` against the
  repository-relative path written with forward slashes, so `*` also crosses `/`; there is no
  negation, so a new file under a directory joins the lane by a binding edit. `check` refuses a
  glob whose literal prefix, the text before its first `*`, `?` or `[`, starts with '.github/',
  'actions/', 'hooks/', 'release/' or '.claude/' (the prefix rule: a literal path there is
  refused too), a glob with a wildcard or a class in its first path segment (`*.md` or `[.]github/…`
  reaches every top-level directory, the protected ones included: name the directory, as
  `docs/*.md`), and a glob that matches any of these probes: '.github/workflows/x.yml',
  '.github/workflows/x.yaml', '.github/actions/x/action.yml', '.github/actions/x/action.yaml',
  'actions/x/action.yml', 'hooks/hooks.json', 'hooks/x.py', 'hooks/x.sh', 'release/x.py',
  'release/x.ps1', '.claude/ouro.toml', '.claude/ouro.local.toml', '.claude/settings.json', or a
  repository path a `[[gate]]` `run` or `ci` line names (a token not starting with `-` that holds
  a slash and does not end in one, or that ends in a file extension, `<ouro>/` stripped). The
  error names the glob and the rule or the probe it matched.
  `python3 bin/ouro-binding.py direct <path>...` reads `ship.direct` and prints each given path
  that no glob matches, one per line, by the same `fnmatch.fnmatchcase` reading: exit 1 when it
  printed any, 0 when every path matches, 2 with a message on stderr when the key is empty or
  absent. This path-only query is a prefilter: `Push-Direct.ps1` validates the whole linear
  commit range against the fetched base binding by the direct lane's rules (contract §4). Like
  every key but `repo.checkout`, the overlay may not set these keys.
- Every `[[gate]]` needs a non-empty `run`. `check` refuses `areas`: `paths` is the only gate
  selector, and a gate without it runs on every change. A `run` may contain
  `<ouro>`, the plugin root, replaced before the command runs — that is how a gate the plugin ships
  is named, since its path differs per machine and per version. The root is inserted as it is, so
  where it may hold a space, quote the token in the `run` string. A copy of the binding tool that
  is not inside an ouro plugin has no root to insert — a vendored one in the consumer's scripts
  directory, or one under a consumer's own plugin, which carries another name — and there `check`
  fails such a `run`, naming the directory the copy sits in. A `run` is one command line: one
  holding a line break is refused, since `gates` prints one run per line.
  `python3 bin/ouro-binding.py gates --changed <base> [--head <rev>]` prints the run of each gate
  a diff selects, by the one rule the gates Action, the driver and the direct lane all read: the
  diff from the merge base of `<base>` and `<rev>` (default `HEAD`), with no rename pairing and no
  configured diff helper; it exits 1 on a diff it cannot read. Without `--changed` it prints every
  gate's run, and `--json` prints the selected `[[gate]]` tables instead.
- `repo.setup`, optional, is checked as a gate's `run` is: non-empty, one command line, and
  `<ouro>` refused where the copy has no plugin root.
- A `[[gate]]` may also declare `ci`, optional: the command the CI gate loop runs, as a pwsh
  command line, in place of `run` when a gate declares one — `run` stays what a local session,
  the driver and `gates` read. It is checked the same way as `run`: non-empty,
  one command line, and `<ouro>` refused where the copy has no plugin root. Declare it for a gate
  whose `run` wraps the real command for the dev box, like `wsl … bash -lc`, which a CI runner
  cannot run as written, or for a gate that another workflow already runs in CI, with a `ci` that
  only prints a notice saying so. The driver reads a `ci` that only prints as that notice: on a
  pull request neither it nor the builder runs the gate, and the record names it, by its `ci`
  text, among the gates the checks run; a `ci` whose printed text starts with `skip` is the other
  case, a gate the checks cannot run, which the driver runs itself, as it runs the token scan by
  name. The gates Action's `selection-mode` output is exactly `full`, `paths` or `fallback`; a
  missing output is unknown, never proof that selection was by paths. Callers delegating a
  whole-set provider should run it conservatively for full, fallback or unknown modes after their
  required gates pass.
- A `[[gate]]` may also declare `paths`, optional: a non-empty list of non-empty strings. `check`
  refuses a value that is not a list, an empty list and an empty or non-string entry, naming the
  gate. Each entry is a git pathspec, matched against the repository-relative paths a pull request
  or a push changes, the way `git diff --name-only` matches its pathspec arguments when run from the
  repository root: git sees each entry as written, magic such as `:(glob)` included. Without magic,
  a wildcard such as `*.md` matches at every level. A gate with no `paths` runs on every change:
  the checks run it, or the driver does where the `ci` bullet says so. A gate
  with `paths` runs only when the pull request changes a path that one of its entries matches, and
  is skipped otherwise. A changed path that no gate's `paths` claims selects no path-scoped gate:
  with only such paths changed, only the gates without `paths` run. The gates Action reads
  `paths` when its selection input is on, and the driver and the direct lane always read them,
  all by the `gates --changed` rule above; in the driver, a gate whose diff cannot be read runs.
  With selection on, a pull request's diff is read against its base and a push's against
  the tip the branch had before it, and every gate runs in these cases: an event that is neither;
  a push with no previous tip, such as a tag or a new branch; a diff that cannot be read; and a
  change to the gates Action. A gate that reads the binding names `.claude/ouro.toml`
  in its `paths`. A path-scoped gate whose list misses a file it depends on is skipped wrongly
  when only that file changes, so a list names everything its gate reads.
  A gate whose CI leg is path-filtered declares as its `paths` pathspecs that select the same paths
  as that filter, and every file the gate reads: without them, the driver runs it locally
  whenever it is selected, though the diff misses the filter.
- `owner.ruling_approvers` is non-empty.
- No `[labels]` set names one of the eight states or the two modifiers — the contract fixes those
  — and `area` and `type` are disjoint. Both are compared case-insensitively, because GitHub label
  names are.
- Every `[docs]` key is optional, and so is the table. `docs.banned` is a **free-key sub-table**:
  its keys are data (substrings to match), so an unknown one is not an error, but every value
  must be a string reason, and an empty key is rejected — it would match every line of every doc.
  A typo in a `[docs]` key, or in the sub-table's own name, still fails. Because the keys may
  contain dots, `get docs.banned` fetches the whole map; a single free key is not addressable.
- `index_exempt`, `planning_paths` and `generated_pattern` must **compile as regexes**.
  `check` compiles each with Python's `re`, but the
  gate matches with .NET, so `check` catches only what Python refuses: Python's named group
  `(?P<n>x)` and possessive `x++` pass `check` and throw in the gate, and .NET's `(?<n>x)` is
  refused by `check` though the gate accepts it. Keep a pattern in the syntax both engines accept.
  All are matched case-insensitively. `repo.release_notes` is compiled the same way and matched
  as its row says.
- `report_only` names signals without regard to case: the index checks are `S4a` and `S4b`, and
  `S4` matches neither. The full set is `S1 S2 S3 S4a S4b S7 S8 S9 S10`. `check` refuses a
  non-list or a non-string entry but not an unknown name; a name outside the set silently
  matches nothing.
- **`index_exempt` and `planning_paths` are regexes; `exclude` and `suppress_prefixes` are not.**
  The two regex lists are matched against the repo-relative path with `-match`; `exclude` is a
  substring test against `"/<relpath>"` and `suppress_prefixes` is a `StartsWith`. Writing a
  regex where a prefix is expected silently matches nothing.

## Rules the skills apply

- **Ship policy is the minimum of the running login's and the issue's.** The login's policy is its
  `ship.person` entry, key by key, else `ship.policy`. A `trivial` label cannot exceed it;
  `stop-at-pr` there means `trivial` is advisory and the run stops at the PR.
- **A gate is the narrowest command that can fail for the diff.** CI runs the matching
  `[[gate]]` entries as bound. The driver runs selected gates the checks skip. Local validation
  separately establishes committed-input proof; explicit CI validation uses the declared final-head
  checks for covered gates. A gate that merely repeats a PR's required status query
  (`gh pr checks <PR> --required`) is a binding smell: its `run` should name the narrow,
  already-scoped check and leave the full suite to CI.
- **Protected prefixes are absolute.** The driver refuses to land them and never cuts a branch
  from one.
- **Overlays are read, not obeyed as protocol.** They add repo checklists to a named step; a
  binding cannot remove, reorder, or replace a step.
- **Nothing in a skill names a repo, a path, a bot id, a workflow, or a script.** If it does,
  that is a defect in the skill — file it against `ouro`.
- **A bug fix's test rows must fail on the code before the fix.** With
  `ship.test_first_for_bugs = true`, a run whose issue carries the `bug` label takes the driver's
  base check, [contract §4](contract.md): each selected gate whose `paths` hold a changed
  file under `ship.test_paths` runs on a copy of the head with every other changed file put back
  to `origin/<default>`, and one must go red. `check` refuses `ship.test_first_for_bugs = true`
  without `ship.test_paths`, an empty `ship.test_paths`, and an entry in it that is blank or not a
  string. The BUILD node holds no test-first rule of its own.
- **The plugin targets github.com.** The binding has no host key, and no gate or template names
  a host to `gh`; a skill names one only where `/ouro:init` has the operator add `--hostname` to
  its bot-id lookup off github.com. A consumer on another GitHub host sets `GH_HOST` in the
  environment its sessions and workflows run in: gh uses it for every command that names no host,
  so the skills' `-R <slug>` and `gh api` calls, and the gates' `GH_REPO` set from the slug, follow
  it without an edit. A clone of that host's repository does not stand in for it: `-R` and
  `gh api` never read the remote's host. gh authenticates with a token from the environment
  variables `gh help environment` names for that kind of host, or with the host's stored
  credentials where none is set. A host key in the binding is absent by decision, not oversight;
  what would add one is a consumer that actually runs on such a host.
- **A session's host must reach GitHub's GraphQL API.** The skills' tracker calls (`gh issue`,
  `gh pr`, `gh api graphql`) and the scripts they run all use it. A Claude Code cloud session's
  proxy serves GitHub's REST API and refuses GraphQL, so the driver's first tracker read
  (`gh issue view`) fails there and the run ends as a driver error (exit 1).
