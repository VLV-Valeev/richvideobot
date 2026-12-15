FROM alpine:edge AS bot-api
RUN printf '%s\n' \
      'https://dl-cdn.alpinelinux.org/alpine/edge/main' \
      'https://dl-cdn.alpinelinux.org/alpine/edge/community' \
      '@testing https://dl-cdn.alpinelinux.org/alpine/edge/testing' > /etc/apk/repositories \
    && mkdir -p /telegram/etc/apk \
    && cp -a /etc/apk/keys /etc/apk/repositories /telegram/etc/apk/ \
    && apk --root /telegram --initdb add --no-cache --no-scripts telegram-bot-api@testing

FROM alpine:3.25
# Keep the Edge loader and libraries private to the Bot API process.
COPY --from=bot-api /telegram/ /opt/telegram/
RUN apk add --no-cache ca-certificates python3 ffmpeg \
    && printf '%s\n' '#!/bin/sh' \
      'exec /opt/telegram/lib/ld-musl-*.so.1 --library-path /opt/telegram/lib:/opt/telegram/usr/lib /opt/telegram/usr/bin/telegram-bot-api "$@"' \
      > /usr/bin/telegram-bot-api \
    && chmod 0755 /usr/bin/telegram-bot-api \
    && addgroup -S -g 10001 videobot \
    && adduser -S -D -H -u 10001 -G videobot videobot \
    && install -d -m 0700 -o 10001 -g 10001 /state \
    && touch /state/.videobot-volume \
    && chown 10001:10001 /state/.videobot-volume \
    && ffmpeg -hide_banner -encoders 2>/dev/null | grep -qw libx264 \
    && ffprobe -version >/dev/null \
    && telegram-bot-api --version
WORKDIR /app
COPY run_local.py /app/
COPY src/ /app/src/
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/state
USER 10001:10001
ENTRYPOINT ["python3", "/app/run_local.py"]
CMD ["run"]
