# Updating a home server

1. Record the current image digest, Compose configuration and mount paths. Save a separate copy of the media.
   Create a backup in Admin → System → Backups and check its verification status. Keep a copy off the server.
   Allow temporary space for two uncompressed database files during verification.
2. Test the candidate on disposable volumes. Keep the previous image tagged locally. Use a specific build tag
   and check that the service still has its original user, mounts and environment.
3. In Admin → Diagnostics start maintenance and wait for the ready message. A running job can finish or
   yield. Health checks, sign-in and the maintenance controls remain available. On older builds check the
   queue directly and pick an idle period. Keep a Compose stop grace period of at least 30 seconds: a stop
   gives open downloads and players 8 seconds, then up to 18 to the running jobs.
   Keep the data folder on a disk of the server: SQLite can break on a network share (NFS, SMB).
4. Recreate the service with Docker Compose. Check container health, the image ID, startup logs, sign-in
   status and the catalog. Maintenance ends on restart. To cancel before restarting, choose End maintenance.

For rollback, stop new traffic and restore the previous image and Compose configuration. Check schema
compatibility first. The library grants table and account flag are additive. Older versions ignore grants,
so restrict access to the server before rolling back if accounts have been limited. Restoring a database
can discard newer progress and cannot undo changes to media. Keep a copy of the current data before a restore.

See [server commands](SERVER.md), [file safety](data-safety.md) and [the test guide](testing.md).
