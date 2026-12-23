import {
  forwardRef,
  type InputHTMLAttributes,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { cx } from "../cx";
import "./Field.css";

type FieldSize = { /** sm 30px (a settings row), md 32px (a dialog or page header, like a Button). */ size?: "sm" | "md" };

const fieldClass = (size: FieldSize["size"], className?: string) =>
  cx("ui-field", size === "sm" && "ui-field--sm", className);

/** A one-line text box: a name, a path, a number. Set `aria-invalid` to mark
 * it wrong. */
export const TextInput = forwardRef<HTMLInputElement, Omit<InputHTMLAttributes<HTMLInputElement>, "size"> & FieldSize>(
  function TextInput({ size = "md", className, type = "text", ...rest }, ref) {
    return <input ref={ref} type={type} className={fieldClass(size, className)} {...rest} />;
  },
);

/** A dropdown of choices (the native one, with the app's chevron). Filled
 * instead of outlined on a settings card. */
export const Select = forwardRef<HTMLSelectElement, Omit<SelectHTMLAttributes<HTMLSelectElement>, "size"> & FieldSize>(
  function Select({ size = "md", className, ...rest }, ref) {
    return <select ref={ref} className={fieldClass(size, cx("ui-select", className))} {...rest} />;
  },
);

/** Several lines of text (a description, a bookmark note). */
export const TextArea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function TextArea(
  { className, ...rest },
  ref,
) {
  return <textarea ref={ref} className={cx("ui-field", "ui-textarea", className)} {...rest} />;
});
