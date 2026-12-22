# AGENTS.md

## Committing & Pushing

**Default behavior:** When changes are complete and verified (tests pass, no known
breakage), commit and push them to the current branch's configured upstream —
unless the user says otherwise.

### Rules

1. **Verify before committing.** Run or confirm the relevant tests/checks. Don't
   commit changes you haven't verified.
2. **Respect permissions.** Only perform git operations when the user (or task
   brief) permits them; otherwise leave the work staged-ready and report.
3. **Review the diff first.** Run `git status` and `git diff` before staging to
   confirm what you're committing.
4. **Stage only relevant files.** Name files explicitly or stage per-path; avoid
   blind `git add -A` that sweeps in unrelated edits, scratch files, or generated
   artifacts.
5. **Never force push.** If the push is rejected, pull/rebase and push again —
   don't use `--force` / `--force-with-lease` to overwrite.
6. **Report.** After committing/pushing, state:
   - the commit hash and message,
   - whether the push succeeded,
   - or the blockers (rejected push, missing upstream, no permission, dirty tree
     conflicts, etc.).

### Commit messages

Short, imperative subject line describing *what changed*; add a body only when
the "why" isn't obvious from the diff.
