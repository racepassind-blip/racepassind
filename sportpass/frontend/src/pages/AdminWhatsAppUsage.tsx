import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { MessageSquare, RefreshCw, Search, CheckCircle2, CircleAlert, Clock3 } from "lucide-react";
import { AdminDashboardLayout } from "@/components/AdminDashboardLayout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { apiRequest } from "@/lib/api";

type Summary = { total: number; accepted: number; delivered: number; read: number; failed: number; pending: number; deliveryRate: number; failureRate: number };
type EventOption = { id: string; name: string };
type Message = { id: string; eventName: string | null; recipient: string; status: string; errorCode: string | null; errorMessage: string | null; failureStage: string | null; triggeredBy: string | null; createdAt: string };

const initialSummary: Summary = { total: 0, accepted: 0, delivered: 0, read: 0, failed: 0, pending: 0, deliveryRate: 0, failureRate: 0 };

function statusClass(status: string) {
  if (status === "failed") return "bg-red-100 text-red-800";
  if (status === "delivered" || status === "read") return "bg-emerald-100 text-emerald-800";
  return "bg-amber-100 text-amber-800";
}

function maskPhone(value: string) { return value.length > 6 ? `${value.slice(0, 3)}••••${value.slice(-4)}` : value; }
function formatDate(value: string) { return new Date(value).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }); }

export default function AdminWhatsAppUsage() {
  const [status, setStatus] = useState("all");
  const [eventId, setEventId] = useState("all");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");

  const query = useMemo(() => {
    const params = new URLSearchParams();
    if (status !== "all") params.set("status", status);
    if (eventId !== "all") params.set("event_id", eventId);
    if (from) params.set("date_from", from);
    if (to) params.set("date_to", to);
    return params.toString();
  }, [eventId, from, status, to]);

  const usage = useQuery({
    queryKey: ["admin", "whatsapp", query],
    queryFn: async () => {
      const suffix = query ? `?${query}` : "";
      const [nextSummary, nextMessages] = await Promise.all([
        apiRequest<Summary>(`/admin/whatsapp/summary${suffix}`),
        apiRequest<{ items: Message[] }>(`/admin/whatsapp/messages${suffix}${suffix ? "&" : "?"}page=1&page_size=50`),
      ]);
      return { summary: nextSummary, messages: nextMessages.items };
    },
  });
  const eventQuery = useQuery({
    queryKey: ["admin", "whatsapp", "events"],
    queryFn: () => apiRequest<{ items: EventOption[] }>("/admin/whatsapp/events"),
  });
  const summary = usage.data?.summary ?? initialSummary;
  const messages = usage.data?.messages ?? [];
  const events = eventQuery.data?.items ?? [];
  const loading = usage.isFetching;
  const error = usage.error?.message ?? eventQuery.error?.message;
  const load = () => usage.refetch();
  const metrics = [
    { label: "Attempts", value: summary.total, Icon: MessageSquare },
    { label: "Accepted", value: summary.accepted, Icon: CheckCircle2 },
    { label: "Delivered", value: summary.delivered, Icon: CheckCircle2 },
    { label: "Pending", value: summary.pending, Icon: Clock3 },
    { label: "Failed", value: summary.failed, Icon: CircleAlert },
  ];

  return <AdminDashboardLayout>
    <div className="mx-auto max-w-[1500px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div><p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Communication operations</p><h1 className="mt-2 text-3xl font-black tracking-tight">WhatsApp usage</h1><p className="mt-2 max-w-2xl text-muted-foreground">Track ticket-message attempts, Meta acceptance, delivery, reads, and failures.</p></div>
        <Button variant="outline" onClick={() => void load()} disabled={loading} className="w-fit gap-2"><RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} />Refresh</Button>
      </div>
      {error && <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{error}</p>}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
        {metrics.map(({label, value, Icon}) => <Card key={label}><CardContent className="flex items-center justify-between p-5"><div><p className="text-sm text-muted-foreground">{label}</p><p className="mt-2 text-3xl font-black">{value.toLocaleString("en-IN")}</p></div><Icon className="h-6 w-6 text-primary" /></CardContent></Card>)}
      </div>
      <Card><CardHeader><CardTitle>Filters</CardTitle><CardDescription>Filter the persisted message log by delivery status, event, or day.</CardDescription></CardHeader><CardContent><div className="grid gap-3 md:grid-cols-4"><label className="space-y-1 text-sm font-medium">Status<select value={status} onChange={(e) => setStatus(e.target.value)} className="mt-1 flex h-10 w-full rounded-md border bg-background px-3 text-sm"><option value="all">All statuses</option><option value="queued">Queued</option><option value="accepted">Accepted</option><option value="delivered">Delivered</option><option value="read">Read</option><option value="failed">Failed</option></select></label><label className="space-y-1 text-sm font-medium">Event<select value={eventId} onChange={(e) => setEventId(e.target.value)} className="mt-1 flex h-10 w-full rounded-md border bg-background px-3 text-sm"><option value="all">All events</option>{events.map((event) => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label><label className="space-y-1 text-sm font-medium">From<Input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label><label className="space-y-1 text-sm font-medium">To<Input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label></div><p className="mt-4 text-sm text-muted-foreground">Delivery rate: <span className="font-semibold text-foreground">{summary.deliveryRate}%</span> · Failure rate: <span className="font-semibold text-foreground">{summary.failureRate}%</span> · Read: <span className="font-semibold text-foreground">{summary.read}</span></p></CardContent></Card>
      <Card><CardHeader><CardTitle>Recent messages</CardTitle><CardDescription>{summary.total ? "Newest 50 records for the selected filters." : "No WhatsApp attempts have been recorded for these filters."}</CardDescription></CardHeader><CardContent>{loading ? <p className="py-8 text-center text-sm text-muted-foreground">Loading…</p> : messages.length === 0 ? <div className="rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground"><Search className="mx-auto mb-2 h-5 w-5" />No messages found.</div> : <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr className="border-b text-muted-foreground"><th className="px-3 py-3">Time</th><th className="px-3 py-3">Recipient</th><th className="px-3 py-3">Event</th><th className="px-3 py-3">Status</th><th className="px-3 py-3">Details</th></tr></thead><tbody>{messages.map((message) => <tr key={message.id} className="border-b last:border-0"><td className="whitespace-nowrap px-3 py-3">{formatDate(message.createdAt)}</td><td className="px-3 py-3 font-mono">{maskPhone(message.recipient)}</td><td className="px-3 py-3">{message.eventName ?? "—"}</td><td className="px-3 py-3"><Badge className={statusClass(message.status)}>{message.status}</Badge></td><td className="max-w-sm px-3 py-3 text-muted-foreground">{message.status === "failed" ? <><span className="font-semibold text-destructive">Meta {message.errorCode ?? "error"}</span>{message.errorMessage ? ` · ${message.errorMessage}` : ""}</> : message.triggeredBy ? `Triggered by ${message.triggeredBy}` : "—"}</td></tr>)}</tbody></table></div>}</CardContent></Card>
    </div>
  </AdminDashboardLayout>;
}
