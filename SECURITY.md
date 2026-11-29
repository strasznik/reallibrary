# Security policy

## Supported versions

Only the latest release (the newest `v*` tag and the `latest` image on `ghcr.io`) gets security fixes.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private reporting instead: the **Security** tab of this repository ->
**Report a vulnerability**. Describe the problem, the affected version and how to reproduce it. You will get an answer
there; a fix is released as a new version and the advisory is published after it.

## How releases are built

- Images are built only by `.github/workflows/image.yml`, and only when a maintainer pushes a `v*` tag (or starts the
  workflow by hand). Pull requests do not run it and get no access to the registry.
- Every action in the workflows is pinned to a full commit SHA; the repository only allows GitHub's own actions and
  `docker/*`, and requires SHA pinning. Base images in the `Dockerfile` are pinned by digest.
- Release tags `v*` cannot be moved or deleted, and the default branch cannot be force-pushed or deleted.
