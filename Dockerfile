# syntax=docker/dockerfile:1

# Base images are pinned by the digest of their multi-arch index (manifest list), taken 2026-12-14, next to the tag
# that names them. To refresh: read the current index digest of the tag (the Docker-Content-Digest header):
#   curl -sI -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.oci.image.index.v1+json" \
#        https://registry-1.docker.io/v2/library/node/manifests/24-slim | grep -i docker-content-digest
# (TOKEN from https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/node:pull), check that
# `docker manifest inspect docker.io/library/node@sha256:<digest>` lists linux/amd64 and linux/arm64, and replace both lines.

# --- frontend build -------------------------------------------------------------------
# built on the build machine's own architecture: the result is static files, the same for every target
FROM --platform=$BUILDPLATFORM node:24-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- runtime ----------------------------------------------------------------------------
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    RC_DATA_DIR=/data \
    RC_LIBRARY_DIR=/library \
    RC_STATIC_DIR=/app/static

# tesseract: collected-issue OCR and language detection (eng/pol/jpn); bsdtar (libarchive): CBR/RAR incl. RAR5 extraction (unar returned short pages for some WinRAR 5 files); djvulibre-bin: DJVU covers and page counts
# unrar (RARLAB, Debian non-free, pinned): fallback only for RAR archives bsdtar cannot decode (solid RAR4, old
# compression; services/archive.py). It is freeware, not free software: its licence allows distributing it inside
# other software packages and is in the image at /usr/share/doc/unrar/copyright. `--build-arg WITH_UNRAR=0` builds an
# image without it (Admin -> Diagnostics then says it is missing).
# unar must never be installed.
# ffmpeg (Debian trixie main/security, pinned; taken 2026-11-18 from the base image's sources): the sound of a video
# lesson as mono 16 kHz Opus for the local Whisper server, and (ffprobe + ffmpeg) text subtitle streams inside a
# video extracted as SRT (services/video_subtitles.py)
ARG WITH_UNRAR=1
ARG UNRAR_VERSION=1:7.1.8-1
ARG FFMPEG_VERSION=7:7.1.6-0+deb13u1
RUN if [ "${WITH_UNRAR}" = "1" ]; then \
      sed -i 's/^Components: main$/Components: main non-free/' /etc/apt/sources.list.d/debian.sources; \
    fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-pol tesseract-ocr-jpn libarchive-tools djvulibre-bin "ffmpeg=${FFMPEG_VERSION}" \
 && if [ "${WITH_UNRAR}" = "1" ]; then apt-get install -y --no-install-recommends "unrar=${UNRAR_VERSION}"; fi \
 && ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libopus \
 && if command -v unar >/dev/null; then echo "unar must not be installed" >&2; exit 1; fi \
 && rm -rf /var/lib/apt/lists/*

# kepubify: EPUB -> KEPUB for "Download for Kobo" (services/send_reader.py). One static Go binary (~3.6 MB) per
# architecture, pinned and checked against the SHA-256 of the release file (upstream publishes no checksum file;
# v5.1.0 for both taken 2026-12-14). TARGETARCH is set by BuildKit (amd64 or arm64).
ARG TARGETARCH
ARG KEPUBIFY_VERSION=v5.1.0
ARG KEPUBIFY_SHA256_AMD64=d66472624f07902b06cbf5ea6d92f23901171010586574ff11a58ba0436a0337
ARG KEPUBIFY_SHA256_ARM64=00d160e8601864c61bf8a951529790ad67adcc60fecf3cb3953fd004f33eafd2
RUN case "${TARGETARCH:-amd64}" in \
      amd64) file=kepubify-linux-64bit; sum="${KEPUBIFY_SHA256_AMD64}" ;; \
      arm64) file=kepubify-linux-arm64; sum="${KEPUBIFY_SHA256_ARM64}" ;; \
      *) echo "no kepubify build pinned for ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
 && python -c "import hashlib, sys, urllib.request; data = urllib.request.urlopen(sys.argv[1], timeout=120).read(); \
digest = hashlib.sha256(data).hexdigest(); sys.exit(f'kepubify checksum mismatch: {digest}') if digest != sys.argv[2] else None; \
open('/usr/local/bin/kepubify', 'wb').write(data)" \
    "https://github.com/pgaskin/kepubify/releases/download/${KEPUBIFY_VERSION}/${file}" "${sum}" \
 && chmod 0755 /usr/local/bin/kepubify \
 && /usr/local/bin/kepubify --version

# deno: the JavaScript runtime yt-dlp needs for YouTube (its README: "yt-dlp-ejs ... A JavaScript runtime/engine like
# deno (recommended) ... is also required"; without one YouTube offers fewer formats and the extraction is
# deprecated). Used by Watch later (services/watch_later.py) and the YouTube subtitles of video lessons. One binary
# per architecture from deno's GitHub releases, pinned and checked against the SHA-256 the release publishes
# (v2.9.9 taken 2026-12-14; yt-dlp 2026.11.23 asks for deno >= 2.9.8). About 96 MB (amd64) / 86 MB (arm64) unpacked.
ARG DENO_VERSION=v2.9.9
ARG DENO_SHA256_AMD64=96d071a7efe3104f3aab665ea4cfd7be8268a9b0e1ecdb4648b0108da91dd909
ARG DENO_SHA256_ARM64=038787cef2029b4c8260abfea17bbfd7b7af2d62e023d4d629d0006848c36df1
RUN case "${TARGETARCH:-amd64}" in \
      amd64) file=deno-x86_64-unknown-linux-gnu.zip; sum="${DENO_SHA256_AMD64}" ;; \
      arm64) file=deno-aarch64-unknown-linux-gnu.zip; sum="${DENO_SHA256_ARM64}" ;; \
      *) echo "no deno build pinned for ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
 && python -c "import hashlib, io, sys, urllib.request, zipfile; data = urllib.request.urlopen(sys.argv[1], timeout=300).read(); \
digest = hashlib.sha256(data).hexdigest(); sys.exit(f'deno checksum mismatch: {digest}') if digest != sys.argv[2] else None; \
open('/usr/local/bin/deno', 'wb').write(zipfile.ZipFile(io.BytesIO(data)).read('deno'))" \
    "https://github.com/denoland/deno/releases/download/${DENO_VERSION}/${file}" "${sum}" \
 && chmod 0755 /usr/local/bin/deno \
 && /usr/local/bin/deno --version

WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt
COPY backend/app ./app
COPY VERSION ./VERSION
COPY HISTORY.md ./HISTORY.md
COPY HISTORY.pl.md ./HISTORY.pl.md
COPY --from=frontend /src/dist ./static

# Runs as any UID (compose sets user: PUID:PGID), so the data dirs must be writable.
RUN mkdir -p /data /library && chmod 0777 /data /library
VOLUME ["/data"]
EXPOSE 8080 8443

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -m app.healthcheck || exit 1

# app.serve runs one uvicorn worker on purpose (background jobs and the folder watcher live
# in-process) over HTTP on 8080, or over HTTPS on 8443 with 8080 redirecting (Admin -> HTTPS).
CMD ["python", "-m", "app.serve"]
