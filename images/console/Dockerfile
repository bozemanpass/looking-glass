# ipmi-connect (browser BMC console) built from a configurable repo/ref, plus the
# looking-glass launcher that starts one instance per console on demand.
ARG IPMI_CONNECT_REPO=https://github.com/mhamzahkhan/ipmi-connect.git
ARG IPMI_CONNECT_REF=main

FROM golang:1.27-bookworm AS build
ARG IPMI_CONNECT_REPO
ARG IPMI_CONNECT_REF
RUN git clone "$IPMI_CONNECT_REPO" /src && cd /src && git checkout --quiet "$IPMI_CONNECT_REF"
WORKDIR /src
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /ipmi-connect ./cmd/ipmi-connect \
 && /ipmi-connect --version

FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1000 -s /usr/sbin/nologin lg \
 && mkdir -p /media && chown lg:lg /media
COPY --from=build /ipmi-connect /usr/local/bin/ipmi-connect
COPY launcher.py /usr/local/bin/lg-console-launcher
RUN chmod +x /usr/local/bin/lg-console-launcher
USER lg
WORKDIR /media
CMD ["python3", "-I", "/usr/local/bin/lg-console-launcher"]
