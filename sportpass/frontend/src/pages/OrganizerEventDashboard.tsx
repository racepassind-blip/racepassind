import { Area, AreaChart, CartesianGrid, XAxis, YAxis } from "recharts";
import { AlertCircle, ArrowLeft, Banknote, BarChart3, CalendarDays, ClipboardList, Copy, Download, Edit3, ExternalLink, Hash, MapPin, MoreHorizontal, Package, Power, RefreshCw, RotateCcw, ScanLine, Timer, Trash2, UserPlus, Users } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Link, useNavigate, useParams } from "react-router-dom";

import { OrganizerDashboardLayout } from "@/components/OrganizerDashboardLayout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useAuth } from "@/contexts/AuthContext";
import { useOrganizerEventDashboard, useOrganizerEventOptions } from "@/hooks/useEvents";
import { apiRequest } from "@/lib/api";
import { eventSupportsTournament, getSportConfig } from "@/data/sportConfig";
import { buildResultsUrl } from "@/lib/eventCommunication";

function MobileSection({ title, children }: { title: string; children: ReactNode }) {
  const [expanded, setExpanded] = useState(false);
  const id = useId();
  return <section>
    <button type="button" aria-expanded={expanded} aria-controls={id} onClick={() => setExpanded(!expanded)} className="flex min-h-12 w-full items-center justify-between gap-3 rounded-xl border bg-card px-4 py-3 text-left text-sm font-semibold sm:hidden">
      {title}<span aria-hidden="true">{expanded ? "−" : "+"}</span>
    </button>
    <div id={id} className={`${expanded ? "block" : "hidden"} mt-2 sm:mt-0 sm:block`}>{children}</div>
  </section>;
}

function formatINR(amountPaise: number) {
  return `₹${(amountPaise / 100).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

function formatDate(value: string) {
  return new Date(`${value}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

function formatTrendDate(value: string) {
  return new Date(`${value}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

function formatDateTime(value: string) {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

function registrationBadge(status: string) {
  const variant = status === "confirmed" || status === "checked_in" ? "default" : status === "rejected" || status === "expired" ? "destructive" : "secondary";
  return <Badge variant={variant}>{status.replaceAll("_", " ")}</Badge>;
}

const chartConfig = {
  quantity: { label: "Participants", color: "hsl(var(--primary))" },
} satisfies ChartConfig;

const OrganizerEventDashboard = () => {
  const navigate = useNavigate();
  const { eventId } = useParams();
  const { user } = useAuth();
  const { data, isLoading, isError, refetch, isFetching } = useOrganizerEventDashboard(eventId);
  const { data: organizerEvents = [] } = useOrganizerEventOptions(user?.role);
  const queryClient = useQueryClient();
  const [resultsCopied, setResultsCopied] = useState(false);
  const [exportingAddons, setExportingAddons] = useState(false);

  useEffect(() => {
    if (data?.event.isArchived) navigate("/organizer", { replace: true });
  }, [data?.event.isArchived, navigate]);

  if (isLoading) {
    return <OrganizerDashboardLayout eventId={eventId}><div className="px-4 py-20 text-center text-sm text-muted-foreground sm:px-6">Loading event dashboard…</div></OrganizerDashboardLayout>;
  }

  if (isError || !data) {
    return <OrganizerDashboardLayout eventId={eventId}><div className="mx-auto max-w-4xl px-4 py-20 text-center sm:px-6"><p className="text-sm text-muted-foreground">Could not load this event dashboard.</p><Button className="mt-4" variant="outline" onClick={() => navigate("/organizer")}>Back to Events</Button></div></OrganizerDashboardLayout>;
  }

  if (!data.overview || !data.overview.visibility || !Array.isArray(data.byCategory) || !Array.isArray(data.signupTrend)) {
    return <OrganizerDashboardLayout eventId={eventId}><div className="mx-auto max-w-2xl px-4 py-20 sm:px-6"><Card><CardHeader><CardTitle>Dashboard update required</CardTitle><CardDescription>The running backend is serving an older dashboard response.</CardDescription></CardHeader><CardContent className="space-y-4"><p className="text-sm leading-6 text-muted-foreground">Restart the backend on port 8010 so this event console can load its real overview, category, and signup-trend data. No placeholder metrics are shown.</p><Button variant="outline" onClick={() => void refetch()} disabled={isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${isFetching ? "animate-spin" : ""}`} /> Retry dashboard</Button></CardContent></Card></div></OrganizerDashboardLayout>;
  }

  const { event, inventory, registrations, overview, byCategory, signupTrend, recentRegistrations, byAddon } = data;
  const exportAddonsCsv = async () => {
    setExportingAddons(true);
    try {
      const content = await apiRequest<string>(`/organizer/events/${eventId}/addons.csv`);
      const url = URL.createObjectURL(new Blob([content], { type: "text/csv;charset=utf-8" }));
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = `addons-${eventId}.csv`; anchor.click(); URL.revokeObjectURL(url);
      toast.success("Add-on CSV downloaded.");
    } catch (error) { toast.error(error instanceof Error ? error.message : "Could not export add-ons"); }
    finally { setExportingAddons(false); }
  };
  const supportsTournament = eventSupportsTournament(event.sport, event.categories);
  const sportOperations = getSportConfig(event.sport);
  const supportsRaceResults = sportOperations.result_type === "race_time";
  const supportsNumbers = sportOperations.numberEnabled;
  const operationalFeatures = event.operationalFeatures ?? { bibNumbersEnabled: false, resultsEnabled: false };
  const resultsUrl = buildResultsUrl(event.id);
  const copyResultsLink = async () => {
    try {
      await navigator.clipboard.writeText(resultsUrl);
      setResultsCopied(true);
      toast.success("Public results link copied.");
      window.setTimeout(() => setResultsCopied(false), 1800);
    } catch {
      toast.error("Could not copy automatically. Select the public results URL from the Tournament page and copy it manually.");
    }
  };
  const updateArchiveState = async () => {
    const message = `Archive ${event.name}? It will be hidden from participants and new registrations will stop. Existing registrations, payments, tickets, audit records, and media will be preserved.`;
    if (!window.confirm(message)) return;
    try {
      await apiRequest(`/organizer/events/${event.id}/archive`, { method: "POST", body: "{}" });
      await queryClient.invalidateQueries({ queryKey: ["organizer-events"] });
      await queryClient.invalidateQueries({ queryKey: ["organizer-event-dashboard", event.id] });
      toast.success("Event archived successfully.");
      navigate("/organizer");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not archive event.");
    }
  };
  const updateRegistrationStatus = async () => {
    const opening = event.registrationStatus !== "open";
    const message = opening
      ? `Open registration for ${event.name}? Participants will be able to submit new responses.`
      : `Close registration for ${event.name}? New participant responses will be stopped, but existing registrations and payments will remain unchanged.`;
    if (!window.confirm(message)) return;
    try {
      await apiRequest(`/organizer/events/${event.id}/registration-status`, {
        method: "POST",
        body: JSON.stringify({ status: opening ? "open" : "closed" }),
      });
      await queryClient.invalidateQueries({ queryKey: ["organizer-events"] });
      await queryClient.invalidateQueries({ queryKey: ["organizer-event-dashboard", event.id] });
      await refetch();
      toast.success(opening ? "Registration is now open." : "Registration is now closed. Existing records were preserved.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not update registration status.");
    }
  };
  const updateOperationalFeature = async (key: "bibNumbersEnabled" | "resultsEnabled", enabled: boolean) => {
    const next = { ...operationalFeatures, [key]: enabled };
    try {
      await apiRequest(`/organizer/events/${event.id}/operational-features`, {
        method: "PUT",
        body: JSON.stringify({ bib_numbers_enabled: next.bibNumbersEnabled, results_enabled: next.resultsEnabled }),
      });
      await queryClient.invalidateQueries({ queryKey: ["organizer-event-dashboard", event.id] });
      toast.success(enabled ? `${key === "bibNumbersEnabled" ? "Bib numbers" : "Results"} enabled` : `${key === "bibNumbersEnabled" ? "Bib numbers" : "Results"} disabled`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not update event features.");
    }
  };
  const location = event.location.name ?? ([event.location.city, event.location.state].filter(Boolean).join(", ") || "Location pending");
  const eventDate = event.eventEndDate && event.eventEndDate !== event.eventDate
    ? `${formatDate(event.eventDate)} – ${formatDate(event.eventEndDate)}`
    : formatDate(event.eventDate);
  const eventOptions = organizerEvents.filter((option) => !option.isArchived);
  const checkInRecordsRate = registrations.confirmed > 0 ? Math.round((registrations.checkedIn / registrations.confirmed) * 100) : 0;
  const salesPercent = inventory.total > 0 ? Math.round((inventory.sold / inventory.total) * 100) : 0;
  const pendingReviewCount = registrations.pendingApproval + registrations.pendingVerification;
  const awaitingPaymentCount = registrations.awaitingPayment;
  const isPastEvent = new Date(`${event.eventEndDate || event.eventDate}T23:59:59`).getTime() < Date.now();

  return (
    <OrganizerDashboardLayout eventId={event.id}>
      <div className="mx-auto max-w-[1500px] space-y-4 px-3 py-3 sm:space-y-6 sm:px-6 sm:py-6 lg:px-8 lg:py-8">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex min-w-0 items-center gap-2">
            <Button variant="ghost" className="w-fit shrink-0 gap-2 px-2 text-muted-foreground" onClick={() => navigate("/organizer")}><ArrowLeft className="h-4 w-4" /> <span className="hidden sm:inline">All events</span><span className="sm:hidden">Events</span></Button>
            <span className="truncate text-xs text-muted-foreground">/ {event.name}</span>
          </div>
          <div className="flex w-full items-center gap-2 sm:w-auto">
            <Select value={event.id} onValueChange={(value) => navigate(`/organizer/events/${value}`)}>
              <SelectTrigger className="min-w-0 flex-1 bg-background sm:w-[280px]" aria-label="Switch event"><SelectValue placeholder="Switch event" /></SelectTrigger>
              <SelectContent>{eventOptions.map((option) => <SelectItem key={option.id} value={option.id}>{option.name}</SelectItem>)}</SelectContent>
            </Select>
            <Button variant="outline" size="icon" onClick={() => void refetch()} disabled={isFetching} aria-label="Refresh dashboard" title="Refresh dashboard"><RefreshCw className={`h-4 w-4 ${isFetching ? "animate-spin" : ""}`} /></Button>
          </div>
        </div>

        <section className="overflow-hidden rounded-xl border border-primary/20 bg-gradient-to-br from-primary/[0.08] via-card to-card shadow-sm sm:rounded-2xl">
          <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_340px]">
            <div className="p-4 sm:p-7 lg:p-8">
              <div className="flex flex-wrap items-center gap-2"><Badge variant={event.status === "published" ? "default" : "secondary"} className="capitalize">{event.status}</Badge><Badge variant={event.registrationStatus === "open" ? "outline" : "secondary"}>{event.registrationStatus === "open" ? "Registration open" : "Registration closed"}</Badge><Badge variant="outline">{isPastEvent ? "Completed" : "Upcoming"}</Badge>{event.eventDate === new Date().toISOString().slice(0, 10) && <Badge variant="outline">Today</Badge>}</div>
              <h1 className="mt-3 break-words text-2xl font-black tracking-tight sm:mt-4 sm:text-4xl">{event.name}</h1>
              <p className="mt-2 hidden max-w-3xl text-sm leading-6 text-muted-foreground sm:mt-3 sm:block">{event.description || "Track registrations, ticket inventory, and event-day readiness for this event."}</p>
              <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted-foreground sm:mt-5 sm:gap-x-6 sm:gap-y-3">
                <span className="inline-flex items-center gap-2"><CalendarDays className="h-4 w-4 text-primary" />{eventDate}</span>
                <span className="inline-flex items-center gap-2"><MapPin className="h-4 w-4 text-primary" />{location}</span>
                <span className="inline-flex items-center gap-2 capitalize"><BarChart3 className="h-4 w-4 text-primary" />{event.sport.replaceAll("_", " ")}</span>
              </div>
              <div className="mt-5 grid grid-cols-2 gap-2 sm:mt-7 sm:flex sm:flex-wrap">
                <Button className="col-span-2 h-10 justify-center gap-2 sm:h-11 sm:w-auto" onClick={() => navigate(`/organizer/registrations?event_id=${event.id}&status=all`)}><ClipboardList className="h-4 w-4" /> Manage registrations</Button>
                <Button variant="outline" className="h-10 justify-center gap-2 sm:h-11 sm:w-auto" onClick={() => navigate(`/organizer/events/${event.id}/check-in`)}><ScanLine className="h-4 w-4" /> Check-in</Button>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild><Button variant="outline" className="h-11 w-full justify-center gap-2 sm:w-auto"><MoreHorizontal className="h-4 w-4" /> More actions</Button></DropdownMenuTrigger>
                  <DropdownMenuContent align="start" className="w-60">
                    <DropdownMenuItem onClick={() => navigate(`/organizer/payments?event_id=${event.id}`)}><Banknote className="mr-2 h-4 w-4" />Payments & settlements</DropdownMenuItem>
                    <DropdownMenuItem onClick={() => navigate(`/organizer/payments?event_id=${event.id}&tab=refunds`)}><RotateCcw className="mr-2 h-4 w-4" />Refunds</DropdownMenuItem>
                    {!event.isArchived && <DropdownMenuItem onClick={() => navigate(`/organizer/events/${event.id}/edit`)}><Edit3 className="mr-2 h-4 w-4" />Edit event</DropdownMenuItem>}
                    <DropdownMenuSeparator />
                    <DropdownMenuItem onClick={() => void updateRegistrationStatus()}><Power className="mr-2 h-4 w-4" />{event.registrationStatus === "open" ? "Close registration" : "Open registration"}</DropdownMenuItem>
                    <DropdownMenuItem onClick={() => navigate(`/organizer/events/${event.id}/check-in`)}><ScanLine className="mr-2 h-4 w-4" />Check-in matrix</DropdownMenuItem>
                    <DropdownMenuItem onClick={() => navigate(`/organizer/events/${event.id}/checkpoints`)}><ClipboardList className="mr-2 h-4 w-4" />Manage checkpoints</DropdownMenuItem>
                    {supportsTournament && <><DropdownMenuSeparator /><DropdownMenuItem asChild><a href={resultsUrl} target="_blank" rel="noreferrer"><ExternalLink className="mr-2 h-4 w-4" />Open public results</a></DropdownMenuItem><DropdownMenuItem onClick={() => void copyResultsLink()}><Copy className="mr-2 h-4 w-4" />{resultsCopied ? "Results link copied" : "Copy results link"}</DropdownMenuItem></>}
                    <DropdownMenuSeparator />
                    <DropdownMenuItem className="text-destructive focus:text-destructive" onClick={() => void updateArchiveState()}><Trash2 className="mr-2 h-4 w-4" />Archive event</DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            </div>
            <div className="relative hidden overflow-hidden border-t bg-muted sm:block sm:min-h-52 xl:min-h-full xl:border-l xl:border-t-0">
              <img src={event.bannerUrl ?? "/placeholder.svg"} alt="" className="absolute inset-0 h-full w-full object-cover" onError={(image) => { image.currentTarget.onerror = null; image.currentTarget.src = "/placeholder.svg"; }} />
              <div className="absolute inset-0 bg-gradient-to-t from-black/65 via-black/5 to-transparent" />
              <div className="absolute inset-x-5 bottom-5 flex items-end justify-between gap-4 text-white"><div><p className="text-xs font-semibold uppercase tracking-[0.14em] text-white/70">Confirmed participants</p><p className="mt-1 text-3xl font-black">{overview.confirmedParticipants.toLocaleString()}</p></div><Badge className="border-white/20 bg-black/45 text-white hover:bg-black/45">{salesPercent}% filled</Badge></div>
            </div>
          </div>
        </section>

        {pendingReviewCount > 0 && (
          <section className="flex flex-col gap-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-amber-950 sm:flex-row sm:items-center sm:justify-between dark:border-amber-900/50 dark:bg-amber-950/20 dark:text-amber-100">
            <div className="flex items-start gap-3"><AlertCircle className="mt-0.5 h-5 w-5 shrink-0" /><div><p className="font-semibold">{pendingReviewCount} registration {pendingReviewCount === 1 ? "needs" : "need"} review</p><p className="mt-1 text-sm text-amber-900/75 dark:text-amber-100/75">Approve registration requests or review submitted payment references.</p></div></div>
            <Button variant="outline" className="w-fit shrink-0 border-amber-300 bg-white text-amber-950 hover:bg-amber-100 dark:border-amber-800 dark:bg-transparent dark:text-amber-100" onClick={() => navigate(`/organizer/registrations?event_id=${event.id}&status=pending`)}>Review registrations</Button>
          </section>
        )}

        {awaitingPaymentCount > 0 && (
          <section className="flex flex-col gap-4 rounded-xl border border-blue-200 bg-blue-50 p-4 text-blue-950 sm:flex-row sm:items-center sm:justify-between dark:border-blue-900/50 dark:bg-blue-950/20 dark:text-blue-100">
            <div className="flex items-start gap-3"><Banknote className="mt-0.5 h-5 w-5 shrink-0" /><div><p className="font-semibold">{awaitingPaymentCount} {awaitingPaymentCount === 1 ? "registration is" : "registrations are"} awaiting payment</p><p className="mt-1 text-sm text-blue-900/75 dark:text-blue-100/75">Follow up with participants before releasing these reserved places.</p></div></div>
            <Button variant="outline" className="w-fit shrink-0 border-blue-300 bg-white text-blue-950 hover:bg-blue-100 dark:border-blue-800 dark:bg-transparent dark:text-blue-100" onClick={() => navigate(`/organizer/registrations?event_id=${event.id}&status=awaiting_payment`)}>View unpaid</Button>
          </section>
        )}

        <section className="hidden gap-3 rounded-xl border bg-card p-3 shadow-sm sm:grid sm:grid-cols-3 sm:rounded-2xl sm:p-5">
          <div><p className="text-xs font-bold uppercase tracking-[0.14em] text-muted-foreground">Next priority</p><p className="mt-1 font-semibold">{pendingReviewCount > 0 ? "Review registrations" : registrations.confirmed === 0 ? "Get your first registrations" : isPastEvent ? "Publish final results" : "Prepare event day"}</p></div>
          <div className="flex items-center gap-3"><div className="min-w-0 flex-1"><div className="flex justify-between text-xs"><span className="text-muted-foreground">Registration capacity</span><span className="font-semibold">{salesPercent}%</span></div><Progress className="mt-2" value={salesPercent} /></div></div>
          <div className="flex items-center justify-between gap-3 sm:justify-end"><span className="text-sm text-muted-foreground">{registrations.checkedIn} of {registrations.confirmed} checked in</span><Button size="sm" variant="outline" onClick={() => navigate(`/organizer/events/${event.id}/check-in`)}>Open check-in</Button></div>
        </section>

        <div className="grid grid-cols-2 gap-2 sm:gap-4 xl:grid-cols-4">
          <Card className="transition-shadow hover:shadow-md"><CardContent className="p-3 sm:p-5"><div className="flex items-start justify-between gap-1"><p className="text-xs font-medium leading-4 text-muted-foreground sm:text-sm">Registrations</p><ClipboardList className="h-4 w-4 shrink-0 text-primary sm:h-5 sm:w-5" /></div><p className="mt-2 text-2xl font-black sm:mt-3 sm:text-3xl">{overview.totalRegistrationRecords.toLocaleString()}</p><p className="mt-1 text-[11px] leading-4 text-muted-foreground sm:text-xs">{overview.signupsToday.toLocaleString()} added today</p></CardContent></Card>
          <Card className="transition-shadow hover:shadow-md"><CardContent className="p-3 sm:p-5"><div className="flex items-start justify-between gap-1"><p className="text-xs font-medium leading-4 text-muted-foreground sm:text-sm">Confirmed</p><Users className="h-4 w-4 shrink-0 text-blue-600 sm:h-5 sm:w-5" /></div><p className="mt-2 text-2xl font-black sm:mt-3 sm:text-3xl">{overview.confirmedParticipants.toLocaleString()}</p><p className="mt-1 text-[11px] leading-4 text-muted-foreground sm:text-xs">{registrations.confirmed.toLocaleString()} records</p></CardContent></Card>
          <Card className="transition-shadow hover:shadow-md"><CardContent className="p-3 sm:p-5"><div className="flex items-start justify-between gap-1"><p className="text-xs font-medium leading-4 text-muted-foreground sm:text-sm">Payments</p><BarChart3 className="h-4 w-4 shrink-0 text-emerald-600 sm:h-5 sm:w-5" /></div><p className="mt-2 text-2xl font-black sm:mt-3 sm:text-3xl">{overview.approvedAmountPaise === 0 ? "₹0" : formatINR(overview.approvedAmountPaise)}</p><p className="mt-1 text-[11px] leading-4 text-muted-foreground sm:text-xs">{overview.paymentSuccessRate}% success</p></CardContent></Card>
          <Card className="transition-shadow hover:shadow-md"><CardContent className="p-3 sm:p-5"><div className="flex items-start justify-between gap-1"><p className="text-xs font-medium leading-4 text-muted-foreground sm:text-sm">Check-in</p><ScanLine className="h-4 w-4 shrink-0 text-violet-600 sm:h-5 sm:w-5" /></div><p className="mt-2 text-2xl font-black sm:mt-3 sm:text-3xl">{overview.checkInRate}%</p><p className="mt-1 text-[11px] leading-4 text-muted-foreground sm:text-xs">{registrations.checkedIn} of {registrations.confirmed} scanned</p></CardContent></Card>
        </div>

        <MobileSection title="Categories & ticket inventory">
        <div className="grid gap-6 xl:grid-cols-[1.2fr_1fr]">
          <Card>
            <CardHeader className="flex-row items-start justify-between space-y-0"><div><CardTitle>Registrations by category</CardTitle><CardDescription>Confirmed participant quantity against each category capacity.</CardDescription></div><Users className="h-5 w-5 text-muted-foreground" /></CardHeader>
            <CardContent className="space-y-5">
              {byCategory.map((category) => {
                const progress = category.capacity > 0 ? Math.min(100, Math.round((category.confirmedQuantity / category.capacity) * 100)) : 0;
                return <div key={category.categoryId}><div className="mb-2 flex items-start justify-between gap-4"><div><p className="font-semibold">{category.categoryName}</p><p className="text-xs text-muted-foreground">{category.distance || "Distance not specified"}{category.pendingQuantity > 0 ? ` · ${category.pendingQuantity} pending` : ""}</p></div><p className="text-sm font-semibold">{category.confirmedQuantity.toLocaleString()} <span className="font-normal text-muted-foreground">/ {category.capacity > 0 ? category.capacity.toLocaleString() : "No capacity"}</span></p></div><Progress value={progress} /><p className="mt-1 text-right text-xs text-muted-foreground">{category.capacity > 0 ? `${progress}% filled` : "Capacity not configured"}</p></div>;
              })}
              {byCategory.length === 0 && <p className="py-8 text-center text-sm text-muted-foreground">No categories configured for this event.</p>}
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle>Inventory snapshot</CardTitle><CardDescription>Ticket quantities currently recorded by the event.</CardDescription></CardHeader>
          <CardContent className="space-y-5"><div><div className="mb-2 flex justify-between text-sm"><span>Tickets sold</span><span className="font-semibold">{inventory.sold.toLocaleString()} / {inventory.total.toLocaleString()}</span></div><Progress value={salesPercent} /></div><div className="grid grid-cols-3 gap-3"><div className="rounded-lg bg-muted/50 p-3"><p className="text-2xl font-black">{inventory.sold.toLocaleString()}</p><p className="text-xs text-muted-foreground">Sold</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-2xl font-black">{inventory.reserved.toLocaleString()}</p><p className="text-xs text-muted-foreground">Reserved</p></div><div className="rounded-lg bg-muted/50 p-3"><p className="text-2xl font-black">{inventory.available.toLocaleString()}</p><p className="text-xs text-muted-foreground">Available</p></div></div><div className="rounded-lg border p-3 text-sm"><div className="flex justify-between"><span className="text-muted-foreground">Confirmed records</span><span className="font-semibold">{registrations.confirmed.toLocaleString()}</span></div><div className="mt-2 flex justify-between"><span className="text-muted-foreground">Pending review</span><span className="font-semibold">{registrations.pendingApproval + registrations.awaitingPayment + registrations.pendingVerification}</span></div><div className="mt-2 flex justify-between"><span className="text-muted-foreground">Checked in</span><span className="font-semibold">{registrations.checkedIn.toLocaleString()} ({checkInRecordsRate}%)</span></div></div></CardContent>
          </Card>
        </div>

        </MobileSection>
        <MobileSection title="Sign-up trend · last 30 days">
        <Card>
          <CardHeader className="flex-row items-start justify-between space-y-0"><div><CardTitle>Sign-up trend</CardTitle><CardDescription>Participant quantity created over the last 30 days. Inactive days remain visible.</CardDescription></div><Badge variant="outline">30 days</Badge></CardHeader>
          <CardContent><ChartContainer config={chartConfig} className="h-[280px] w-full"><AreaChart data={signupTrend} margin={{ top: 10, right: 8, left: -18, bottom: 0 }}><defs><linearGradient id="signup-fill" x1="0" y1="0" x2="0" y2="1"><stop offset="5%" stopColor="var(--color-quantity)" stopOpacity={0.28} /><stop offset="95%" stopColor="var(--color-quantity)" stopOpacity={0.02} /></linearGradient></defs><CartesianGrid vertical={false} strokeDasharray="3 3" /><XAxis dataKey="date" tickLine={false} axisLine={false} tickMargin={8} minTickGap={24} tickFormatter={formatTrendDate} /><YAxis allowDecimals={false} tickLine={false} axisLine={false} width={32} /><ChartTooltip cursor={false} content={<ChartTooltipContent labelFormatter={(value) => formatTrendDate(String(value))} />} /><Area type="monotone" dataKey="quantity" stroke="var(--color-quantity)" strokeWidth={2} fill="url(#signup-fill)" activeDot={{ r: 5 }} /></AreaChart></ChartContainer></CardContent>
        </Card>

        </MobileSection>
        <div className="grid gap-4 sm:gap-6 xl:grid-cols-[1.35fr_0.65fr]">
          <Card>
            <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0">
              <div className="min-w-0"><CardTitle>Recent registrations</CardTitle><CardDescription>Select a participant to find their registration.</CardDescription></div>
              <Button variant="outline" size="sm" className="shrink-0" onClick={() => navigate(`/organizer/registrations?event_id=${event.id}&status=all`)}>View all</Button>
            </CardHeader>
            <CardContent>
              <div className="divide-y md:hidden">
                {recentRegistrations.slice(0, 3).map((registration) => <Link key={registration.id} to={`/organizer/registrations?event_id=${event.id}&status=all&registration_reference=${encodeURIComponent(registration.registrationReference)}`} className="block space-y-1 rounded-lg py-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                  <p className="break-words font-semibold text-primary">{registration.participant.name}</p>
                  <p className="break-all font-mono text-xs text-muted-foreground">{registration.registrationReference}</p>
                  <p className="break-words text-sm text-muted-foreground">{registration.ticket.category || registration.ticket.name} · {formatDateTime(registration.createdAt)}</p>
                  <div className="flex flex-wrap items-center justify-between gap-2">{registrationBadge(registration.status)}<span className="text-sm font-semibold">{registration.amountPaise === 0 ? "Free" : formatINR(registration.amountPaise)}</span></div>
                </Link>)}
                {recentRegistrations.length === 0 && <p className="py-6 text-sm text-muted-foreground">No registrations yet.</p>}
              </div>
              <div className="hidden overflow-x-auto md:block"><Table>
                <TableHeader><TableRow><TableHead>Participant</TableHead><TableHead>Category</TableHead><TableHead>Registered</TableHead><TableHead>Amount</TableHead><TableHead>Status</TableHead></TableRow></TableHeader>
                <TableBody>{recentRegistrations.map((registration) => <TableRow key={registration.id}>
                  <TableCell><Link className="font-semibold text-primary hover:underline" to={`/organizer/registrations?event_id=${event.id}&status=all&registration_reference=${encodeURIComponent(registration.registrationReference)}`}>{registration.participant.name}</Link><p className="text-xs text-muted-foreground">{registration.registrationReference}</p></TableCell>
                  <TableCell>{registration.ticket.category || registration.ticket.name}</TableCell><TableCell className="whitespace-nowrap text-sm text-muted-foreground">{formatDateTime(registration.createdAt)}</TableCell><TableCell>{registration.amountPaise === 0 ? "Free" : formatINR(registration.amountPaise)}</TableCell><TableCell>{registrationBadge(registration.status)}</TableCell>
                </TableRow>)}{recentRegistrations.length === 0 && <TableRow><TableCell colSpan={5} className="py-10 text-center text-muted-foreground">No registrations yet.</TableCell></TableRow>}</TableBody>
              </Table></div>
            </CardContent>
          </Card>

          <MobileSection title="Event tools & settings">
          <Card>
            <CardHeader><CardTitle>Event tools</CardTitle><CardDescription>Turn on only the participant information this event will use.</CardDescription></CardHeader>
            <CardContent className="grid gap-3">
              {supportsNumbers && <div className="flex items-start justify-between gap-3 rounded-lg border p-3"><div><p className="text-sm font-semibold">Bib numbers</p><p className="mt-1 text-xs leading-5 text-muted-foreground">Shows bib management to your team and published numbers to participants.</p></div><Switch checked={operationalFeatures.bibNumbersEnabled} onCheckedChange={(enabled) => void updateOperationalFeature("bibNumbersEnabled", enabled)} aria-label="Enable bib numbers" /></div>}
              {sportOperations.result_type !== "none" && <div className="flex items-start justify-between gap-3 rounded-lg border p-3"><div><p className="text-sm font-semibold">Results</p><p className="mt-1 text-xs leading-5 text-muted-foreground">Shows the results workspace and lets participants see released results.</p></div><Switch checked={operationalFeatures.resultsEnabled} onCheckedChange={(enabled) => void updateOperationalFeature("resultsEnabled", enabled)} aria-label="Enable results" /></div>}
              <Button className="justify-start gap-2" onClick={() => navigate(`/organizer/events/${event.id}/participants/new`)}><UserPlus className="h-4 w-4" /> Add offline participant</Button>
              <Button variant="outline" className="justify-start gap-2" onClick={() => navigate(`/organizer/check-in?event_id=${encodeURIComponent(event.id)}`)}><ScanLine className="h-4 w-4" /> Open check-in scanner</Button>
              <Button variant="outline" className="justify-start gap-2" onClick={() => navigate(`/organizer/events/${event.id}/check-in`)}><ClipboardList className="h-4 w-4" /> View check-in matrix</Button>
              <Button variant="outline" className="justify-start gap-2" onClick={() => navigate(`/organizer/events/${event.id}/checkpoints`)}><ClipboardList className="h-4 w-4" /> Manage checkpoints</Button>
              {supportsNumbers && operationalFeatures.bibNumbersEnabled && <Button variant="outline" className="justify-start gap-2" onClick={() => navigate(`/organizer/events/${event.id}/allocations`)}><Hash className="h-4 w-4" /> Bib management</Button>}
              {supportsRaceResults && operationalFeatures.resultsEnabled && <Button variant="outline" className="justify-start gap-2" onClick={() => navigate(`/organizer/events/${event.id}/race-results`)}><Timer className="h-4 w-4" /> Race results</Button>}
              <div className="mt-2 rounded-lg bg-muted/50 p-3 text-xs leading-5 text-muted-foreground"><p className="font-semibold text-foreground">Event-day readiness</p><p className="mt-1">{overview.confirmedParticipants.toLocaleString()} confirmed participants, {overview.checkInRate}% checked in by participant quantity.</p></div>
            </CardContent>
          </Card>
          </MobileSection>
        </div>

        <MobileSection title="Add-ons & fulfilment">
        <Card id="add-ons" className="scroll-mt-24">
          <CardHeader className="flex-col items-stretch justify-between gap-3 space-y-0 sm:flex-row sm:items-start">
              <div>
                <div className="flex items-center gap-2"><Package className="h-5 w-5 text-primary" /><CardTitle>Add-ons & fulfilment</CardTitle></div>
                <CardDescription className="mt-1">See what confirmed participants selected so you can prepare food, merchandise, and other extras.</CardDescription>
              </div>
              <Button size="sm" variant="outline" onClick={() => void exportAddonsCsv()} disabled={exportingAddons || !byAddon?.length} className="w-full shrink-0 gap-2 whitespace-normal sm:w-auto">
                <Download className="h-4 w-4" />{exportingAddons ? "Exporting…" : "Export add-on CSV"}
              </Button>
            </CardHeader>
            <CardContent>
              {!byAddon?.length ? (
                <div className="rounded-lg border border-dashed bg-muted/20 px-4 py-6 text-center">
                  <p className="font-medium">No add-on selections yet</p>
                  <p className="mt-1 text-sm text-muted-foreground">When confirmed participants choose an add-on, its quantity and details will appear here.</p>
                </div>
              ) : <div className="space-y-5">
                {byAddon.map((addon) => (
                  <div key={addon.addonId} className="rounded-lg border p-4">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <p className="font-semibold">{addon.addonName}</p>
                        <p className="text-xs text-muted-foreground">
                          {addon.type === "single_select" ? "Single select" : "Quantity"} ·{" "}
                          {addon.pricePaise === 0 ? "Free" : formatINR(addon.pricePaise)}
                        </p>
                      </div>
                      <div className="text-right">
                        <p className="text-2xl font-black">{addon.totalQuantity.toLocaleString()}</p>
                        <p className="text-xs text-muted-foreground">
                          {addon.type === "single_select" ? "opted in" : "total qty"}
                          {addon.totalRevenuePaise > 0 && ` · ${formatINR(addon.totalRevenuePaise)}`}
                        </p>
                      </div>
                    </div>
                    {addon.type === "single_select" && addon.byOption.length > 0 && (
                      <div className="mt-3 grid grid-cols-2 gap-2 border-t pt-3 sm:grid-cols-3 md:grid-cols-4">
                        {addon.byOption.map(({ option, count }) => (
                          <div key={option} className="rounded-md bg-muted/50 px-3 py-2 text-center">
                            <p className="text-lg font-bold">{count}</p>
                            <p className="text-xs text-muted-foreground">{option}</p>
                          </div>
                        ))}
                      </div>
                    )}
                    {addon.type === "single_select" && addon.totalQuantity === 0 && (
                      <p className="mt-2 text-xs text-muted-foreground">No selections yet.</p>
                    )}
                    {addon.entries.length > 0 && (
                      <div className="mt-4 border-t pt-3">
                        <p className="mb-2 text-sm font-semibold">Who opted in</p>
                        <div className="max-h-64 overflow-auto rounded-md border">
                          <Table>
                            <TableHeader>
                              <TableRow>
                                <TableHead>Participant</TableHead>
                                <TableHead>Reference</TableHead>
                                {addon.type === "single_select" && <TableHead>Option</TableHead>}
                                <TableHead className="text-right">Qty</TableHead>
                                <TableHead className="text-right">Amount</TableHead>
                              </TableRow>
                            </TableHeader>
                            <TableBody>
                              {addon.entries.map((entry) => (
                                <TableRow key={`${addon.addonId}-${entry.registrationReference}`}>
                                  <TableCell className="font-medium">{entry.participantName}</TableCell>
                                  <TableCell className="font-mono text-xs">{entry.registrationReference || "—"}</TableCell>
                                  {addon.type === "single_select" && <TableCell>{entry.selection || "—"}</TableCell>}
                                  <TableCell className="text-right">{entry.quantity}</TableCell>
                                  <TableCell className="text-right">{entry.amountPaise ? formatINR(entry.amountPaise) : "Free"}</TableCell>
                                </TableRow>
                              ))}
                            </TableBody>
                          </Table>
                        </div>
                      </div>
                    )}
                  </div>
                ))}
              </div>}
            </CardContent>
          </Card>
        </MobileSection>
      </div>
    </OrganizerDashboardLayout>
  );
};

export default OrganizerEventDashboard;
