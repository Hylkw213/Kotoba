import { createContext, useContext, type ReactNode } from "react";

/** Where the full-page library puts the engine status notice: right under
 * each page header. App provides the element; headers render `<BannerSlot />`. */
export const BannerContext = createContext<ReactNode>(null);

export function BannerSlot(): ReactNode {
  return useContext(BannerContext);
}
