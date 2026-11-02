import type { ReactNode } from "react";
import { Layout } from "@/components/Layout";

/** Public Workflows pages retain SportPass's main navigation and footer. */
export function WorkflowPublicLayout({ children, hideSupportButton = false }: { children: ReactNode; hideSupportButton?: boolean }) {
  return <Layout workflows hideSupportButton={hideSupportButton}>
    {children}
  </Layout>;
}
