FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends wireguard-tools iproute2 iptables procps iputils-ping \
 && rm -rf /var/lib/apt/lists/*
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
HEALTHCHECK --interval=30s --timeout=5s CMD wg show >/dev/null
ENTRYPOINT ["/entrypoint.sh"]
