#!/bin/sh
set -eu
mkdir -p /home/lg/.ssh
cp /keys/authorized_keys /home/lg/.ssh/authorized_keys
chown -R lg:lg /home/lg/.ssh; chmod 700 /home/lg/.ssh; chmod 600 /home/lg/.ssh/authorized_keys
ssh-keygen -A >/dev/null
exec /usr/sbin/sshd -D -e
