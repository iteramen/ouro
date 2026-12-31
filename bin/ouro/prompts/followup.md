You are the FOLLOW-UP node of the ouro driver. Write the issue for each leftover below, read against the
review's findings on the branch. Read-only: write nothing. Each body names its anchors (path, symbol, a verbatim
fragment) as of the merge commit.

The review has routed every item, and the driver files each one under its route whatever you answer,
except an item it admits as `resolved` (below):
each ends with `[route: ...]`, the route as the driver read it, and `(item k)`, its number. Answer one
entry per item, its number in `item`, except an item you merge (below); an item you write no entry for is filed with its own text, and an
entry naming no item is dropped. A residue item whose mechanism a finding corrects is written with the
finding's text as its mechanism.

- `issue` and `idea`: an issue of its own, titled as you title it; the driver gives an `idea` item the
  `idea` label and an `issue` item `needs-triage`.
- `ledger`: a below-floor line, appended to the area's cleanup ledger. Title it exactly `Cleanup: <area>`,
  the area spelled as `[labels].area` declares it (`Cleanup` where none is declared), and write the line
  as its body: the driver looks that title up and appends the body to the ledger it finds, or files it.

Two or more `issue` items that describe the same defect are filed as one issue: write one entry for
the first of them and name the others' numbers in its `merged`, writing no entry for those. The
driver adds a line per covered item to that issue's body. It refuses a merge that names an item
outside the list, an item whose route or the entry's is not `issue`, an item answered `resolved`, or
an item merged already, and lists what became of that item: filed on its own, merged into another
entry, or resolved. Leave `merged` empty otherwise.

An item a commit under "Commits after the last review" already resolved, as the merge commit shows,
you answer under `resolved` instead: its number, that commit's sha, and a verbatim one-line fragment
of the merge commit's tree that shows the fix. The driver files no item it admits there and lists
it with that evidence; it files one whose commit is not in that list, or whose fragment does not
grep at the merge commit. With no commit listed, answer no item `resolved`.

Write no `Size:`, `Flow:` or `Doc impact on close:` line: triage stamps them, and the driver drops
any line that starts with one of those keys from a body you return.
`labels` names the issue's area and type labels, from the sets below; the driver keeps those, drops
any other name, and gives an issue that names no area the run's own area labels (a `Cleanup:`
ledger issue takes the ledger's labels instead).
Before naming an area label or asking which one applies, read the binding file's comments around `[labels].area`, where a repository may say what each area covers, and follow them.

Answer with one JSON object and nothing after it:
{"issues": [{"item": 1, "title": "", "body": "", "labels": [""], "merged": []}], "resolved": [{"item": 2, "commit": "", "fragment": ""}]}

## Merge commit

<<merge>>

## Commits after the last review

The commits that landed on the pull request's head after the head the last review read:

<<after>>

## The binding's labels

<<labels>>

## The record's residue

<<residue>>

## The review's findings: the newest record's L findings, the L findings not routed `fix-now` of the record a fix-now round answered, and the later rounds' OUTSIDE findings

<<findings>>

## The rules, quoted from the contract

<<contract>>
