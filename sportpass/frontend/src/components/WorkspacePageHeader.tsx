import type { ReactNode } from "react";
import { ArrowLeft } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/button";

type WorkspacePageHeaderProps = {
  eyebrow: ReactNode;
  title: ReactNode;
  description: ReactNode;
  backTo?: string;
  backLabel?: string;
  actions?: ReactNode;
  className?: string;
};

export function WorkspacePageHeader({ eyebrow, title, description, backTo, backLabel = "Go back", actions, className }: WorkspacePageHeaderProps) {
  const navigate = useNavigate();

  return (
    <section className={`rounded-2xl border border-border/70 bg-card p-4 shadow-sm sm:p-6 ${className ?? ""}`}>
      <div className="flex flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
        <div className="flex min-w-0 flex-1 items-start gap-3 lg:min-w-[18rem]">
          {backTo && <Button variant="ghost" size="icon" className="mt-0.5 shrink-0" onClick={() => navigate(backTo)} aria-label={backLabel} title={backLabel}><ArrowLeft className="h-4 w-4" /></Button>}
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2 text-[11px] font-bold uppercase tracking-[0.16em] text-primary sm:text-xs">{eyebrow}</div>
            <h1 className="mt-1 break-normal text-2xl font-black tracking-tight sm:text-3xl">{title}</h1>
            <p className="mt-2 max-w-3xl text-sm leading-6 text-muted-foreground">{description}</p>
          </div>
        </div>
        {actions && <div className="flex w-full flex-wrap gap-2 sm:w-auto sm:shrink-0 lg:max-w-[68%] lg:justify-end">{actions}</div>}
      </div>
    </section>
  );
}
