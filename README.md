# videobot1

A personal Telegram bot that turns a direct or forwarded MP4 into a 1080×1920 video at 30 fps. It works in a private chat with one configured owner. Choose a format and one of three reusable template slots; each slot can hold a background, top video, banner and hook. You can skip or replace elements. The bot renders one job at a time, sends the result as an MP4, and deletes the job only after Telegram confirms delivery. The template stays available for the next job.

- **Format 1:** layered vertical montage with the original audio and an optional green-screen hook near the end.
- **Format 2:** layered montage followed by a full-screen hook with its own audio.
- **Format 3:** a full-screen hook interrupts the original midway, then the original montage and audio resume where they paused.

[Инструкция по установке на русском](INSTALL.ru.md)

## Install on Ubuntu

After cloning and reviewing this repository, open a real SSH terminal in the clone and run:

```sh
sudo ./install.sh
```

The installer targets **Ubuntu 24.04 LTS and 26.04 LTS on x86_64/amd64**, with systemd. Other Ubuntu releases (including future ones), ARM64, other distributions, WSL and container/chroot installs are not supported. Run `./install.sh --check` for a read-only host preflight. Use a server with outbound access to Ubuntu package mirrors, Docker Hub, Alpine mirrors and Telegram. One CPU and about 1 GB RAM are a starting point for light use, not a guarantee for large or complex videos; allow several GB of free disk space for the image, input, output and Telegram’s file cache.

Have a token from BotFather, your own **numeric Telegram user ID**, and your `api_id` and `api_hash` from Telegram’s application settings (`my.telegram.org`). The installer prompts for all four with echo disabled. Do not paste them into shell commands, chat, source files, or Git. If Docker is missing, it installs Ubuntu’s `docker.io` and `docker-buildx` from Universe, with CA certificates. It enables the local system Docker service, builds the application image, and starts the bot with a restart policy. No port needs to be opened or forwarded. The Local Bot API is bound to `127.0.0.1:8081` **inside** the container and is not published to the host. The same container runs both the API and the worker unprivileged.

For **cloud mode** without an `api_id` or `api_hash`, run `sudo ./install.sh --cloud` instead. Inputs are limited to 20 MB, and the bot accepts up to 50 MB for outgoing video. Local mode supports larger files. The installer will not change an existing volume’s API mode or overwrite credentials.

**Before reusing a token:** stop any other worker and remove any webhook without dropping pending updates. For local setup, the installer calls Telegram’s cloud `logOut` before the first local start and records confirmation in the private volume. Telegram does not allow returning to its cloud Bot API for ten minutes after `logOut`. When moving from another Local Bot API instance, follow Telegram’s server-to-server migration guidance instead of running this fresh-install procedure over it. Existing installations and data are not migrated automatically.

Send `/start` to the bot in its private chat, configure a template, and try a short non-sensitive MP4. A running container does not establish that the credential, user ID, or Telegram connection is correct.

## Operate and update

```sh
sudo docker ps --filter name=videobot1
sudo docker logs --tail 100 videobot1
sudo docker stop videobot1
sudo docker start videobot1
```

The named volume `videobot1-state` contains credentials, templates, pending work, and the local API’s files. Treat the entire volume and its backups as private; Docker administrators can read it. Stop the bot before backing up or restoring the volume. Preserve ownership and permissions (`10001:10001` for application data). Do not prune volumes or publish volume contents. Monitor disk space; the bot’s job cleanup does **not** prune Telegram’s cache.

For updates, wait for the bot to be idle, back up the volume, and keep a copy of the previous image if you need rollback. Stop and remove **only** the `videobot1` container, update the reviewed clone, and rerun the same installer command. It reuses the saved configuration and data. A manually stopped container stays stopped across reboots. To uninstall, stop and remove the container; deleting the volume separately is irreversible and is not part of uninstall or updates.

## Packages and verification

The image uses the Docker Official Image `alpine:edge` and `apk`’s normal signature verification. Python and FFmpeg come from Alpine’s main/community repositories; only `telegram-bot-api` is explicitly selected from Edge testing. Nothing is compiled. Edge testing is rolling and the package or its dependencies may change; a future build is not guaranteed to match a previous build. Keep the known-good image for rollback.

Offline test command (Python 3.11+, Bash, FFmpeg with `libx264`, and ffprobe required):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Tests use generated clips, fake credentials, and loopback test servers. Staging verification covered the Ubuntu 26.04 amd64 host preflight, signed Alpine packages (Bot API 10.5, FFmpeg 9.1 and Python 3.14.11), and all 20 tests in an isolated Alpine filesystem. A separate offline check verified hidden terminal input, private secret-file permissions, and a real Bot API HTTP listener bound only to loopback. A Docker build and full install, boot restart, live Telegram delivery, large-file throughput and an Ubuntu 24.04 host were not tested in staging.

Upstream references: the official Alpine package index (`pkgs.alpinelinux.org`), the Docker Alpine Official Image (`docker.io/library/alpine`), and the Telegram Bot API documentation (`core.telegram.org/bots/api`, “Using a Local Bot API Server”).
