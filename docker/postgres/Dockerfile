ARG POSTGRES_IMAGE=postgres:19.0-trixie@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e
FROM ${POSTGRES_IMAGE} AS builder
ARG PG_TEXTSEARCH_VERSION=1.6.0 PG_TEXTSEARCH_REVISION=8827063c73f53fd90433dd6371db53c13d0a9c59
ARG PG_TEXTSEARCH_SHA256=fea329410b7e3cb99b65375c418b9b88ac0e45f2b1f8dbd6500a77a0b7a24668
RUN apt-get update && apt-get install -y --no-install-recommends build-essential "postgresql-server-dev-${PG_MAJOR}=${PG_VERSION}" ca-certificates curl libicu-dev libssl-dev liblz4-dev libzstd-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /tmp/src
RUN curl -fsSL -o /tmp/pg_textsearch.tar.gz "https://codeload.github.com/timescale/pg_textsearch/tar.gz/${PG_TEXTSEARCH_REVISION}" \
    && echo "${PG_TEXTSEARCH_SHA256}  /tmp/pg_textsearch.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/pg_textsearch.tar.gz --strip-components=1 \
    && grep -Eq "^default_version[[:space:]]*=[[:space:]]*'${PG_TEXTSEARCH_VERSION}'$" pg_textsearch.control \
    && make -j"$(nproc)" && make DESTDIR=/opt/install install

FROM ${POSTGRES_IMAGE} AS runtime
ARG PGVECTOR_PACKAGE_VERSION=0.8.7-2.pgdg13+1
ARG POSTGIS_PACKAGE_VERSION=3.7.0+dfsg-2.pgdg13+1
ARG PATRONI_VERSION=4.1.5
ARG PSYCOPG_VERSION=3.3.4
ENV PGDATA=/var/lib/postgresql/19/data PYTHONDONTWRITEBYTECODE=1
COPY --from=builder /opt/install/ /
COPY --chmod=0644 docker/postgres/requirements.lock /tmp/requirements.lock
RUN apt-mark hold "postgresql-${PG_MAJOR}" "postgresql-client-${PG_MAJOR}" "postgresql-${PG_MAJOR}-jit" \
    && apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        "postgresql-${PG_MAJOR}-pgvector=${PGVECTOR_PACKAGE_VERSION}" \
        "postgresql-${PG_MAJOR}-postgis-3=${POSTGIS_PACKAGE_VERSION}" \
        "postgresql-${PG_MAJOR}-postgis-3-scripts=${POSTGIS_PACKAGE_VERSION}" \
        python3 python3-pip curl util-linux \
    && rm -f /usr/local/bin/gosu \
    && sed -i 's|exec gosu postgres "\$BASH_SOURCE" "\$@"|exec setpriv --reuid postgres --regid "'"$(id -g postgres)"'" --init-groups -- "\$BASH_SOURCE" "\$@"|' /usr/local/bin/docker-entrypoint.sh \
    && grep -q 'exec setpriv --reuid postgres' /usr/local/bin/docker-entrypoint.sh \
    && grep -q "^patroni==${PATRONI_VERSION} " /tmp/requirements.lock \
    && grep -q "^psycopg==${PSYCOPG_VERSION} " /tmp/requirements.lock \
    && pip3 install --no-cache-dir --break-system-packages --require-hashes -r /tmp/requirements.lock \
    && rm -f /tmp/requirements.lock && rm -rf /var/lib/apt/lists/*
COPY --chmod=0755 docker/postgres/entrypoint.sh /usr/local/bin/brotal-entrypoint.sh
COPY --chmod=0755 docker/postgres/post_bootstrap.sh /usr/local/bin/post_bootstrap.sh
COPY --chmod=0755 docker/postgres/init-extensions.sh /docker-entrypoint-initdb.d/10-extensions.sh
COPY --chmod=0755 docker/postgres/render-patroni.sh /usr/local/bin/render-patroni.sh
COPY --chmod=0644 docker/postgres/patroni.yml /usr/share/doc/brotal/patroni.example.yml
COPY THIRD_PARTY_NOTICES /usr/share/doc/brotal/THIRD_PARTY_NOTICES
RUN mkdir -p /etc/patroni "$PGDATA" && chown -R postgres:postgres /etc/patroni /var/lib/postgresql && chmod 0700 "$PGDATA"
ENTRYPOINT ["/usr/local/bin/brotal-entrypoint.sh"]
CMD ["postgres"]
