FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    bash python3 gcc libc6-dev golang-go nodejs node-typescript \
    && rm -rf /var/lib/apt/lists/*
USER 65533:65533
