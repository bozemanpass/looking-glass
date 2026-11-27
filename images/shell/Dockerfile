FROM tsl0922/ttyd:1.7.7 AS ttyd

FROM debian:bookworm-slim
COPY --from=ttyd /usr/bin/ttyd /usr/local/bin/ttyd
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      tmux openssh-client ca-certificates curl iputils-ping mtr-tiny dnsutils \
      netcat-openbsd less vim-tiny procps \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1000 -s /bin/bash lg \
 && mkdir -p /home/lg/.ssh /home/lg/work && chown -R lg:lg /home/lg
COPY lg-shell /usr/local/bin/lg-shell
COPY tmux.conf /home/lg/.tmux.conf
RUN chmod +x /usr/local/bin/lg-shell && chown lg:lg /home/lg/.tmux.conf
USER lg
WORKDIR /home/lg/work
ENV TERM=xterm-256color
# -W writable, -a allow ?arg= from the URL (the landing page's SSH buttons), bound to loopback only.
CMD ["ttyd", "-W", "-a", "-i", "127.0.0.1", "-p", "7681", "-t", "fontSize=14", "-t", "disableLeaveAlert=true", "/usr/local/bin/lg-shell"]
