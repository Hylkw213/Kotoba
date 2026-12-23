import { IconSearch } from "../../components/icons";
import { cx } from "../cx";
import "./SearchField.css";

/** The quiet search box in a page header (magnifier + "Search"). */
export function SearchField({
  value,
  onChange,
  label,
  placeholder = "Search",
  className,
}: {
  value: string;
  onChange: (value: string) => void;
  label: string;
  placeholder?: string;
  className?: string;
}) {
  return (
    <label className={cx("ui-search-field", className)}>
      <IconSearch />
      <input
        type="search"
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-label={label}
      />
    </label>
  );
}
