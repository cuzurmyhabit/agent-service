#!/usr/bin/env bash
# Build the sample test runner image and record its real digest.
# Uses the network only for the base image / wheels during this build.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="agent-service-runner:pytest_sample_v1"
LOCK="$ROOT/.agent-service/runner-lock.json"
cd "$ROOT"
cmd="${1:-build}"
case "$cmd" in build|lock) ;; *) echo "usage: $0 {build|lock}" >&2; exit 2 ;; esac
if [[ "$cmd" == build ]]; then docker build --pull=false -t "$TAG" docker/runner; fi
{
    id="$(docker image inspect --format '{{.Id}}' "$TAG")"
    py="$(docker run --rm --network none "$TAG" python -c 'import platform;print(platform.python_version())')"
    pt="$(docker run --rm --network none "$TAG" python -c 'import pytest;print(pytest.__version__)')"
    dep="$(shasum -a 256 docker/runner/requirements.lock | cut -d' ' -f1)"
    base="$(sed -n 's/^FROM .*@\(sha256:[0-9a-f]*\).*/\1/p' docker/runner/Dockerfile)"
    mkdir -p "$(dirname "$LOCK")"
    printf '{\n  "status": "resolved",\n  "test_profile_id": "pytest_sample_v1",\n  "image_tag": "%s",\n  "image_id": "%s",\n  "base_image_digest": "%s",\n  "python_version": "%s",\n  "pytest_version": "%s",\n  "dependency_lock_hash": "%s",\n  "recorded_by": "scripts/runner_image.sh"\n}\n' \
      "$TAG" "$id" "$base" "$py" "$pt" "$dep" > "$LOCK"
    cat "$LOCK"
}
