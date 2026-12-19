// Ambient decoration for the control room: two layers of luminous green ribbons in the
// bottom-left corner. Static SVG (glow from stacked strokes, no blur filter), moved only with
// CSS transform/opacity so the browser composites it without repainting. Hidden from
// assistive tech, never receives clicks, and frozen when the user prefers reduced motion.

const RIBBONS = {
  a: {
    band: "M 560 610 C 430 560, 300 520, 210 430 S 60 230, -20 90 L -20 150 C 40 270, 120 400, 190 470 S 360 590, 470 620 Z",
    edge: "M 560 610 C 430 560, 300 520, 210 430 S 60 230, -20 90",
    thread: "M 650 560 C 480 520, 330 470, 240 380 S 110 160, 40 -30",
  },
  b: {
    band: "M 600 645 C 470 600, 330 572, 230 482 S 90 300, -20 205 L -20 240 C 62 330, 160 468, 252 528 S 420 622, 520 652 Z",
    edge: "M -20 240 C 62 330, 160 468, 252 528 S 420 622, 520 652",
    thread: "M 610 690 C 450 640, 300 600, 200 520 S 30 360, -30 300",
  },
};

function Layer({ id, r }: { id: string; r: (typeof RIBBONS)["a"] }) {
  const grad = `river-grad-${id}`;
  return (
    <svg className={`river-layer river-${id}`} viewBox="0 0 600 600" preserveAspectRatio="xMinYMax meet" focusable="false">
      <defs>
        <linearGradient id={grad} gradientUnits="userSpaceOnUse" x1="620" y1="660" x2="-20" y2="40">
          <stop offset="0" stopColor="#2ff59a" stopOpacity="0" />
          <stop offset="0.25" stopColor="#2ff59a" stopOpacity="0.9" />
          <stop offset="0.65" stopColor="#14c98a" stopOpacity="0.7" />
          <stop offset="1" stopColor="#0a8f6a" stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={r.band} fill={`url(#${grad})`} opacity="0.16" />
      <path d={r.edge} fill="none" stroke={`url(#${grad})`} strokeWidth="26" strokeLinecap="round" opacity="0.06" />
      <path d={r.edge} fill="none" stroke={`url(#${grad})`} strokeWidth="9" strokeLinecap="round" opacity="0.14" />
      <path d={r.edge} fill="none" stroke={`url(#${grad})`} strokeWidth="1.6" strokeLinecap="round" opacity="0.85" />
      <path d={r.thread} fill="none" stroke={`url(#${grad})`} strokeWidth="7" strokeLinecap="round" opacity="0.07" />
      <path d={r.thread} fill="none" stroke={`url(#${grad})`} strokeWidth="1" strokeLinecap="round" opacity="0.55" />
    </svg>
  );
}

export function RiverBackdrop() {
  return (
    <div className="river" aria-hidden="true">
      <Layer id="a" r={RIBBONS.a} />
      <Layer id="b" r={RIBBONS.b} />
    </div>
  );
}
