FROM alpine:edge
RUN printf '%s\n' \
      'https://dl-cdn.alpinelinux.org/alpine/edge/main' \
      'https://dl-cdn.alpinelinux.org/alpine/edge/community' \
      '@testing https://dl-cdn.alpinelinux.org/alpine/edge/testing' > /etc/apk/repositories \
    && apk add --no-cache ca-certificates python3 ffmpeg telegram-bot-api@testing \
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
