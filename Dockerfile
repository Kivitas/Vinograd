# Reproducible toolchain plus an image that runs the offline review demo.
#
# Stages:
#   toolchain  compilers, runtimes and Python dev tools matching
#              .github/workflows/ci.yml; no sources, no tests.
#              .devcontainer/devcontainer.json uses this stage.
#   build      toolchain plus the sources, then `make && make test`.
#   runtime    (default) only the offline review package; no compilers, no sources.
#
# The image needs no device access: run it without --device, --privileged or
# host /dev and /sys mounts.
#
# Base pinned by the multi-arch index digest of ubuntu:24.04. Refresh with
#   docker buildx imagetools inspect ubuntu:24.04
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 AS toolchain

ARG GO_VERSION=1.22.12
ARG GO_SHA256_AMD64=4fa4f869b0f7fc6bb1eb2660e74657fbf04cdd290b5aef905585c86051b34d43
ARG GO_SHA256_ARM64=fd017e647ec28525e86ae8203236e0653242722a7436929b1f775744e26278e7
ARG NODE_VERSION=20.20.2
ARG NODE_SHA256_AMD64=df770b2a6f130ed8627c9782c988fda9669fa23898329a61a871e32f965e007d
ARG NODE_SHA256_ARM64=73093db209e4e9e09dd7d15a47aeaab1b74833830df03efa5f942a1122c5fa71
ARG RUSTUP_VERSION=1.29.4
ARG RUSTUP_SHA256_AMD64=dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13
ARG RUSTUP_SHA256_ARM64=62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125
# The stable release at the time of pinning.
ARG RUST_VERSION=1.101.0
# Python dev tools; keep in step with the "Python tools" steps in ci.yml.
ARG PYTEST_VERSION=9.1.1
ARG PYTEST_COV_VERSION=7.1.0
ARG HYPOTHESIS_VERSION=6.179.0
ARG RUFF_VERSION=0.16.9
ARG MYPY_VERSION=2.3.1

ENV LANG=C.UTF-8 \
    RUSTUP_HOME=/opt/rust/rustup \
    PATH=/opt/pytools/bin:/opt/rust/cargo/bin:/usr/local/go/bin:$PATH

# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        git \
        openjdk-17-jdk-headless \
        python3 \
        python3-venv \
        xz-utils \
    && rm -rf /var/lib/apt/lists/*

SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# Official Go, Node and rustup downloads, each checked against a pinned SHA-256.
WORKDIR /tmp
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
      amd64) go_arch=amd64; node_arch=x64; rust_arch=x86_64; \
             go_sha="$GO_SHA256_AMD64"; node_sha="$NODE_SHA256_AMD64"; rustup_sha="$RUSTUP_SHA256_AMD64" ;; \
      arm64) go_arch=arm64; node_arch=arm64; rust_arch=aarch64; \
             go_sha="$GO_SHA256_ARM64"; node_sha="$NODE_SHA256_ARM64"; rustup_sha="$RUSTUP_SHA256_ARM64" ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac; \
    curl -fsSLo go.tar.gz "https://dl.google.com/go/go${GO_VERSION}.linux-${go_arch}.tar.gz"; \
    echo "${go_sha}  go.tar.gz" | sha256sum -c -; \
    tar -C /usr/local -xzf go.tar.gz; \
    curl -fsSLo node.tar.xz "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${node_arch}.tar.xz"; \
    echo "${node_sha}  node.tar.xz" | sha256sum -c -; \
    tar -C /usr/local --strip-components=1 --no-same-owner -xJf node.tar.xz; \
    curl -fsSLo rustup-init "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/${rust_arch}-unknown-linux-gnu/rustup-init"; \
    echo "${rustup_sha}  rustup-init" | sha256sum -c -; \
    chmod +x rustup-init; \
    CARGO_HOME=/opt/rust/cargo ./rustup-init -y --no-modify-path --profile minimal \
        --default-toolchain "$RUST_VERSION" --component clippy,rustfmt; \
    rm -f go.tar.gz node.tar.xz rustup-init

# A venv first on PATH, so `python3` in make targets resolves to it (as in CI).
RUN python3 -m venv /opt/pytools \
    && /opt/pytools/bin/pip install --no-cache-dir \
        "pytest==$PYTEST_VERSION" \
        "pytest-cov==$PYTEST_COV_VERSION" \
        "hypothesis==$HYPOTHESIS_VERSION" \
        "ruff==$RUFF_VERSION" \
        "mypy==$MYPY_VERSION"

RUN useradd --create-home --uid 10001 --shell /bin/bash vinograd \
    && install -d -o vinograd -g vinograd /opt/vinograd
USER 10001:10001
# Toolchains stay root-owned; cargo's writable state lives in the user's home.
ENV CARGO_HOME=/home/vinograd/.cargo HOME=/home/vinograd

WORKDIR /opt/vinograd

FROM toolchain AS build
COPY --chown=vinograd:vinograd . .

# Build and verify, then stage the offline review package (the same file set
# .github/workflows/offline.yml and release.yml stage, plus LICENSE).
RUN make && make test \
    && package=/tmp/vinograd-offline \
    && mkdir -p "$package/tools" "$package/examples" "$package/schemas" \
    && cp Makefile LICENSE "$package/" \
    && cp tools/vinograd_offline.py tools/vinograd_extras.py tools/report.py "$package/tools/" \
    && cp -R tools/offline_review "$package/tools/" \
    && cp -R examples/offline "$package/examples/" \
    && cp schemas/telemetry.fields.json "$package/schemas/"

FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 AS runtime
ENV LANG=C.UTF-8
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends make python3 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 vinograd \
    && install -d -o vinograd -g vinograd /opt/vinograd
USER 10001:10001
WORKDIR /opt/vinograd
COPY --from=build --chown=vinograd:vinograd /tmp/vinograd-offline/ ./

CMD ["sh", "-c", "make offline-demo && printf '\\nOffline review page: %s\\nCopy it out with: docker cp <container>:%s .\\n' \"$PWD/build/offline-demo/review.html\" \"$PWD/build/offline-demo/review.html\""]
