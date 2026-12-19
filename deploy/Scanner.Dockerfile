# Only architecture-independent signed databases are copied from this stage.
ARG SEED_PLATFORM=linux/amd64
FROM --platform=$SEED_PLATFORM clamav/clamav:1.4 AS database
FROM python:3.13-slim-bookworm
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       clamav-daemon clamdscan clamav-freshclam \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /run/clamav && chown clamav:clamav /run/clamav /var/lib/clamav /var/log/clamav
COPY --from=database --chown=clamav:clamav /var/lib/clamav/*.cvd /var/lib/clamav/
COPY deploy/clamd.conf /etc/clamav/clamd.conf
USER clamav
CMD ["sh", "-ec", "freshclam --daemon --stdout; exec clamd --foreground"]
