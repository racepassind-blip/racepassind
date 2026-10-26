import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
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
    const cell = (v: unknown) => `"${String(v ?? "").replace(/^[=+@\-]/, "'$&").replaceAll('"', '""')}"`;
    const csv = [["Order", "Storefront", "Buyer", "Status", "Amount paise", "Fee paise", "Refund paise"], ...(report.data?.items ?? []).map(r => [r.id, r.storefront, r.buyer, r.status, r.amountPaise, r.feePaise, r.refundPaise])].map(r => r.map(cell).join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const a = document.createElement("a"); a.href = url; a.download = `merchandise-${environment}-payments.csv`; a.click(); URL.revokeObjectURL(url);
  };
  return <section className="space-y-5">
    <h1 className="text-2xl font-semibold">Merchandise payments</h1>
    <p>Cashfree collections, refunds and recorded payouts. Direct UPI goes to the seller and is excluded from these balances.</p>
    <div className="flex flex-wrap gap-3"><label>Storefront<select className="ml-2 rounded border p-2" value={store} onChange={e => { setStore(e.target.value); setRequestKey(crypto.randomUUID()); }}><option value="">All storefronts</option>{report.data?.stores.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label><label>Environment<select className="ml-2 rounded border p-2" value={environment} onChange={e => setEnvironment(e.target.value)}><option value="production">Live</option><option value="sandbox">Sandbox</option></select></label><Button variant="outline" onClick={() => void report.refetch()}>Refresh</Button><Button variant="outline" disabled={!report.data || report.isError} onClick={exportCsv}>Export CSV</Button></div>
    {(error || report.isError) && <p role="alert" className="text-destructive">{error || report.error?.message}</p>}
    {report.isLoading ? <p>Loading…</p> : report.data && <>
      {environment === "sandbox" && <p>Test payments are excluded from balances and payouts.</p>}
      <div className="grid gap-3 sm:grid-cols-4">{[["Net payable", report.data.summary.payablePaise], ["Paid out", report.data.summary.paidPaise], ["Outstanding", report.data.summary.outstandingPaise], ["Available after refund reservations", report.data.summary.availablePaise]].map(([label, value]) => <div key={label} className="rounded border p-4"><p>{label}</p><strong>{money(Number(value))}</strong></div>)}</div>
      <h2 className="font-semibold">Collections and refunds</h2>
      {report.data.items.length === 0 && <p>No merchandise payments found.</p>}
      {report.data.items.map(r => <article key={r.id} className="rounded border p-4"><p className="font-semibold">{r.buyer} · {r.storefront}</p><p className="break-all text-xs">{r.id}</p><p>{money(r.amountPaise)} · Fee {money(r.feePaise)} · Refunded {money(r.refundPaise)}</p><p>{r.status.replaceAll("_", " ")}{!r.verified && " · No confirmed fulfillment receipt"}</p></article>)}
      <h2 className="font-semibold">Payout history</h2>
      {report.data.payouts.length === 0 && <p>No payouts recorded.</p>}
      {report.data.payouts.map(p => <article key={p.id} className="rounded border p-4">{p.storefront} · {money(p.amountPaise)} · {p.reference}</article>)}
      {isAdmin && store && environment === "production" && <div className="space-y-3 rounded border p-4"><h2 className="font-semibold">Record a completed transfer</h2><p>This records money already transferred to the organizer. It does not send money.</p><Input aria-label="Transfer amount in rupees" type="number" min="1" step="0.01" value={amount} onChange={e => setAmount(e.target.value)} placeholder="Amount (₹)" /><Input aria-label="Bank transfer reference" value={reference} onChange={e => setReference(e.target.value)} placeholder="Bank / UPI reference" /><Button disabled={busy || !reference.trim() || Number(amount) < 1 || !amount} onClick={() => void record()}>Record completed transfer</Button></div>}
    </>}
  </section>;
}
