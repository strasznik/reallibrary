# Metadata changes

Start with [the series rules](DEVELOPMENT.md#series-runs) and [who decided a series](DEVELOPMENT.md#who-decided-a-series).
Follow a single invented item from filename parsing through the scanner and library assignment, then check
the Dump proposal, the user's edits and a rescan. Keep provenance and user locks when sources disagree.

- Compare a regular issue, an annual and a collected edition. Numbering and missing-issue coverage differ.
- Test translated titles and distinct runs of the same name. An ambiguous run should still reach the owner.
- Check a book with metadata, without it, and with a `metadata.opf` beside it. A guess from the file name stays marked
  until a better source or the user settles it, and never replaces stored authors.
- Check alternate book formats together and in isolation. Keep sidecars out of in-place libraries.
- Use the [publisher and tag contribution guide](DEVELOPMENT.md#contributing-data) for seed data.
  Use [module maps](architecture.md) to locate a parser or provider.
