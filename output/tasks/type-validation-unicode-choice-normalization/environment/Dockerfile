FROM python:3.12.8-slim@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
RUN mkdir click \
    && git -C click init \
    && git -C click remote add origin https://github.com/pallets/click.git \
    && git -C click fetch --depth=1 origin fd183b2ced1cb5857784fe7fb22f4982f671f098 \
    && git -C click checkout --detach FETCH_HEAD \
    && python -m pip install --no-cache-dir flit_core==3.12.0 pytest==8.3.5 \
    && python -m pip install --no-cache-dir --no-build-isolation -e /workspace/click

WORKDIR /workspace/click
