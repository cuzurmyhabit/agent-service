import type { EdgeKind, NodeKind } from "@/shared/api/types";
import { KindIcon } from "@/shared/components/Icons";

export const KIND_LABEL: Record<NodeKind, string> = {
  evidence: "근거", hypothesis: "가설", experiment: "실험", observation: "관찰", patch: "수정", approval: "승인",
};

const SAMPLE: Record<NodeKind, [string, string]> = {
  evidence: ["report/cutoff.py:41–58", "스냅샷 a1b2c3d · 원본 1"],
  hypothesis: ["TZ에 따라 마감일이 하루 밀림", "근거 2 · 실험 1"],
  experiment: ["UTC ↔ Asia/Seoul 비교", "팔당 3회 · 새 실행"],
  observation: ["Seoul 3/3 실패, UTC 3/3 통과", "조건 일치 · 비교 가능"],
  patch: ["cutoff 계산에 tz 인자 전달", "+3 −1 · 격리 테스트 통과"],
  approval: ["원본 반영 승인 대기", "base·patch·캡슐 해시 고정"],
};

/** Edge legend: each relation differs by line pattern and end mark, not colour alone. */
export const EDGE_STYLE: Record<EdgeKind, { label: string; dash?: string; end: "arrow" | "bar" | "dot" | "diamond"; desc: string }> = {
  supports: { label: "지지", end: "arrow", desc: "근거·관찰이 가설을 뒷받침" },
  refutes: { label: "반증", dash: "6 4", end: "bar", desc: "근거·관찰이 가설과 어긋남" },
  tested_by: { label: "실험", dash: "1.5 3.5", end: "arrow", desc: "가설을 이 실험으로 확인" },
  derived_from: { label: "파생", dash: "10 3 2 3", end: "dot", desc: "새 revision·요약의 출처" },
  validated_by: { label: "검증", end: "diamond", desc: "수정 후보를 격리 테스트로 확인" },
  authorized_by: { label: "승인", end: "diamond", dash: "3 2", desc: "원본 반영을 사람이 승인" },
};

function EdgeSwatch({ kind }: { kind: EdgeKind }) {
  const s = EDGE_STYLE[kind];
  const stroke = "var(--text-2)";
  return (
    <svg viewBox="0 0 74 12" aria-hidden>
      <line x1="2" y1="6" x2="64" y2="6" stroke={stroke} strokeWidth="1.6" strokeDasharray={s.dash} strokeLinecap="round" />
      {s.end === "arrow" && <path d="M62 2 70 6 62 10" fill="none" stroke={stroke} strokeWidth="1.6" strokeLinejoin="round" />}
      {s.end === "bar" && <path d="M68 1.5v9M64 1.5v9" stroke={stroke} strokeWidth="1.6" />}
      {s.end === "dot" && <circle cx="68" cy="6" r="3" fill={stroke} />}
      {s.end === "diamond" && <path d="M64 6 68 2.5 72 6 68 9.5z" fill={stroke} />}
    </svg>
  );
}

export function CanvasLegend() {
  const kinds = Object.keys(KIND_LABEL) as NodeKind[];
  return (
    <section className="panel" aria-labelledby="legend-h">
      <div className="panelhead"><h2 id="legend-h">캔버스 읽는 법</h2><span className="meta">범례 · 예시 문구</span></div>
      <div className="legend">
        <div>
          <h3>노드 6종 · 왼쪽 띠 색과 아이콘으로 구분</h3>
          <div className="kinds">
            {kinds.map((k) => (
              <div className="node" data-kind={k} key={k}>
                <span className="nk"><KindIcon kind={k} size={13} />{KIND_LABEL[k]}</span>
                <span className="nl">{SAMPLE[k][0]}</span>
                <span className="ns">{SAMPLE[k][1]}</span>
              </div>
            ))}
          </div>
        </div>
        <div>
          <h3>관계선 · 선 모양과 끝 표시로 구분 (실행 순서가 아님)</h3>
          <div className="edges">
            {(Object.keys(EDGE_STYLE) as EdgeKind[]).map((k) => (
              <div className="edge" key={k}><EdgeSwatch kind={k} /><span><b>{EDGE_STYLE[k].label}</b>{EDGE_STYLE[k].desc}</span></div>
            ))}
          </div>
        </div>
        <div>
          <h3>가설의 두 가지 상태 · 하나로 합치지 않음</h3>
          <div className="axes">
            <div className="axis">
              <strong>당시 판단</strong>
              <p>그때 자료로 내린 결론 · 채운 배지</p>
              <div className="badges">
                <span className="badge judg">제안</span><span className="badge judg supported">지지됨</span>
                <span className="badge judg refuted">반증됨</span><span className="badge judg inconclusive">판별 불가</span>
              </div>
            </div>
            <div className="axis">
              <strong>현재 기준 유효성</strong>
              <p>지금 스냅샷에서 다시 쓸 수 있나 · 테두리 배지</p>
              <div className="badges">
                <span className="badge valid reusable">재사용 가능</span><span className="badge valid needs_review">재검토 필요</span>
                <span className="badge valid unknown">알 수 없음</span>
              </div>
            </div>
          </div>
        </div>
        <p className="note">여러 역할 배지가 보여도 모델은 로컬 8B 하나가 순서대로 처리합니다.</p>
      </div>
    </section>
  );
}
