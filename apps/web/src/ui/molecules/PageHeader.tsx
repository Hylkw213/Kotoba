import type { ReactNode } from "react";
import "./PageHeader.css";

/** The top of a full page: its title, and tools (search, sort) at the right. */
export function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="ui-page-header">
      <h1 className="ui-page-title">{title}</h1>
      {children && <div className="ui-page-header-tools">{children}</div>}
    </div>
  );
}
