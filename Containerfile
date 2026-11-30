# Run Scorch from this source checkout in a container.
#
#   podman build -t scorch .
#   podman run --rm -it --userns=keep-id:uid=1000,gid=1000 \
#     -v ~/.config/scorch:/home/scorch/.config/scorch:Z scorch --help
#
# keep-id maps your user onto the container's (UID 1000), so the private 0600
# configuration files stay readable and writable through the mount.
#
# Only the locked runtime dependencies are installed; tests and development tools
# stay out. There is no OS keychain in the container, so the mounted
# configuration directory must keep its credentials in the file store. See
# docs/packaging.md#container for the mount, credentials, and sign-in.
#
# Users build the image by hand, and CI builds it to check that it still
# builds and starts; no image is published. The base is a tag, not a digest,
# so each build starts from Fedora 45's current security updates; nothing
# would keep a pinned digest up to date.
FROM registry.fedoraproject.org/fedora:45

# Fedora's Python 3.14 rather than its default python3 (3.15): every locked
# dependency has a 3.14 wheel, while PyYAML has none for 3.15 yet and would be
# built from source. Move to python3 once each one ships a 3.15 wheel. The
# fixed UID is the one the keep-id mapping above names.
RUN dnf install -y --setopt=install_weak_deps=False ca-certificates python3.14 uv \
    && dnf clean all \
    && useradd --create-home --uid 1000 --shell /sbin/nologin scorch

# Use Fedora's Python, never a downloaded one, and keep the environment outside
# the source tree so a mounted checkout cannot shadow it.
ENV UV_PYTHON=/usr/bin/python3.14 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/scorch \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

WORKDIR /src
# Dependencies first, so source edits rebuild only the last layer. Wheels
# only: a dependency without one for this Python fails the build instead of
# running its build code here.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-build
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

USER scorch
WORKDIR /home/scorch
ENV PATH=/opt/scorch/bin:$PATH \
    XDG_CONFIG_HOME=/home/scorch/.config
ENTRYPOINT ["scorch"]
CMD ["--help"]
