# Server commands (SSH)

Maintenance that does not need the web UI: forgotten passwords, admin rights, an HTTPS lockout, logs and
updates. Run the commands on the server (for example over `ssh <your server>`), where the container is called
`reallibrary`. Put `sudo` in front of `docker` when your Docker needs it (some NAS systems do).

Every `app.manage` command touches only accounts or the HTTPS switch: comics, metadata and reading progress
stay as they are. They work while the app is running.

## Accounts

```bash
# list accounts and who is an administrator
docker exec reallibrary python -m app.manage users

# set a new password: asks twice, nothing is shown on screen (-it is needed for the prompt)
docker exec -it reallibrary python -m app.manage set-password <user>

# the same without a prompt, e.g. from a script (one line on standard input)
echo 'new-password' | docker exec -i reallibrary python -m app.manage set-password <user> --stdin

# give an account administrator rights
docker exec reallibrary python -m app.manage make-admin <user>
```

- A new password signs the account out on every device. The keys of its reading apps and AI clients keep working: they
  are removed one by one in My account, or all at once with the tick "Remove them too" when the password is changed in
  the app.
- Passwords have 8 to 256 characters; another length, or an unknown user name, changes nothing.
- No account yet? Open the web UI: the first account registered becomes the administrator. After that the login
  page offers no registration unless `RC_ALLOW_REGISTRATION=true` or Admin -> Users -> "Allow new accounts" is on.

## HTTPS

```bash
# is HTTPS on, and which certificate is stored (addresses, expiry)
docker exec reallibrary python -m app.manage https status

# locked out (broken or expired certificate, wrong port): back to plain HTTP
docker exec reallibrary python -m app.manage https off && docker restart reallibrary

# switch it on again (a certificate must be stored, see Admin -> System -> HTTPS)
docker exec reallibrary python -m app.manage https on && docker restart reallibrary
```

A certificate that does not load switches HTTPS off by itself at start-up, so the app always comes back over
HTTP. Certificate files live in `data/tls/` (`cert.pem`, `key.pem`).

## Logs and status

```bash
docker ps --filter name=reallibrary             # running? "(healthy)"?
docker logs --tail 100 reallibrary              # server output
tail -n 100 <data>/logs/reallibrary.log         # application log (also in Admin -> Diagnostics)
```

## Updating

With an image pulled from a registry:

```bash
cd <folder with docker-compose.yml>
docker compose pull && docker compose up -d
```

Building from the repository instead: `docker compose up -d --build`. Database changes are applied
automatically at start-up; take a backup first (Admin -> System -> Backups, or copy `data/`).

To go back to an older version, start it and restore the backup made before the update: the updated database holds
values the older version does not know. For the same reason the app refuses a backup made by a newer version.

## Backups

Admin -> System -> Backups creates them (and automatically every 7 days by default). They are ZIP files in
`data/backups/`; copy that folder off the server from time to time. They hold the database, the settings, and the notes
and subtitles kept in the data folder; not the comic files. With libraries left in place copy `data/own` and
`data/extras` too: the pictures and files of your notes, variant covers, found covers and extracted audio are only there.
