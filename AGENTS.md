# Working on RealLibrary

Read [CLAUDE.md](CLAUDE.md) for the shared contribution rules and [Development](docs/DEVELOPMENT.md)
for mission, product rules and release conventions. Use invented data. Keep private deployment details out of
commits. Keep the two history files aligned and include Polish translations in each UI change.

## Commit identity

Every commit in this repository, author and committer, is `real <40029862+strasznik@users.noreply.github.com>`.
The repository is public: a name or address from the machine's global git config (a personal or work address)
must never reach it, in any branch.

- Before the first commit in a clone, set the identity for this clone only:
  `git config user.name real && git config user.email 40029862+strasznik@users.noreply.github.com`.
- Before every commit and every push, check it: `git config user.email` and
  `git log --format='%an <%ae> | %cn <%ce>' origin/next..HEAD` must show only that identity.
- A wrong identity in commits that are not pushed yet: fix it before pushing
  (`git commit --amend --reset-author --no-edit` for the last commit, or `git rebase -x 'git commit --amend
  --reset-author --no-edit' origin/next` for several). Never push it to fix it later.
- Already pushed: stop and tell the maintainer; do not force-push on your own.

| Task | Start here |
| --- | --- |
| Find a backend service or frontend component | [Architecture](docs/architecture.md) |
| Write or move files, migrate settings, verify backups | [Data safety](docs/data-safety.md) |
| Change locks, priorities, shutdown or resume behaviour | [Jobs](docs/jobs.md) |
| Change catalog matching and source selection | [Metadata](docs/metadata.md) |
| Add a model provider or AI action | [AI providers](docs/ai-providers.md) |
| Modify access, progress, OPDS or streaming | [Readers](docs/readers.md) |
| Test a change or rehearse an upgrade | [Testing](docs/testing.md) and [Deployment](docs/deployment.md) |

Run the dependency check, backend tests, frontend build, translation check and frontend tests from
[the checklist](CLAUDE.md#tests-and-checks). Run destructive smoke tests only on a disposable sample instance.
