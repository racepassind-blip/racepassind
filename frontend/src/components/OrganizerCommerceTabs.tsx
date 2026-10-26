import { ShoppingBag, Trophy } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";

export function OrganizerCommerceTabs() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const merchandise = params.get("scope") === "merchandise";
  const creditPage = location.pathname === "/organizer/credits";
  const link = (scope: "events" | "merchandise") => creditPage ? `/organizer/credits?scope=${scope}` : `/organizer/payments?scope=${scope}`;
  return <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border bg-card p-2 shadow-sm"><div className="flex gap-1 rounded-xl bg-muted/50 p-1"><Button asChild size="sm" variant={!merchandise ? "default" : "ghost"} className="gap-2"><Link to={link("events")}><Trophy className="h-4 w-4" />Events</Link></Button><Button asChild size="sm" variant={merchandise ? "default" : "ghost"} className="gap-2"><Link to={link("merchandise")}><ShoppingBag className="h-4 w-4" />Merchandise</Link></Button></div><p className="px-3 text-xs text-muted-foreground">{merchandise ? "Store sales, refunds and payouts" : "Registration payments, refunds and payouts"}</p></div>;
}
