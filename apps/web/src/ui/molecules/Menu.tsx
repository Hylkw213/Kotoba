import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type HTMLAttributes,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { cx } from "../cx";
import { TextInput } from "../atoms/Field";
import "./Menu.css";

const ITEMS = '[role="menuitem"]:not(:disabled), [role="menuitemradio"]:not(:disabled), [role="menuitemcheckbox"]:not(:disabled)';

type SurfaceProps = Omit<HTMLAttributes<HTMLDivElement>, "onKeyDown"> & {
  /** Escape closes it and hands focus back (`true`); Tab moves on and
   * closes it (`false`). */
  onClose?: (refocus: boolean) => void;
  /** The accessible name. */
  label?: string;
  /** Feature class: placement only (top/left/right/bottom, width, z-index). */
  className?: string;
  style?: CSSProperties;
  onKeyDown?: (e: KeyboardEvent<HTMLDivElement>) => void;
  /** Place it on screen next to this element (usually its trigger):
   * below it, or above when there is more room there, kept inside the
   * window and never clipped by a scrolling parent. Without it the
   * feature's class places it. */
  anchor?: RefObject<HTMLElement | null>;
  /** With `anchor`: line up the left edges ("start") or the right ones ("end"). */
  align?: "start" | "end";
  children: ReactNode;
};

const GAP = 6;
const EDGE = 8;

/** Fixed-position style that puts a panel next to `anchor`: below it, or
 * above when that has more room; its height capped to the room there. */
function useAnchoredStyle(
  panel: RefObject<HTMLElement | null>,
  anchor: RefObject<HTMLElement | null> | undefined,
  align: "start" | "end",
): CSSProperties | undefined {
  const [style, setStyle] = useState<CSSProperties | undefined>(anchor ? { position: "fixed", opacity: 0 } : undefined);
  useLayoutEffect(() => {
    if (!anchor) return;
    // The feature's own max-height (a class), read before the inline one.
    const css = panel.current ? parseFloat(getComputedStyle(panel.current).maxHeight) : NaN;
    const cap = Number.isFinite(css) ? css : Infinity;
    const place = () => {
      const a = anchor.current?.getBoundingClientRect();
      const el = panel.current;
      if (!a || !el) return;
      const below = window.innerHeight - a.bottom - GAP - EDGE;
      const above = a.top - GAP - EDGE;
      const height = Math.min(cap, el.scrollHeight);
      const down = below >= height || below >= above;
      const horizontal: CSSProperties =
        align === "end" ? { right: Math.max(EDGE, window.innerWidth - a.right) } : { left: Math.max(EDGE, Math.min(a.left, window.innerWidth - el.offsetWidth - EDGE)) };
      setStyle({
        position: "fixed",
        ...horizontal,
        ...(down ? { top: a.bottom + GAP } : { bottom: window.innerHeight - a.top + GAP }),
        maxHeight: Math.min(cap, Math.max(120, down ? below : above)),
      });
    };
    place();
    // Its content can come later (a word being looked up).
    const grown = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(place);
    for (const child of panel.current?.children ?? []) grown?.observe(child);
    if (panel.current) grown?.observe(panel.current);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      grown?.disconnect();
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [anchor, align, panel]);
  return style;
}

/** The floating panel every popover sits on: a raised card with a border
 * and shadow. Escape closes it. For a list of actions use <Menu>. */
export const Popover = forwardRef<HTMLDivElement, SurfaceProps & { role?: string }>(function Popover(
  { onClose, label, className, role = "dialog", anchor, align = "start", style, children, ...rest },
  ref,
) {
  const inner = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => inner.current!);
  const anchored = useAnchoredStyle(inner, anchor, align);
  const latest = useRef(onClose);
  latest.current = onClose;

  // Escape anywhere closes the popover first (before a dialog under it):
  // captured on the document, so it works wherever focus is.
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "Escape" || !latest.current || e.defaultPrevented) return;
      e.preventDefault();
      e.stopPropagation();
      latest.current(true);
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, []);

  return (
    <div
      ref={inner}
      role={role}
      aria-label={label}
      className={cx("ui-popover", anchor && "ui-popover--anchored", className)}
      style={anchored ? { ...style, ...anchored } : style}
      {...rest}
    >
      {children}
    </div>
  );
});

/** A list of actions on a popover: focus goes to the checked or current
 * item (else the first) when it opens, the arrow keys, Home and End move
 * between items, Escape closes and hands focus back, Tab closes. Fill it
 * with <MenuItem>, <MenuSeparator> and <MenuLabel>. */
export const Menu = forwardRef<
  HTMLDivElement,
  SurfaceProps & {
    autoFocus?: boolean;
    /** Only the list, for a menu that is part of a bigger <Popover> (it has
     * the surface and Escape). */
    inline?: boolean;
    /** A search field at the top, for a long list: focused on opening;
     * the feature filters the items by `value`. Enter picks the first item,
     * the arrows move into the list. */
    search?: { value: string; onChange: (value: string) => void; placeholder: string };
    /** Items that stay in view under the list, however long it is. */
    footer?: ReactNode;
  }
>(function Menu({ onClose, onKeyDown, autoFocus = true, inline = false, search, footer, children, ...rest }, ref) {
  const inner = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => inner.current!);

  useEffect(() => {
    if (!autoFocus) return;
    const root = inner.current;
    if (!root) return;
    if (search) {
      root.querySelector<HTMLInputElement>(".ui-menu-search")?.focus();
      return;
    }
    const items = [...root.querySelectorAll<HTMLElement>(ITEMS)];
    (items.find((el) => el.getAttribute("aria-checked") === "true" || el.getAttribute("aria-current")) ?? items[0])?.focus();
    // Once, on opening.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const keys = (e: KeyboardEvent<HTMLDivElement>) => {
    onKeyDown?.(e);
    if (e.defaultPrevented) return;
    if (e.key === "Tab") {
      onClose?.(false);
      return;
    }
    const items = [...(inner.current?.querySelectorAll<HTMLElement>(ITEMS) ?? [])];
    const inSearch = (e.target as HTMLElement).classList?.contains("ui-menu-search");
    if (inSearch && e.key === "Enter") {
      e.preventDefault();
      const first = items[0];
      if (first?.closest(".ui-menu-items")) first.click();
      return;
    }
    // In the search field Home/End move the caret; ArrowUp from the first
    // item goes back to the field.
    if (inSearch && (e.key === "Home" || e.key === "End")) return;
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
    if (items.length === 0) return;
    if (search && e.key === "ArrowUp" && document.activeElement === items[0]) {
      e.preventDefault();
      inner.current?.querySelector<HTMLInputElement>(".ui-menu-search")?.focus();
      return;
    }
    e.preventDefault();
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next =
      e.key === "Home"
        ? 0
        : e.key === "End"
          ? items.length - 1
          : e.key === "ArrowDown"
            ? (at + 1) % items.length
            : (at - 1 + items.length) % items.length;
    items[next].focus();
  };

  if (inline) {
    const { label, className, ...attrs } = rest;
    return (
      <div ref={inner} role="menu" aria-label={label} className={cx("ui-menu-inline", className)} onKeyDown={keys} {...attrs}>
        {children}
      </div>
    );
  }
  if (search) {
    const { label } = rest;
    return (
      <Popover ref={inner} role="dialog" onClose={onClose} onKeyDown={keys} {...rest} className={cx("ui-menu--search", rest.className)}>
        <TextInput
          type="search"
          size="sm"
          className="ui-menu-search"
          value={search.value}
          placeholder={search.placeholder}
          aria-label={search.placeholder}
          onChange={(e) => search.onChange(e.target.value)}
        />
        <div role="menu" aria-label={label} className="ui-menu-items">
          {children}
        </div>
        {footer && (
          <div role="menu" aria-label={`${label}: more`} className="ui-menu-footer">
            {footer}
          </div>
        )}
      </Popover>
    );
  }
  return (
    <Popover ref={inner} role="menu" onClose={onClose} onKeyDown={keys} {...rest}>
      {children}
      {footer}
    </Popover>
  );
});

/** A line between groups of items. */
export function MenuSeparator() {
  return <div className="ui-menu-separator" role="separator" />;
}

/** A small heading or question inside a menu (not an item). */
export function MenuLabel({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cx("ui-menu-label", className)} role="none">
      {children}
    </div>
  );
}
