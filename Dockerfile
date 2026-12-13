# Arkstead in a container (Linux). The archive is a folder you mount at /archive.
#   docker run -d --name arkstead --network host -v "/path/to/Media Archive:/archive" ghcr.io/ghostbytes-anujrohatgi/arkstead
# Then open http://127.0.0.1:8787 on that machine. The server only listens on 127.0.0.1 (host networking keeps it
# that way); turn on the local network in Settings to reach it from other devices, with the owner passphrase.
# Disc reading needs macOS for now, so the disc tools aren't in the image.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libimage-exiftool-perl flac libchromaprint-tools lame sox libarchive-tools \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 arkstead
WORKDIR /app
COPY *.py arkstead tvframes.js LICENSE README.md ./
COPY ui ui
COPY plugins plugins
RUN chmod 755 arkstead && ln -s /app/arkstead /usr/local/bin/arkstead && python -m compileall -q /app

ENV ARKSTEAD_ARCHIVE=/archive PYTHONUNBUFFERED=1
VOLUME /archive
USER arkstead
CMD ["python", "-I", "/app/arkstead", "serve"]
