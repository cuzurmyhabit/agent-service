// Comparison experiments: two hypotheses, fixed conditions, one allowed difference.
import { Fragment, useEffect, useRef, useState } from "react";
import { api, errorText, newKey } from "@/shared/api/client";
import type { ExperimentPreview, ExperimentView, RunDetail } from "@/shared/api/types";
import { COMPARABILITY, CONCLUSION, outcomeGrid, reasonText, samePredictions } from "./canvas";
import { short, HSTATUS, OUTCOME, useRunEvents, RunPicker, useBase } from "./useInvestigation";

function ManifestTable({ m }: { m: ExperimentPreview["baseline"] }) {
  const rows: [string, string][] = [
    ["스냅샷", short(m.snapshot_id, 8)], ["원본 트리 해시", short(m.source_tree_hash, 12)], ["실행 이미지", short(m.runner_image_digest, 19)],
    ["테스트 프로파일", m.test_profile_id], ["명령", m.command_argv.join(" ")], ["시각 고정", m.fixed_clock_contract === "fixture_v1" ? `fixture_v1 · ${m.fixed_clock_value}` : "확인 안 됨"],
    ["Python", m.python_version], ["의존성 잠금", short(m.dependency_lock_hash, 12)], ["네트워크", m.network_policy],
  ];
  return <dl className="kv mtable">{rows.map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd className="mono">{v}</dd></Fragment>)}</dl>;
}

function ExperimentCard({ id, detail }: { id: string; detail: RunDetail }) {
  const [v, setV] = useState<ExperimentView | null>(null);
  useEffect(() => { api.experiment(id).then(setV).catch(() => undefined); }, [id, detail.run.state_revision]);
  if (!v) return <div className="xcard pad note">불러오는 중…</div>;
  const hy = new Map(detail.hypotheses.map((h, i) => [h.id, { ...h, alias: `H${i + 1}` }]));
  const tzs = v.experiment.arms.map((a) => a.timezone);
  const grid = outcomeGrid(v.observations);
  const c = v.comparison;
  const fake = v.observations.some((o) => o.executor === "fake");
  return (
    <article className="xcard">
      <header>
        <b>{tzs.join(" vs ")} × {v.experiment.repetitions_per_arm}회</b>
        <span className="meta">{v.experiment.hypothesis_ids.map((h) => hy.get(h)?.alias).join(" · ")}{v.revalidates ? " · 새 기준 재검증" : ""}</span>
        {fake ? <span className="tag fake">가짜 실행기</span> : v.observations.length > 0 && <span className="tag">Docker 격리</span>}
        <span className="spacer" />
        {c ? <span className={`pill ${COMPARABILITY[c.comparability][1]}`}>{COMPARABILITY[c.comparability][0]}</span> : <span className="pill wait">{v.experiment.status === "failed" ? "실행 실패" : v.experiment.status === "cancelled" ? "취소됨" : "진행 중"}</span>}
      </header>
      <div className="xgrid">
        <section>
          <h4>실험 전 예측</h4>
          {v.predictions ? (
            <table className="vtable"><thead><tr><th>가설</th>{tzs.map((t) => <th key={t}>{t}</th>)}</tr></thead>
              <tbody>{Object.entries(v.predictions).map(([h, p]) => (
                <tr key={h}><td>{hy.get(h)?.alias} {hy.get(h)?.label}</td>{tzs.map((t) => <td key={t}>{p[t] === "pass" ? "통과" : p[t] === "fail" ? "실패" : "모름"}</td>)}</tr>))}</tbody></table>
          ) : <p className="note">아직 기록 전</p>}
        </section>
        <section>
          <h4>관찰 (새 실행만 셈)</h4>
          <table className="vtable"><thead><tr><th>시간대</th><th>#1</th><th>#2</th><th>#3</th></tr></thead>
            <tbody>{v.experiment.arms.map((a) => (
              <tr key={a.key}><td>{a.timezone}</td>{grid[a.key].map((o, i) => <td key={i}><span className={`res ${o}`}>{OUTCOME[o] ?? o}</span></td>)}</tr>))}</tbody></table>
        </section>
      </div>
      {c && (c.comparability === "comparable" ? (
        <p className={`verdict ${c.conclusion}`}>
          <b>{CONCLUSION[c.conclusion]}</b>{c.conclusion === "inconclusive" && samePredictions(v.predictions) && <> — 두 가설의 예측이 같아 이 실험으로는 가릴 수 없어요. 예측이 다른 가설을 골라 보세요.</>}{c.hypothesis_id && <> — {hy.get(c.hypothesis_id)?.alias} {hy.get(c.hypothesis_id)?.label}</>}
          {Object.keys(c.pattern).length > 0 && <span className="meta"> · {Object.entries(c.pattern).map(([t, r]) => `${t} ${r === "pass" ? "통과" : "실패"}`).join(", ")}</span>}
          <span className="note block">기록한 조건이 같다는 뜻이며, 숨은 조건까지 같거나 인과가 증명됐다는 뜻은 아닙니다.</span>
        </p>
      ) : (
        <div className="blocked" role="note"><b>결론을 만들지 않았어요 — {COMPARABILITY[c.comparability][0]}</b>
          <ul>{c.reason_details.slice(0, 8).map((d, i) => <li key={i} className="mono">{reasonText(d)}</li>)}</ul></div>
      ))}
      {v.clock_reasons.length > 0 && <p className="note">시각 고정 확인 실패: {v.clock_reasons.join(" · ")}</p>}
      {v.clock_probe && v.clock_probe.status !== "skipped" && (
        <p className={v.clock_probe.status === "clock_dependent" ? "formerr" : "note"}>
          실행 중 시계 확인 ({v.clock_probe.status === "no_clock_effect" ? "영향 없음" : v.clock_probe.status === "clock_dependent" ? "시계에 의존" : "확인 불가"}):{" "}
          {v.clock_probe.reason}
          <span className="meta"> · {v.clock_probe.runs.map((r) => `${r.offset_seconds === 0 ? "그대로" : `${Math.round(r.offset_seconds / 31557600)}년`} ${r.outcome === "passed" ? "통과" : r.outcome === "failed" ? "실패" : r.outcome}`).join(", ")}</span>
          <span className="note block">파이썬 수준에서 시계를 옮겨 본 확인이에요. C 확장·하위 프로세스가 읽는 시계는 옮기지 못해요.</span>
        </p>
      )}
    </article>
  );
}

export function ComparePage({ embedded = false }: { embedded?: boolean } = {}) {
  const b = useBase();
  const [pick, setPick] = useState<string[]>([]);
  const [preview, setPreview] = useState<ExperimentPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const key = useRef(newKey());
  useRunEvents(b.runId, b.reload, b.detail?.run.state_revision);
  useEffect(() => { setPick([]); setPreview(null); setMsg(null); }, [b.runId]);
  useEffect(() => {
    if (!b.runId || pick.length !== 2) { setPreview(null); return; }
    let on = true;
    api.experimentPreview(b.runId, pick).then((p) => { if (on) setPreview(p); }).catch((e) => { if (on) setMsg(errorText(e)); });
    return () => { on = false; };
  }, [b.runId, pick]);
  const d = b.detail;
  const active = d && ["queued", "running", "cancelling"].includes(d.run.status);
  const ended = d && ["cancelled", "failed"].includes(d.run.status);   // the server refuses experiments on these
  const toggle = (id: string) => setPick((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : cur.length < 2 ? [...cur, id] : [cur[1], id]));
  const create = async () => {
    if (!d || !b.runId) return;
    setBusy(true); setMsg(null);
    try { await api.createExperiment(b.runId, pick, d.run.state_revision, key.current); key.current = newKey(); setMsg("실험을 접수했어요. 예측을 먼저 기록한 뒤 6번 새로 실행합니다."); await b.reload(); }
    catch (e) { setMsg(errorText(e)); } finally { setBusy(false); }
  };
  return (
    <div className={embedded ? "tabpane" : "page wide"}>
      <div className={embedded ? "tabtools" : "pagehead"}>
        {embedded ? <p className="hint tabnote">가설 두 개를 고르면 같은 스냅샷·이미지·명령·고정 시각에서 TZ만 바꿔 각각 3번 새로 실행합니다.</p> : <div><h1>비교 실험</h1><p className="lede">가설 두 개를 고르면 같은 스냅샷·이미지·명령·고정 시각에서 TZ만 바꿔 각각 3번 새로 실행합니다.</p></div>}
        <div className="toolbar">{!embedded && <RunPicker runs={b.runs} repos={b.repos} value={b.runId} onChange={b.setRunId} />}</div>
      </div>
      {b.err && <p className="formerr" role="alert">{b.err}</p>}
      {d && (
        <div className="cols">
          <div className="stack">
            <section className="panel">
              <div className="panelhead"><h2>1 · 가설 두 개 선택</h2><span className="meta">{pick.length}/2</span></div>
              <ul className="hpick">
                {d.hypotheses.map((h, i) => (
                  <li key={h.id}><label className={pick.includes(h.id) ? "on" : ""}>
                    <input type="checkbox" checked={pick.includes(h.id)} onChange={() => toggle(h.id)} />
                    <span><b>H{i + 1} {h.label}</b><span className="note block">{h.summary}</span></span>
                    <span className={`badge judg ${h.status}`}>{HSTATUS[h.status]}</span>
                  </label></li>
                ))}
                {d.hypotheses.length < 2 && <li className="note pad">가설이 두 개 이상 있어야 비교할 수 있어요.</li>}
              </ul>
            </section>
            {d.experiments.slice().reverse().map((x) => <ExperimentCard key={x.id} id={x.id} detail={d} />)}
          </div>
          <section className="panel">
            <div className="panelhead"><h2>2 · 고정 조건 확인</h2><span className="meta">허용된 차이: TZ 하나</span></div>
            <div className="pad stack">
              {preview ? <>
                <ManifestTable m={preview.baseline} />
                <p className="arms">{preview.arms.map((a) => <span key={a.key} className="pill">{a.key === "control" ? "기준" : "변경"} · TZ={a.timezone}</span>)} <span className="meta">각 {preview.repetitions_per_arm}회 새 실행</span></p>
                {preview.warnings.length > 0 && <div className="blocked"><b>실행해도 결론을 만들 수 없어요 (판단 불가)</b><ul>{preview.warnings.map((w) => <li key={w}>{w}</li>)}</ul></div>}
                <p className="note">실행 후에는 실제 실행 기록(manifest)으로 다시 검사합니다. 캐시된 결과는 반복 횟수로 세지 않아요.</p>
              </> : <p className="note">왼쪽에서 가설 두 개를 고르세요.</p>}
              {msg && <p className="note" role="status">{msg}</p>}
              <button className="btn primary" disabled={busy || !preview || !!active || !!ended} onClick={() => void create()}>{busy ? "접수 중…" : ended ? "취소되거나 실패한 조사에는 실험할 수 없어요" : active ? "조사가 끝난 뒤 실행할 수 있어요" : "비교 실험 실행"}</button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
