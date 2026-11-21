import { ExternalLink, LogOut } from "lucide-react";
import { Link } from "react-router-dom";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { ThemeToggle } from "@/components/ThemeToggle";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";

export function WorkflowWorkspaceHeader({ subtitle, name, role, publicHref, onLogout, workspaceLabel = "Workspace" }: { subtitle: string; name: string; role: string; publicHref: string; onLogout: () => void; workspaceLabel?: string }) {
  return <header className="sticky top-0 z-40 flex h-16 items-center justify-between gap-2 border-b bg-card px-4 sm:px-6 lg:px-8">
    <div className="min-w-0"><p className="truncate text-xs font-bold uppercase tracking-[0.12em] text-primary">{workspaceLabel}</p><p className="mt-0.5 hidden truncate text-sm text-muted-foreground sm:block">{subtitle}</p></div>
    <div className="flex shrink-0 items-center gap-2 sm:gap-3">
      <Button asChild variant="ghost" size="sm" className="hidden gap-2 text-muted-foreground sm:flex"><Link to={publicHref}><ExternalLink className="h-4 w-4" />Public site</Link></Button>
      <DropdownMenu><DropdownMenuTrigger asChild><Button variant="ghost" aria-label="Open account menu" className="h-11 min-w-11 gap-2 px-1.5 sm:px-2"><Avatar className="h-8 w-8"><AvatarFallback className="bg-primary text-xs text-primary-foreground">{name.split(" ").map(part => part[0]).join("").slice(0, 2)}</AvatarFallback></Avatar><span className="hidden max-w-36 text-left sm:block"><span className="block truncate text-sm font-medium">{name}</span><span className="block truncate text-xs font-semibold text-primary">{role}</span></span></Button></DropdownMenuTrigger><DropdownMenuContent align="end"><DropdownMenuItem asChild><Link to={publicHref}>Browse events</Link></DropdownMenuItem><DropdownMenuItem onClick={onLogout} className="text-destructive"><LogOut className="mr-2 h-4 w-4" />Log out</DropdownMenuItem></DropdownMenuContent></DropdownMenu>
      <div className="border-l border-border pl-1"><ThemeToggle /></div>
    </div>
  </header>;
}
