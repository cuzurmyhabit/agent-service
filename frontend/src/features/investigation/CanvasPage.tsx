// The canvas is a projection of the domain DB: it can move nodes (positions only) but never add,
// remove or reconnect relations; verdicts and validity come from the server.
import "@xyflow/react/dist/style.css";
import { Background, Controls, Handle, MarkerType, MiniMap, ReactFlow, Position as HPos, type Edge, type Node, type NodeProps, type Viewport } from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, errorText, newKey } from "@/shared/api/client";
import type { GraphNode, GraphSnapshot, RunDetail } from "@/shared/api/types";
import { KindIcon } from "@/shared/components/Icons";
import { CanvasLegend, EDGE_STYLE, KIND_LABEL } from "./CanvasLegend";
import { VALIDITY_LABEL, edgeEmphasis, placeNodes, validityCounts, visibleEdges } from "./canvas";
import { short, HSTATUS, OUTCOME, useRunEvents, RunPicker, useBase } from "./useInvestigation";

type NodeData = { node: GraphNode; selected?: boolean };

function KindNode({ data }: NodeProps<Node<NodeData>>) {
  const n = data.node;
  const judg = n.kind === "hypothesis" ? Object.entries(HSTATUS).find(([, v]) => v === n.status_text)?.[0] : undefined;
  return (
    <div className="node cnode" data-kind={n.kind} data-validity={n.validity ?? undefined}>
      <Handle type="target" position={HPos.Left} isConnectable={false} />
      <span className="nk"><KindIcon kind={n.kind} size={13} />{KIND_LABEL[n.kind]}{n.role && <em className="role">{n.role}</em>}</span>
      <span className="nl">{n.label}</span>
      <span className="badges">
        <span className={`badge judg${judg ? ` ${judg}` : ""}`}>{n.status_text}</span>
        {n.validity && <span className={`badge valid ${n.validity}`}>{VALIDITY_LABEL[n.validity]}</span>}
      </span>
      <Handle type="source" position={HPos.Right} isConnectable={false} />
      <Handle type="source" id="l" position={HPos.Left} isConnectable={false} />
      <Handle type="target" id="r" position={HPos.Right} isConnectable={false} />
    </div>
  );
}
const NODE_TYPES = { kind: KindNode };

function edgeProps(kind: GraphSnapshot["edges"][number]["kind"], focus: boolean, dim: boolean, showLabel: boolean): Partial<Edge> {
  const s = EDGE_STYLE[kind];
  const color = kind === "refutes" ? "var(--fail)" : kind === "supports" ? "var(--ok)" : "var(--text-3)";
  return {
    style: { stroke: color, strokeWidth: focus ? 2.4 : 1.6, strokeDasharray: s.dash, opacity: dim ? 0.12 : 1 },
    markerEnd: s.end === "arrow" ? { type: MarkerType.ArrowClosed, color, width: 16, height: 16 } : undefined,
    zIndex: focus ? 10 : 0,
    // labels on every edge were most of the clutter: show them for the selected node's edges (or all, on request)
    ...(focus || showLabel ? { label: s.label, labelStyle: { fill: "var(--text-2)", fontSize: 10 }, labelBgStyle: { fill: "var(--surface-1)" } } : {}),
  };
}

const EDGE_KINDS = ["supports", "refutes", "tested_by", "derived_from", "validated_by", "authorized_by"] as const;

function Inspector({ node, detail, onClose }: { node: GraphNode; detail: RunDetail; onClose: () => void }) {
  const ev = detail.evidence.find((e) => e.id === node.entity_id);
  const hy = detail.hypotheses.find((h) => h.id === node.entity_id);
  const ob = detail.observations.find((o) => o.id === node.entity_id);
  const rev = detail.artifact_revisions.find((r) => r.id === node.artifact_revision_id);
  return (
    <aside className="inspector panel" aria-label="노드 상세">
      <div className="panelhead"><h2><KindIcon kind={node.kind} size={13} /> {KIND_LABEL[node.kind]} 상세</h2><button className="btn ghost sm" onClick={onClose}>닫기</button></div>
      <div className="pad stack">
        <b>{node.label}</b>
        <div className="badges"><span className="badge judg">{node.status_text}</span>{node.validity && <span className={`badge valid ${node.validity}`}>{VALIDITY_LABEL[node.validity]}</span>}
          {node.role && <span className="tag">{node.role}</span>}</div>
        {ev && <pre className="excerpt mono">{ev.excerpt}</pre>}
        {hy && <><p>{hy.summary}</p><p className="note">맞다면 보일 것: {hy.expected_observation}</p>
          <p className="note">당시 판단과 현재 기준 유효성은 따로 표시합니다.</p></>}
        {ob && <dl className="kv"><dt>시간대</dt><dd>{ob.actual_manifest.timezone}</dd><dt>결과</dt><dd>{OUTCOME[ob.outcome]} (exit {ob.exit_code ?? "—"})</dd>
          <dt>실행</dt><dd>{ob.fresh_execution ? "새 실행" : `재사용 ${ob.reused_from}`}</dd><dt>이미지</dt><dd className="mono">{short(ob.actual_manifest.runner_image_digest, 19)}</dd></dl>}
        {rev && <dl className="kv"><dt>자료 버전</dt><dd className="mono">r{rev.revision} · {short(rev.content_hash, 10)}</dd><dt>의존</dt><dd>{rev.dependency_artifact_ids.length}개{rev.dependencies_complete ? "" : " (불완전)"}</dd></dl>}
      </div>
    </aside>
  );
}

function CanvasView({ runId, detail, target }: { runId: string; detail: RunDetail; target: string | null }) {
  const [graph, setGraph] = useState<GraphSnapshot | null>(null);
  const [nodes, setNodes] = useState<Node<NodeData>[]>([]);
  const [sel, setSel] = useState<GraphNode | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [saved, setSaved] = useState<string>("");
  const [hidden, setHidden] = useState<ReadonlySet<GraphSnapshot["edges"][number]["kind"]>>(new Set());
  const [allLabels, setAllLabels] = useState(false);
  const layoutRev = useRef(0);
  const view = useRef<Viewport>({ x: 0, y: 0, zoom: 1 });
  const saveTimer = useRef<number | undefined>(undefined);

  const load = useCallback(async () => {
    try {
      const g = await api.graph(runId, target ?? undefined);
      setGraph(g); layoutRev.current = g.layout.layout_revision; view.current = g.layout.viewport;
      const pos = placeNodes(g.nodes, g.layout.positions);
      setNodes(g.nodes.map((n) => ({ id: n.id, type: "kind", position: pos.get(n.id)!, data: { node: n }, connectable: false, deletable: false })));
      setErr(null);
    } catch (e) { setErr(errorText(e)); }
  }, [runId, target]);
  useEffect(() => { void load(); }, [load, detail.run.state_revision]);

  const save = useCallback((ns: Node<NodeData>[]) => {
    window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(async () => {
      try {
        const out = await api.saveLayout(runId, { layout_revision: layoutRev.current, viewport: { x: view.current.x, y: view.current.y, zoom: Math.min(2, Math.max(0.25, view.current.zoom)) },
          positions: ns.map((n) => ({ node_id: n.id, x: Math.round(n.position.x), y: Math.round(n.position.y) })) }, newKey());
        layoutRev.current = out.layout_revision; setSaved(`배치 저장됨 · r${out.layout_revision}`);
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) { setSaved("다른 화면에서 배치가 바뀌어 다시 불러왔어요"); void load(); } else setSaved(errorText(e));
      }
    }, 500);
  }, [runId, load]);

  const edges: Edge[] = useMemo(() => {
    if (!graph) return [];
    const kind = new Map(graph.nodes.map((n) => [n.id, n.kind]));
    // observations sit right of hypotheses: attach their verdict lines to the facing sides
    return edgeEmphasis(visibleEdges(graph.nodes, graph.edges), sel?.id ?? null, hidden).map(({ edge: e, focus, dim }) => ({
      id: e.id, source: e.source, target: e.target, ...edgeProps(e.kind, focus, dim, allLabels), deletable: false, reconnectable: false,
      ...(kind.get(e.source) === "observation" && kind.get(e.target) === "hypothesis" ? { sourceHandle: "l", targetHandle: "r" } : {}),
    }));
  }, [graph, sel, hidden, allLabels]);
  const total = graph ? visibleEdges(graph.nodes, graph.edges).length : 0;
  const counts = validityCounts(graph?.nodes.map((n) => n.validity) ?? []);
  if (err) return <p className="formerr pad" role="alert">{err}</p>;
  if (!graph) return <p className="note pad">불러오는 중…</p>;
  return (
    <div className="canvaswrap">
      <div className="canvas" aria-label="조사 캔버스">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={NODE_TYPES} defaultViewport={graph.layout.viewport} fitView={graph.layout.positions.length === 0}
          nodesConnectable={false} edgesReconnectable={false} deleteKeyCode={null} minZoom={0.25} maxZoom={2} proOptions={{ hideAttribution: true }}
          onNodesChange={(changes) => setNodes((cur) => {
            let next = cur;
            for (const c of changes) {
              if (c.type === "position" && c.position) next = next.map((n) => (n.id === c.id ? { ...n, position: c.position! } : n));
              if (c.type === "select") next = next.map((n) => (n.id === c.id ? { ...n, selected: c.selected } : n));
            }
            return next;
          })}
          onNodeDragStop={() => setNodes((cur) => { save(cur); return cur; })}
          onMoveEnd={(ev, vp) => { view.current = vp; if (ev) setNodes((cur) => { save(cur); return cur; }); }}   /* ev is null for the automatic first fit: opening a run must not save a layout */
          onNodeClick={(_, n) => setSel(n.data.node)} onPaneClick={() => setSel(null)}>
          <Background gap={20} size={1} color="var(--bg-dots)" />
          <Controls showInteractive={false} />
          <MiniMap pannable zoomable nodeColor={(n) => `var(--k-${(n.data as NodeData).node.kind})`} maskColor="rgba(0,0,0,.25)" />
        </ReactFlow>
        <div className="canvasbar">
          <span>노드 {graph.nodes.length} · 관계 {total}{edges.length < total ? ` (그림에 ${edges.length})` : ""}</span>
          <span className="edgefilter" role="group" aria-label="관계 종류 표시">
            {EDGE_KINDS.filter((k) => graph.edges.some((e) => e.kind === k)).map((k) => (
              <label key={k} className="chk"><input type="checkbox" checked={!hidden.has(k)}
                onChange={() => setHidden((h) => { const n = new Set(h); if (n.has(k)) n.delete(k); else n.add(k); return n; })} />{EDGE_STYLE[k].label}</label>
            ))}
            <label className="chk"><input type="checkbox" checked={allLabels} onChange={(e) => setAllLabels(e.target.checked)} />모든 관계 이름</label>
          </span>
          {target && <span>현재 기준: 유지 {counts.reusable} · 재검토 {counts.needs_review} · 알 수 없음 {counts.unknown}</span>}
          <span className="spacer" />
          <span className="meta">{saved || (sel ? "선택한 노드의 관계만 강조 중 · 빈 곳을 누르면 해제" : "노드를 누르면 그 관계만 강조돼요 · 끌어서 배치 변경")}</span>
        </div>
      </div>
      {sel && <Inspector node={sel} detail={detail} onClose={() => setSel(null)} />}
    </div>
  );
}

export function CanvasPage({ embedded = false }: { embedded?: boolean } = {}) {
  const b = useBase();
  const [target, setTarget] = useState<string>("");
  useRunEvents(b.runId, b.reload, b.detail?.run.state_revision);
  const snaps = b.repo?.snapshots ?? [];
  return (
    <div className={embedded ? "tabpane" : "page wide"}>
      <div className={embedded ? "tabtools" : "pagehead"}>
        {embedded ? <p className="hint tabnote">근거·가설·실험·관찰·수정·승인과 그 관계. 선은 서버가 기록한 관계만 그리며, 끌어서 옮긴 위치만 저장합니다.</p> : <div><h1>조사 캔버스</h1><p className="lede">근거·가설·실험·관찰·수정·승인과 그 관계. 선은 서버가 기록한 관계만 그리며, 끌어서 옮긴 위치만 저장합니다.</p></div>}
        <div className="toolbar">
          {!embedded && <RunPicker runs={b.runs} repos={b.repos} value={b.runId} onChange={b.setRunId} />}
          <label className="inline">유효성 기준
            <select value={target} onChange={(e) => setTarget(e.target.value)}>
              <option value="">조사 기준 (표시 안 함)</option>
              {snaps.filter((s) => s.id !== b.detail?.run.snapshot_id).map((s) => <option key={s.id} value={s.id}>{short(s.commit, 10)}</option>)}
            </select>
          </label>
        </div>
      </div>
      {b.err && <p className="formerr" role="alert">{b.err}</p>}
      {b.detail && b.runId ? <CanvasView runId={b.runId} detail={b.detail} target={target || null} /> : <p className="note">조사를 먼저 실행하세요.</p>}
      {embedded && <details className="fold legendfold"><summary><span>캔버스 읽는 법</span></summary><div className="fold-body"><CanvasLegend /></div></details>}
    </div>
  );
}
