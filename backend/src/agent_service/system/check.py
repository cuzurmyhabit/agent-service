"""`make check`: read-only environment check (ENV-01, ENV-03).

Never downloads, starts, stops or writes anything. Missing pieces are reported as
not ready; nothing is reported as installed unless it was actually observed.
"""

from __future__ import annotations

import json
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass

from agent_service.core.config import BACKEND_ROOT, PROJECT_ROOT, get_settings
from agent_service.storage.db import check_readiness
from agent_service.system.health import docker_ready, model_status, runner_status


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    required_for: str = "core"


def _run(cmd: list[str], timeout: float = 5.0) -> str | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if out.returncode != 0 or not (out.stdout or out.stderr):
        return None
    lines = [ln for ln in (out.stdout + "\n" + out.stderr).splitlines() if ln.strip()]
    # Prefer a line that names a version (e.g. `ollama --version` warns about 11434 first).
    return next((ln.strip() for ln in lines if "version" in ln.lower()), lines[0].strip())


def port_owner(port: int) -> str | None:
    out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True)
    rows = [line.split() for line in out.stdout.splitlines()[1:]]
    if not rows:
        return None
    return ", ".join(sorted({f"{r[0]}(pid {r[1]})" for r in rows}))


def collect() -> list[Check]:
    s = get_settings()
    checks: list[Check] = []

    def tool(name: str, cmd: list[str], want: str | None = None, required_for: str = "core") -> None:
        v = _run(cmd)
        ok = v is not None and (want is None or want in v)
        checks.append(Check(name, ok, v or "없음", required_for))

    checks.append(Check("platform", platform.machine() == "arm64", f"{platform.system()} {platform.release()} {platform.machine()}"))
    tool("python(uv)", [sys.executable, "--version"], "3.13")
    tool("uv", ["uv", "--version"])
    tool("node", ["node", "--version"])
    tool("yarn", ["yarn", "--version"], "1.22.22")
    tool("git", ["git", "--version"])
    tool("ollama", ["ollama", "--version"])
    ok, msg = docker_ready()
    checks.append(Check("docker daemon", ok, msg))
    if ok:
        rok, rmsg = runner_status(s)
        checks.append(Check("테스트 실행 이미지", rok, rmsg, "patch"))

    for f, label in [("backend/uv.lock", "uv.lock"), ("frontend/yarn.lock", "yarn.lock")]:
        p = PROJECT_ROOT / f
        checks.append(Check(label, p.exists(), "있음" if p.exists() else "없음"))
    stray = [n for n in ("package-lock.json", "pnpm-lock.yaml") if (PROJECT_ROOT / "frontend" / n).exists()]
    checks.append(Check("다른 프런트 lockfile 없음", not stray, ", ".join(stray) or "없음"))

    mp = s.model.port
    own_11434 = port_owner(11434)
    checks.append(Check("기존 11434 서버(변경 안 함)", True, own_11434 or "실행 중 아님", "정보"))
    own = port_owner(mp)
    pidfile = s.data_dir / "run" / "ollama.pid"
    ours = pidfile.exists() and own is not None and f"pid {pidfile.read_text().strip()})" in own
    checks.append(Check(f"모델 포트 {mp} 소유", own is None or ours, own or "비어 있음 (make model-up 전)", "core"))

    ms = model_status(s)
    checks.append(Check("모델 잠금", ms.locked, "resolved" if ms.locked else "unresolved · 추론 불가"))
    checks.append(Check("모델 준비", ms.ready, "; ".join(ms.issues) or f"ready (Ollama {ms.runtime_version}, {'로드됨' if ms.loaded else '콜드'})"))

    db = check_readiness(s)
    checks.append(
        Check(
            "database_ready",
            db.ready,
            "; ".join(db.issues) or f"PostgreSQL {db.server_version}, vector {db.vector_version}, migration v{db.migration_version}",
        )
    )
    infra = BACKEND_ROOT / "config" / "infra-lock.json"
    status = json.loads(infra.read_text()).get("status") if infra.exists() else "없음"
    checks.append(Check("infra-lock", status == "resolved", str(status)))
    return checks


def main(argv: list[str]) -> int:
    checks = collect()
    if "--json" in argv:
        print(json.dumps([asdict(c) for c in checks], ensure_ascii=False, indent=2))
    else:
        width = max(len(c.name) for c in checks)
        for c in checks:
            mark = "OK " if c.ok else "-- "
            print(f"{mark} {c.name.ljust(width)}  {c.detail}")
    blocking = [c for c in checks if not c.ok and c.required_for == "core"]
    print(f"\n준비 안 됨 {len(blocking)}개" if blocking else "\n모든 항목 준비됨", file=sys.stderr)
    return 1 if blocking else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
