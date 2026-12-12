# Standards for committed text

These are judgement calls for a reviewer to apply to the text in a diff: code
comments, docstrings, committed docs, and specs. Rules for the code itself are
the "Key Conventions" in [CLAUDE.md](../../CLAUDE.md). What text must never
contain (real locations and other personal details) is in
[docs/privacy-location-data.md](../privacy-location-data.md), and the
pre-commit hook checks the coordinate part of it.

## References and claims

**Refer to code by file and symbol.** Write "`get_last_timezone` in
`core.py`", not "core.py line 212". Line numbers drift with every edit, and a
stale one points the reader at the wrong code without any sign that it's
wrong.

**Don't count members of a set that can grow.** "The only two endpoints that
write to the database" or "one of three collectors" turns wrong the moment a
member is added somewhere else, and nothing flags it. Point to where the set
lives instead: "every write endpoint is in the marked section of
`ApiClient`". Counts that record a fact of a moment ("6,074 files were
migrated") are fine.

**Comments stand on their own.** A comment or committed doc must not cite a
private tracker or notes file ("see todo item 4.3", "per the backlog"). This
repo is public and its tracker is not, so readers can't follow the reference,
and it breaks when the item moves. Say what the reference would have told the
reader.

## Prose in docs

Watch for this cluster of rhetorical devices used as a default rhythm:

- "X, not Y" antithesis ("the source of truth is `Op[]`, not a mutable
  array")
- terse aphoristic one-liners as section openers ("This is where a
  touchscreen app is won or lost")
- justifying a decision with an averted-failure clause ("which is also
  why ..., and it cannot be reconstructed after the fact")

None of these is banned. Used where the contrast or emphasis is earned, they
help. Flag them when they come at a rate of one or more per paragraph, where
they read as a tic, and suggest plainer, more varied sentences.
