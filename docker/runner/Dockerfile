# Sample test runner for the pytest_sample_v1 profile.
# Base pinned by digest; Python deps installed from a hash-locked file. Network is only used
# while building this image (`make runner-image`); tests run with --network none.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
COPY requirements.lock /opt/runner/requirements.lock
RUN pip install --no-cache-dir --no-deps --require-hashes -r /opt/runner/requirements.lock \
 && useradd --uid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin runner \
 && python -c "import pytest, zoneinfo; zoneinfo.ZoneInfo('Asia/Seoul'); print(pytest.__version__)"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_INDEX=1
USER 10001:10001
WORKDIR /work
