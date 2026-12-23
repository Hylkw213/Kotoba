import type { ReactNode } from "react";
import { SectionTitle } from "../atoms/SectionTitle";
import { cx } from "../cx";
import "./SectionHeader.css";

/** A section's title with a line running to its action: "Completed 3 ——— Clear". */
export function SectionHeader({
  title,
  count,
  action,
  as = "h2",
  className,
}: {
  title: string;
  count?: number;
  action?: ReactNode;
  as?: "h2" | "h3" | "h4";
  className?: string;
}) {
  return (
    <div className={cx("ui-section-header", className)}>
      <SectionTitle as={as} size="md" count={count}>
        {title}
      </SectionTitle>
      <span className="ui-section-header-rule" aria-hidden="true" />
      {action}
    </div>
  );
}
