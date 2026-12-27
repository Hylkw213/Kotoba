/** The app's icons: the library shell, menus, the reader's top bar. Every
 * one draws in the shared <Icon> frame (./Icon.tsx). */
import { Icon } from "./Icon";

interface IconProps {
  className?: string;
}

/** 20px on a 24 grid, 2px stroke. */
function StrokeSvg({ className, children }: IconProps & { children: React.ReactNode }): React.ReactElement {
  return (
    <Icon className={className} size={20} grid={24} weight={2}>
      {children}
    </Icon>
  );
}

/** Kotoba's mark: 言 ("word"), with a sound wave for its mouth (口).
 * `silent`: the wave is flat, for when the app has stopped. */
export function KotobaMark({ className, silent }: IconProps & { silent?: boolean }): React.ReactElement {
  return (
    <Icon className={className} size={26} grid={24} weight={1.7}>
      <path d="M9.8 3h4.4M3.5 6.5h17M7 10h10M7 13.4h10" />
      <path d={silent ? "M5.6 18.8h0M8.8 18.8h0M12 18.8h0M15.2 18.8h0M18.4 18.8h0" : "M5.6 18.5v.6M8.8 17.4v2.8M12 16.5v4.6M15.2 17.4v2.8M18.4 18.5v.6"} />
    </Icon>
  );
}

/** Hamburger menu -- opens a library card's per-book actions (generate,
 * re-extract, mark finished, delete; see `Library.tsx`). */
export function IconMenu({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <line x1="4" y1="6.5" x2="20" y2="6.5" />
      <line x1="4" y1="12" x2="20" y2="12" />
      <line x1="4" y1="17.5" x2="20" y2="17.5" />
    </StrokeSvg>
  );
}

/** Left-hand panel (the app sidebar) -- the "hide/show sidebar" toggle. */
export function IconSidebar({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <rect x="3.5" y="4.5" width="17" height="15" rx="2" />
      <line x1="9.5" y1="4.5" x2="9.5" y2="19.5" />
    </StrokeSvg>
  );
}

/** Down arrow onto a baseline -- the "download audiobook" marker on a
 * library card (ring while downloading, solid once downloaded). */
export function IconDownload({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <line x1="12" y1="4.5" x2="12" y2="15" />
      <polyline points="7 10.5 12 15.5 17 10.5" />
      <line x1="6" y1="19.5" x2="18" y2="19.5" />
    </StrokeSvg>
  );
}

/** Waveform bars -- Settings "Voices" category. */
export function IconVoices({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <line x1="5" y1="10" x2="5" y2="14" />
      <line x1="9" y1="6" x2="9" y2="18" />
      <line x1="13" y1="9" x2="13" y2="15" />
      <line x1="17" y1="4" x2="17" y2="20" />
      <line x1="21" y1="10" x2="21" y2="14" />
    </StrokeSvg>
  );
}

/** Chip outline -- Settings "Performance" category. */
export function IconChip({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <rect x="6" y="6" width="12" height="12" rx="2" />
      <rect x="10" y="10" width="4" height="4" />
      <path d="M9 3v3M15 3v3M9 18v3M15 18v3M3 9h3M3 15h3M18 9h3M18 15h3" />
    </StrokeSvg>
  );
}

/** Folder -- Settings "Library" category. */
export function IconFolder({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
    </StrokeSvg>
  );
}

/** Text lines with a strike-through -- Settings "Text to skip" category. */
export function IconTextCleanup({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <line x1="4" y1="6" x2="20" y2="6" />
      <line x1="4" y1="12" x2="14" y2="12" />
      <line x1="4" y1="18" x2="17" y2="18" />
      <line x1="16" y1="10" x2="21" y2="15" />
    </StrokeSvg>
  );
}

/* ---- library shell icons: 16px grid, 1.6px stroke, currentColor ---- */

/** 16px on a 16 grid, 1.6px stroke; `fill` draws it solid instead. */
function Svg16({
  className,
  children,
  fill = "none",
  size = 16,
}: IconProps & { children: React.ReactNode; fill?: string; size?: number }): React.ReactElement {
  return (
    <Icon className={className} size={size} filled={fill !== "none"}>
      {children}
    </Icon>
  );
}

/** Three books on a shelf (All books). */
export function IconNavBooks({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M3 2.5h3v11H3zM7 2.5h3v11H7zM11 3.5l2.8-.8 1 10.6-2.8.8z" />
    </Svg16>
  );
}

/** Tray with an arrow going in (Uploads). */
export function IconNavUploads({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M8 10V2.5M5 5.2l3-2.7 3 2.7M2.5 10v3h11v-3" />
    </Svg16>
  );
}

/** Three lines with a play mark at the top (Queue). */
export function IconNavQueue({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2.5 4.5h6M2.5 8h6M2.5 11.5h4M11 8.6V13l3-2.2z" />
    </Svg16>
  );
}

export function IconNavDisk({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <rect x="2" y="3" width="12" height="10" rx="1.5" />
      <path d="M2 9.5h12M11 11.25h.01" />
    </Svg16>
  );
}

/** Two stacked machines (Settings "Server" category). */
export function IconNavServer({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <rect x="2" y="2.5" width="12" height="4.75" rx="1.5" />
      <rect x="2" y="8.75" width="12" height="4.75" rx="1.5" />
      <path d="M4.75 4.9h.01M4.75 11.1h.01" />
    </Svg16>
  );
}

/** Play mark in a circle (Settings "Playback" category). */
export function IconNavPlayback({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <circle cx="8" cy="8" r="5.8" />
      <path d="M6.8 5.8v4.4L10.3 8z" />
    </Svg16>
  );
}

export function IconNavSettings({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <circle cx="8" cy="8" r="2.2" />
      <path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M12.6 3.4l-1.4 1.4M4.8 11.2l-1.4 1.4" />
    </Svg16>
  );
}

export function IconNavPhone({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <rect x="4.5" y="1.5" width="7" height="13" rx="1.6" />
      <path d="M7 12.5h2" />
    </Svg16>
  );
}

/** Three bars (Stats). */
export function IconNavStats({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M3 13.5v-4M8 13.5v-9M13 13.5v-6M2 13.5h12" />
    </Svg16>
  );
}

export function IconNavBackup({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2 2.5h12v3H2zM3 5.5v8h10v-8M6.5 8h3" />
    </Svg16>
  );
}

export function IconNavTrash({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2.5 4h11M6 4V2.5h4V4M4 4l.7 9.5h6.6L12 4" />
    </Svg16>
  );
}

export function IconSearch({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <circle cx="7" cy="7" r="4.2" />
      <path d="M10.2 10.2l3.3 3.3" />
    </Svg16>
  );
}

/** Three dots (the per-book "more" button). */
export function IconEllipsis({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className} fill="currentColor">
      <circle cx="3.2" cy="8" r="1.3" />
      <circle cx="8" cy="8" r="1.3" />
      <circle cx="12.8" cy="8" r="1.3" />
    </Svg16>
  );
}

/** Bulleted list (chapters). */
/** A printed page (the PDF reader's "Pages" view). */
export function IconPages({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M4 1.75h5.5l3 3v9.5H4z" />
      <path d="M9.5 1.75v3h3" />
    </Svg16>
  );
}

/** Lines of text (the PDF reader's "Text" view). */
export function IconTextLines({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2.5 4h11M2.5 8h11M2.5 12h7" />
    </Svg16>
  );
}

export function IconChapters({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M5.5 4h8M5.5 8h8M5.5 12h8M2.5 4h.01M2.5 8h.01M2.5 12h.01" />
    </Svg16>
  );
}

/** Broadcast waves (audio mode "Stream": listen only, nothing kept). */
export function IconAudioStream({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M8 8.01h.01M5.4 5.4a3.7 3.7 0 0 0 0 5.2M10.6 5.4a3.7 3.7 0 0 1 0 5.2M3.2 3.2a6.8 6.8 0 0 0 0 9.6M12.8 3.2a6.8 6.8 0 0 1 0 9.6" />
    </Svg16>
  );
}

/** Download into a tray (audio mode "Save": audio is kept). */
export function IconAudioSave({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M8 2.5v7.5M5 7.3l3 2.9 3-2.9M2.5 10.5v3h11v-3" />
    </Svg16>
  );
}

/** Lightning bolt (audio mode "Full": generate the whole book). */
export function IconAudioFull({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M9 1.8L3.8 9h3.6L7 14.2 12.2 7H8.6z" />
    </Svg16>
  );
}

/** Outward corners (enter focus mode). */
export function IconExpand({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M9.5 2.5h4v4M13.5 2.5L9 7M6.5 13.5h-4v-4M2.5 13.5L7 9" />
    </Svg16>
  );
}

/** Inward corners (leave focus mode). */
export function IconCollapse({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M13.5 6.5h-4v-4M9.5 6.5L14 2M2.5 9.5h4v4M6.5 9.5L2 14" />
    </Svg16>
  );
}

export function IconPlayMini({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className} fill="currentColor">
      <path d="M4.5 2.5v11l9-5.5z" />
    </Svg16>
  );
}

export function IconPauseMini({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className} fill="currentColor">
      <path d="M3.5 2.5h3.2v11H3.5zM9.3 2.5h3.2v11H9.3z" />
    </Svg16>
  );
}

export function IconStopMini({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className} fill="currentColor">
      <rect x="3.5" y="3.5" width="9" height="9" rx="1.5" />
    </Svg16>
  );
}

export function IconMoveUp({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M3.5 8.5L8 4l4.5 4.5M3.5 13L8 8.5l4.5 4.5" />
    </Svg16>
  );
}

export function IconRefresh({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M13 8a5 5 0 1 1-1.6-3.7M13 2.5v3h-3" />
    </Svg16>
  );
}

export function IconEdit({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M10.5 3.5l2 2L6 12l-3 1 1-3 6.5-6.5z" />
    </Svg16>
  );
}

export function IconUndo({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M3 8a5 5 0 1 1 1.6 3.7M3 13.5v-3h3" />
    </Svg16>
  );
}

export function IconChevronLeft({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className} size={18}>
      <path d="M10 3L5 8l5 5" />
    </Svg16>
  );
}

export function IconChevronRight({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className} size={18}>
      <path d="M6 3l5 5-5 5" />
    </Svg16>
  );
}

/** Back to current: the sentence being read is above the view. */
export function IconArrowUp16({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M8 13V3.5M3.75 7.75L8 3.5l4.25 4.25" />
    </Svg16>
  );
}

/** Back to current: the sentence being read is below the view. */
export function IconArrowDown16({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M8 3v9.5M3.75 8.25L8 12.5l4.25-4.25" />
    </Svg16>
  );
}

/** Back to current, direction unknown: a "now playing" level meter, the
 * mark music apps use for what's playing. */
export function IconNowPlaying({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M3.5 10v2.5M8 4v8.5M12.5 7v5.5" />
    </Svg16>
  );
}

/** Speedometer (engines per book: Auto, filling the free video memory). */
export function IconEnginesAuto({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2.6 11.5a5.6 5.6 0 1 1 10.8 0M8 9.6l2.6-3" />
    </Svg16>
  );
}

/** One block (engines per book: a single engine). */
export function IconEnginesOne({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <rect x="5" y="3.5" width="6" height="9" rx="1.2" />
    </Svg16>
  );
}

/** A slider (engines per book: a number the user picks). */
export function IconEnginesCustom({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2.5 8h11M6 5.5v5" />
    </Svg16>
  );
}

/** Two arrows, one each way: change places. */
export function IconSwap({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2.5 5.5h10M10 3l2.5 2.5L10 8M13.5 10.5h-10M6 8l-2.500 2.500L6 13" />
    </Svg16>
  );
}

/** Two overlapping speech marks, one with a letter: a translation. */
export function IconTranslation({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M1.5 3.5h7M5 2v1.5M7 3.5C6.3 6.200 4.500 8 2 9M3.200 5.500C4 7.200 5.300 8.300 7 9M8 14l3-7.500L14 14M9 11.600h4" />
    </Svg16>
  );
}

/** A bookmarked page of words: the nav's word list. */
export function IconNavWords({ className }: IconProps): React.ReactElement {
  return (
    <StrokeSvg className={className}>
      <path d="M5 4.500h11a2.500 2.500 0 0 1 2.500 2.500v12.500H7.500A2.500 2.500 0 0 1 5 17z" />
      <path d="M5 17a2.500 2.500 0 0 1 2.500-2.500h11M9 8.500h5.500M9 11.500h3" />
    </StrokeSvg>
  );
}

/** A loudspeaker: hear this word or sentence. */
export function IconSpeaker({ className }: IconProps): React.ReactElement {
  return (
    <Svg16 className={className}>
      <path d="M2.500 6.200v3.600h2.300L8 12.500v-9L4.800 6.200zM10.500 6a3 3 0 0 1 0 4M12.500 4a6 6 0 0 1 0 8" />
    </Svg16>
  );
}
