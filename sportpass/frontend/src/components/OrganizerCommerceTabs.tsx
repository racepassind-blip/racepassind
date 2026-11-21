import { Coins, CreditCard, ShoppingBag, Trophy } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";

export function OrganizerCommerceTabs() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const requestedScope = params.get("scope");
  const merchandise = requestedScope === "merchandise";
  const creditPage = location.pathname === "/organizer/credits";
  const scope = merchandise ? "merchandise" : "events";
  const destination = (nextScope: "events" | "merchandise", section: "credits" | "payments" = creditPage ? "credits" : "payments") => `/organizer/${section}?scope=${nextScope}`;
  return <nav aria-label="Finance navigation" className="mt-2 flex flex-col gap-2 border-b pb-2 sm:mt-4 sm:flex-row sm:items-center sm:justify-between sm:gap-4 sm:pb-3">
    <div className="flex min-w-0 items-center gap-2 sm:gap-3">
      <div className="inline-flex min-w-0 rounded-md border bg-card p-0.5">
        <Button asChild size="sm" variant={!merchandise ? "secondary" : "ghost"} className="gap-2 shadow-none"><Link to={destination("events")} aria-current={!merchandise ? "page" : undefined}><Trophy className="h-4 w-4" />Events</Link></Button>
        <Button asChild size="sm" variant={merchandise ? "secondary" : "ghost"} className="gap-2 shadow-none"><Link to={destination("merchandise")} aria-current={merchandise ? "page" : undefined}><ShoppingBag className="h-4 w-4" />Merchandise</Link></Button>
      </div>
    </div>
    <div className="grid max-w-full grid-cols-2 items-center gap-1 sm:flex sm:gap-1">
      <Button asChild size="sm" variant="ghost" className={`min-w-0 gap-2 whitespace-normal border-b-2 rounded-b-none ${creditPage ? "border-primary text-foreground" : "border-transparent text-muted-foreground"}`}><Link className="min-w-0 text-center" to={destination(scope, "credits")} aria-current={creditPage ? "page" : undefined}><Coins className="h-4 w-4 shrink-0" />SportPass Credits</Link></Button>
      <Button asChild size="sm" variant="ghost" className={`min-w-0 gap-2 whitespace-normal border-b-2 rounded-b-none ${!creditPage ? "border-primary text-foreground" : "border-transparent text-muted-foreground"}`}><Link aria-label="Payments & Settlements" className="min-w-0 text-center" to={destination(scope, "payments")} aria-current={!creditPage ? "page" : undefined}><CreditCard className="h-4 w-4 shrink-0" /><span className="sm:hidden">Payments</span><span className="hidden sm:inline">Payments &amp; Settlements</span></Link></Button>
    </div>
  </nav>;
}
