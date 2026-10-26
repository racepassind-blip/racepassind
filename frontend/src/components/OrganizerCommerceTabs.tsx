import { ShoppingBag, Trophy } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";

export function OrganizerCommerceTabs() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const requestedScope = params.get("scope");
  const merchandise = requestedScope === "merchandise";
  const all = requestedScope === "all";
  const creditPage = location.pathname === "/organizer/credits";
  const link = (scope: "events" | "merchandise") => creditPage ? `/organizer/credits?scope=${scope}` : `/organizer/payments?scope=${scope}`;
  return <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border bg-card p-2 shadow-sm">
    <div className="flex flex-wrap items-center gap-2">
      <div className="flex gap-1 rounded-xl bg-muted/50 p-1">
        <Button asChild size="sm" variant={!merchandise && !all ? "default" : "ghost"} className="gap-2"><Link to={link("events")}><Trophy className="h-4 w-4" />Events</Link></Button>
        <Button asChild size="sm" variant={merchandise ? "default" : "ghost"} className="gap-2"><Link to={link("merchandise")}><ShoppingBag className="h-4 w-4" />Merchandise</Link></Button>
      </div>
      {creditPage && <>
        <span className="hidden text-xs font-medium text-muted-foreground sm:inline">Credit activity:</span>
        <div className="flex gap-1 rounded-xl border bg-background p-1">
          <Button asChild size="sm" variant={all ? "default" : "ghost"}><Link to="/organizer/credits?scope=all">Everything</Link></Button>
          <Button asChild size="sm" variant={!merchandise && !all ? "default" : "ghost"}><Link to="/organizer/credits?scope=events">Events</Link></Button>
          <Button asChild size="sm" variant={merchandise ? "default" : "ghost"}><Link to="/organizer/credits?scope=merchandise">Merchandise</Link></Button>
        </div>
      </>}
    </div>
    <p className="px-3 text-xs text-muted-foreground">{merchandise ? "Store sales, refunds and payouts" : all ? "Shared organization credit activity" : "Registration payments, refunds and payouts"}</p>
  </div>;
}
