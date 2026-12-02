# Wine base for the hosted MT5 bridge.
#
# This image prepares Wine, a Windows Python and the worker source. It does NOT
# download MetaTrader 5: the broker's terminal is licensed and must be installed
# once into a template prefix by the operator. The agent copies that template per
# account.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl wine64 wine32 xvfb python3 procps \
    && rm -rf /var/lib/apt/lists/*

# Windows Python 3.11 and MetaTrader5 are installed into the template prefix by
# the operator (see ../README.md). The agent mounts /srv/signal-trader/mt5.
COPY worker.py /opt/signal-trader/worker.py
COPY agent.py /opt/signal-trader/agent.py

VOLUME ["/srv/signal-trader/mt5"]
ENTRYPOINT ["python3", "/opt/signal-trader/agent.py"]
