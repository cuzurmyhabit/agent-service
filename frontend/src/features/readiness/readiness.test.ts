import { describe, expect, it } from "vitest";
import type { Health } from "@/shared/api/types";
import { readinessChecks } from "./readiness";

const base: Health = {
  status: "not_ready", version: "0.1.0", model_ready: false, model_locked: false, docker_ready: true,
  active_job_id: null, database_ready: true,
  issues: ["모델 잠금 미확정 (make setup-models 필요)", "전용 모델 서버 http://127.0.0.1:11435 응답 없음 (make model-up)"],
};

describe("readinessChecks", () => {
  it("orders failing rows first and never marks a missing model as ready", () => {
    const rows = readinessChecks(base);
    expect(rows.map((r) => r.state)).toEqual(["fail", "wait", "ok", "ok", "ok"]);
    expect(rows[0].id).toBe("model_lock");
    expect(rows.find((r) => r.id === "model_server")?.command).toBe("make model-up");
  });
  it("reports a stopped worker, and does not guess while the database is down", () => {
    const worker = (h: Health) => readinessChecks(h).find((r) => r.id === "worker")!;
    expect(worker({ ...base, issues: ["워커가 실행 중이 아닙니다 (make up)"] })).toMatchObject({ state: "fail", command: "make up" });
    expect(worker({ ...base, database_ready: false }).state).toBe("wait");
  });
  it("routes issues to their row", () => {
    const rows = readinessChecks({ ...base, database_ready: false, issues: ["DB 연결 실패: x"] });
    expect(rows.find((r) => r.id === "database")?.issues).toEqual(["DB 연결 실패: x"]);
  });
});
