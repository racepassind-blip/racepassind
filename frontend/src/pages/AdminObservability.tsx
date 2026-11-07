import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { SecurityInvestigation } from "@/components/SecurityInvestigation";
import { Activity, AlertTriangle, Bot, Eye, RefreshCw, ShieldAlert, Users } from "lucide-react";

import { AdminDashboardLayout } from "@/components/AdminDashboardLayout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { apiRequest } from "@/lib/api";

type Period = "24h" | "7d" | "30d";
type MetricKey = "uniqueVisitors" | "pageViews" | "serverRequests" | "botRequests" | "suspiciousEvents" | "rateLimitedRequests" | "authFailures";

interface ObservabilitySnapshot {
  alerts: Array<{ id: string; source: string; severity: string; title: string; count: number; firstSeen: string; lastSeen: string; reason: string; advice: string }>;
  sourceReliable: boolean;
  generatedAt: string;
  period: { key: Period; label: string; start: string; end: string };
  metrics: Record<MetricKey, number>;
  daily: Array<{ date: string; visitors: number; pageViews: number; bots: number; suspicious: number }>;
  topThreatPaths: Array<{ path: string; count: number }>;
  recentEvents: Array<{ source: string; id: string; createdAt: string; method: string; path: string; statusCode: number | null; userAgentFamily: string; isBot: boolean; threatType: string | null; responseTimeMs: number | null }>;
  privacyNote: string;
}

const metricCards: Array<{ key: MetricKey; label: string; description: string; icon: typeof Users; tone: string }> = [
  { key: "uniqueVisitors", label: "Unique visitors", description: "Privacy-preserving estimate", icon: Users, tone: "bg-blue-100 text-blue-700" },
  { key: "pageViews", label: "Page views", description: "Public pages viewed", icon: Eye, tone: "bg-emerald-100 text-emerald-700" },
  { key: "botRequests", label: "Bot requests", description: "Known crawler-like clients", icon: Bot, tone: "bg-violet-100 text-violet-700" },
  { key: "suspiciousEvents", label: "Probe signals", description: "Review patterns below", icon: ShieldAlert, tone: "bg-red-100 text-red-700" },
  { key: "rateLimitedRequests", label: "Rate limited", description: "Requests blocked by limits", icon: Activity, tone: "bg-orange-100 text-orange-700" },
  { key: "authFailures", label: "Auth failures", description: "Failed protected requests", icon: AlertTriangle, tone: "bg-amber-100 text-amber-700" },
];

function formatDateTime(value: string) {
  const date = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : `${value}Z`);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }).format(date);
}

function threatLabel(value: string | null) {
  return (value ?? "security event").replaceAll("_", " ");
}

function AdminObservability() {
  const queryClient = useQueryClient();
  const [refresh, setRefresh] = useState(0);
  const [period, setPeriod] = useState<Period>("24h");
  const [data, setData] = useState<ObservabilitySnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [severity, setSeverity] = useState("all");
  const [source, setSource] = useState("");
  const [edge, setEdge] = useState<{ status: string; message: string; checkedAt?: string; events: Array<{time: string; action: string; source: string; ruleSource: string}> } | null>(null);
  const generation = useRef(0);

  const load = useCallback(async (selectedPeriod = period) => {
    const current = ++generation.current;
    setLoading(true);
    setError(null);
    try {
      const next = await apiRequest<ObservabilitySnapshot>(`/admin/observability?period=${selectedPeriod}`);
      if (current === generation.current) setData(next);
    } catch (loadError) {
      if (current === generation.current) setError(loadError instanceof Error ? loadError.message : "Could not load traffic and security logs.");
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, [period]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    let active = true;
    setEdge(null);
    void apiRequest<NonNullable<typeof edge>>("/admin/observability/edge")
      .then(value => { if (active) setEdge(value); })
      .catch(() => { if (active) setEdge({status: "unavailable", message: "Edge feed unavailable. Refresh to retry.", events: []}); });
    return () => { active = false; };
  }, [refresh]);

  const maxDaily = useMemo(() => Math.max(...(data?.daily.map((item) => Math.max(item.visitors, item.pageViews, item.bots, item.suspicious)) ?? [0]), 1), [data]);

  return (
    <AdminDashboardLayout>
      <div className="mx-auto max-w-[1500px] space-y-8 px-4 py-8 sm:px-6 lg:px-8">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Visibility & protection</p>
            <h1 className="mt-2 text-3xl font-black tracking-tight sm:text-4xl">Traffic & security</h1>
            <p className="mt-2 max-w-2xl text-muted-foreground">Understand your audience. Review unusual activity. Know what needs attention.</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select aria-label="Log period" className="h-10 rounded-md border border-input bg-background px-3 text-sm" value={period} onChange={(event) => setPeriod(event.target.value as Period)}>
              <option value="24h">Last 24 hours</option>
              <option value="7d">Last 7 days</option>
              <option value="30d">Last 30 days</option>
            </select>
            <Button variant="outline" onClick={() => { void load(); setRefresh(v => v + 1); void queryClient.invalidateQueries({ queryKey: ["admin", "security-health"] }); void queryClient.invalidateQueries({ queryKey: ["admin", "security-events"] }); }} disabled={loading} className="gap-2"><RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} /> Refresh</Button>
          </div>
        </div>

        {loading && !data ? <Card><CardContent className="p-8 text-sm text-muted-foreground">Loading traffic and security logs…</CardContent></Card> : error ? <Card><CardContent className="flex flex-col gap-4 p-6"><p role="alert" className="text-sm text-destructive">{error}</p><Button onClick={() => void load()} className="w-fit">Try again</Button></CardContent></Card> : data ? <>
          <section className="rounded-2xl bg-slate-950 p-6 text-white sm:p-8">
            <div className="flex flex-wrap items-start justify-between gap-4"><div><p className="text-xs uppercase tracking-widest text-slate-400">Application signals · {data.period.label}</p><h2 className="mt-3 text-2xl">{data.alerts.length ? `${data.alerts.length} activity groups to review` : "No repeated patterns flagged"}</h2><p className="mt-2 max-w-2xl text-sm text-slate-300">Flags identify patterns worth investigating. They do not establish that an account or system was compromised.</p></div><Badge variant="outline" className="border-slate-600 text-white">30-day history</Badge></div>
            <p className="mt-5 text-xs text-slate-400">Updated {formatDateTime(data.generatedAt)} IST · Refresh to check for new activity</p>
          </section>
          <section className="grid gap-4 md:grid-cols-2">
            <Card><CardHeader><CardTitle className="text-base">Application coverage</CardTitle><CardDescription>Requests reaching the backend and public browser page views.</CardDescription></CardHeader><CardContent className="text-sm text-muted-foreground">{data.sourceReliable ? "Configured, unverified: proxy settings exist, but forwarding and origin protection still require verification. Shared networks may include several visitors." : "Visitor IP forwarding is not configured. Source grouping may reflect a proxy rather than individual visitor networks; validate trusted proxies before acting on alerts."}</CardContent></Card>
            <Card><CardHeader><div className="flex items-center justify-between gap-2"><CardTitle className="text-base">Cloudflare edge coverage</CardTitle><Badge variant="secondary">{edge?.status.replaceAll("_", " ") ?? "Checking"}</Badge></div><CardDescription>{edge?.message ?? "Checking the edge security feed…"}</CardDescription></CardHeader><CardContent><p className="mb-3 text-xs text-muted-foreground">{edge?.checkedAt ? `Last checked ${formatDateTime(edge.checkedAt)} IST · cached for up to 60 seconds` : "No successful freshness timestamp available"}</p><a className="text-sm underline" href="https://dash.cloudflare.com/" target="_blank" rel="noreferrer">Open Cloudflare security dashboard ↗</a></CardContent></Card>
          </section>
          <SecurityInvestigation key={`${period}-${refresh}`} period={period} />
          <Card><CardHeader><div className="flex flex-wrap items-center justify-between gap-3"><div><CardTitle>Patterns to investigate</CardTitle><CardDescription>Same network, same signal, within a fixed ten-minute window. Up to 100 groups per signal.</CardDescription></div><select aria-label="Alert severity" className="h-10 rounded-md border bg-background px-3 text-sm" value={severity} onChange={e => setSeverity(e.target.value)}><option value="all">All severities</option><option value="high">High</option><option value="medium">Medium</option></select></div><input aria-label="Filter source" placeholder="Filter by source label…" className="mt-3 h-10 rounded-md border bg-background px-3 text-sm" value={source} onChange={e => setSource(e.target.value)} /></CardHeader><CardContent className="space-y-3">{data.alerts.filter(a => (severity === "all" || a.severity === severity) && a.source.toLowerCase().includes(source.toLowerCase())).map(a => <details key={a.id} className="rounded-xl border p-4"><summary className="cursor-pointer"><span className="mr-3 inline-block"><Badge variant={a.severity === "high" ? "destructive" : "secondary"}>{a.severity}</Badge></span><span className="font-semibold">{a.title}</span><span className="mt-2 block text-xs text-muted-foreground">{a.source} · {a.count} events · {formatDateTime(a.lastSeen)} IST</span></summary><div className="mt-4 space-y-3 border-t pt-4 text-sm"><p>{a.reason}</p><p className="text-muted-foreground">First: {formatDateTime(a.firstSeen)} · Last: {formatDateTime(a.lastSeen)} IST</p><p>{a.advice}</p><Button variant="outline" size="sm" onClick={() => setSource(a.source)}>Show this source</Button></div></details>)}{!data.alerts.some(a => (severity === "all" || a.severity === severity) && a.source.toLowerCase().includes(source.toLowerCase())) && <p className="rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">No matching groups. Individual signals remain available in the event log below.</p>}</CardContent></Card>
          {edge?.status === "connected" && <Card><CardHeader><CardTitle>Edge security events</CardTitle><CardDescription>Last 24 hours · sampled · separate from application totals</CardDescription></CardHeader><CardContent><div className="max-h-80 overflow-auto">{edge.events.map((e, i) => <div key={i} className="flex flex-wrap justify-between gap-3 border-b py-3 text-sm"><span>{e.source}</span><Badge variant="secondary">{e.action}</Badge><span>{e.ruleSource}</span><span className="text-muted-foreground">{formatDateTime(e.time)} IST</span></div>)}{!edge.events.length && <p className="text-sm text-muted-foreground">No events returned by Cloudflare for this window.</p>}</div></CardContent></Card>}
          <section className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {metricCards.map(({ key, label, description, icon: Icon, tone }) => <Card key={key}><CardContent className="flex items-start justify-between gap-4 p-5"><div><p className="text-sm font-medium text-muted-foreground">{label}</p><p className="mt-3 text-3xl font-black tracking-tight">{data.metrics[key].toLocaleString("en-IN")}</p><p className="mt-1 text-xs text-muted-foreground">{description}</p></div><span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${tone}`}><Icon className="h-5 w-5" /></span></CardContent></Card>)}
          </section>

          <Card>
            <CardHeader><CardTitle>Daily activity</CardTitle><CardDescription>{data.period.label}. Visitors are unique browser IDs; page views and bot activity are event counts.</CardDescription></CardHeader>
            <CardContent>
              {data.daily.length === 0 ? <p className="rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">No traffic recorded for this period yet.</p> : <div className="space-y-4">{data.daily.map((day) => <div key={day.date} className="grid gap-2 sm:grid-cols-[90px_1fr_190px] sm:items-center"><span className="text-xs font-semibold text-muted-foreground">{day.date}</span><div className="space-y-1.5"><div className="h-2 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-blue-500" style={{ width: `${Math.max(2, (day.visitors / maxDaily) * 100)}%` }} /></div><div className="h-2 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-emerald-500" style={{ width: `${Math.max(2, (day.pageViews / maxDaily) * 100)}%` }} /></div></div><div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"><span><span className="font-semibold text-blue-700">{day.visitors}</span> visitors</span><span><span className="font-semibold text-emerald-700">{day.pageViews}</span> views</span><span><span className="font-semibold text-violet-700">{day.bots}</span> bots</span><span><span className="font-semibold text-red-700">{day.suspicious}</span> suspicious</span></div></div>)}</div>}
              <div className="mt-5 flex flex-wrap gap-4 border-t pt-4 text-xs text-muted-foreground"><span><span className="mr-1 inline-block h-2 w-2 rounded-full bg-blue-500" />Visitors</span><span><span className="mr-1 inline-block h-2 w-2 rounded-full bg-emerald-500" />Page views</span></div>
            </CardContent>
          </Card>

          <section className="grid gap-4 xl:grid-cols-[1fr_1.6fr]">
            <Card><CardHeader><CardTitle>Top threat paths</CardTitle><CardDescription>Common paths that triggered security detection.</CardDescription></CardHeader><CardContent>{data.topThreatPaths.length === 0 ? <p className="text-sm text-muted-foreground">No suspicious probes detected.</p> : <div className="space-y-3">{data.topThreatPaths.map((item) => <div key={item.path} className="flex items-center justify-between gap-4 rounded-lg border px-3 py-2.5"><code className="min-w-0 truncate text-xs">{item.path}</code><Badge variant="destructive">{item.count}</Badge></div>)}</div>}</CardContent></Card>
            <Card><CardHeader><CardTitle>Recent security events</CardTitle><CardDescription>Latest 100 signals · isolated errors are informational · times in IST.</CardDescription></CardHeader><CardContent className="p-0"><div className="overflow-x-auto"><Table><TableHeader><TableRow><TableHead>Time</TableHead><TableHead>Request</TableHead><TableHead>Signal</TableHead><TableHead>Source / client</TableHead></TableRow></TableHeader><TableBody>{data.recentEvents.length === 0 ? <TableRow><TableCell colSpan={4} className="h-24 text-center text-muted-foreground">No security events detected.</TableCell></TableRow> : data.recentEvents.filter(event => event.source.toLowerCase().includes(source.toLowerCase())).map((event) => <TableRow key={event.id}><TableCell className="whitespace-nowrap text-xs text-muted-foreground">{formatDateTime(event.createdAt)}</TableCell><TableCell><div className="flex items-center gap-2"><Badge variant="outline">{event.statusCode ?? "—"}</Badge><code className="max-w-[260px] truncate text-xs">{event.method} {event.path}</code></div></TableCell><TableCell><Badge variant={event.threatType === "suspicious_probe" ? "destructive" : "secondary"}>{threatLabel(event.threatType)}</Badge></TableCell><TableCell className="whitespace-nowrap text-xs text-muted-foreground"><span className="block font-medium text-foreground">{event.source}</span>{event.userAgentFamily}{event.isBot ? " · bot" : ""}</TableCell></TableRow>)}</TableBody></Table></div></CardContent></Card>
          </section>

          <Card className="border-blue-200 bg-blue-50/60"><CardContent className="flex gap-3 p-5 text-sm text-blue-950"><Eye className="mt-0.5 h-5 w-5 shrink-0 text-blue-700" /><p>{data.privacyNote} A bot label is heuristic, so use repeated patterns and rate-limit/auth-failure counts as signals—not proof that a person is malicious.</p></CardContent></Card>
        </> : null}
      </div>
    </AdminDashboardLayout>
  );
}

export default AdminObservability;
