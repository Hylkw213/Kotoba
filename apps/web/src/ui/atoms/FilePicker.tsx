import { forwardRef, type InputHTMLAttributes, type ReactNode } from "react";
import { cx } from "../cx";
import { buttonClass, type ButtonVariant } from "./Button";
import "./FilePicker.css";

/** Choose files: a <Button> (or, with variant="link", underlined text in a
 * sentence) that opens the file dialog. The file input itself is hidden
 * inside it; `ref`, `id`, `accept`, `multiple`, `onChange` and
 * `aria-label` go to that input. */
export const FilePicker = forwardRef<
  HTMLInputElement,
  Omit<InputHTMLAttributes<HTMLInputElement>, "type" | "size"> & {
    children: ReactNode;
    variant?: ButtonVariant;
    size?: "sm" | "md" | "lg";
  }
>(function FilePicker({ children, variant = "secondary", size = "md", className, ...input }, ref) {
  return (
    <label className={cx(buttonClass(variant, size, false), "ui-file-picker", className)}>
      <input ref={ref} type="file" className="ui-file-picker-input" {...input} />
      {children}
    </label>
  );
});

/** The file dialog for something that isn't a button of its own (a menu item):
 * nothing to see, `ref.current.click()` opens it. */
export const HiddenFileInput = forwardRef<HTMLInputElement, Omit<InputHTMLAttributes<HTMLInputElement>, "type">>(function HiddenFileInput(props, ref) {
  return <input ref={ref} type="file" hidden {...props} />;
});
