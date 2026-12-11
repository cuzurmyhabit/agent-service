import { IconGraph, IconInbox, IconPulse, IconRipple, IconSearch, IconSplit } from "@/shared/components/Icons";

export type Screen = "readiness" | "sources" | "runs" | "canvas" | "compare" | "impact";

const screens: { id: Screen; label: string; icon: typeof IconGraph }[] = [
  { id: "canvas", label: "조사 캔버스", icon: IconGraph },
  { id: "compare", label: "비교 실험", icon: IconSplit },
  { id: "impact", label: "변경 영향", icon: IconRipple },
];

/** Every screen here is backed by real API data; the report lives in the run view. */
export function SideNav({ screen, onSelect }: { screen: Screen; onSelect: (s: Screen) => void }) {
  const cur = (s: Screen) => (screen === s ? "page" : undefined);
  return (
    <nav className="sidenav" aria-label="화면">
      <button className="navitem" aria-current={cur("readiness")} onClick={() => onSelect("readiness")}><IconPulse /> 준비 상태</button>
      <button className="navitem" aria-current={cur("sources")} onClick={() => onSelect("sources")}><IconSearch /> 근거 검색</button>
      <div className="navlabel">조사</div>
      <button className="navitem" aria-current={cur("runs")} onClick={() => onSelect("runs")}><IconInbox /> 실행 접수</button>
      {screens.map(({ id, label, icon: Icon }) => (
        <button key={id} className="navitem" aria-current={cur(id)} onClick={() => onSelect(id)}>
          <Icon /> {label}
        </button>
      ))}
      <div className="navfoot">localhost 전용 · 사용자 1명</div>
    </nav>
  );
}
