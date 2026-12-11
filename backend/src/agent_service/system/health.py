"""Readiness checks shared by GET /api/v1/health and `make check`. Side-effect free."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from agent_service import __version__
from agent_service.core.config import Settings
from agent_service.llm.lock import load_lock, normalize_digest
from agent_service.llm.ollama_client import probe
from agent_service.storage.db import check_readiness, read_activity


def docker_ready(timeout: float = 5.0) -> tuple[bool, str]:
    if not shutil.which("docker"):
        return False, "docker CLI 없음"
    try:
        out = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return False, "docker info 시간 초과"
    if out.returncode != 0:
        return False, "Docker 데몬 연결 실패"
    return True, out.stdout.strip()


@dataclass
class ModelStatus:
    locked: bool
    ready: bool
    server_reachable: bool
    runtime_version: str | None = None
    loaded: bool = False
    issues: list[str] = field(default_factory=list)


def kapitsa_status(settings: Settings, lock) -> ModelStatus:
    from agent_service.llm.kapitsa_model import probe_models

    st = ModelStatus(locked=bool(lock and lock.resolved and lock.runtime == "kapitsa"), ready=False, server_reachable=False)
    if not st.locked:
        st.issues.append("Kapitsa 모델 잠금 미확정 (make setup-kapitsa 필요)")
    ids = probe_models(settings.model.base_url)
    st.server_reachable = ids is not None
    if ids is None:
        st.issues.append(f"Kapitsa 서버 {settings.model.base_url} 응답 없음 (make kapitsa-up)")
        return st
    if lock is None:
        return st
    st.runtime_version = lock.section.get("runtime_version")
    if lock.alias not in ids:
        st.issues.append(f"모델 미설치: {lock.alias}")
        return st
    # file hashes are checked before every generation call (models/kapitsa_model.verify_files), not on each health poll
    st.loaded = True
    st.ready = st.locked
    return st


def model_status(settings: Settings) -> ModelStatus:
    lock = load_lock(settings.path(settings.model.lock_file))
    if settings.model.runtime == "kapitsa_macos":
        return kapitsa_status(settings, lock)
    st = ModelStatus(locked=bool(lock and lock.resolved), ready=False, server_reachable=False)
    if not st.locked:
        st.issues.append("모델 잠금 미확정 (make setup-models 필요)")
    res = probe(settings.model.base_url)
    st.server_reachable = res.reachable
    st.runtime_version = res.version
    if not res.reachable:
        st.issues.append(f"전용 모델 서버 {settings.model.base_url} 응답 없음 (make model-up)")
        return st
    if lock is None:
        return st
    tag = next((t for t in res.tags or [] if lock.alias in (t.get("name"), t.get("model"))), None)
    if tag is None:
        st.issues.append(f"모델 미설치: {lock.alias}")
        return st
    if lock.resolved and normalize_digest(tag.get("digest", "")) != normalize_digest(lock.digest or ""):
        st.issues.append("MODEL_DIGEST_MISMATCH: 설치 digest가 잠금과 다름")
        return st
    st.loaded = any(lock.alias in (m.get("name"), m.get("model")) for m in res.loaded or [])
    st.ready = st.locked
    return st


def runner_status(settings: Settings, timeout: float = 5.0) -> tuple[bool, str]:
    """Locked sample test image present locally (no pull, no build)."""
    import json

    lock = settings.data_dir / "runner-lock.json"
    if not lock.exists():
        return False, "테스트 실행 이미지 미준비 (make runner-image)"
    try:
        d = json.loads(lock.read_text())
        r = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", d["image_id"]], capture_output=True, text=True, timeout=timeout)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return False, "테스트 실행 이미지 확인 실패"
    if r.returncode != 0 or r.stdout.strip() != d["image_id"]:
        return False, "잠근 테스트 실행 이미지가 로컬에 없음 (make runner-image)"
    return True, f"{d['image_tag']} {d['image_id'][:19]}"


def health_payload(settings: Settings) -> dict[str, Any]:
    db = check_readiness(settings)
    model = model_status(settings)
    dock_ok, dock_msg = docker_ready()
    issues = list(db.issues) + list(model.issues)
    from agent_service.llm import cancel_guard as G

    pending = G.read(G.path_for(settings.path(settings.app.data_dir)))
    model_ready = model.ready and pending is None
    if pending is not None:
        issues.append("모델 취소 완료 미확인 — " + G.HINT)
    if not dock_ok:
        issues.append(dock_msg)
    else:
        dock_ok, dock_msg = runner_status(settings)
        if not dock_ok:
            issues.append(dock_msg)
    activity = read_activity(settings) if db.ready else None
    worker_ok = activity is None or activity.worker_running   # unknown is not reported as stopped
    if not worker_ok:
        issues.append("워커가 실행 중이 아닙니다. 접수한 작업이 시작되지 않습니다 (make up)")
    ready = db.ready and model_ready and dock_ok and worker_ok
    return {
        "status": "ready" if ready else "not_ready",
        "version": __version__,
        "model_ready": model_ready,
        "model_locked": model.locked,
        "docker_ready": dock_ok,
        "active_job_id": activity.active_job_id if activity else None,
        "issues": issues,
        "database_ready": db.ready,
    }
