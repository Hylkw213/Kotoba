/** Inline SVG icons for the player bar (1.6px strokes, currentColor, no
 * unicode glyphs). Kept local to the player so the bar doesn't depend on
 * the shared `icons.tsx`. Play/pause are filled; the rest are strokes. */

interface P {
  className?: string;
  size?: number;
}

/** The 1.6px stroke frame every stroked icon here draws in; also used by
 * `DevicesButton`. */
export function Stroke({ size = 18, className, children }: P & { children: React.ReactNode }): React.ReactElement {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

function Fill({ size = 16, className, children }: P & { children: React.ReactNode }): React.ReactElement {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

export const PlayGlyph = (p: P) => (
  <Fill {...p}>
    <path d="M8 5.2v13.6a.6.6 0 0 0 .9.5l11-6.8a.6.6 0 0 0 0-1l-11-6.8a.6.6 0 0 0-.9.5z" />
  </Fill>
);
export const PauseGlyph = (p: P) => (
  <Fill {...p}>
    <rect x="6" y="5" width="4.2" height="14" rx="1" />
    <rect x="13.8" y="5" width="4.2" height="14" rx="1" />
  </Fill>
);
export const PrevChapterGlyph = (p: P) => (
  <Stroke {...p}>
    <path d="M6 5v14" />
    <path d="M19 5.5v13L9 12z" />
  </Stroke>
);
export const NextChapterGlyph = (p: P) => (
  <Stroke {...p}>
    <path d="M18 5v14" />
    <path d="M5 5.5v13L15 12z" />
  </Stroke>
);
export const SentenceBackGlyph = (p: P) => (
  <Stroke {...p}>
    <path d="M9 7 4 12l5 5" />
    <path d="M4.5 12H15a5 5 0 0 1 5 5v1" />
  </Stroke>
);
export const SentenceForwardGlyph = (p: P) => (
  <Stroke {...p}>
    <path d="m15 7 5 5-5 5" />
    <path d="M19.5 12H9a5 5 0 0 0-5 5v1" />
  </Stroke>
);
export const MoreGlyph = (p: P) => (
  <Fill {...p} size={p.size ?? 18}>
    <circle cx="5" cy="12" r="1.8" />
    <circle cx="12" cy="12" r="1.8" />
    <circle cx="19" cy="12" r="1.8" />
  </Fill>
);
export const VoiceGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <rect x="9" y="3" width="6" height="11" rx="3" />
    <path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21" />
  </Stroke>
);
export const SlidersGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <path d="M4 7h9M17 7h3M4 17h3M11 17h9" />
    <circle cx="15" cy="7" r="2" />
    <circle cx="9" cy="17" r="2" />
  </Stroke>
);
export const RecenterGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <circle cx="12" cy="12" r="3" />
    <path d="M12 3v3M12 18v3M3 12h3M18 12h3" />
  </Stroke>
);
export const ExportGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <path d="M12 15V4M8 8l4-4 4 4" />
    <path d="M5 13v5.5a1.5 1.5 0 0 0 1.5 1.5h11a1.5 1.5 0 0 0 1.5-1.5V13" />
  </Stroke>
);
export const ChevronLeftGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <path d="m15 6-6 6 6 6" />
  </Stroke>
);
export const VolumeGlyph = (p: P) => (
  <Stroke {...p}>
    <path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z" />
    <path d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11" />
  </Stroke>
);
export const VolumeMutedGlyph = (p: P) => (
  <Stroke {...p}>
    <path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z" />
    <path d="m16 9.5 5 5M21 9.5l-5 5" />
  </Stroke>
);
/** "Connect to a device": a speaker with a small screen, Spotify-style. */
export const DevicesGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 18}>
    <rect x="3" y="4" width="18" height="12" rx="2" />
    <path d="M8 20h8M12 16v4" />
    <circle cx="12" cy="10" r="1.8" />
  </Stroke>
);
export const BackSecondsGlyph = ({ seconds = 15, ...p }: P & { seconds?: number }) => (
  <Stroke {...p} size={p.size ?? 20}>
    <path d="M5 9.5A8 8 0 1 1 4 13" />
    <path d="M5 4.5v5h5" />
    <text x="12" y="16" textAnchor="middle" fontSize="7.5" fontWeight="600" fill="currentColor" stroke="none">
      {seconds}
    </text>
  </Stroke>
);
export const ForwardSecondsGlyph = ({ seconds = 30, ...p }: P & { seconds?: number }) => (
  <Stroke {...p} size={p.size ?? 20}>
    <path d="M19 9.5A8 8 0 1 0 20 13" />
    <path d="M19 4.5v5h-5" />
    <text x="12" y="16" textAnchor="middle" fontSize="7.5" fontWeight="600" fill="currentColor" stroke="none">
      {seconds}
    </text>
  </Stroke>
);
export const MinusGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <path d="M6 12h12" />
  </Stroke>
);
export const PlusGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <path d="M6 12h12M12 6v12" />
  </Stroke>
);
export const CloseGlyph = (p: P) => (
  <Stroke {...p} size={p.size ?? 16}>
    <path d="m6 6 12 12M18 6 6 18" />
  </Stroke>
);
export function Spinner({ size = 16 }: P): React.ReactElement {
  return (
    <svg className="pb-spinner" width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
      <circle cx="12" cy="12" r="8.5" stroke="currentColor" strokeOpacity=".25" strokeWidth="2.6" />
      <path d="M12 3.5a8.5 8.5 0 0 1 8.5 8.5" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" />
    </svg>
  );
}

/** Circular arrow with the skip length in its centre (`seconds` = 10-60). */
function SkipGlyph({ seconds, flip, ...p }: P & { seconds: number; flip?: boolean }): React.ReactElement {
  return (
    <Stroke size={22} {...p}>
      <g transform={flip ? "translate(24 0) scale(-1 1)" : undefined}>
        <path d="M5.2 8.2A8.5 8.5 0 1 1 3.8 13" />
        <path d="M5.4 3.6v4.8h4.8" />
      </g>
      <text
        x="12"
        y="15.6"
        textAnchor="middle"
        fontSize="8"
        fontWeight="600"
        fill="currentColor"
        stroke="none"
        fontFamily="inherit"
      >
        {seconds}
      </text>
    </Stroke>
  );
}
export const SkipBackGlyph = ({ seconds, ...p }: P & { seconds: number }) => <SkipGlyph seconds={seconds} {...p} />;
export const SkipForwardGlyph = ({ seconds, ...p }: P & { seconds: number }) => (
  <SkipGlyph seconds={seconds} flip {...p} />
);

/** A stopwatch: the player bar's "stop playing after" timer. */
export const TimerGlyph = (p: P) => (
  <Stroke {...p}>
    <circle cx="12" cy="13.5" r="7.5" />
    <path d="M12 13.5V9.5M10 2.5h4M18.5 6.5l1.5-1.5" />
  </Stroke>
);
