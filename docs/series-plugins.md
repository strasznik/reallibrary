# Series catalogue plugins (experimental)

Run a trusted catalogue service separately. Give it no access to the database or library.
Set `RC_SERIES_PLUGINS` to a JSON array in the server environment and start RealLibrary.
Omit the variable to disable all plugins. Each entry has a unique lowercase ID, a button name,
a library kind (`comic` or `manga`),
an HTTP(S) endpoint and the exact host for HTTPS listing links. Use a private connection or HTTPS.
Do not put credentials in the configuration.

```json
[{"kind":"comic","id":"sample","name":"Sample","endpoint":"http://localhost:8766/check","site":"catalogue.example"}]
```

Open a series of the selected kind as an administrator and choose **Check Sample**. The server sends one JSON POST
to that endpoint. It never follows redirects, fetches listing pages or schedules checks.
The plugin may query its catalogue. Review its privacy policy before enabling it.

## Version 1

Each target is an inclusive range in one numbering. A year is a hint from the collection and may
be null. Formats include `issue`, `tpb`, `omnibus`, `annual` and `manga`. The next number follows
the highest owned number. Known catalogue gaps count as missing even after the last owned volume.

```json
{"version":1,"series":"Example","targets":[{"format":"issue","year":2024,"first":2,"last":5,"next":false}]}
```

Reply with uncompressed JSON (at most 256 KiB and 100 matches). Each match references the zero-based target
and gives the intersection of its range with a listing. Return a path starting with one slash, without a query
or fragment. Set `partial` when a limit or unsupported format leaves results unchecked. Use a non-success
HTTP status for failures. An empty result means no listing was identified in the checked results.

```json
{"matches":[{"target":0,"first":2,"last":3,"title":"Example #1–3","path":"/issues/example-1-3/"}],"partial":false}
```
