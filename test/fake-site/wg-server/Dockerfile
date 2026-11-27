FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends wireguard-tools iproute2 iptables procps \
 && rm -rf /var/lib/apt/lists/*
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
