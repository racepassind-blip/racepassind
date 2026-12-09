import { Fragment, useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Eye, RefreshCw, RotateCcw, ShieldCheck } from "lucide-react";

import { AdminDashboardLayout } from "@/components/AdminDashboardLayout";
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "@/components/ui/sonner";
import { apiRequest } from "@/lib/api";

interface UnknownNotification {
  id: string;
  outboxId: string;
  channel: "email" | "whatsapp" | string;
  purpose: string;
  templateId: string;
  recipient: string;
  recipientRef: string | null;
  eventId: string | null;
  registrationId: string | null;
  registrationReference?: string | null;
  orderId: string | null;
  status: string;
  reason: string | null;
  resultEventType: string | null;
  createdAt: string | null;
  completedAt: string | null;
  attempts: number;
  retryOutboxId: string | null;
  retryOfOutboxId: string | null;
  retryRequestedBy: string | null;
  retryRequestedAt: string | null;
}

interface UnknownNotificationPage {
  items: UnknownNotification[];
  total: number;
  page: number;
  pageSize: number;
  summary: { email: number; whatsapp: number };
}

type Action = { kind: "retry" | "reconcile"; item: UnknownNotification } | null;

function formatDate(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
}

function statusClass(status: string) {
  return status === "needs_review" ? "bg-amber-100 text-amber-900" : "bg-muted text-muted-foreground";
}

export default function AdminNotificationReview() {
  const [channel, setChannel] = useState("all");
  const [data, setData] = useState<UnknownNotificationPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [action, setAction] = useState<Action>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const suffix = channel === "all" ? "" : `?channel=${encodeURIComponent(channel)}`;
      setData(await apiRequest<UnknownNotificationPage>(`/admin/notifications/unknown${suffix}`));
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "Could not load unknown notifications.");
    } finally {
      setLoading(false);
    }
  }, [channel]);

  useEffect(() => { void load(); }, [load]);

  const openAction = (kind: "retry" | "reconcile", item: UnknownNotification) => {
    setReason("");
    setAction({ kind, item });
  };

  const submitAction = async () => {
    if (!action || reason.trim().length < 3) {
      toast.error("Add a short review reason first.");
      return;
    }
    setBusy(true);
    try {
      const path = `/admin/notifications/${encodeURIComponent(action.item.outboxId)}/${action.kind === "retry" ? "retry" : "reconcile"}`;
      const body = action.kind === "retry"
        ? { reason: reason.trim(), idempotency_key: `admin-review-${crypto.randomUUID()}` }
        : { reason: reason.trim(), status: "sent" };
      await apiRequest(path, { method: "POST", body: JSON.stringify(body) });
      setAction(null);
      toast.success(action.kind === "retry" ? "A new notification send was queued." : "Notification marked as sent after review.");
      await load();
    } catch (actionError) {
      toast.error(actionError instanceof Error ? actionError.message : "Could not complete the notification action.");
    } finally {
      setBusy(false);
    }
  };

  const items = data?.items ?? [];

  return <AdminDashboardLayout>
    <div className="mx-auto max-w-[1500px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-primary"><ShieldCheck className="h-4 w-4" /> Admin-only delivery review</div>
          <h1 className="text-3xl font-black tracking-tight">Unknown notifications</h1>
          <p className="mt-2 max-w-3xl text-muted-foreground">Review notifications where the provider result was uncertain. Automatic retries are stopped so an email or WhatsApp message is not accidentally sent twice.</p>
        </div>
        <Button variant="outline" onClick={() => void load()} disabled={loading} className="w-fit gap-2"><RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} /> Refresh</Button>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card><CardContent className="flex items-center gap-3 p-5"><AlertTriangle className="h-5 w-5 text-amber-700" /><div><p className="text-3xl font-black">{data?.total ?? 0}</p><p className="text-sm text-muted-foreground">Needs review</p></div></CardContent></Card>
        <Card><CardContent className="p-5"><p className="text-sm text-muted-foreground">Email</p><p className="mt-2 text-3xl font-black">{data?.summary.email ?? 0}</p></CardContent></Card>
        <Card><CardContent className="p-5"><p className="text-sm text-muted-foreground">WhatsApp</p><p className="mt-2 text-3xl font-black">{data?.summary.whatsapp ?? 0}</p></CardContent></Card>
      </div>

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between"><div><CardTitle>Review queue</CardTitle><CardDescription>First inspect the safe delivery details. Mark as sent only when provider evidence confirms delivery; otherwise queue a deliberate new send.</CardDescription></div><label className="text-sm font-medium">Channel<select value={channel} onChange={(event) => setChannel(event.target.value)} className="mt-1 flex h-10 rounded-md border bg-background px-3 text-sm"><option value="all">All channels</option><option value="email">Email</option><option value="whatsapp">WhatsApp</option></select></label></CardHeader>
        <CardContent className="p-0">
          {error && <p role="alert" className="m-6 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{error}</p>}
          <div className="overflow-x-auto">
            <table className="w-full min-w-[1050px] text-left text-sm">
              <thead className="border-y bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground"><tr><th className="px-5 py-3">Created</th><th className="px-5 py-3">Channel</th><th className="px-5 py-3">Recipient</th><th className="px-5 py-3">Purpose</th><th className="px-5 py-3">Reason</th><th className="px-5 py-3">Action</th></tr></thead>
              <tbody className="divide-y">
                {loading ? <tr><td colSpan={6} className="px-5 py-12 text-center text-muted-foreground">Loading review queue…</td></tr> : items.length === 0 ? <tr><td colSpan={6} className="px-5 py-12 text-center text-muted-foreground"><CheckCircle2 className="mx-auto mb-2 h-5 w-5 text-emerald-600" />No unknown notifications need review.</td></tr> : items.map((item) => <Fragment key={item.id}>
                  <tr className="align-top">
                    <td className="whitespace-nowrap px-5 py-4 text-muted-foreground">{formatDate(item.createdAt)}</td>
                    <td className="px-5 py-4"><Badge variant="outline">{item.channel}</Badge></td>
                    <td className="px-5 py-4"><p className="font-medium">{item.recipient}</p><p className="mt-1 font-mono text-xs text-muted-foreground">{item.templateId}</p></td>
                    <td className="px-5 py-4"><p className="capitalize">{item.purpose}</p><p className="mt-1 text-xs text-muted-foreground">{item.attempts} attempt{item.attempts === 1 ? "" : "s"}</p></td>
                    <td className="max-w-xs px-5 py-4"><Badge className={statusClass(item.status)}>{item.status}</Badge><p className="mt-2 text-xs text-muted-foreground">{item.reason ?? "Provider outcome was not confirmed"}</p></td>
                    <td className="px-5 py-4"><div className="flex flex-wrap gap-2"><Button size="sm" variant="ghost" className="gap-1" onClick={() => setExpandedId(expandedId === item.id ? null : item.id)}><Eye className="h-4 w-4" />Details</Button><Button size="sm" variant="outline" className="gap-1" onClick={() => openAction("reconcile", item)} disabled={Boolean(item.retryOutboxId)}><CheckCircle2 className="h-4 w-4" />Mark sent</Button><Button size="sm" className="gap-1" onClick={() => openAction("retry", item)} disabled={Boolean(item.retryOutboxId)}><RotateCcw className="h-4 w-4" />Retry</Button></div>{item.retryOutboxId && <p className="mt-2 text-xs text-muted-foreground">Retry queued: {item.retryOutboxId}</p>}</td>
                  </tr>
                  {expandedId === item.id && <tr key={`${item.id}-details`} className="bg-muted/20"><td colSpan={6} className="px-5 py-4"><div className="grid gap-3 text-xs sm:grid-cols-3"><div><p className="font-semibold text-muted-foreground">Outbox ID</p><p className="mt-1 break-all font-mono">{item.outboxId}</p></div><div><p className="font-semibold text-muted-foreground">Registration / order</p><p className="mt-1 break-all font-mono">{item.registrationReference ?? item.registrationId ?? "—"} / {item.orderId ?? "—"}</p></div><div><p className="font-semibold text-muted-foreground">Event</p><p className="mt-1 break-all font-mono">{item.eventId ?? "—"}</p></div><div><p className="font-semibold text-muted-foreground">Result event</p><p className="mt-1">{item.resultEventType ?? "—"} · completed {formatDate(item.completedAt)}</p></div><div><p className="font-semibold text-muted-foreground">Retry history</p><p className="mt-1">{item.retryOfOutboxId ?? "No prior retry"}{item.retryRequestedBy ? ` · by ${item.retryRequestedBy}` : ""}</p></div><div><p className="font-semibold text-muted-foreground">Recipient reference</p><p className="mt-1 break-all font-mono">{item.recipientRef ?? "—"}</p></div></div></td></tr>}
                </Fragment>) }
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>
    </div>

    <AlertDialog open={Boolean(action)} onOpenChange={(open) => { if (!open && !busy) setAction(null); }}>
      <AlertDialogContent>
        <AlertDialogHeader><AlertDialogTitle>{action?.kind === "retry" ? "Retry this notification?" : "Mark this notification as sent?"}</AlertDialogTitle><AlertDialogDescription>{action?.kind === "retry" ? "This creates a new notification job. If the original provider call actually succeeded, the recipient could receive a duplicate, so only do this after checking provider evidence." : "Use this only when provider evidence confirms the original message was sent. The system will not send anything from this action."}</AlertDialogDescription></AlertDialogHeader>
        <div className="space-y-2"><label htmlFor="notification-review-reason" className="text-sm font-medium">Review reason</label><Textarea id="notification-review-reason" value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Example: SES message search shows no MessageId and no delivery event." /></div>
        <AlertDialogFooter><AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel><Button onClick={() => void submitAction()} disabled={busy}>{busy ? "Saving…" : action?.kind === "retry" ? "Queue new send" : "Mark as sent"}</Button></AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </AdminDashboardLayout>;
}
