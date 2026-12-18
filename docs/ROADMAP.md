# Roadmap

The [history](../HISTORY.md) records shipped changes. The ideas below are candidates for a home NAS,
with no release dates assigned.

## Current baseline

RealLibrary 1.8 includes OPDS, reading progress sync, multiple book formats, the Dump, coverage checks,
admin diagnostics and the setup wizard. The [unreleased changes](../HISTORY.md#unreleased) add selected
libraries per account, maintenance controls, bulk previews, backup verification and partial byte accounting.

## Candidates

| Area | Useful next step | How to evaluate it |
| --- | --- | --- |
| Recovery | Rehearse a full upgrade from an older anonymized backup | Compare counts, permissions and progress after migration |
| Storage | Add byte counters for streamed ranges and remaining media operations | Compare against a known fixture without extra disk reads |
| Household | Let an administrator choose the initial grants for new accounts | Verify a new reader sees only the intended libraries |
| Reading | Explore offline reading with an explicit device storage limit | Test disconnection, progress conflicts and removal of cached files |
| Translation | Evaluate a contributor workflow for another language | Keep the existing translation and history checks passing |

See the [mission](DEVELOPMENT.md#mission) before planning new automatic work on library disks.
