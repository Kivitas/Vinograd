# Reproducible toolchain for the simulator core and host tools.
#
# NOTE: Docker is not available in the development environment where this
# project was built, so this image has NOT been built or run there. The
# host build (make / make test) is what all reported results come from.
# Kept minimal and pinned where practical.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        make \
        python3 \
        rustc \
        cargo \
        golang-go \
        openjdk-17-jdk-headless \
        nodejs \
        npm \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/vinograd
COPY . .

# Build and run the full verification suite inside the image.
RUN make && make test && make acceptance

# Default: a short deterministic demonstration run.
CMD ["bash", "-lc", "./build/bin/sim-engine run --scenario examples/demo_scenario.json --output build/container-demo.csv --steps 600 && ./build/bin/rust-guard validate build/container-demo.csv --strict"]
