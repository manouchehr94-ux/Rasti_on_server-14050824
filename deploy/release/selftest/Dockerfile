FROM ubuntu:24.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y --no-install-recommends python3 python3-venv python3-pip openssh-server openssh-client postgresql-16 postgresql-client-16 redis-server restic sudo ca-certificates git curl systemd && rm -rf /var/lib/apt/lists/*
# Validate real systemd unit files during the isolated backup installer tests.
# systemd is a build-time test dependency here; PID 1 remains the rehearsal process.
RUN test -x /usr/bin/systemd-analyze && /usr/bin/systemd-analyze --version
RUN python3 -m venv /opt/test-venv
ENV PATH=/opt/test-venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
