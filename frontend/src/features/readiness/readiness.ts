import type { Health } from "@/shared/api/types";

export type CheckState = "ok" | "fail" | "wait";

export interface ReadinessCheck {
  id: "database" | "model_lock" | "model_server" | "docker" | "worker";
  title: string;
  state: CheckState;
  stateText: string;
  detail: string;
  issues: string[];
  command: string | null;
  why: string;
}

const match = (issues: string[], words: string[]) => issues.filter((i) => words.some((w) => i.includes(w)));

/** Turn the contract's Health booleans + issue strings into ordered checklist rows. */
export function readinessChecks(h: Health): ReadinessCheck[] {
  const dbIssues = match(h.issues, ["DB", "스키마", "마이그레이션", "체크포인터", "vector", "DATABASE_URL", "PostgreSQL"]);
  const lockIssues = match(h.issues, ["잠금"]);
  const serverIssues = match(h.issues, ["모델 서버", "모델 미설치", "DIGEST", "11435", "모델 취소"]);
  const dockerIssues = match(h.issues, ["Docker", "docker", "실행 이미지"]);
  const workerIssues = match(h.issues, ["워커"]);

  const checks: ReadinessCheck[] = [
    {
      id: "database",
      title: "로컬 PostgreSQL",
      state: h.database_ready ? "ok" : "fail",
      stateText: h.database_ready ? "준비됨" : "준비 안 됨",
      detail: h.database_ready
        ? "127.0.0.1:5433 · app·rag·langgraph 스키마, pgvector, 마이그레이션 확인"
        : "조사 기록과 검색 자료를 저장할 DB가 아직 준비되지 않았어요.",
      issues: dbIssues,
      command: h.database_ready ? null : "make db-up && make db-migrate",
      why: "조사·이벤트·체크포인트가 여기에 저장돼 재시작 뒤에도 이어집니다.",
    },
    {
      id: "model_lock",
      title: "모델 잠금 (qwen3 8B Q4)",
      state: h.model_locked ? "ok" : "fail",
      stateText: h.model_locked ? "확정" : "미확정",
      detail: h.model_locked
        ? "설치한 모델의 전체 digest가 기록되어 있고 능력 검증을 통과했어요."
        : "모델을 내려받아 digest를 기록하고 능력 검증을 통과하기 전에는 추론하지 않아요.",
      issues: lockIssues,
      command: h.model_locked ? null : "make setup-models",
      why: "잠금이 없으면 어떤 모델이 답했는지 증명할 수 없어요. 다운로드는 이 명령에서만 일어납니다.",
    },
    {
      id: "model_server",
      title: "전용 모델 서버 :11435",
      state: h.model_ready ? "ok" : h.model_locked ? "fail" : "wait",
      stateText: h.model_ready ? "준비됨" : h.model_locked ? "응답 없음" : "잠금 대기",
      detail: h.model_ready
        ? "프로젝트 전용 Ollama가 잠긴 digest와 같은 모델을 제공하고 있어요."
        : "기존 11434 서버는 건드리지 않고 이 프로젝트 전용 서버만 씁니다.",
      issues: serverIssues,
      command: h.model_ready ? null : "make model-up",
      why: "동시 생성 1개, 문맥 4096, thinking 끔으로 서버를 띄웁니다.",
    },
    {
      id: "docker",
      title: "Docker",
      state: h.docker_ready ? "ok" : "fail",
      stateText: h.docker_ready ? "연결됨" : "연결 안 됨",
      detail: h.docker_ready ? "DB 컨테이너와 격리 테스트 컨테이너를 쓸 수 있어요." : "Docker Desktop을 실행해 주세요.",
      issues: dockerIssues,
      command: null,
      why: "샘플 저장소의 테스트는 네트워크 없는 컨테이너 안에서만 실행합니다.",
    },
  ];
  checks.push({
    id: "worker",
    title: "작업 워커",
    state: !h.database_ready ? "wait" : workerIssues.length ? "fail" : "ok",
    stateText: !h.database_ready ? "DB 대기" : workerIssues.length ? "꺼져 있음" : "준비됨",
    detail: !h.database_ready ? "DB가 준비되면 확인할 수 있어요."
      : workerIssues.length ? "접수한 조사와 색인이 시작되지 않고 대기 상태로 남아요." : "색인·조사·실험을 한 번에 하나씩 처리해요.",
    issues: workerIssues,
    command: workerIssues.length ? "make up" : null,
    why: "워커가 다시 켜지면 대기 중이던 작업부터 이어서 처리합니다.",
  });
  // Attention first: failing → waiting → ok (merge-box ordering).
  const rank: Record<CheckState, number> = { fail: 0, wait: 1, ok: 2 };
  return checks.sort((a, b) => rank[a.state] - rank[b.state]);
}
