import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiRequest } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';

type Health = { checkedAt: string; deploymentVersion: string | null; checks: { key: string; label: string; status: string; detail: string }[] };
type Event = { id: string; requestId: string | null; createdAt: string; method: string; path: string; statusCode: number | null; signal: string | null; source: string; responseTimeMs: number | null; reason: string };
type History = { events: Event[]; hasMore: boolean; before: string; offset: number; limit: number };
const date = (v: string) => new Intl.DateTimeFormat('en-IN', { timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'medium' }).format(new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(v) ? v : `${v}Z`));
const empty = { path: '', source: '', signal: '', status: '', request_id: '' };

export function SecurityInvestigation({ period }: { period: string }) {
  const [draft, setDraft] = useState(empty);
  const [filters, setFilters] = useState(empty);
  const [paging, setPaging] = useState({ offset: 0, before: '' });
  const [selected, setSelected] = useState<Event | null>(null);
  const health = useQuery({ queryKey: ['admin', 'security-health'], queryFn: () => apiRequest<Health>('/admin/observability/health'), retry: false });
  const query = new URLSearchParams({ period, offset: String(paging.offset), limit: '50' });
  Object.entries(filters).forEach(([key, value]) => { if (value.trim()) query.set(key, value.trim()); });
  if (paging.before) query.set('before', paging.before);
  const history = useQuery({ queryKey: ['admin', 'security-events', query.toString()], queryFn: () => apiRequest<History>(`/admin/observability/events?${query}`), retry: false });
  function download() {
    if (!history.data || !health.data) return;
    const report = { schemaVersion: 1, exportedAt: new Date().toISOString(), period,
      coverage: 'Current filtered page only, at most 50 events. Application data only. Edge feed, paths, filter values, headers, bodies and credentials excluded. Older events may lack request IDs.',
      offset: history.data.offset, hasMore: history.data.hasMore, before: history.data.before, health: health.data,
      events: history.data.events.map(({ id, requestId, createdAt, method, statusCode, signal, source, responseTimeMs }) => ({ id, requestId, createdAt, method, statusCode, signal, source, responseTimeMs })) };
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
    const link = document.createElement('a'); link.href = url; link.download = 'sportpass-security-diagnostics.json'; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <>
    <Card><CardHeader><CardTitle>Security health</CardTitle><CardDescription>Observed configuration and coverage gaps. Unknown does not mean protected.</CardDescription></CardHeader><CardContent>
      {health.isPending ? <p>Checking security health…</p> : health.isError ? <p role="alert">Security health unavailable. Refresh to retry.</p> : <><div className="grid gap-3 sm:grid-cols-2">{health.data.checks.map(check => <div key={check.key} className="rounded-lg border p-4"><h3 className="font-medium">{check.label} <Badge variant={check.status === 'disabled' ? 'destructive' : 'secondary'}>{check.status.replaceAll('_', ' ')}</Badge></h3><p className="mt-2 text-sm text-muted-foreground">{check.detail}</p></div>)}</div><p className="mt-3 text-xs text-muted-foreground">Checked {date(health.data.checkedAt)} IST · Deployment {health.data.deploymentVersion ?? 'unknown'}</p></>}
    </CardContent></Card>
    <Card><CardHeader><CardTitle>Investigate event history</CardTitle><CardDescription>Search stored application requests in the selected period. Up to 30 days; 50 events per page. Narrow filters beyond 10,000 results. Times in IST.</CardDescription></CardHeader><CardContent className="space-y-4">
      <form className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" onSubmit={e => { e.preventDefault(); setFilters(draft); setPaging({ offset: 0, before: '' }); }}>
        {(['path', 'source', 'request_id'] as const).map(key => <label key={key} className="text-sm">{key === 'request_id' ? 'Request ID' : key === 'path' ? 'Route or path' : 'Source label'}<input className="mt-1 h-10 w-full rounded-md border bg-background px-3" value={draft[key]} maxLength={key === 'path' ? 240 : 80} onChange={e => setDraft({ ...draft, [key]: e.target.value })} /></label>)}
        <label className="text-sm">Signal<select className="mt-1 h-10 w-full rounded-md border bg-background px-3" value={draft.signal} onChange={e => setDraft({ ...draft, signal: e.target.value })}><option value="">All signals and requests</option>{['suspicious_probe', 'auth_failure', 'access_denied', 'rate_limited'].map(s => <option key={s} value={s}>{s.replaceAll('_', ' ')}</option>)}</select></label>
        <label className="text-sm">HTTP status<input type="number" min={100} max={599} className="mt-1 h-10 w-full rounded-md border bg-background px-3" value={draft.status} onChange={e => setDraft({ ...draft, status: e.target.value })} /></label>
        <div className="flex items-end gap-2"><Button type="submit">Search events</Button><Button type="button" variant="outline" onClick={() => { setDraft(empty); setFilters(empty); setPaging({ offset: 0, before: '' }); }}>Clear</Button></div>
      </form>
      {history.isPending ? <p>Loading event history…</p> : history.isError ? <p role="alert">Could not load events. Check the request ID and filters, then retry.</p> : <>
        {!history.data.events.length && <p className="py-6 text-sm text-muted-foreground">No events match these filters.</p>}
        <div className="divide-y">{history.data.events.map(event => <button key={event.id} className="flex w-full flex-wrap items-center gap-2 py-3 text-left hover:bg-muted/50" onClick={() => setSelected(event)}><span className="text-xs text-muted-foreground">{date(event.createdAt)}</span><Badge variant="outline">{event.statusCode ?? '—'}</Badge><code className="min-w-0 flex-1 break-all text-xs">{event.method} {event.path}</code><span className="text-xs">{event.signal?.replaceAll('_', ' ') ?? 'request'} · {event.source}</span><span className="text-xs underline">Details</span></button>)}</div>
        <div className="flex flex-wrap items-center gap-3"><Button variant="outline" disabled={!paging.offset} onClick={() => setPaging({ before: history.data.before, offset: Math.max(0, paging.offset - 50) })}>Previous</Button><span className="text-sm">Page {paging.offset / 50 + 1}</span><Button variant="outline" disabled={!history.data.hasMore || paging.offset >= 10000} onClick={() => setPaging({ before: history.data.before, offset: paging.offset + 50 })}>Next</Button><Button variant="outline" disabled={!health.data || health.isError || health.isFetching || history.isFetching} onClick={download}>Download diagnostic report</Button></div><p className="text-xs text-muted-foreground">Export includes this page and security health only. Paths and search values are excluded to protect private data.</p>
      </>}
    </CardContent></Card>
    <Sheet open={!!selected} onOpenChange={open => { if (!open) setSelected(null); }}><SheetContent className="overflow-y-auto"><SheetHeader><SheetTitle>Event investigation</SheetTitle><SheetDescription>Correlate with protected server logs. A signal alone is not proof of compromise.</SheetDescription></SheetHeader>{selected && <dl className="mt-6 space-y-4 break-words text-sm">{[['Time', `${date(selected.createdAt)} IST`], ['Request ID', selected.requestId ?? 'Unavailable — older event'], ['Request', `${selected.method} ${selected.path}`], ['Status', String(selected.statusCode ?? 'unknown')], ['Source', selected.source], ['Duration', `${selected.responseTimeMs ?? 'unknown'} ms`], ['Evidence', selected.reason]].map(([label, value]) => <div key={label}><dt className="font-medium">{label}</dt><dd className="mt-1 text-muted-foreground">{value}</dd></div>)}<Button variant="outline" onClick={() => { setDraft({ ...empty, source: selected.source }); setFilters({ ...empty, source: selected.source }); setPaging({ offset: 0, before: '' }); setSelected(null); }}>Show related source events</Button></dl>}</SheetContent></Sheet>
  </>;
}
