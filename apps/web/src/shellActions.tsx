import { createContext, useContext } from "react";

/** Things the app shell (`App.tsx`) lets descendants ask for, so a
 * component that lives under the shell (the player bar, say) can switch
 * the page without knowing about its tab state. `null` outside the shell. */
export interface ShellActions {
  /** Leaves any open book and shows the Generation view in the library page. */
  openGeneration: () => void;
}

export const ShellActionsContext = createContext<ShellActions | null>(null);

export function useShellActions(): ShellActions | null {
  return useContext(ShellActionsContext);
}
