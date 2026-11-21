import { CalendarDays, ChevronRight, ClipboardList, History, UserCircle } from "lucide-react";
import { Link, useLocation } from "react-router-dom";

import { cn } from "@/lib/utils";

const items = [
  { title: "My Tickets", url: "/dashboard", icon: ClipboardList },
  { title: "My Registrations", url: "/dashboard/registrations", icon: ClipboardList },
  { title: "Upcoming Events", url: "/dashboard/upcoming", icon: CalendarDays },
  { title: "Past Events", url: "/dashboard/past", icon: History },
  { title: "Profile", url: "/dashboard/profile", icon: UserCircle },
];

/** Sidebar contents, shared by the persistent desktop sidebar and the mobile drawer. */
export function DashboardSidebarContent() {
  const location = useLocation();

  return (
    <div className="workspace-sidebar flex h-full flex-col p-4 lg:sticky lg:top-0 lg:h-screen">
      <Link to="/dashboard" className="mb-7 flex items-center rounded-md px-3 py-2 transition-colors hover:bg-muted">
        <span><span className="brand-lockup block text-xl font-extrabold leading-tight tracking-tight">SportPass <span className="text-primary">India</span></span><span className="mt-1 block text-xs font-medium text-muted-foreground">Participant workspace</span></span>
      </Link>

      <nav className="space-y-1" aria-label="Participant dashboard">
        <p className="mb-2 px-3 text-xs font-semibold text-muted-foreground">My race day</p>
        {items.map((item) => {
          const active = item.url === "/dashboard" ? location.pathname === item.url : location.pathname === item.url || location.pathname.startsWith(`${item.url}/`);
          return (
            <Link
              key={item.url}
              to={item.url}
              className={cn(
                "flex items-center gap-3 rounded-md px-3 py-2.5 text-sm font-medium transition-colors",
                active ? "bg-primary text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              <item.icon className="h-4 w-4" />
              <span>{item.title}</span>
              {active && <ChevronRight className="ml-auto h-4 w-4" />}
            </Link>
          );
        })}
      </nav>

      <div className="mt-auto hidden border-t border-border px-3 pt-5 text-xs leading-5 text-muted-foreground lg:block">
        Keep your tickets, registrations, and race-day details ready in one place.
      </div>
    </div>
  );
}

export function DashboardSidebar() {
  return (
    <aside className="hidden shrink-0 border-r border-transparent sportpass-navy text-foreground lg:block lg:w-64">
      <DashboardSidebarContent />
    </aside>
  );
}
