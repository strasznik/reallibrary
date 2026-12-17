# Working on RealLibrary

Read [CLAUDE.md](CLAUDE.md) for the shared contribution rules and [Development](docs/DEVELOPMENT.md)
for mission, product rules and release conventions. Use invented data. Keep private deployment details out of
commits. Keep the two history files aligned and include Polish translations in each UI change.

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
