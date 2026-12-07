import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Archive, ArrowUpRight, Calendar, CalendarDays, ChevronLeft, ChevronRight, ClipboardList, CreditCard, LayoutDashboard, MapPin, Package, Plus, Search, Shield, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { OrganizerDashboardLayout } from "@/components/OrganizerDashboardLayout";
import { WorkspacePageHeader } from "@/components/WorkspacePageHeader";
import OrganizerSetup from "@/pages/OrganizerSetup";
import { OrganizerWorkspaceTabs } from "@/components/OrganizerWorkspaceTabs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/contexts/AuthContext";
import { apiRequest } from "@/lib/api";
import { useOrganizerEvents } from "@/hooks/useEvents";

type OrganizerOrganization = {
  id: string;
  onboardingStatus: "pending" | "completed";
};

type EventFilter = "all" | "upcoming" | "past" | "published" | "draft";

const eventFilters: Array<{ value: EventFilter; label: string }> = [
  { value: "all", label: "All events" },
  { value: "upcoming", label: "Upcoming" },
  { value: "past", label: "Past" },
  { value: "published", label: "Published" },
  { value: "draft", label: "Drafts" },
];

function formatEventDate(value: string) {
  const date = new Date(`${value}T00:00:00`);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

function formatEventDateRange(start: string, end?: string | null) {
  return end && end !== start ? `${formatEventDate(start)} – ${formatEventDate(end)}` : formatEventDate(start);
}

const OrganizerDashboard = () => {
  const navigate = useNavigate();
  const { user } = useAuth();
  const { data: events = [], isLoading, isError, refetch } = useOrganizerEvents(user?.role);
  const queryClient = useQueryClient();
  const [updatingEventId, setUpdatingEventId] = useState<string | null>(null);
  const [eventSearch, setEventSearch] = useState("");
  const [eventFilter, setEventFilter] = useState<EventFilter>("all");
  const [eventPage, setEventPage] = useState(1);
  const [searchParams, setSearchParams] = useSearchParams();
  const [organizationTabOpen, setOrganizationTabOpen] = useState(searchParams.get("tab") === "organization");
  const activeEvents = events.filter((event) => !event.isArchived);
  const now = Date.now();
  const eventEndTime = (event: (typeof events)[number]) => new Date(`${event.eventEndDate || event.eventDate}T23:59:59`).getTime();

  useEffect(() => {
    if (searchParams.get("tab") === "organization") {
      setOrganizationTabOpen(true);
      // Clear the tab param after opening the workspace, while preserving the hash.
      const next = new URLSearchParams(searchParams);
      next.delete("tab");
      setSearchParams(next, { replace: true });
      if (window.location.hash === "#paid-verification") {
        window.setTimeout(() => document.getElementById("paid-verification")?.scrollIntoView({ behavior: "smooth", block: "start" }), 250);
      }
    }
  }, [searchParams, setSearchParams]);

  const updateArchiveState = async (event: (typeof events)[number]) => {
    const message = `Archive ${event.name}? It will be hidden from participants and new registrations will stop. Existing registrations, payments, tickets, audit records, and media will be preserved.`;
    if (!window.confirm(message)) return;
    setUpdatingEventId(event.id);
    try {
      await apiRequest(`/organizer/events/${event.id}/archive`, { method: "POST", body: "{}" });
      await queryClient.invalidateQueries({ queryKey: ["organizer-events"] });
      await queryClient.invalidateQueries({ queryKey: ["organizer-event-dashboard", event.id] });
      toast.success("Event archived successfully.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not archive event.");
    } finally {
      setUpdatingEventId(null);
    }
  };

  const { data: organizations = [], isLoading: organizationsLoading, isError: organizationsError } = useQuery({
    queryKey: ["organizer-organizations"],
    queryFn: () => apiRequest<OrganizerOrganization[]>("/organizer/organizations"),
    enabled: user?.role === "organizer",
  });
  const { data: creditAccounts = [] } = useQuery({
    queryKey: ["organizer-credit-accounts"],
    queryFn: async () => (await apiRequest<{ accounts: Array<{ organizationId: string; balancePaise: number }> }>("/organizer/credits")).accounts,
    enabled: user?.role === "organizer" || user?.role === "admin",
    staleTime: 30_000,
  });
  const { data: paidVerification, isSuccess: paidVerificationLoaded } = useQuery({
    queryKey: ["organizer-paid-verification", organizations[0]?.id],
    queryFn: () => apiRequest<{ paidVerificationStatus: "NOT_SUBMITTED" | "UNDER_REVIEW" | "VERIFIED" | "REJECTED" | "SUSPENDED" }>(`/organizer/organizations/${organizations[0].id}/paid-verification`),
    enabled: user?.role === "organizer" && Boolean(organizations[0]?.id),
  });
  const onboardingPending = user?.role === "organizer" && !organizationsLoading && !organizationsError && organizations.length > 0 && organizations[0].onboardingStatus !== "completed";
  const availableCredits = creditAccounts.reduce((sum, account) => sum + account.balancePaise, 0) / 100;
  const totalRevenuePaise = activeEvents.reduce((sum, event) => sum + event.categories.flatMap((category) => category.tickets).reduce((ticketSum, ticket) => ticketSum + ticket.quantitySold * ticket.pricePaise, 0), 0);
  const totalParticipants = activeEvents.reduce((sum, event) => sum + event.participants, 0);
  const totalInventory = activeEvents.reduce((sum, event) => sum + event.categories.flatMap((category) => category.tickets).reduce((ticketSum, ticket) => ticketSum + ticket.quantityTotal, 0), 0);
  const totalSold = activeEvents.reduce((sum, event) => sum + event.categories.flatMap((category) => category.tickets).reduce((ticketSum, ticket) => ticketSum + ticket.quantitySold, 0), 0);
  const averageFillRate = totalInventory > 0 ? Math.round((totalSold / totalInventory) * 100) : 0;
  const normalizedSearch = eventSearch.trim().toLowerCase();
  const filteredEvents = activeEvents.filter((event) => {
    const matchesSearch = !normalizedSearch || [event.name, event.sport, event.location.name, event.location.city, event.location.state].filter(Boolean).some((value) => value!.toLowerCase().includes(normalizedSearch));
    const eventTime = eventEndTime(event);
    const matchesFilter = eventFilter === "all"
      || (eventFilter === "upcoming" && eventTime >= now)
      || (eventFilter === "past" && eventTime < now)
      || (eventFilter === "published" && event.status === "published")
      || (eventFilter === "draft" && event.status !== "published");
    return matchesSearch && matchesFilter;
  }).sort((left, right) => {
    const leftTime = new Date(left.eventDate).getTime();
    const rightTime = new Date(right.eventDate).getTime();
    if (!Number.isFinite(leftTime)) return 1;
    if (!Number.isFinite(rightTime)) return -1;
    if (eventFilter === "upcoming") return leftTime - rightTime;
    return rightTime - leftTime;
  });
  const eventPageSize = 12;
  const eventPageCount = Math.max(1, Math.ceil(filteredEvents.length / eventPageSize));
  const visibleEvents = filteredEvents.slice((eventPage - 1) * eventPageSize, eventPage * eventPageSize);
  const publishedCount = activeEvents.filter((event) => event.status === "published").length;
  const draftCount = activeEvents.filter((event) => event.status !== "published").length;
  const upcomingCount = activeEvents.filter((event) => eventEndTime(event) >= now).length;
  const pastCount = activeEvents.filter((event) => eventEndTime(event) < now).length;
  const activeEventCount = activeEvents.filter((event) => event.status === "published" && eventEndTime(event) >= now).length;
  const workspaceSummary = activeEventCount > 0
    ? `${activeEventCount} published ${activeEventCount === 1 ? "event is" : "events are"} currently active. Keep registrations, participants, and race-day tasks on track.`
    : pastCount > 0
      ? "Your previous events are safely stored below. Create the next one when you are ready."
      : "Create your first event, then manage registrations and race-day operations from one place.";
  const overviewMetrics = [
    { label: "Active events", value: activeEventCount.toLocaleString(), detail: `${upcomingCount} upcoming · ${pastCount} past`, icon: CalendarDays },
    { label: "Participants", value: totalParticipants.toLocaleString(), detail: "Across active events", icon: Users },
    { label: "Ticket value", value: `₹${(totalRevenuePaise / 100).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`, detail: "Gross ticket value", icon: CreditCard },
    { label: "Capacity filled", value: `${averageFillRate}%`, detail: `${totalSold.toLocaleString()} of ${totalInventory.toLocaleString()} sold`, icon: Activity },
  ];

  return (
    <OrganizerDashboardLayout showNavigation={false}>
      <div className="mx-auto max-w-7xl space-y-5 px-3 py-4 sm:space-y-6 sm:px-6 sm:py-8 lg:px-8 lg:py-9">
        <OrganizerWorkspaceTabs organizationEmbedded={organizationTabOpen} onOrganizationSelect={() => setOrganizationTabOpen(true)} onEventsSelect={() => setOrganizationTabOpen(false)} />
        {organizationTabOpen ? <OrganizerSetup embedded /> : <>
        {onboardingPending && (
          <section className="flex flex-col gap-4 rounded-lg border border-amber-200 bg-amber-50 p-4 text-amber-950 sm:flex-row sm:items-center sm:justify-between dark:border-amber-900/50 dark:bg-amber-950/20 dark:text-amber-100">
            <div><p className="font-semibold">Organizer onboarding is pending</p><p className="mt-1 text-sm text-amber-900/75 dark:text-amber-100/75">Add your organization type, primary city, and state before creating your first event.</p></div>
            <Button variant="outline" className="w-fit shrink-0 border-amber-300 bg-white text-amber-950 hover:bg-amber-100 dark:border-amber-800 dark:bg-transparent dark:text-amber-100 dark:hover:bg-amber-950/40" onClick={() => navigate("/organizer/setup")}>Complete onboarding</Button>
          </section>
        )}
        {user?.role === "organizer" && paidVerificationLoaded && paidVerification && paidVerification.paidVerificationStatus !== "VERIFIED" && (
          <section className="flex flex-col gap-4 rounded-lg border border-orange-200 bg-orange-50 p-4 text-orange-950 sm:flex-row sm:items-center sm:justify-between dark:border-orange-900/50 dark:bg-orange-950/20 dark:text-orange-100">
            <div className="flex items-start gap-3"><div className="mt-0.5 rounded-lg bg-orange-100 p-2 text-orange-700 dark:bg-orange-900/40 dark:text-orange-200"><CreditCard className="h-5 w-5" /></div><div><p className="font-semibold">{paidVerification?.paidVerificationStatus === "UNDER_REVIEW" ? "Payment verification under review" : paidVerification?.paidVerificationStatus === "REJECTED" ? "Payment verification needs changes" : paidVerification?.paidVerificationStatus === "SUSPENDED" ? "Payment verification suspended" : "Complete payment verification"}</p><p className="mt-1 text-sm leading-5 text-orange-900/75 dark:text-orange-100/75">{paidVerification?.paidVerificationStatus === "UNDER_REVIEW" ? "Your details were submitted and are now with SportPass for approval." : paidVerification?.paidVerificationStatus === "REJECTED" ? "Review the admin feedback and resubmit your details before collecting paid registrations." : paidVerification?.paidVerificationStatus === "SUSPENDED" ? "Review the suspension reason and update your details." : "Your account is approved. Submit your PAN, billing details, and supporting documents before collecting paid registrations."}</p></div></div>
            <Button variant="outline" className="w-full shrink-0 border-orange-300 bg-white text-orange-950 hover:bg-orange-100 sm:w-fit dark:border-orange-800 dark:bg-transparent dark:text-orange-100 dark:hover:bg-orange-950/40" onClick={() => navigate("/organizer?tab=organization#paid-verification")}>{paidVerification?.paidVerificationStatus === "UNDER_REVIEW" ? "View status" : paidVerification?.paidVerificationStatus === "NOT_SUBMITTED" ? "Start verification" : "Review details"} <ArrowUpRight className="ml-2 h-4 w-4" /></Button>
          </section>
        )}
        {user?.role === "admin" && (
          <section className="flex flex-col gap-4 rounded-lg border border-blue-300 bg-blue-50 p-4 text-blue-950 sm:flex-row sm:items-center sm:justify-between dark:border-blue-900/60 dark:bg-blue-950/20 dark:text-blue-100">
            <div><p className="font-semibold">Admin console access</p><p className="mt-1 text-sm text-blue-900/75 dark:text-blue-100/75">Switch to the admin workspace to manage organizers, Credits, and platform operations.</p></div>
            <Button className="w-fit shrink-0 gap-2 bg-blue-600 text-white hover:bg-blue-700 hover:text-white dark:bg-blue-600 dark:text-white dark:hover:bg-blue-500 dark:hover:text-white" onClick={() => navigate("/admin")}>
              <Shield className="h-4 w-4" /> Admin Console
            </Button>
          </section>
        )}
        <section className="space-y-5" aria-labelledby="organizer-home-heading">
          <WorkspacePageHeader
            eyebrow={user?.role === "admin" ? "Admin event operations" : "Organizer workspace"}
            title={user?.role === "admin" ? "All organizer events" : "Your events"}
            description={user?.role === "admin" ? "Review and operate events across the platform." : workspaceSummary}
            className="border-primary/20 bg-gradient-to-br from-primary/[0.08] via-card to-card"
            actions={<div className="grid grid-cols-2 gap-2 sm:flex sm:shrink-0">
              <Button className="gap-2" onClick={() => navigate("/organizer/events/new")}><Plus className="h-4 w-4" />Create event</Button>
              <Button variant="outline" className="gap-2" onClick={() => navigate("/organizer/registrations?status=all")}><ClipboardList className="h-4 w-4" />Registrations</Button>
            </div>}
          />

          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {overviewMetrics.map(({ label, value, detail, icon: Icon }) => (
              <div key={label} className="rounded-2xl border border-border/70 bg-card p-4 shadow-sm transition-shadow hover:shadow-md sm:p-5">
                <div className="flex items-start justify-between gap-3">
                  <p className="text-sm font-semibold text-muted-foreground">{label}</p>
                  <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary/10 text-primary"><Icon className="h-4 w-4" /></span>
                </div>
                <p className="mt-4 text-3xl font-black tracking-tight tabular-nums">{value}</p>
                <p className="mt-1 text-xs text-muted-foreground">{detail}</p>
              </div>
            ))}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            {user?.role === "organizer" && <button type="button" onClick={() => navigate("/organizer/credits")} className="group flex items-center justify-between gap-3 rounded-2xl border border-primary/20 bg-primary/[0.06] p-4 text-left shadow-sm transition-colors hover:bg-primary/10"><span className="flex items-center gap-3"><span className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary/10 text-primary"><CreditCard className="h-4 w-4" /></span><span><span className="block text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">Available credits</span><span className="mt-1 block text-lg font-black tabular-nums">{availableCredits.toLocaleString("en-IN", { maximumFractionDigits: 2 })}</span></span></span><ArrowUpRight className="h-4 w-4 text-muted-foreground transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" /></button>}
            {user?.role === "admin" ? <button type="button" onClick={() => navigate("/admin")} className="group flex items-center justify-between gap-3 rounded-2xl border bg-card p-4 text-left shadow-sm transition-colors hover:border-primary/30 hover:bg-muted/30"><span className="flex items-center gap-3"><span className="flex h-9 w-9 items-center justify-center rounded-xl bg-muted text-foreground"><Shield className="h-4 w-4" /></span><span><span className="block text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">Workspace</span><span className="mt-1 block text-lg font-black">Admin console</span></span></span><ArrowUpRight className="h-4 w-4 text-muted-foreground transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" /></button> : <button type="button" onClick={() => navigate("/organizer/products")} className="group flex items-center justify-between gap-3 rounded-2xl border bg-card p-4 text-left shadow-sm transition-colors hover:border-primary/30 hover:bg-muted/30"><span className="flex items-center gap-3"><span className="flex h-9 w-9 items-center justify-center rounded-xl bg-muted text-foreground"><Package className="h-4 w-4" /></span><span><span className="block text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">Explore</span><span className="mt-1 block text-lg font-black">Products</span></span></span><ArrowUpRight className="h-4 w-4 text-muted-foreground transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" /></button>}
          </div>
        </section>

        <section className="overflow-hidden rounded-2xl border bg-card shadow-sm">
          <div className="border-b bg-gradient-to-b from-muted/30 to-card p-3 sm:p-6">
            <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
              <div><div className="flex items-center gap-2"><CalendarDays className="h-5 w-5 text-primary" /><h2 className="text-xl font-black tracking-tight">Your events</h2><Badge variant="secondary">{filteredEvents.length}</Badge></div><p className="mt-1 hidden text-sm text-muted-foreground sm:block">All events are shown by default. Filter by upcoming, past, published, or draft when needed.</p></div>
              <p className="text-sm font-medium text-muted-foreground">{upcomingCount} upcoming · {pastCount} past</p>
            </div>
            <div className="mt-5 flex flex-col gap-3 rounded-xl border bg-background/70 p-2 lg:flex-row lg:items-center lg:justify-between">
              <div className="relative w-full lg:max-w-sm"><Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><input aria-label="Search events" value={eventSearch} onChange={(event) => { setEventSearch(event.target.value); setEventPage(1); }} placeholder="Search events, sports, or locations" className="h-10 w-full rounded-lg border border-input bg-background pl-9 pr-3 text-sm outline-none transition-colors placeholder:text-muted-foreground focus:border-primary focus:ring-2 focus:ring-primary/20" /></div>
              <div className="flex gap-1 overflow-x-auto" role="tablist" aria-label="Filter events">
                {eventFilters.map((filter) => { const count = filter.value === "all" ? activeEvents.length : filter.value === "upcoming" ? upcomingCount : filter.value === "past" ? pastCount : filter.value === "published" ? publishedCount : draftCount; return <button key={filter.value} type="button" role="tab" aria-selected={eventFilter === filter.value} onClick={() => { setEventFilter(filter.value); setEventPage(1); }} className={`whitespace-nowrap border-b-2 px-3 py-2 text-sm font-semibold transition-colors ${eventFilter === filter.value ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground"}`}>{filter.label}<span className="ml-1.5 text-xs text-muted-foreground">{count}</span></button>; })}
              </div>
            </div>
          </div>

          {isLoading ? (
            <div className="grid gap-4 p-4 sm:p-5 xl:grid-cols-2">{[0, 1].map((item) => <div key={item} className="rounded-lg border p-4"><div className="h-36 rounded-lg bg-muted" /><div className="mt-4 h-5 w-2/3 rounded bg-muted" /><div className="mt-2 h-4 w-1/2 rounded bg-muted" /><div className="mt-6 h-2 rounded bg-muted" /></div>)}</div>
          ) : isError ? (
            <div className="p-12 text-center"><p className="font-semibold">Could not load your events</p><p className="mt-1 text-sm text-muted-foreground">Check your connection and try again.</p><Button variant="outline" className="mt-4" onClick={() => void refetch()}>Try again</Button></div>
          ) : activeEvents.length === 0 ? (
            <div className="p-12 text-center"><div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-primary/10 text-primary"><CalendarDays className="h-6 w-6" /></div><p className="mt-4 font-semibold">No events yet</p><p className="mx-auto mt-1 max-w-md text-sm text-muted-foreground">Create your first event to start building its organizer console.</p><Button className="mt-5 gap-2" onClick={() => navigate("/organizer/events/new")}><Plus className="h-4 w-4" /> Create event</Button></div>
          ) : filteredEvents.length === 0 ? (
            <div className="p-12 text-center"><Search className="mx-auto h-8 w-8 text-muted-foreground" /><p className="mt-4 font-semibold">No matching events</p><p className="mt-1 text-sm text-muted-foreground">Try a different search or filter.</p><Button variant="ghost" className="mt-3" onClick={() => { setEventSearch(""); setEventFilter("all"); }}>Clear filters</Button></div>
          ) : (
            <div className="grid gap-3 p-3 sm:gap-4 sm:p-5 xl:grid-cols-2">
              {visibleEvents.map((event) => {
                const fill = event.maxParticipants > 0 ? Math.min(100, Math.round((event.participants / event.maxParticipants) * 100)) : 0;
                const location = event.location.name ?? "Location pending";
                const cityState = [event.location.city, event.location.state].filter(Boolean).join(", ");
                const isPast = eventEndTime(event) < now;
                return <article key={event.id} className="group overflow-hidden rounded-xl border bg-background shadow-sm transition-shadow hover:shadow-md">
                  <div className="p-3 sm:hidden">
                    <div className="flex items-start gap-3">
                      <img src={event.bannerUrl ?? "/placeholder.svg"} alt="" className="h-16 w-16 shrink-0 rounded-lg bg-muted object-cover" onError={(image) => { image.currentTarget.onerror = null; image.currentTarget.src = "/placeholder.svg"; }} />
                      <div className="min-w-0 flex-1"><h3 className="break-words text-sm font-bold leading-5">{event.name}</h3><p className="mt-1 text-xs text-muted-foreground">{formatEventDateRange(event.eventDate, event.eventEndDate)}</p><p className="mt-1 text-xs text-muted-foreground">{event.status !== "published" ? "Draft" : isPast ? "Completed" : "Upcoming"} · {event.participants.toLocaleString()} participants</p></div>
                    </div>
                    <div className="mt-3 flex items-center gap-2 border-t pt-3">
                      <Button variant="outline" className="min-w-0 flex-1 px-2 text-xs" onClick={() => navigate(`/organizer/registrations?event_id=${event.id}&status=all`)}>Registrations</Button>
                      <Button className="min-w-0 flex-1 gap-1 px-2 text-xs" onClick={() => navigate(`/organizer/events/${event.id}`)}>Manage<ArrowUpRight className="h-3.5 w-3.5" /></Button>
                      <Button size="icon" variant="ghost" className="shrink-0 text-muted-foreground" onClick={() => void updateArchiveState(event)} disabled={updatingEventId === event.id} aria-label={`Archive ${event.name}`}><Archive className="h-4 w-4" /></Button>
                    </div>
                  </div>
                  <div className="hidden sm:block">
                  <div className="relative h-36 overflow-hidden bg-muted sm:h-40"><img src={event.bannerUrl ?? "/placeholder.svg"} alt={event.name} className="h-full w-full object-cover" onError={(image) => { image.currentTarget.onerror = null; image.currentTarget.src = "/placeholder.svg"; }} /><div className="absolute inset-0 bg-black/25" /><div className="absolute inset-x-3 bottom-3 flex items-center justify-between gap-2"><Badge className="capitalize border-white/20 bg-black/60 text-white hover:bg-black/60">{event.sport.replaceAll("_", " ")}</Badge><Badge variant={event.status === "published" ? "default" : "secondary"}>{event.status === "published" ? "Published" : "Draft"}</Badge></div></div>
                  <div className="p-4 sm:p-5">
                    <div className="min-w-0">
                      <div className="flex items-start justify-between gap-3"><h3 className="truncate text-lg font-black tracking-tight">{event.name}</h3><span className={`shrink-0 text-xs font-semibold ${isPast ? "text-muted-foreground" : "text-emerald-700 dark:text-emerald-400"}`}>{isPast ? "Completed" : "Upcoming"}</span></div>
                      <div className="mt-2 space-y-1 text-sm text-muted-foreground"><p className="flex items-center gap-2"><Calendar className="h-3.5 w-3.5 shrink-0 text-primary" />{formatEventDateRange(event.eventDate, event.eventEndDate)}</p><p className="flex items-center gap-2"><MapPin className="h-3.5 w-3.5 shrink-0 text-primary" /><span className="font-medium">{location}</span></p>{cityState && <p className="flex items-center gap-2 pl-6 text-xs text-muted-foreground"><span className="h-1 w-1 rounded-full bg-muted-foreground" />{cityState}</p>}</div>
                    </div>
                  <div className="mt-5 grid grid-cols-2 gap-3 rounded-lg bg-muted/40 p-3"><div><p className="text-lg font-black">{event.participants.toLocaleString()}</p><p className="text-xs text-muted-foreground">Participants</p></div><div><p className="text-lg font-black">{fill}%</p><p className="text-xs text-muted-foreground">Capacity filled</p><div className="mt-2 h-1.5 overflow-hidden rounded-full bg-border"><div className="h-full rounded-full bg-primary transition-[width]" style={{ width: `${fill}%` }} /></div></div></div>
                    <div className="mt-4 flex flex-wrap items-center gap-2"><Badge variant={event.registrationStatus === "open" ? "outline" : "secondary"}>{event.registrationStatus === "open" ? "Registration open" : "Registration closed"}</Badge></div>
                    <div className="mt-5 flex flex-wrap gap-2"><Button variant="outline" className="min-w-[9rem] flex-1 gap-2" onClick={() => navigate(`/organizer/registrations?event_id=${event.id}&status=all`)}><ClipboardList className="h-4 w-4" /> Registrations</Button><Button className="min-w-[9rem] flex-1 gap-2" onClick={() => navigate(`/organizer/events/${event.id}`)}><LayoutDashboard className="h-4 w-4" /> Manage <ArrowUpRight className="ml-auto h-4 w-4" /></Button><Button size="icon" variant="outline" className="shrink-0 text-destructive hover:text-destructive" onClick={() => void updateArchiveState(event)} disabled={updatingEventId === event.id} aria-label={`Archive ${event.name}`} title="Archive event"><Archive className="h-4 w-4" /></Button></div>
                  </div>
                  </div>
                </article>;
              })}
            </div>
          )}
          {filteredEvents.length > eventPageSize && <div className="flex items-center justify-between gap-3 border-t px-4 py-4 sm:px-5"><p className="text-sm text-muted-foreground">Page {eventPage} of {eventPageCount} · {filteredEvents.length} events</p><div className="flex gap-2"><Button variant="outline" size="sm" disabled={eventPage <= 1} onClick={() => setEventPage((current) => Math.max(1, current - 1))}><ChevronLeft className="mr-1 h-4 w-4" />Previous</Button><Button variant="outline" size="sm" disabled={eventPage >= eventPageCount} onClick={() => setEventPage((current) => Math.min(eventPageCount, current + 1))}>Next<ChevronRight className="ml-1 h-4 w-4" /></Button></div></div>}
        </section>
        </>}
      </div>
    </OrganizerDashboardLayout>
  );
};

export default OrganizerDashboard;
