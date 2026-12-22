import { forwardRef, useEffect, useImperativeHandle, useRef, type CSSProperties, type HTMLAttributes, type KeyboardEvent, type ReactNode } from "react";
import { cx } from "../cx";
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
  children: ReactNode;
};

/** The floating panel every popover sits on: a raised card with a border
 * and shadow. Escape closes it. For a list of actions use <Menu>. */
export const Popover = forwardRef<HTMLDivElement, SurfaceProps & { role?: string }>(function Popover(
  { onClose, label, className, role = "dialog", children, ...rest },
  ref,
) {
  const inner = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => inner.current!);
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
    <div ref={inner} role={role} aria-label={label} className={cx("ui-popover", className)} {...rest}>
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
  }
>(function Menu({ onClose, onKeyDown, autoFocus = true, inline = false, children, ...rest }, ref) {
  const inner = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => inner.current!);

  useEffect(() => {
    if (!autoFocus) return;
    const root = inner.current;
    if (!root) return;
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
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
    const items = [...(inner.current?.querySelectorAll<HTMLElement>(ITEMS) ?? [])];
    if (items.length === 0) return;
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
  return (
    <Popover ref={inner} role="menu" onClose={onClose} onKeyDown={keys} {...rest}>
      {children}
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
