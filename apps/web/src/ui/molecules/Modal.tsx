import type { FormEvent, ReactNode, Ref } from "react";
import { useEscapeToClose } from "../../lib/useEscapeToClose";
import { useModalFocus } from "../../lib/useModalFocus";
import { CloseButton } from "../atoms/IconButton";
import { cx } from "../cx";
import "./Modal.css";

type ModalProps = {
  /** Escape, a click beside the dialog and the ✕ close it. Leave it out for
   * a dialog that must stay up (first run): no ✕, Escape and clicks do
   * nothing, but it still counts as a modal. */
  onClose?: () => void;
  /** What Escape does, when that isn't simply closing (a step back). */
  onEscape?: () => void;
  /** The heading in the header bar. Leave it out to lay out your own header. */
  title?: ReactNode;
  /** Id for the heading, when something else points at it (`aria-labelledby`). */
  titleId?: string;
  /** More in the header bar, before the ✕. */
  headerExtra?: ReactNode;
  /** The accessible name, when there is no `title` to use. */
  label?: string;
  /** The feature's own class, for its size and layout: `modal` stays on. */
  className?: string;
  overlayClassName?: string;
  /** Selector for what gets focus on opening; otherwise the dialog itself. */
  initialFocus?: string;
  /** Make the dialog a `<form>` that calls this on submit (default prevented). */
  onSubmit?: () => void;
  children: ReactNode;
};

/** Every dialog in the app: the dimmed overlay, the panel, its header with
 * the ✕, Escape to close, the keyboard kept inside, and focus handed back to
 * what opened it. Change how dialogs look or behave here, not per dialog. */
export function Modal({
  onClose,
  onEscape,
  title,
  titleId,
  headerExtra,
  label,
  className,
  overlayClassName,
  initialFocus,
  onSubmit,
  children,
}: ModalProps) {
  useEscapeToClose(onEscape ?? onClose ?? noop);
  const ref = useModalFocus<HTMLDivElement>(initialFocus);
  const named = titleId ? { "aria-labelledby": titleId } : { "aria-label": label ?? (typeof title === "string" ? title : undefined) };

  const Panel = onSubmit ? "form" : "div";

  return (
    <div className={cx("modal-overlay", overlayClassName)} onClick={onClose}>
      <Panel
        ref={ref as Ref<HTMLDivElement & HTMLFormElement>}
        className={cx("modal", className)}
        role="dialog"
        aria-modal="true"
        tabIndex={-1}
        {...named}
        onClick={(e) => e.stopPropagation()}
        onSubmit={
          onSubmit &&
          ((e: FormEvent) => {
            e.preventDefault();
            onSubmit();
          })
        }
      >
        {title !== undefined && (
          <ModalHeader title={title} titleId={titleId} onClose={onClose}>
            {headerExtra}
          </ModalHeader>
        )}
        {children}
      </Panel>
    </div>
  );
}

/** The header bar on its own, for a panel that is laid out like a dialog
 * but isn't one (the docked voice picker). */
export function ModalHeader({
  title,
  titleId,
  onClose,
  children,
}: {
  title: ReactNode;
  titleId?: string;
  onClose?: () => void;
  children?: ReactNode;
}) {
  return (
    <div className="modal-header">
      <h2 id={titleId}>{title}</h2>
      {children}
      {onClose && <CloseButton onClick={onClose} />}
    </div>
  );
}

function noop(): void {}
