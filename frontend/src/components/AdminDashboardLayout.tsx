import type { ComponentType, ReactNode } from "react";
import { useContext } from "react";
import { EmbeddedAdminPage } from "@/components/AdminPaymentContext";
import { ArchiveRestore, Building2, CalendarDays, ChevronRight, CreditCard, ExternalLink, LayoutDashboard, LockOpen, LogOut, ShieldAlert, ShieldCheck, UserPlus } from "lucide-react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useAuth } from "@/contexts/AuthContext";
import { MobileNavDrawer } from "@/components/MobileNavDrawer";
import { cn } from "@/lib/utils";

type AdminDashboardLayoutProps = { children: ReactNode };
type NavItem = { label: string; to: string; icon: ComponentType<{ className?: string }> };
type NavGroup = { label: string; items: NavItem[] };

const navGroups: NavGroup[] = [
  { label: "Overview", items: [{ label: "Dashboard", to: "/admin", icon: LayoutDashboard }] },
  {
    label: "Communication",
    items: [
      { label: "Communication settings", to: "/admin/communication", icon: ShieldCheck },
      { label: "Privacy requests", to: "/admin/privacy-requests", icon: ShieldAlert },
    ],
  },
  {
    label: "Organizer management",
    items: [
      { label: "Organizers", to: "/admin/organizers", icon: Building2 },
    ],
  },
  {
    label: "Race operations",
    items: [
      { label: "Events & registrations", to: "/organizer", icon: CalendarDays },
      { label: "Free event email access", to: "/admin/event-features", icon: LockOpen },
      { label: "Event recovery", to: "/admin/events", icon: ArchiveRestore },
      { label: "Payments", to: "/admin/payments", icon: CreditCard },
    ],
  },
];

function isActivePath(pathname: string, to: string) {
  if (to === "/admin/payments" && ["/admin/credits", "/admin/cashfree", "/admin/refunds", "/admin/settlements", "/admin/organizer-pricing"].includes(pathname)) return true;
  return to === "/admin" ? pathname === to : pathname === to || pathname.startsWith(`${to}/`);
}

function AdminSidebarContent() {
  const location = useLocation();
  return (
    <div className="flex h-full flex-col p-4 lg:sticky lg:top-0 lg:h-screen">
      <Link to="/admin" className="mb-7 flex items-center rounded-xl px-3 py-2 transition-colors hover:bg-white/10">
        <span><span className="block text-sm font-black tracking-tight">SportPass <span className="text-primary">India</span></span><span className="mt-0.5 block text-xs text-slate-400">Admin workspace</span></span>
      </Link>
      <nav className="space-y-6">
        {navGroups.map((group) => (
          <div key={group.label}>
            <p className="mb-2 px-3 text-[10px] font-bold uppercase tracking-[0.18em] text-slate-500">{group.label}</p>
            <div className="space-y-1">
              {group.items.map((item) => {
                const active = isActivePath(location.pathname, item.to);
                return (
                  <Link
                    key={item.to}
                    to={item.to}
                    className={cn(
                      "flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-colors",
                      active ? "bg-primary text-primary-foreground shadow-sm" : "text-slate-300 hover:bg-white/10 hover:text-white",
                    )}
                  >
                    <item.icon className="h-4 w-4" />
                    <span>{item.label}</span>
                    {active && <ChevronRight className="ml-auto hidden h-4 w-4 lg:block" />}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>
      <div className="mt-auto hidden border-t border-white/10 px-3 pt-5 text-xs leading-5 text-slate-500 lg:block">
        Review growth, unblock organizers, and keep every race moving.
      </div>
    </div>
  );
}

export function AdminDashboardLayout({ children }: AdminDashboardLayoutProps) {
  const embedded = useContext(EmbeddedAdminPage);
  const location = useLocation();
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const initials = user?.name?.split(" ").map((part) => part[0]).join("").toUpperCase() ?? "AD";
  if (embedded) return <>{children}</>;

  const handleLogout = async () => {
    await logout().catch(() => undefined);
    navigate("/");
  };

  return (
    <div className="min-h-screen bg-muted/30">
      <div className="flex min-h-screen flex-col lg:flex-row">
        <aside className="hidden shrink-0 bg-slate-950 text-slate-100 lg:block lg:w-72">
          <AdminSidebarContent />
        </aside>
        <div className="flex min-w-0 flex-1 flex-col">
          <header className="sticky top-0 z-40 flex h-16 items-center justify-between gap-2 border-b bg-card/95 px-4 backdrop-blur sm:px-6 lg:px-8">
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <MobileNavDrawer title="Admin menu"><AdminSidebarContent /></MobileNavDrawer>
              <div className="min-w-0"><p className="truncate text-xs font-bold uppercase tracking-[0.12em] text-primary">Admin control center</p><p className="mt-0.5 hidden truncate text-sm text-muted-foreground sm:block">Operate the marketplace and support organizers</p></div>
            </div>
            <div className="flex shrink-0 items-center gap-2 sm:gap-3">
              <Button asChild variant="ghost" size="sm" className="hidden gap-2 text-muted-foreground sm:flex"><Link to="/"><ExternalLink className="h-4 w-4" /> Public site</Link></Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild><Button variant="ghost" aria-label="Open account menu" className="h-11 min-w-11 gap-2 px-2"><Avatar className="h-8 w-8"><AvatarFallback className="bg-primary text-xs text-primary-foreground">{initials}</AvatarFallback></Avatar><span className="hidden max-w-40 truncate text-sm font-medium md:inline">{user?.name ?? "Administrator"}</span></Button></DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-56">
                  <div className="px-2 py-1.5"><p className="text-sm font-medium">{user?.name ?? "Administrator"}</p><p className="text-xs text-muted-foreground">{user?.email ?? ""}</p></div>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onClick={() => navigate("/admin")}><ShieldCheck className="mr-2 h-4 w-4" />Admin dashboard</DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onClick={() => void handleLogout()} className="text-destructive"><LogOut className="mr-2 h-4 w-4" />Log out</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </header>
          <main className="min-w-0 flex-1">{children}</main>
        </div>
      </div>
    </div>
  );
}
