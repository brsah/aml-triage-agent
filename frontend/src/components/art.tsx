/** The logo, the navigation icons and the picture on the sign-in page. Decoration only. */

export function Brand() {
  return (
    <div className="brand">
      <svg viewBox="0 0 48 48" fill="none" aria-hidden="true">
        <rect width="48" height="48" rx="13" fill="#1757ac" />
        <path d="M8 24c4-7 9.5-10.5 16-10.500S36 17 40 24c-4 7-9.5 10.5-16 10.500S12 31 8 24Z" stroke="#fff" strokeWidth="2.8" strokeLinejoin="round" />
        <circle cx="24" cy="24" r="5.6" fill="#6aabf1" />
        <circle cx="24" cy="24" r="2.3" fill="#0b1730" />
      </svg>
      <span>Argus AI</span>
    </div>
  );
}

const ICONS = {
  dashboard: "M4 4h7v9H4zM13 4h7v5h-7zM13 11h7v9h-7zM4 15h7v5H4z",
  alerts: "M6 10a6 6 0 0 1 12 0c0 6 2 7 2 7H4s2-1 2-7M10 20.500h4",
  investigations: "M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13M15.5 15.5 20.5 20.5",
  evidence: "M6 3.500h9l4 4v13H6zM9.5 11h6M9.5 15h6",
  approvals: "M12 3.500l7.5 3v5c0 4.5-3 7.5-7.5 9-4.5-1.5-7.5-4.5-7.5-9v-5zM8.5 12l2.5 2.5 4.5-5",
  analytics: "M4 20h16M6 16l4-5 3.5 3L19 7",
  settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
};
export type IconName = keyof typeof ICONS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

// Five deposits just below the 10,000 reporting limit, collected in one account and sent on.
const DEPOSITS = ["9,500", "9,600", "9,400", "9,700", "9,700"];

export function FlowPicture() {
  return (
    <svg className="flow-picture" viewBox="0 0 560 290" fill="none" role="img" aria-label="Five deposits just below 10,000 flow into one flagged account, which sends 47,900 on">
      {DEPOSITS.map((amount, i) => {
        const y = 29 + i * 58;
        return (
          <g key={i}>
            <path className="moving" d={`M104 ${y} C190 ${y} 190 145 232 145`} stroke="#6aabf1" strokeWidth="2.5" strokeLinecap="round" />
            <rect x="4" y={y - 19} width="100" height="38" rx="11" fill="#1c3260" />
            <text x="54" y={y + 5} textAnchor="middle" fill="#d5e2f6">{amount}</text>
          </g>
        );
      })}
      <path className="moving" d="M352 145 H446" stroke="#fbb315" strokeWidth="3.5" strokeLinecap="round" />
      <rect className="ring" x="232" y="117" width="120" height="56" rx="16" stroke="#fbb315" strokeWidth="2" />
      <rect x="232" y="117" width="120" height="56" rx="16" fill="#fbb315" />
      <text x="292" y="150" textAnchor="middle" fill="#2a1c00">Flagged</text>
      <rect x="446" y="124" width="110" height="42" rx="12" fill="#1c3260" />
      <text x="501" y="150" textAnchor="middle" fill="#d5e2f6">47,900</text>
    </svg>
  );
}
