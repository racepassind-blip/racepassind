import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { FlaskConical, ShieldCheck } from "lucide-react";
import { apiRequest } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Report = {
  stores: { id: string; name: string }[];
  summary: { payablePaise: number; paidPaise: number; outstandingPaise: number; availablePaise: number };
  items: { id: string; storefront: string; buyer: string; status: string; amountPaise: number; feePaise: number; refundPaise: number; verified: boolean }[];
  payouts: { id: string; storefront: string; amountPaise: number; reference: string; createdAt: string }[];
};
const money = (value: number) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(value / 100);

export default function MerchandisePayments() {
  const { isAdmin } = useAuth();
  const [store, setStore] = useState("");
  const [environment, setEnvironment] = useState("production");
  const [amount, setAmount] = useState("");
  const [reference, setReference] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [requestKey, setRequestKey] = useState(() => crypto.randomUUID());
  const report = useQuery({ queryKey: ["merchandise-finance", store, environment], queryFn: ({ signal }) => apiRequest<Report>(`/organizer/merchandise-payments?${new URLSearchParams({ environment, ...(store ? { listing_id: store } : {}) })}`, { signal }) });
  const record = async () => {
    setBusy(true); setError("");
    try {
      await apiRequest(`/admin/product-listings/${store}/payouts`, { method: "POST", body: JSON.stringify({ amount_paise: Math.round(Number(amount) * 100), reference, request_key: requestKey }) });
      setRequestKey(crypto.randomUUID()); setAmount(""); setReference(""); await report.refetch();
    } catch (e) { setError(e instanceof Error ? e.message : "Could not record payout"); }
    finally { setBusy(false); }
  };
  const exportCsv = () => {
    const cell = (v: unknown) => `"${String(v ?? "").replace(/^[=+@-]/, "'$&").replaceAll('"', '""')}"`;
    const csv = [["Order", "Storefront", "Buyer", "Status", "Amount paise", "Fee paise", "Refund paise"], ...(report.data?.items ?? []).map(r => [r.id, r.storefront, r.buyer, r.status, r.amountPaise, r.feePaise, r.refundPaise])].map(r => r.map(cell).join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const a = document.createElement("a"); a.href = url; a.download = `merchandise-${environment}-payments.csv`; a.click(); URL.revokeObjectURL(url);
  };
  return <section className="space-y-4 sm:space-y-6">
    <div><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Merchandise finance</p><h1 className="mt-1 text-2xl font-black tracking-tight sm:text-4xl">Payments & settlements</h1><p className="mt-2 max-w-2xl text-sm leading-6 text-muted-foreground">Track store payments, manage refunds, and see payouts to your organization.</p></div>
    <section aria-label="Payment environment" className="flex w-full min-w-0 flex-wrap items-center justify-between gap-3 rounded-xl border bg-card p-3 shadow-sm sm:p-4"><div className="min-w-0"><p className="font-semibold">Viewing {environment === "sandbox" ? "sandbox test payments" : "live payments"}</p><p className="mt-1 text-sm leading-5 text-muted-foreground">{environment === "sandbox" ? "Test activity is separate from financial records and cannot create a payout." : "Use sandbox mode to review test checkout activity without mixing it into financial records."}</p></div><div className="inline-flex max-w-full rounded-lg border bg-muted/40 p-1"><Button size="sm" className="min-w-0 px-2 text-xs sm:px-3 sm:text-sm" variant={environment === "production" ? "default" : "ghost"} onClick={() => setEnvironment("production")}>Live payments</Button><Button size="sm" className="min-w-0 px-2 text-xs sm:px-3 sm:text-sm" variant={environment === "sandbox" ? "default" : "ghost"} onClick={() => setEnvironment("sandbox")}>Sandbox / test</Button></div></section>
    <div className="flex flex-wrap items-end gap-2 sm:gap-3"><label className="min-w-0 flex-1 space-y-1 text-sm font-medium sm:w-80 sm:flex-none">Storefront<select className="h-10 w-full min-w-0 rounded-md border bg-background px-3 text-sm" value={store} onChange={e => { setStore(e.target.value); setRequestKey(crypto.randomUUID()); }}><option value="">All storefronts</option>{report.data?.stores.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label><Button variant="outline" className="shrink-0" onClick={() => void report.refetch()}>Refresh</Button><Button variant="outline" className="w-full sm:w-auto" disabled={!report.data || report.isError} onClick={exportCsv}>Export CSV</Button></div>
    {(error || report.isError) && <p role="alert" className="text-destructive">{error || report.error?.message}</p>}
    {report.isLoading ? <p>Loading…</p> : report.data && <>
      {environment === "sandbox" && <section className="overflow-hidden rounded-2xl border border-amber-200 bg-gradient-to-br from-amber-50 via-orange-50 to-card shadow-sm"><div className="flex gap-3 p-4 sm:p-5"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-amber-100 text-amber-800"><FlaskConical className="h-5 w-5" /></span><div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><p className="font-bold text-amber-950">Sandbox workspace</p><span className="rounded-full bg-amber-200/70 px-2 py-0.5 text-[11px] font-bold uppercase tracking-wide text-amber-900">Test data</span></div><p className="mt-1 text-sm leading-6 text-amber-950/75">Review sample merchandise checkout activity without affecting seller balances or payouts.</p><div className="mt-3 flex flex-wrap gap-x-4 gap-y-2 text-xs font-semibold text-amber-900/80"><span className="inline-flex items-center gap-1.5"><ShieldCheck className="h-4 w-4" /> No live money involved</span><span>Safe to export and review</span></div></div></div></section>}
      <div className="grid grid-cols-2 divide-x overflow-hidden rounded-2xl border bg-card shadow-sm lg:grid-cols-4">{[[environment === "sandbox" ? "Test payable" : "Net payable", report.data.summary.payablePaise], [environment === "sandbox" ? "Test paid out" : "Paid out", report.data.summary.paidPaise], ["Outstanding", report.data.summary.outstandingPaise], ["Available after refunds", report.data.summary.availablePaise]].map(([label, value], index) => <div key={label} className={`p-3 sm:p-4 ${index > 1 ? "border-t lg:border-t-0" : ""}`}><p className="text-xs leading-4 text-muted-foreground">{label}</p><p className="mt-1 text-lg font-bold tabular-nums sm:text-xl">{money(Number(value))}</p></div>)}</div>
      <p className="text-xs leading-5 text-muted-foreground">Balances use verified {environment === "sandbox" ? "sandbox" : "live"} Cashfree collections, completed refunds and recorded merchandise payouts. Direct UPI payments go to the seller and are excluded.</p>
      <section className="overflow-hidden rounded-2xl border bg-card shadow-sm"><div className="flex flex-col gap-1 border-b p-4 sm:flex-row sm:items-center sm:justify-between sm:p-5"><div><div className="flex flex-wrap items-center gap-2"><h2 className="text-lg font-bold tracking-tight">Collections & refunds</h2><span className={`rounded-full px-2 py-0.5 text-[11px] font-bold uppercase tracking-wide ${environment === "sandbox" ? "bg-amber-100 text-amber-900" : "bg-emerald-100 text-emerald-800"}`}>{environment === "sandbox" ? "Sandbox" : "Live"}</span></div><p className="mt-1 text-sm text-muted-foreground">{report.data.items.length} payment records for {store ? "the selected storefront" : "all storefronts"}.</p></div></div>{report.data.items.length === 0 && <p className="p-8 text-center text-sm text-muted-foreground">No merchandise payments found.</p>}{report.data.items.map(r => <article key={r.id} className="grid gap-4 border-b p-4 transition-colors last:border-b-0 hover:bg-muted/20 sm:grid-cols-[1.2fr_1fr_auto] sm:items-start sm:px-5"><div className="min-w-0"><p className="break-words text-sm font-bold">{r.buyer}</p><p className="mt-1 break-words text-xs text-muted-foreground">{r.storefront}</p><p className="mt-2 break-all text-[11px] text-muted-foreground">Order {r.id}</p></div><div className="text-xs"><p className="font-medium">Cashfree payment</p><p className="mt-1 text-muted-foreground">{r.verified ? "Verified collection" : "Awaiting verified receipt"}</p><p className="mt-1 text-muted-foreground">Fee {money(r.feePaise)} · refund {money(r.refundPaise)}</p></div><div className="sm:text-right"><p className="text-base font-bold tabular-nums">{money(r.amountPaise)}</p><span className={`mt-2 inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-xs font-semibold ${r.status === "successful" || r.verified ? "bg-emerald-50 text-emerald-800" : "bg-muted text-muted-foreground"}`}><span className={`h-1.5 w-1.5 rounded-full ${r.status === "successful" || r.verified ? "bg-emerald-500" : "bg-muted-foreground"}`} />{r.status.replaceAll("_", " ")}</span></div></article>)}</section>
      <section className="overflow-hidden rounded-2xl border bg-card shadow-sm"><div className="border-b p-4 sm:p-5"><h2 className="text-lg font-bold tracking-tight">Payout history</h2><p className="mt-1 text-sm text-muted-foreground">Completed merchandise transfers recorded for your organization.</p></div>{report.data.payouts.length === 0 && <p className="p-6 text-sm text-muted-foreground">No payouts recorded yet.</p>}{report.data.payouts.map(p => <article key={p.id} className="flex flex-wrap items-start justify-between gap-3 border-b p-4 last:border-b-0 sm:px-5"><div className="min-w-0"><p className="font-semibold">{p.storefront}</p><p className="mt-1 break-all text-xs text-muted-foreground">Reference: {p.reference}</p></div><p className="font-bold tabular-nums">{money(p.amountPaise)}</p></article>)}</section>
      {isAdmin && store && environment === "production" && <section className="space-y-3 rounded-xl border bg-card p-4"><h2 className="font-semibold">Record a completed transfer</h2><p className="text-sm text-muted-foreground">This records money already transferred to the organizer. It does not send money.</p><Input aria-label="Transfer amount in rupees" type="number" min="1" step="0.01" value={amount} onChange={e => setAmount(e.target.value)} placeholder="Amount (₹)" /><Input aria-label="Bank transfer reference" value={reference} onChange={e => setReference(e.target.value)} placeholder="Bank / UPI reference" /><Button disabled={busy || !reference.trim() || Number(amount) < 1 || !amount} onClick={() => void record()}>Record completed transfer</Button></section>}
    </>}
  </section>;
}
