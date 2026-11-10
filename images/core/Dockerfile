# dsa/core: the image of the `migrate` service (docs/contracts/M1.md §10.2), built by `docker compose build migrate` from the
# repository root (the context), filtered by .dockerignore. Two stages on one base image: the build stage installs the locked
# project into /opt/dsa/venv, the runtime stage copies only that venv.

# python:3.12-slim-bookworm: index digest verified 2026-11-03 with a registry HEAD request (the header Docker-Content-Digest equals
# the sha256 of the index body, which lists linux/amd64 and arm64):
#   TOKEN=<"token" of GET https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull>
#   curl -sI -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.oci.image.index.v1+json" https://registry-1.docker.io/v2/library/python/manifests/3.12-slim-bookworm
FROM python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337 AS build

# uv 0.11.21 (this PC's uv, and the bake-off runner's pin): index digest verified 2026-11-03 with the same request against ghcr.io
#   TOKEN=<"token" of GET https://ghcr.io/token?service=ghcr.io&scope=repository:astral-sh/uv:pull>
#   curl -sI -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.oci.image.index.v1+json" https://ghcr.io/v2/astral-sh/uv/manifests/0.11.21
# Its linux/amd64 image holds /uv and /uvx at the root (its two layers listed with tar -tzf; the other entry is an empty io/).
COPY --from=ghcr.io/astral-sh/uv:0.11.21@sha256:ff07b86af50d4d9391d9daf4ff89ce427bc544f9aae87057e69a1cc0aa369946 /uv /uvx /bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/dsa/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /build
# the dependency layer: rebuilt only when pyproject.toml or uv.lock change
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-editable --no-install-project
# the project, non-editable: its data files (migrations, kinds.d) are installed inside site-packages
COPY src ./src
RUN uv sync --frozen --no-editable

# Same base image and digest as the build stage, verified 2026-11-03 with the request above.
FROM python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337 AS runtime

# user and group dsa, uid and gid 10001, no home, no shell
RUN groupadd --gid 10001 dsa \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin dsa
# the named volumes dsa_cas and dsa_projects take their directory's owner when first mounted; left to root, the service user cannot
# write a blob (L-62) or a project's files (docs/contracts/M4a.md §3.2, M4-12)
RUN mkdir -p /srv/dsa/cas /srv/dsa/projects && chown 10001:10001 /srv/dsa/cas /srv/dsa/projects
COPY --from=build /opt/dsa/venv /opt/dsa/venv
ENV PATH=/opt/dsa/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
CMD ["dsa", "--version"]
