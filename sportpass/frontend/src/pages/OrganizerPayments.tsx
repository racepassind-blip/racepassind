import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { FlaskConical, ShieldCheck } from "lucide-react";
import { Link, Navigate, useParams, useSearchParams } from "react-router-dom";
import { OrganizerDashboardLayout } from "@/components/OrganizerDashboardLayout";
import { OrganizerWorkspaceTabs } from "@/components/OrganizerWorkspaceTabs";
import { WorkspacePageHeader } from "@/components/WorkspacePageHeader";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { apiRequest, downloadApiFile } from "@/lib/api";
import OrganizerRefunds from "./OrganizerRefunds";
import MerchandisePayments from "@/components/MerchandisePayments";

type Overview = { events: { id: string; name: string; paymentMode: string }[];
  summary: { organizerPayablePaise: number; settledAmountPaise: number; outstandingAmountPaise: number; pendingSettlementPaise: number;
    totalRegistrationCount: number; paidRegistrationCount: number; organizerAmountPaise: number; refundsPaise: number; netOrganizerAmountPaise: number };
  eventReports: { eventId: string; eventName: string; totalRegistrationCount: number; paidRegistrationCount: number; organizerAmountPaise: number; refundsPaise: number; netOrganizerAmountPaise: number }[];
  payouts: { id: string; eventName: string; amountPaise: number; status: string; reference: string | null; date: string; method: string }[];
  environment: "production" | "sandbox"; settlementEligible: boolean };
type Ledger = { total: number; summary: { collectedPaise: number; organizerAmountPaise: number; refundedPaise: number }; items: {
  registration_id: string; registration_reference: string | null; participant_name: string; event_name: string;
  ledger_status: string; amount_paise: number | null; organizer_amount_paise: number | null; fee_paise: number; refund_paise: number;
  created_at: string; provider_order_id: string | null; payment_ids: string[];
}[] };
const money = (value: number | null | undefined) => value == null ? "—" : new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(value / 100);
const statuses = { all: "All statuses", successful: "Collected", awaiting: "Awaiting payment", needs_review: "Needs review", refund_in_progress: "Refund in progress", refunded: "Refunded", partially_refunded: "Partly refunded", expired: "Expired", failed: "Failed" };
const selectClass = "h-10 w-full min-w-0 rounded-md border bg-background px-3 text-sm";

export function OrganizerFinanceRedirect({ refunds = false }: { refunds?: boolean }) {
  const { eventId } = useParams();
  const [params] = useSearchParams();
  const next = new URLSearchParams(params);
  if (eventId) next.set("event_id", eventId);
  if (refunds) next.set("tab", "refunds");
  return <Navigate replace to={`/organizer/payments?${next}`} />;
}

export default function OrganizerPayments() {
  const [params, setParams] = useSearchParams();
  const eventId = params.get("event_id") || "";
  const tab = params.get("tab") || "collections";
  const environment = params.get("environment") === "sandbox" ? "sandbox" : "production";
  const activeTab = environment === "sandbox" ? "collections" : tab;
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const [exportError, setExportError] = useState("");
  const [exporting, setExporting] = useState(false);
  const invalidDates = Boolean(from && to && from > to);
  const filters = new URLSearchParams({ search, status, environment });
  if (eventId) filters.set("event_id", eventId);
  if (from) filters.set("date_from", from);
  if (to) filters.set("date_to", to);
  const key = filters.toString();
  const overview = useQuery({ queryKey: ["organizer-payments-overview", eventId, environment],
    queryFn: ({ signal }) => apiRequest<Overview>(`/organizer/payments/overview?${new URLSearchParams(eventId ? { event_id: eventId, environment } : { environment })}`, { signal }) });
  const ledger = useQuery({ queryKey: ["organizer-payments", key, page], enabled: activeTab === "collections" && !invalidDates,
    queryFn: ({ signal }) => apiRequest<Ledger>(`/organizer/payments?${key}&page=${page}`, { signal }) });
  const changeParam = (name: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(name, value); else next.delete(name); setParams(next); setPage(1); };
  const changeEnvironment = (value: "production" | "sandbox") => {
    const next = new URLSearchParams(params);
    if (value === "sandbox") next.set("environment", value); else next.delete("environment");
    next.set("tab", "collections");
    setParams(next);
    setPage(1);
  };
  const exportCsv = async () => { setExporting(true); setExportError(""); try { await downloadApiFile(`/organizer/payments/export?${key}`, "event-payments.csv"); } catch (error) { setExportError(error instanceof Error ? error.message : "Export failed"); } finally { setExporting(false); } };
  const summary = overview.data?.summary;
  const selected = overview.data?.events.find(e => e.id === eventId);
  const report = eventId ? overview.data?.eventReports.find(item => item.eventId === eventId) : undefined;
  if (params.get("scope") === "merchandise") return <OrganizerDashboardLayout showNavigation={false}><div className="mx-auto max-w-7xl space-y-3 px-3 py-3 sm:space-y-6 sm:px-6 sm:py-6"><OrganizerWorkspaceTabs /><MerchandisePayments /></div></OrganizerDashboardLayout>;
  return <OrganizerDashboardLayout showNavigation={false}><div className="mx-auto max-w-7xl space-y-3 px-3 py-3 sm:space-y-6 sm:px-6 sm:py-6">
    <OrganizerWorkspaceTabs />
    <WorkspacePageHeader eyebrow="Organizer workspace" title="Payments & settlements" description="See your registration revenue, refunds, balance due, and payouts." actions={<section aria-label="Payment environment" className="flex w-full min-w-0 items-center justify-between gap-2 sm:w-auto sm:flex-col sm:items-end sm:gap-1"><span className="shrink-0 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">Viewing</span><div className="inline-flex min-w-0 rounded-md border bg-card p-0.5">
        <Button size="sm" className="min-w-0 px-2 text-xs sm:px-3 sm:text-sm" aria-pressed={environment === "production"} variant={environment === "production" ? "default" : "ghost"} onClick={() => changeEnvironment("production")}>Live payments</Button>
        <Button size="sm" className="min-w-0 px-2 text-xs sm:px-3 sm:text-sm" aria-pressed={environment === "sandbox"} variant={environment === "sandbox" ? "default" : "ghost"} onClick={() => changeEnvironment("sandbox")}>Sandbox / test</Button>
      </div></section>} />
    <div className="flex flex-wrap items-end gap-2 sm:gap-3"><label className="min-w-0 flex-1 space-y-1 text-sm font-medium sm:w-80 sm:flex-none">Event<select className={selectClass} value={eventId} onChange={e => changeParam("event_id", e.target.value)}><option value="">All my events</option>{overview.data?.events.map(event => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label><Button variant="outline" className="shrink-0" onClick={() => { void overview.refetch(); void ledger.refetch(); }}>Refresh</Button>{eventId && <Button asChild variant="ghost" className="w-full sm:w-auto"><Link to={`/organizer/events/${eventId}`}>Event overview</Link></Button>}</div>
    {overview.isError && <p role="alert" className="text-sm text-destructive">{overview.error.message}</p>}
    {environment === "sandbox" ? <section className="overflow-hidden rounded-2xl border border-amber-200 bg-gradient-to-br from-amber-50 via-orange-50 to-card shadow-sm"><div className="flex gap-3 p-4 sm:p-5"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-amber-100 text-amber-800"><FlaskConical className="h-5 w-5" /></span><div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><p className="font-bold text-amber-950">Sandbox workspace</p><span className="rounded-full bg-amber-200/70 px-2 py-0.5 text-[11px] font-bold uppercase tracking-wide text-amber-900">Test data</span></div><p className="mt-1 max-w-3xl text-sm leading-6 text-amber-950/75">Use this view to validate payment flows with sample transactions. Sandbox activity never changes live balances, payouts, or participant payment status.</p><div className="mt-3 flex flex-wrap gap-x-4 gap-y-2 text-xs font-semibold text-amber-900/80"><span className="inline-flex items-center gap-1.5"><ShieldCheck className="h-4 w-4" /> No live money involved</span><span>Safe to export and review</span></div></div></div></section> : <><section aria-label="Organizer event report" className="rounded-lg border bg-card p-3 sm:p-4"><div className="mb-3"><h2 className="font-semibold">{report?.eventName || "Organizer report"}</h2><p className="text-xs text-muted-foreground">Registration amounts only. SportPass fees and participant-paid totals are excluded.</p></div><div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-4">{[["Total registrations", report?.totalRegistrationCount ?? summary?.totalRegistrationCount ?? 0], ["Paid registrations", report?.paidRegistrationCount ?? summary?.paidRegistrationCount ?? 0], ["Organizer amount", money(report?.organizerAmountPaise ?? summary?.organizerAmountPaise)], ["Refunds", money(report?.refundsPaise ?? summary?.refundsPaise)]].map(([label, value]) => <div key={label} className="bg-card p-3"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 text-lg font-bold tabular-nums">{value}</p></div>)}</div><p className="mt-3 text-sm font-semibold">Net organizer amount: {money(report?.netOrganizerAmountPaise ?? summary?.netOrganizerAmountPaise)}</p></section><section aria-label="Payment balances" className="grid grid-cols-2 overflow-hidden rounded-lg border bg-card lg:grid-cols-4">{[["Net payable", money(summary?.organizerPayablePaise)], ["Paid out", money(summary?.settledAmountPaise)], ["Outstanding", money(summary?.outstandingAmountPaise)], ["Payout pending", money(summary?.pendingSettlementPaise)]].map(([label, value], index) => <div key={label} className={`p-3 sm:p-4 ${index > 0 ? "border-l" : ""} ${index === 2 ? "border-t lg:border-t-0" : ""} ${index === 3 ? "border-t border-l lg:border-t-0" : ""}`}><p className="text-xs text-muted-foreground">{label}</p><p className={`mt-1 text-lg tabular-nums sm:text-xl ${index === 0 ? "font-bold" : "font-semibold"}`}>{value}</p></div>)}</section><p className="hidden text-xs text-muted-foreground sm:block">Balances use verified payments, completed refunds, and recorded payouts. The event report includes approved direct UPI payments; SportPass fees are never shown as organizer revenue.</p><details className="rounded-lg border bg-card px-3 py-2 text-xs text-muted-foreground sm:hidden"><summary className="cursor-pointer font-medium text-foreground">How balances are calculated</summary><p className="mt-2">The event report includes approved direct UPI payments. Balance cards use verified Cashfree payments, completed refunds, and recorded payouts.</p></details>{selected?.paymentMode === "DIRECT_UPI" && <p className="rounded-lg border bg-card p-3 text-sm">This event collects payments directly. <Link className="font-semibold text-primary" to={`/organizer/registrations?event_id=${eventId}&status=all`}>Review its UPI payments in registrations.</Link></p>}</>}
    <nav aria-label="Payment sections" className={environment === "sandbox" ? "hidden" : "flex gap-1 overflow-x-auto border-b pb-1"}>{([ ["collections", environment === "sandbox" ? "Test collections" : "Collections"], ...(environment === "production" ? [["refunds", "Refunds"], ["payouts", "Payout history"]] : []) ] as [string, string][]).map(([value, label]) => <Button key={value} size="sm" className="min-w-max px-3" variant={activeTab === value ? "default" : "ghost"} onClick={() => changeParam("tab", value)}>{label}</Button>)}</nav>
    {activeTab === "refunds" ? <OrganizerRefunds key={eventId} embedded /> : activeTab === "payouts" ? <section className="divide-y rounded-xl border bg-card"><h2 className="p-4 font-semibold">Payout history</h2>{overview.isLoading ? <p className="p-4">Loading payouts…</p> : overview.data?.payouts.length === 0 ? <p className="p-6 text-sm text-muted-foreground">No payouts recorded yet.</p> : overview.data?.payouts.map(payout => <article key={payout.id} className="flex flex-wrap justify-between gap-3 p-4"><div><p className="font-semibold">{payout.eventName}</p><p className="mt-1 text-xs text-muted-foreground">{payout.date} · {payout.method.replaceAll("_", " ")}</p><p className="mt-1 break-all text-xs">Reference: {payout.reference || "Pending"}</p></div><div className="text-right"><p className="font-bold">{money(payout.amountPaise)}</p><p className="text-xs">{payout.status}</p></div></article>)}</section> : <>
      <section aria-label="Collection filters" className="space-y-3 rounded-lg border bg-card p-3 sm:p-4">
        <div className="flex items-center gap-2">
          <Input aria-label="Search payments" className="min-w-0 flex-1" value={search} placeholder="Search name or payment ID" onChange={e => { setSearch(e.target.value); setPage(1); }} />
          <Button variant="outline" aria-expanded={filtersOpen} aria-controls="payment-filters" onClick={() => setFiltersOpen(!filtersOpen)}>
            Filters{[status !== "all", Boolean(from), Boolean(to)].filter(Boolean).length > 0 ? ` (${[status !== "all", Boolean(from), Boolean(to)].filter(Boolean).length})` : ""}
          </Button>
        </div>
        <div id="payment-filters" className={filtersOpen ? "space-y-3 border-t pt-3" : "hidden"}>
          <label className="block space-y-1 text-xs font-medium">Status<select className={selectClass} value={status} onChange={e => { setStatus(e.target.value); setPage(1); }}>{Object.entries(statuses).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
          <div className="grid grid-cols-2 gap-3">
            <label className="min-w-0 space-y-1 text-xs font-medium">From date (IST)<Input className="min-w-0 max-w-full" type="date" value={from} onChange={e => { setFrom(e.target.value); setPage(1); }} /></label>
            <label className="min-w-0 space-y-1 text-xs font-medium">To date (IST)<Input className="min-w-0 max-w-full" type="date" min={from || undefined} value={to} onChange={e => { setTo(e.target.value); setPage(1); }} /></label>
          </div>
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs text-muted-foreground">Dates use checkout creation time.</p>
            <Button size="sm" variant="ghost" onClick={() => { setStatus("all"); setFrom(""); setTo(""); setPage(1); }}>Clear filters</Button>
          </div>
        </div>
      </section>
      {(invalidDates || ledger.isError || exportError) && <p role="alert" className="text-sm text-destructive">{invalidDates ? "End date must be on or after start date." : exportError || ledger.error?.message}</p>}
      <section className="overflow-hidden rounded-2xl border bg-card shadow-sm">
        <div className="space-y-4 border-b p-4 sm:p-5">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><h2 className="text-lg font-bold tracking-tight">{environment === "sandbox" ? "Test collections" : "Gateway collections"}</h2><span className={`rounded-full px-2 py-0.5 text-[11px] font-bold uppercase tracking-wide ${environment === "sandbox" ? "bg-amber-100 text-amber-900" : "bg-emerald-100 text-emerald-800"}`}>{environment === "sandbox" ? "Sandbox" : "Live"}</span></div><p className="mt-1 text-sm text-muted-foreground">{environment === "sandbox" ? "Sample Cashfree transactions for testing and review." : "Successful Cashfree transactions across your events."}</p></div>
            <Button size="sm" disabled={exporting || invalidDates || ledger.isFetching || !ledger.data || ledger.isError} variant="outline" onClick={() => void exportCsv()}>{exporting ? "Exporting…" : "Export CSV"}</Button>
          </div>
          <div className="grid grid-cols-2 divide-x overflow-hidden rounded-xl border bg-muted/20 sm:grid-cols-3">
            <div className="p-3 sm:p-4"><p className="text-xs text-muted-foreground">Organizer amount</p><p className="mt-1 text-lg font-bold tabular-nums">{money(ledger.data?.summary.organizerAmountPaise)}</p></div>
            <div className="p-3 sm:p-4"><p className="text-xs text-muted-foreground">Refunded</p><p className="mt-1 text-lg font-bold tabular-nums">{money(ledger.data?.summary.refundedPaise)}</p></div>
            <div className="col-span-2 border-t p-3 sm:col-span-1 sm:border-t-0 sm:p-4"><p className="text-xs text-muted-foreground">Payment records</p><p className="mt-1 text-lg font-bold tabular-nums">{ledger.data?.total ?? "—"}</p></div>
          </div>
        </div>
      {ledger.isFetching ? <p className="p-6 text-center text-sm sm:p-8">Loading collections…</p> : !invalidDates && !ledger.isError && ledger.data?.items.length === 0 ? <p className="p-6 text-center text-sm text-muted-foreground sm:p-8">{environment === "sandbox" ? "No sandbox Cashfree payments match these filters." : "No live Cashfree payments match these filters."}</p> : !invalidDates && !ledger.isError && ledger.data?.items.map(row => <article key={row.registration_id} className="border-b p-4 transition-colors last:border-b-0 hover:bg-muted/20 sm:px-5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0"><p className="break-words text-sm font-bold">{row.participant_name}</p><p className="mt-1 break-words text-xs text-muted-foreground">{row.event_name}</p></div>
          <div className="shrink-0 text-right"><p className="text-sm font-bold tabular-nums">{money(row.organizer_amount_paise)}</p><span className={`mt-1 inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-semibold ${row.ledger_status === "successful" ? "bg-emerald-50 text-emerald-800" : row.ledger_status === "failed" || row.ledger_status === "expired" ? "bg-red-50 text-red-800" : "bg-muted text-muted-foreground"}`}><span className={`h-1.5 w-1.5 rounded-full ${row.ledger_status === "successful" ? "bg-emerald-500" : row.ledger_status === "failed" || row.ledger_status === "expired" ? "bg-red-500" : "bg-muted-foreground"}`} />{statuses[row.ledger_status as keyof typeof statuses] || row.ledger_status}</span></div>
        </div>
        <details className="group mt-1">
          <summary className="flex min-h-9 cursor-pointer list-none items-center justify-between gap-3 text-xs text-muted-foreground [&::-webkit-details-marker]:hidden">
            <span>{new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(row.created_at) ? row.created_at : `${row.created_at}Z`).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" })}</span>
            <span className="font-medium text-primary">Details <span className="inline-block transition-transform group-open:rotate-180" aria-hidden="true">⌄</span></span>
          </summary>
          <dl className="mt-1 space-y-2 rounded-lg bg-muted/40 p-3 text-xs">
            <div><dt className="text-muted-foreground">Registration</dt><dd className="break-all">{row.registration_reference || row.registration_id}</dd></div>
            <div><dt className="text-muted-foreground">Order ID</dt><dd className="break-all">{row.provider_order_id || "Pending"}</dd></div>
            <div><dt className="text-muted-foreground">Payment ID</dt><dd className="break-all">{row.payment_ids.join(", ") || "Awaiting receipt"}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-muted-foreground">Refund</dt><dd>{money(row.refund_paise)}</dd></div>
            <div><dt className="text-muted-foreground">Created (IST)</dt><dd>{new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(row.created_at) ? row.created_at : `${row.created_at}Z`).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}</dd></div>
          </dl>
        </details>
      </article>)}
      <div className="flex flex-wrap justify-between gap-2 p-3"><p className="text-xs text-muted-foreground">{ledger.data?.total ?? 0} registrations · Page {page}</p><div className="flex gap-2"><Button size="sm" variant="outline" disabled={page === 1 || ledger.isFetching} onClick={() => setPage(page - 1)}>Previous</Button><Button size="sm" variant="outline" disabled={!ledger.data || page * 25 >= ledger.data.total || ledger.isFetching} onClick={() => setPage(page + 1)}>Next</Button></div></div></section>
    </>}
  </div></OrganizerDashboardLayout>;
}
