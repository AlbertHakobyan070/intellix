# DS Agents control panel. Builder pinned to rust 1.99.0 (published 2026-10-06), runtime to debian bookworm-20261020-slim.
FROM rust:1.99.0-slim-bookworm AS build
ENV CARGO_BUILD_JOBS=4
WORKDIR /src
COPY Cargo.toml Cargo.lock* ./
COPY src src
COPY registry registry
# A test in logic.rs reads the proxy template (kernel deny rules must precede every allow rule).
COPY haproxy.cfg.template haproxy.cfg.template
# The build fails if a test fails.
RUN cargo test --release
RUN cargo build --release

# `docker build --target lockfile --output type=local,dest=<dir> .` copies the resolved Cargo.lock back out.
FROM scratch AS lockfile
COPY --from=build /src/Cargo.lock /Cargo.lock

FROM debian:bookworm-20261020-slim AS runtime
ARG GIT_COMMIT=
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin panel \
    && mkdir -p /app /data \
    && date -u +%Y-%m-%dT%H:%M:%SZ > /app/built_at
COPY --from=build /src/target/release/dsa-panel /app/dsa-panel
COPY static /app/static
COPY registry /app/registry
ENV GIT_COMMIT=${GIT_COMMIT}
USER 10001
EXPOSE 8790
HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 CMD ["/app/dsa-panel", "--healthcheck"]
ENTRYPOINT ["/app/dsa-panel"]
