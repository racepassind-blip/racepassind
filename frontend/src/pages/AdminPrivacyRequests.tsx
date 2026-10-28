import { useEffect, useState } from "react";
import { RefreshCw, ShieldCheck } from "lucide-react";

import { AdminDashboardLayout } from "@/components/AdminDashboardLayout";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { apiRequest } from "@/lib/api";

type PrivacyRequest = { id: string; requestType: string; status: string; registrationReference: string | null; verificationMethod: string | null; requestedAt: string; resolvedAt: string | null; resolutionNote: string | null };

const AdminPrivacyRequests = () => {
  const [items, setItems] = useState<PrivacyRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    try { setItems(await apiRequest<PrivacyRequest[]>("/privacy/admin/requests")); setError(null); }
    catch (loadError) { setError(loadError instanceof Error ? loadError.message : "Could not load privacy requests."); }
    finally { setLoading(false); }
  };

  useEffect(() => { void load(); }, []);

  const updateStatus = async (item: PrivacyRequest, nextStatus: string) => {
    setBusy(item.id);
    try {
      await apiRequest(`/privacy/admin/requests/${item.id}`, { method: "PATCH", body: JSON.stringify({ status: nextStatus, resolution_note: nextStatus === "resolved" ? "Request reviewed and completed." : nextStatus === "rejected" ? "Request could not be completed after verification." : "Request is under review." }) });
      await load();
    } catch (updateError) { setError(updateError instanceof Error ? updateError.message : "Could not update this request."); }
    finally { setBusy(null); }
  };

  return <AdminDashboardLayout><div className="mx-auto max-w-[1500px] space-y-6 px-4 py-8 sm:px-6 lg:px-8"><div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between"><div><p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Privacy operations</p><h1 className="mt-2 text-3xl font-black tracking-tight">Privacy requests</h1><p className="mt-2 max-w-2xl text-muted-foreground">Verify identity, complete or reject manual requests, and keep the audit trail.</p></div><Button variant="outline" onClick={() => void load()} disabled={loading} className="w-fit gap-2"><RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />Refresh</Button></div>{error && <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{error}</p>}<Card><CardHeader><CardTitle className="flex items-center gap-2"><ShieldCheck className="h-5 w-5 text-primary" />Request history</CardTitle><CardDescription>Guest erasures are completed only after the private token and email are verified. Staff and manual requests require review.</CardDescription></CardHeader><CardContent>{loading ? <p className="py-8 text-center text-sm text-muted-foreground">Loading…</p> : items.length === 0 ? <p className="py-8 text-center text-sm text-muted-foreground">No privacy requests yet.</p> : <div className="space-y-3">{items.map((item) => <div key={item.id} className="rounded-xl border p-4"><div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between"><div><div className="flex flex-wrap items-center gap-2"><span className="font-semibold capitalize">{item.requestType}</span><span className="rounded-full bg-muted px-2 py-0.5 text-xs capitalize">{item.status.replaceAll("_", " ")}</span></div><p className="mt-1 text-xs text-muted-foreground">{item.verificationMethod ?? "manual"}{item.registrationReference ? ` · ${item.registrationReference}` : ""} · {new Date(item.requestedAt).toLocaleString()}</p>{item.resolutionNote && <p className="mt-2 text-sm text-muted-foreground">{item.resolutionNote}</p>}</div><div className="flex flex-wrap gap-2">{item.status !== "under_review" && <Button size="sm" variant="outline" disabled={busy === item.id} onClick={() => void updateStatus(item, "under_review")}>Review</Button>}{item.status !== "resolved" && <Button size="sm" disabled={busy === item.id} onClick={() => void updateStatus(item, "resolved")}>Mark resolved</Button>}{item.status !== "rejected" && <Button size="sm" variant="destructive" disabled={busy === item.id} onClick={() => void updateStatus(item, "rejected")}>Reject</Button>}</div></div></div>)}</div>}</CardContent></Card></div></AdminDashboardLayout>;
};

export default AdminPrivacyRequests;
