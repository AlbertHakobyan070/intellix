# dsa/ds-py: the Python kernel image (docs/contracts/M4a.md section 5), built by `dsa images build ds-py` from the repository root
# (the context; images/ds-py/Dockerfile.dockerignore filters it). Two stages on one base image: the build stage installs the hashed
# lock into /opt/dsa/venv and places the kernel agent and dsa_kernel beside it; the runtime stage copies only that venv.
# Wheels only (--no-build): neither stage has a compiler.

# python:3.12-slim-bookworm: the digest images/core/Dockerfile pins (index digest verified 2026-11-03, see that file).
FROM python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337 AS build

# uv 0.11.21, the digest images/core/Dockerfile pins (its linux/amd64 image holds /uv at the root).
COPY --from=ghcr.io/astral-sh/uv:0.11.21@sha256:ff07b86af50d4d9391d9daf4ff89ce427bc544f9aae87057e69a1cc0aa369946 /uv /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never

RUN uv venv /opt/dsa/venv
COPY images/ds-py/requirements.lock /tmp/requirements.lock
# the lock is the whole closure with hashes (the presidio model wheel included, so nothing is downloaded at runtime)
RUN uv pip install --python /opt/dsa/venv/bin/python --require-hashes --no-deps --no-build -r /tmp/requirements.lock
# `python -I -m kernel_agent` ignores PYTHONPATH and the working directory, so both packages live in the venv's site-packages
COPY src/ds_agents/kernel_agent /opt/dsa/venv/lib/python3.12/site-packages/kernel_agent
COPY images/ds-py/dsa_kernel /opt/dsa/venv/lib/python3.12/site-packages/dsa_kernel
RUN /opt/dsa/venv/bin/python -m compileall -q /opt/dsa/venv/lib/python3.12/site-packages/kernel_agent \
        /opt/dsa/venv/lib/python3.12/site-packages/dsa_kernel

# Same base image and digest as the build stage.
FROM python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337 AS runtime

# user and group dsa, uid and gid 10001, no home, no shell
RUN groupadd --gid 10001 dsa \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin dsa
# IPYTHONDIR, JUPYTER_CONFIG_DIR and JUPYTER_DATA_DIR of sandboxd's create body (M4a section 3.2): empty, owned by root, so they
# are read-only under ReadonlyRootfs and a cell cannot plant a startup file or a kernelspec there
RUN mkdir -p /opt/dsa/ipython /opt/dsa/jupyter/config /opt/dsa/jupyter/data \
    && chown root:root /opt/dsa/ipython /opt/dsa/jupyter/config /opt/dsa/jupyter/data \
    && chmod 755 /opt/dsa/ipython /opt/dsa/jupyter/config /opt/dsa/jupyter/data
COPY --from=build /opt/dsa/venv /opt/dsa/venv
ENV PATH=/opt/dsa/venv/bin:$PATH
WORKDIR /
USER 10001:10001
# equals the create body's Cmd (M4a section 3.2)
CMD ["python", "-I", "-m", "kernel_agent"]
