import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiRequest } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { OrganizerWorkspaceTabs } from "@/components/OrganizerWorkspaceTabs";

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
    const cell = (v: unknown) => `"${String(v ?? "").replace(/^[=+@\-]/, "'$&").replaceAll('"', '""')}"`;
    const csv = [["Order", "Storefront", "Buyer", "Status", "Amount paise", "Fee paise", "Refund paise"], ...(report.data?.items ?? []).map(r => [r.id, r.storefront, r.buyer, r.status, r.amountPaise, r.feePaise, r.refundPaise])].map(r => r.map(cell).join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const a = document.createElement("a"); a.href = url; a.download = `merchandise-${environment}-payments.csv`; a.click(); URL.revokeObjectURL(url);
  };
  return <section className="space-y-6">
    <OrganizerWorkspaceTabs />
    <div><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Organizer workspace</p><h1 className="mt-2 text-3xl font-black tracking-tight sm:text-4xl">Payments & Settlements</h1><p className="mt-2 text-sm text-muted-foreground">Track merchandise payments, manage refunds, and see payouts to your organization.</p></div>
    <section aria-label="Payment environment" className="flex flex-wrap items-center justify-between gap-4 rounded-xl border bg-card p-4"><div><p className="font-semibold">Viewing {environment === "sandbox" ? "sandbox test payments" : "live payments"}</p><p className="mt-1 text-sm text-muted-foreground">{environment === "sandbox" ? "Test activity is separate from financial records and cannot create a payout." : "Use sandbox mode to review test checkout activity without mixing it into financial records."}</p></div><div className="inline-flex rounded-lg border bg-muted/40 p-1"><Button size="sm" variant={environment === "production" ? "default" : "ghost"} onClick={() => setEnvironment("production")}>Live payments</Button><Button size="sm" variant={environment === "sandbox" ? "default" : "ghost"} onClick={() => setEnvironment("sandbox")}>Sandbox / test</Button></div></section>
    <div className="flex flex-wrap items-end gap-3"><label className="w-full space-y-1 text-sm font-medium sm:w-80">Storefront<select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={store} onChange={e => { setStore(e.target.value); setRequestKey(crypto.randomUUID()); }}><option value="">All storefronts</option>{report.data?.stores.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label><Button variant="outline" onClick={() => void report.refetch()}>Refresh</Button><Button variant="outline" disabled={!report.data || report.isError} onClick={exportCsv}>Export CSV</Button></div>
    {(error || report.isError) && <p role="alert" className="text-destructive">{error || report.error?.message}</p>}
    {report.isLoading ? <p>Loading…</p> : report.data && <>
      {environment === "sandbox" && <p>Test payments are excluded from balances and payouts.</p>}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{[["Net payable", report.data.summary.payablePaise], ["Paid out", report.data.summary.paidPaise], ["Outstanding", report.data.summary.outstandingPaise], ["Available after refund reservations", report.data.summary.availablePaise]].map(([label, value]) => <div key={label} className="rounded-xl border bg-card p-4"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-2 text-xl font-bold tabular-nums">{money(Number(value))}</p></div>)}</div>
      <p className="text-xs text-muted-foreground">Balances use verified live Cashfree collections, completed refunds and recorded merchandise payouts. Direct UPI payments go to the seller and are excluded.</p>
      <nav aria-label="Payment sections" className="flex gap-2 overflow-x-auto border-b pb-2"><Button variant="default">Collections</Button><Button variant="ghost">Refunds</Button><Button variant="ghost">Payout history</Button></nav>
      <section className="overflow-hidden rounded-xl border bg-card"><div className="border-b p-4"><h2 className="font-semibold">Collections and refunds</h2><p className="mt-1 text-xs text-muted-foreground">Cashfree merchandise payments for the selected storefront.</p></div>{report.data.items.length === 0 && <p className="p-8 text-center text-sm text-muted-foreground">No merchandise payments found.</p>}{report.data.items.map(r => <article key={r.id} className="grid gap-3 border-b p-4 sm:grid-cols-[1fr_1fr_auto]"><div><p className="font-semibold">{r.buyer}</p><p className="mt-1 text-xs text-muted-foreground">{r.storefront}</p><p className="mt-1 break-all font-mono text-xs">{r.id}</p></div><div className="text-xs"><p>Payment method: Cashfree</p><p className="mt-1 text-muted-foreground">{r.verified ? "Verified collection" : "Awaiting verified receipt"}</p></div><div><p className="font-bold">{money(r.amountPaise)}</p><p className="text-xs text-muted-foreground">Fee {money(r.feePaise)} · refund {money(r.refundPaise)}</p><span className="mt-2 inline-block rounded-full bg-muted px-2 py-1 text-xs">{r.status.replaceAll("_", " ")}</span></div></article>)}</section>
      <section className="divide-y rounded-xl border bg-card"><div className="p-4"><h2 className="font-semibold">Payout history</h2></div>{report.data.payouts.length === 0 && <p className="p-6 text-sm text-muted-foreground">No payouts recorded yet.</p>}{report.data.payouts.map(p => <article key={p.id} className="flex flex-wrap justify-between gap-3 p-4"><div><p className="font-semibold">{p.storefront}</p><p className="mt-1 break-all text-xs text-muted-foreground">Reference: {p.reference}</p></div><p className="font-bold">{money(p.amountPaise)}</p></article>)}</section>
      {isAdmin && store && environment === "production" && <section className="space-y-3 rounded-xl border bg-card p-4"><h2 className="font-semibold">Record a completed transfer</h2><p className="text-sm text-muted-foreground">This records money already transferred to the organizer. It does not send money.</p><Input aria-label="Transfer amount in rupees" type="number" min="1" step="0.01" value={amount} onChange={e => setAmount(e.target.value)} placeholder="Amount (₹)" /><Input aria-label="Bank transfer reference" value={reference} onChange={e => setReference(e.target.value)} placeholder="Bank / UPI reference" /><Button disabled={busy || !reference.trim() || Number(amount) < 1 || !amount} onClick={() => void record()}>Record completed transfer</Button></section>}
    </>}
  </section>;
}
