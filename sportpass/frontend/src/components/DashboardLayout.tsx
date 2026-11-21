import { ExternalLink, LayoutDashboard, LogOut } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";

import { DashboardSidebar, DashboardSidebarContent } from "@/components/DashboardSidebar";
import { MobileNavDrawer } from "@/components/MobileNavDrawer";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useAuth } from "@/contexts/AuthContext";
import { ThemeToggle } from "@/components/ThemeToggle";

export function DashboardLayout({ children }: { children: React.ReactNode }) {
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const initials = user?.name?.split(" ").map((part) => part[0]).join("").toUpperCase() ?? "RP";

  const handleLogout = async () => {
    await logout().catch(() => undefined);
    navigate("/");
  };

  return (
    <div className="min-h-screen bg-muted/30">
      <div className="flex min-h-screen flex-col lg:flex-row">
        <DashboardSidebar />
        <div className="flex min-w-0 flex-1 flex-col">
          <header className="sticky top-0 z-40 flex h-16 items-center justify-between gap-2 border-b border-border/80 bg-muted/45 px-4 sm:px-6 lg:px-8">
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <MobileNavDrawer title="Participant menu"><DashboardSidebarContent /></MobileNavDrawer>
              <div className="min-w-0"><p className="truncate text-[11px] font-extrabold uppercase tracking-[0.14em] text-primary sm:text-xs">Participant workspace</p><p className="mt-0.5 hidden truncate text-sm text-muted-foreground sm:block">Keep your race-day plans and tickets together</p></div>
            </div>
            <div className="flex shrink-0 items-center gap-2 sm:gap-3">
              <Button asChild variant="ghost" size="sm" className="hidden gap-2 text-muted-foreground sm:flex"><Link to="/"><ExternalLink className="h-4 w-4" /> Public site</Link></Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild><Button variant="ghost" aria-label="Open account menu" className="h-11 min-w-11 gap-2 px-2"><Avatar className="h-8 w-8"><AvatarFallback className="bg-primary text-xs text-primary-foreground">{initials}</AvatarFallback></Avatar><span className="hidden max-w-40 truncate text-sm font-medium md:inline">{user?.name ?? "Participant"}</span></Button></DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-56">
                  <div className="px-2 py-1.5"><p className="text-sm font-medium">{user?.name ?? "Participant"}</p><p className="text-xs text-muted-foreground">{user?.email ?? ""}</p></div>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onClick={() => navigate("/dashboard")}><LayoutDashboard className="mr-2 h-4 w-4" />My dashboard</DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onClick={() => void handleLogout()} className="text-destructive"><LogOut className="mr-2 h-4 w-4" />Log out</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
              <div className="border-l border-border pl-1"><ThemeToggle /></div>
            </div>
          </header>
          <main className="ui-reveal min-w-0 flex-1" data-reveal>{children}</main>
        </div>
      </div>
    </div>
  );
}
