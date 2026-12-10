import { useMemo, useState } from "react";
import { ArrowLeft, CalendarDays, ChevronLeft, ChevronRight, FileText, Hash, MapPin, Printer, Search, Share2, X } from "lucide-react";
import { useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";

import { Layout } from "@/components/Layout";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { usePublicStartList } from "@/hooks/useAllocations";
import { buildStartListPrintDocument } from "@/lib/start-list-print";

function formatDate(value: string): string {
  const date = new Date(`${value}T00:00:00`);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "long", year: "numeric" });
}

const PublicEventStartList = () => {
  const { eventId } = useParams();
  const navigate = useNavigate();
  const { data, isLoading, isError, refetch } = usePublicStartList(eventId || "");
  const [search, setSearch] = useState("");
  const [group, setGroup] = useState("all");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);

  const entries = useMemo(() => data?.entries ?? [], [data?.entries]);
  const groups = data?.groups ?? [];
  const normalized = search.trim().toLowerCase();
  const filtered = useMemo(() => entries.filter((entry) => {
    const matchesSearch = !normalized || entry.displayName.toLowerCase().includes(normalized) || String(entry.bibNumber).includes(normalized);
    const matchesGroup = group === "all" || entry.groupId === group;
    return matchesSearch && matchesGroup;
  }), [entries, group, normalized]);
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const safePage = Math.min(page, totalPages);
  const visible = filtered.slice((safePage - 1) * pageSize, safePage * pageSize);

  const share = async () => {
    const url = window.location.href;
    try { if (navigator.share) await navigator.share({ title: `${data?.event.title ?? "Event"} start list`, url }); else await navigator.clipboard.writeText(url); toast.success("Start-list link copied."); } catch (error) { if (error instanceof DOMException && error.name === "AbortError") return; toast.error("Could not share the start list."); }
  };

  if (isLoading) return <Layout><div className="flex min-h-[55vh] items-center justify-center px-4"><p className="text-sm text-muted-foreground">Loading start list…</p></div></Layout>;
  if (isError || !data) return <Layout><div className="mx-auto flex min-h-[55vh] max-w-xl flex-col items-center justify-center px-4 py-16 text-center"><FileText className="h-8 w-8 text-primary" /><h1 className="mt-5 text-2xl font-black">Could not load the start list</h1><p className="mt-2 text-sm leading-6 text-muted-foreground">Check your connection and try again. If the list has not been released, it will appear here when the organizer publishes it.</p><div className="mt-6 flex flex-wrap justify-center gap-2"><Button variant="outline" onClick={() => void refetch()}>Try again</Button><Button variant="ghost" onClick={() => navigate(eventId ? `/event/${eventId}` : "/")}><ArrowLeft className="mr-2 h-4 w-4" /> Back to event</Button></div></div></Layout>;
  if (!data.published) return <Layout><div className="mx-auto flex min-h-[55vh] max-w-xl flex-col items-center justify-center px-4 py-16 text-center"><FileText className="h-8 w-8 text-muted-foreground" /><h1 className="mt-5 text-2xl font-black">Start list not released</h1><p className="mt-2 text-sm leading-6 text-muted-foreground">The organizer will publish category-wise starting order here when it is ready.</p><Button variant="outline" className="mt-6" onClick={() => navigate(eventId ? `/event/${eventId}` : "/")}><ArrowLeft className="mr-2 h-4 w-4" /> Back to event</Button></div></Layout>;

  const printList = () => {
    const printWindow = window.open("", "_blank");
    if (!printWindow) { toast.error("Allow pop-ups to print the complete start list."); return; }
    printWindow.document.write(buildStartListPrintDocument(
      data.event.title,
      data.event.date,
      data.event.location,
      data.numberLabel,
      entries.map((entry) => ({
        position: entry.position,
        bibNumber: entry.bibNumber,
        participantName: entry.displayName,
        groupLabel: entry.groupLabel,
        categoryName: entry.categoryName,
      })),
    ));
    printWindow.document.close();
  };

  return <Layout>
    <div className="min-h-screen bg-muted/20"><div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-6 lg:py-10">
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3 print:hidden"><Button variant="ghost" className="-ml-3 gap-2 text-muted-foreground" onClick={() => navigate(`/event/${encodeURIComponent(data.event.id)}`)}><ArrowLeft className="h-4 w-4" /> Event page</Button><div className="flex gap-2"><Button variant="outline" size="sm" onClick={() => void share()}><Share2 className="mr-2 h-4 w-4" /> Share</Button><Button variant="outline" size="sm" onClick={printList}><Printer className="mr-2 h-4 w-4" /> Print / Save PDF</Button></div></div>
      <header className="overflow-hidden rounded-3xl bg-slate-950 text-white shadow-lg"><div className="h-1 bg-primary" /><div className="grid gap-8 p-6 sm:p-8 lg:grid-cols-[minmax(0,1fr)_220px] lg:items-end lg:p-10"><div><div className="flex flex-wrap items-center gap-2"><Badge className="border-emerald-400/30 bg-emerald-400/15 text-emerald-200 hover:bg-emerald-400/15">Published start list</Badge><span className="text-xs font-bold uppercase tracking-[0.16em] text-slate-400">Version {data.version ?? "—"}</span></div><p className="mt-5 text-xs font-bold uppercase tracking-[0.18em] text-primary">Category-wise starting order</p><h1 className="mt-2 text-3xl font-black tracking-tight sm:text-4xl">{data.event.title}</h1><div className="mt-5 flex flex-wrap gap-x-5 gap-y-2 text-sm text-slate-300"><span className="inline-flex items-center gap-2"><CalendarDays className="h-4 w-4 text-primary" />{formatDate(data.event.date)}</span><span className="inline-flex items-center gap-2"><MapPin className="h-4 w-4 text-primary" />{data.event.location}</span></div></div><div className="rounded-2xl border border-white/10 bg-white/5 p-5"><p className="text-xs font-bold uppercase tracking-[0.16em] text-slate-400">Participants</p><p className="mt-2 text-4xl font-black">{entries.length.toLocaleString("en-IN")}</p><p className="mt-1 text-sm text-slate-300">in the published order</p></div></div></header>

      <Alert className="mt-5 border-primary/20 bg-primary/[0.035]"><AlertDescription className="flex items-start gap-2 text-sm leading-6 text-muted-foreground"><Hash className="mt-0.5 h-4 w-4 shrink-0 text-primary" />Starting position is separate from the assigned {data.numberLabel.toLowerCase()}. Use the position to find where a participant starts, and the {data.numberLabel.toLowerCase()} for race-day identification.</AlertDescription></Alert>

      <section className="mt-8 overflow-hidden rounded-2xl border bg-card shadow-sm"><div className="border-b p-4 sm:p-5"><div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between"><div><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Published list</p><h2 className="mt-1 text-2xl font-black tracking-tight">Find your starting position</h2><p className="mt-1 text-sm text-muted-foreground">Search by participant or {data.numberLabel.toLowerCase()}.</p></div><div className="grid gap-3 sm:grid-cols-[minmax(260px,1fr)_220px] lg:w-[570px]"><div className="relative"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input aria-label="Search start list" placeholder={`Name or ${data.numberLabel.toLowerCase()}…`} value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} className="pl-9 pr-9" />{search && <button type="button" aria-label="Clear search" onClick={() => { setSearch(""); setPage(1); }} className="absolute right-2 top-1/2 flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground hover:bg-muted"><X className="h-4 w-4" /></button>}</div><Select value={group} onValueChange={(value) => { setGroup(value); setPage(1); }}><SelectTrigger aria-label="Filter by start group"><SelectValue placeholder="All groups" /></SelectTrigger><SelectContent><SelectItem value="all">All groups</SelectItem>{groups.map((item) => <SelectItem key={item.id} value={item.id}>{item.label}</SelectItem>)}</SelectContent></Select></div></div><div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t pt-4"><p className="text-sm text-muted-foreground"><strong className="text-foreground">{filtered.length.toLocaleString("en-IN")}</strong> of {entries.length.toLocaleString("en-IN")} participants</p>{(search || group !== "all") && <Button variant="ghost" size="sm" onClick={() => { setSearch(""); setGroup("all"); setPage(1); }}><X className="mr-2 h-3.5 w-3.5" /> Clear filters</Button>}</div></div>
        <div className="hidden overflow-x-auto md:block"><Table><TableHeader><TableRow className="bg-muted/30"><TableHead className="w-[140px] px-6">Position</TableHead><TableHead>{data.numberLabel}</TableHead><TableHead>Participant</TableHead><TableHead>Group</TableHead><TableHead>Category</TableHead></TableRow></TableHeader><TableBody>{visible.map((entry) => <TableRow key={`${entry.groupId}-${entry.position}-${entry.bibNumber}`}><TableCell className="px-6"><span className="inline-flex min-w-14 items-center justify-center rounded-lg bg-primary/10 px-3 py-2 font-mono text-lg font-black text-primary">{entry.position}</span></TableCell><TableCell className="font-mono font-bold">{entry.bibNumber}</TableCell><TableCell className="font-semibold">{entry.displayName}</TableCell><TableCell>{entry.groupLabel}</TableCell><TableCell><Badge variant="outline">{entry.categoryName || "General admission"}</Badge></TableCell></TableRow>)}</TableBody></Table></div>
        <div className="divide-y md:hidden">{visible.map((entry) => <article key={`${entry.groupId}-${entry.position}-${entry.bibNumber}`} className="flex items-start gap-4 p-4"><span className="flex min-h-14 min-w-14 shrink-0 items-center justify-center rounded-xl bg-primary/10 px-3 font-mono text-xl font-black text-primary">{entry.position}</span><div className="min-w-0 flex-1"><p className="font-bold">{entry.displayName}</p><p className="mt-1 text-sm text-muted-foreground">{data.numberLabel} {entry.bibNumber} · {entry.groupLabel}</p><Badge variant="outline" className="mt-2">{entry.categoryName || "General admission"}</Badge></div></article>)}</div>
        {filtered.length > 25 && <div className="flex flex-col gap-3 border-t bg-muted/20 px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-5 print:hidden"><div className="flex items-center gap-2 text-sm text-muted-foreground"><span>Rows</span><Select value={String(pageSize)} onValueChange={(value) => { setPageSize(Number(value)); setPage(1); }}><SelectTrigger className="h-8 w-20" aria-label="Rows per page"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="25">25</SelectItem><SelectItem value="50">50</SelectItem><SelectItem value="100">100</SelectItem></SelectContent></Select><span>per page</span></div><div className="flex items-center gap-3"><span className="text-sm text-muted-foreground">Page {safePage} of {totalPages}</span><Button variant="outline" size="sm" disabled={safePage <= 1} onClick={() => setPage((current) => Math.max(1, current - 1))}><ChevronLeft className="mr-1 h-4 w-4" /> Previous</Button><Button variant="outline" size="sm" disabled={safePage >= totalPages} onClick={() => setPage((current) => Math.min(totalPages, current + 1))}>Next <ChevronRight className="ml-1 h-4 w-4" /></Button></div></div>}
      </section>
    </div></div>
  </Layout>;
};

export default PublicEventStartList;
