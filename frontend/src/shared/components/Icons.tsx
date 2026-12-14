import type { ReactElement, SVGProps } from "react";
import type { NodeKind } from "@/shared/api/types";

type P = SVGProps<SVGSVGElement> & { size?: number };
const base = (size = 16): SVGProps<SVGSVGElement> => ({
  width: size, height: size, viewBox: "0 0 16 16", fill: "none", stroke: "currentColor",
  strokeWidth: 1.5, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true,
});

export const Logo = ({ size = 20 }: P) => (
  <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden>
    <rect x="1" y="1" width="18" height="18" rx="5" fill="var(--text)" />
    <circle cx="6.5" cy="7" r="2" fill="var(--bg)" />
    <circle cx="13.5" cy="13" r="2" fill="var(--bg)" />
    <path d="M8.2 8.3 11.8 11.7" stroke="var(--bg)" strokeWidth="1.6" strokeLinecap="round" />
    <path d="M13.5 4.5v3M12 6h3" stroke="var(--bg)" strokeWidth="1.4" strokeLinecap="round" />
  </svg>
);

export const IconPulse = (p: P) => (<svg {...base(p.size)}><path d="M1.5 8h3l1.8-4 3 8 1.8-4h3.4" /></svg>);
export const IconInbox = (p: P) => (<svg {...base(p.size)}><path d="M2 9.5 3.6 3.5h8.8L14 9.5V13H2z" /><path d="M2 9.5h3.5l1 1.5h3l1-1.5H14" /></svg>);
export const IconGraph = (p: P) => (<svg {...base(p.size)}><circle cx="3.5" cy="4" r="1.8" /><circle cx="12.5" cy="4" r="1.8" /><circle cx="8" cy="12.5" r="1.8" /><path d="M5 5.2 7 11M11 5.2 9 11M5.3 4h5.4" /></svg>);
export const IconSplit = (p: P) => (<svg {...base(p.size)}><rect x="1.8" y="2.5" width="5.2" height="11" rx="1.2" /><rect x="9" y="2.5" width="5.2" height="11" rx="1.2" /><path d="M3.6 6h1.6M10.8 6h1.6M3.6 9h1.6M10.8 9h1.6" /></svg>);
export const IconRipple = (p: P) => (<svg {...base(p.size)}><circle cx="8" cy="8" r="1.6" /><path d="M4.6 4.6a4.8 4.8 0 0 0 0 6.8M11.4 4.6a4.8 4.8 0 0 1 0 6.8M2.4 2.4a8 8 0 0 0 0 11.2M13.6 2.4a8 8 0 0 1 0 11.2" /></svg>);
export const IconReport = (p: P) => (<svg {...base(p.size)}><path d="M3.5 1.8h6l3 3v9.4h-9z" /><path d="M9.5 1.8v3h3M5.5 8h5M5.5 10.5h5M5.5 5.5h2" /></svg>);
export const IconSun = (p: P) => (<svg {...base(p.size)}><circle cx="8" cy="8" r="2.8" /><path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M3.4 12.6l1.1-1.1M11.5 4.5l1.1-1.1" /></svg>);
export const IconMoon = (p: P) => (<svg {...base(p.size)}><path d="M13.2 9.8A5.6 5.6 0 0 1 6.2 2.8 5.6 5.6 0 1 0 13.2 9.8z" /></svg>);
export const IconRefresh = (p: P) => (<svg {...base(p.size)}><path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9" /><path d="M13.5 2.2v3.2h-3.2" /></svg>);
export const IconSearch = (p: P) => (<svg {...base(p.size)}><circle cx="7" cy="7" r="4.5" /><path d="m10.5 10.5 3.5 3.5" /></svg>);
export const IconPlus = (p: P) => (<svg {...base(p.size)}><path d="M8 3v10M3 8h10" /></svg>);
export const IconFolder = (p: P) => (<svg {...base(p.size)}><path d="M1.8 4.2c0-.7.5-1.2 1.2-1.2h3l1.5 1.6H13c.7 0 1.2.5 1.2 1.2v6.4c0 .7-.5 1.2-1.2 1.2H3c-.7 0-1.2-.5-1.2-1.2z" /></svg>);
export const IconArrowUp = (p: P) => (<svg {...base(p.size)}><path d="M8 13V3M3.8 7.2 8 3l4.2 4.2" /></svg>);
export const IconClose = (p: P) => (<svg {...base(p.size)}><path d="M4 4l8 8M12 4l-8 8" /></svg>);
export const IconChat = (p: P) => (<svg {...base(p.size)}><path d="M2.5 3.5h11v7.2H7.2L4 13.3v-2.6H2.5z" /><path d="M5.2 6.3h5.6M5.2 8.4h3.6" /></svg>);
export const IconChevron = (p: P) => (<svg {...base(p.size ?? 14)}><path d="M6 3.5 10.5 8 6 12.5" /></svg>);

const kindPaths: Record<NodeKind, ReactElement> = {
  evidence: (<><path d="M4 1.8h5.5l2.5 2.5v9.9H4z" /><path d="M6 7h4M6 9.5h4M6 12h2.5" /></>),
  hypothesis: (<><path d="M8 1.8 14.2 8 8 14.2 1.8 8z" /><path d="M6.6 6.6a1.5 1.5 0 1 1 2 1.4c-.4.2-.6.5-.6.9v.3" /><path d="M8 11.1v.1" /></>),
  experiment: (<><path d="M6 1.8h4M6.6 1.8v4.4L2.8 12.6a1.1 1.1 0 0 0 1 1.6h8.4a1.1 1.1 0 0 0 1-1.6L9.4 6.2V1.8" /><path d="M4.6 10h6.8" /></>),
  observation: (<><path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" /><circle cx="8" cy="8" r="2" /></>),
  patch: (<><path d="M3 4.5h4M5 2.5v4M3 11.5h4" /><rect x="9" y="2" width="5" height="12" rx="1.2" /><path d="M10.5 5h2M10.5 8h2M10.5 11h2" /></>),
  approval: (<><circle cx="8" cy="7" r="4.6" /><path d="m5.9 7 1.5 1.5 2.8-3" /><path d="M5.2 11 4.4 14.4 8 13l3.6 1.4-.8-3.4" /></>),
};

export const KindIcon = ({ kind, size = 14 }: { kind: NodeKind; size?: number }) => (
  <svg {...base(size)}>{kindPaths[kind]}</svg>
);
