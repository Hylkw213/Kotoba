import { Fragment, useEffect, useRef, type KeyboardEvent } from "react";
import { fieldClass } from "../atoms/Field";
import { MenuItem } from "../atoms/MenuItem";
import { cx } from "../cx";
import { useDropdown } from "../hooks/useDropdown";
import { Menu, MenuSeparator } from "./Menu";
import "./SelectMenu.css";

/** How long after a letter the next one still belongs to the same word. */
const TYPING_MS = 700;

/** A character being typed, not a shortcut or a named key. */
const isTyped = (e: KeyboardEvent) => e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey;

/** A dropdown of a few choices that opens the app's own <Menu>: closed it
 * looks like a <Select>, as wide as its longest choice. The keys are a native
 * select's: Enter, Space and the up and down arrows open it, typing jumps to
 * the choice that starts with it. `options` are `[value, label]` pairs in
 * groups, with a line between two groups. `prefix` goes before the choice on
 * the button only ("Sort: "). */
export function SelectMenu<V extends string>({
  label,
  options,
  value,
  onChange,
  prefix = "",
  size,
  className,
}: {
  /** The accessible name; the chosen option is added to it. */
  label: string;
  options: readonly (readonly (readonly [V, string])[])[];
  value: V;
  onChange: (value: V) => void;
  prefix?: string;
  /** As on <Select>. */
  size?: "sm" | "md";
  /** Feature class: layout only. */
  className?: string;
}) {
  const menu = useDropdown();
  const listRef = useRef<HTMLDivElement>(null);
  const typed = useRef({ text: "", at: 0 });
  const all = options.flat();
  const chosen = prefix + (all.find(([v]) => v === value)?.[1] ?? "");

  /** Focus the choice that starts with what was typed. The same letter again
   * goes to the next one with it. */
  const jump = () => {
    const items = [...(listRef.current?.querySelectorAll<HTMLElement>('[role="menuitemradio"]') ?? [])];
    const { text } = typed.current;
    const repeated = [...text].every((c) => c === text[0]);
    const find = repeated ? text[0] : text;
    const from = Math.max(0, items.indexOf(document.activeElement as HTMLElement)) + (repeated ? 1 : 0);
    for (let i = 0; i < items.length; i++) {
      const at = (from + i) % items.length;
      if (all[at][1].toLowerCase().startsWith(find)) return items[at].focus();
    }
  };
  /** Whether the key was a letter of a choice (a space only inside a word). */
  const type = (e: KeyboardEvent): boolean => {
    if (!isTyped(e)) return false;
    const now = Date.now();
    const text = now - typed.current.at < TYPING_MS ? typed.current.text : "";
    if (e.key === " " && !text) return false;
    typed.current = { text: text + e.key.toLowerCase(), at: now };
    e.preventDefault();
    return true;
  };

  // Opened by a letter: go to its choice, after <Menu> focused the chosen one.
  useEffect(() => {
    if (menu.open && typed.current.text) jump();
    if (!menu.open) typed.current = { text: "", at: 0 };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [menu.open]);

  return (
    <span
      ref={menu.wrapRef}
      className={cx("ui-select-menu", className)}
      onKeyDown={(e) => {
        // Its keys are its own, as in a native select: a letter or a space
        // here is not one of the reader's shortcuts.
        if (e.key !== "Escape" && e.key !== "Tab" && !e.ctrlKey && !e.metaKey && !e.altKey) e.stopPropagation();
      }}
    >
      <button
        ref={menu.triggerRef}
        type="button"
        className={fieldClass(size, "ui-select ui-select-menu-trigger")}
        aria-label={`${label}, ${chosen}`}
        {...menu.triggerProps}
        onKeyDown={(e) => {
          if (menu.open) return;
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            menu.setOpen(true);
          } else if (type(e)) menu.setOpen(true);
        }}
      >
        <span className="ui-select-menu-value">{chosen}</span>
        {/* Unseen: they keep it as wide as the longest choice. */}
        {all.map(([v, text]) => (
          <span key={v} className="ui-select-menu-sizer" aria-hidden="true">
            {prefix + text}
          </span>
        ))}
      </button>
      {menu.open && (
        <Menu
          ref={listRef}
          label={label}
          anchor={menu.triggerRef}
          onClose={menu.close}
          onKeyDown={(e) => {
            if (type(e)) jump();
          }}
        >
          {options.map((group, i) => (
            <Fragment key={group[0]?.[0] ?? i}>
              {i > 0 && <MenuSeparator />}
              {group.map(([v, text]) => (
                <MenuItem
                  key={v}
                  checked={v === value}
                  onSelect={() => {
                    menu.close(true);
                    if (v !== value) onChange(v);
                  }}
                >
                  {text}
                </MenuItem>
              ))}
            </Fragment>
          ))}
        </Menu>
      )}
    </span>
  );
}
