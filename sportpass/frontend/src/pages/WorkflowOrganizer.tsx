import { WorkflowWorkspaceHeader } from "@/components/WorkflowWorkspaceHeader";
import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Calendar, CalendarDays, FileText, ExternalLink, LogOut, Plus, Search, MapPin, LayoutDashboard, ArrowUpRight } from "lucide-react";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { StatCard } from "@/components/StatCard";
import { Badge } from "@/components/ui/badge";
import motorsportHero from "@/assets/event-motorsport.jpg";
import { Button } from "@/components/ui/button";

import WorkflowEventSetup, { defaultSetup, type EventSetup } from "./WorkflowEventSetup";

export type WorkflowProgramme = { setup?: EventSetup; id: string; name: string; about: string; venue: string; date: string; eligibility: string; status: "Draft" | "Published" };
const seed: WorkflowProgramme[] = [
  { id: "ffs-india-2026", name: "FFS India Season 7", about: "FFS INDIA Season 7 will be organised at Kari Motor Speedways in the month of November 2026. The competition is organised for the combustion and electric categories and involves students in designing, engineering and building their own Formula Prototype Car.", venue: "Kari Motor Speedways, Coimbatore", date: "November 2026", eligibility: "Student teams representing a college or university may participate in the combustion or electric category. Each team should provide a Team Captain and Team Manager as the primary event contacts.", status: "Published" },
  { id: "fkdc-season-9", name: "FKDC Season 9", about: "Student go-kart design and development programme.", venue: "", date: "", eligibility: "Student engineering teams.", status: "Draft" },
  { id: "fmae-baja-2026", name: "FMAE Baja", about: "Student off-road vehicle programme.", venue: "", date: "", eligibility: "Student engineering teams.", status: "Draft" },
];
export function readProgrammes(): WorkflowProgramme[] {
  try { const saved = JSON.parse(sessionStorage.getItem("workflow-organizer-programmes") || "null"); return Array.isArray(saved) ? saved : seed; } catch { return seed; }
}
const empty: WorkflowProgramme = { id: "", name: "", about: "", venue: "", date: "", eligibility: "", status: "Draft" };
const input = "mt-2 w-full rounded-lg border bg-card px-3 py-2.5 text-sm";
export default function WorkflowOrganizer() {
  const [params, setParams] = useSearchParams();
  const [events, setEvents] = useState(readProgrammes);
  const [draft, setDraft] = useState<WorkflowProgramme>(empty);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("All events");
  const [notice, setNotice] = useState("");
  const editing = params.get("mode") === "edit";
  const preview = events.find(event => event.id === params.get("preview"));
  const save = (next: WorkflowProgramme[]) => { setEvents(next); sessionStorage.setItem("workflow-organizer-programmes", JSON.stringify(next)); };
  const edit = (event: WorkflowProgramme) => { setDraft({ ...event }); setParams({ mode: "edit" }); };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!draft.name.trim() || !draft.about.trim()) return;
    const config = draft.setup;
    if (config) {
      const f = config.fields;
      if ((f.endDate && draft.date && f.endDate < draft.date) || (f.registrationOpen && f.registrationClose && f.registrationClose < f.registrationOpen)) { setNotice("Check the dates: closing and end dates must follow opening and start dates."); return; }
      if (f.minMembers && f.maxMembers && Number(f.minMembers) > Number(f.maxMembers)) { setNotice("Maximum members must be at least the minimum."); return; }
      if (config.phases.some(phase => !phase.name.trim() || (phase.opens && phase.deadline && phase.deadline < phase.opens))) { setNotice("Each phase needs a name and a deadline after its opening date."); return; }
    }
    const record = { ...draft, name: draft.name.trim(), id: draft.id || "programme-" + crypto.randomUUID() };
    save(draft.id ? events.map(item => item.id === draft.id ? record : item) : [...events, record]);
    setParams({ preview: record.id }); setNotice("Event saved. Continue to preview or manage it.");
  };
  const filteredEvents = events.filter(event => event.name.toLowerCase().includes(search.toLowerCase()) && (filter === "All events" || event.status === filter));
  return <div className="min-h-screen bg-muted/30 text-foreground">
    <WorkflowWorkspaceHeader workspaceLabel="Organizer workspace" subtitle="Plan, publish, and run your events" name="FMAE" role="Organiser" publicHref="/workflows/events" onLogout={() => { sessionStorage.removeItem("sportpass_ffs_organizer_demo_authenticated"); window.location.assign("/login"); }} />
    <main className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
      {!editing && !preview && <section className="flex flex-wrap items-end justify-between gap-4"><div><h1 className="text-lg font-black tracking-tight">Event overview</h1><p className="mt-1 text-sm text-muted-foreground">Plan, publish and manage your programmes with SportPass Workflows.</p></div><Button className="gap-2" onClick={() => edit(empty)}><Plus className="h-4 w-4" />Create event</Button></section>}
      {(editing || preview) && <div><Button variant="ghost" onClick={() => setParams({})}>← All events</Button><h1 className="mt-2 text-3xl font-black tracking-tight">{editing ? draft.id ? "Edit event" : "Create event" : "Event preview"}</h1></div>}
      {notice && <p role="status" className="rounded-lg border border-orange-200 bg-orange-50 p-3 text-sm">{notice}</p>}
      {editing ? <form onSubmit={submit} className="rounded-xl border bg-card p-6"><h2 className="font-semibold">Event information</h2><div className="mt-5 grid gap-5 sm:grid-cols-2">
        <label className="text-xs font-medium sm:col-span-2">Event name *<input className={input} required value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
        <label className="text-xs font-medium">Venue<input className={input} value={draft.venue} onChange={e => setDraft({ ...draft, venue: e.target.value })} /></label>
        <label className="text-xs font-medium">Event start date<input type="date" className={input} value={draft.date} onChange={e => setDraft({ ...draft, date: e.target.value })} /></label>
        <label className="text-xs font-medium sm:col-span-2">About the event *<textarea rows={4} required className={input} value={draft.about} onChange={e => setDraft({ ...draft, about: e.target.value })} /></label>
        <label className="text-xs font-medium sm:col-span-2">Eligibility<textarea rows={2} className={input} value={draft.eligibility} onChange={e => setDraft({ ...draft, eligibility: e.target.value })} /></label>
      </div><WorkflowEventSetup value={draft.setup || defaultSetup()} onChange={setup => setDraft({ ...draft, setup })} /><div className="mt-5 flex gap-3"><Button type="submit">Save & preview</Button><Button type="button" variant="outline" onClick={() => setParams({})}>Cancel</Button></div></form> : preview ? <>
        <button onClick={() => setParams({})} className="text-sm text-orange-700">← All events</button>
        <section className="overflow-hidden rounded-xl border bg-card"><div className="bg-slate-950 p-8 text-white"><p className="text-xs uppercase tracking-widest text-orange-300">Hosted by FMAE · {preview.status}</p><h2 className="mt-3 text-3xl font-bold">{preview.name}</h2><p className="mt-3 text-sm text-slate-300">{preview.venue || "Venue to be announced"} · {preview.date || "Date to be announced"}</p></div><div className="space-y-5 p-6"><div><h3 className="font-semibold">About the event</h3><p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-muted-foreground">{preview.about}</p></div><div><h3 className="font-semibold">Eligibility</h3><p className="mt-2 text-sm text-muted-foreground">{preview.eligibility || "To be confirmed"}</p></div></div></section>
        <section className="rounded-xl border bg-card p-6"><h3 className="font-semibold">Event setup</h3><dl className="mt-4 grid gap-4 text-sm sm:grid-cols-2">{Object.entries(preview.setup?.fields || {}).filter(([,value]) => value).map(([key,value]) => <div key={key}><dt className="text-xs capitalize text-muted-foreground">{key.replace(/([A-Z])/g, " $1")}</dt><dd className="mt-1 whitespace-pre-wrap break-words">{value}</dd></div>)}</dl><h4 className="mt-6 font-semibold">Submission phases</h4>{preview.setup?.phases.length ? preview.setup.phases.map((phase,index) => <div key={index} className="mt-3 rounded-lg bg-muted/30 p-4 text-sm"><p className="font-medium">{index+1}. {phase.name}</p><p className="mt-1 whitespace-pre-wrap text-muted-foreground">{phase.instructions}</p><p className="mt-2 text-xs">{phase.opens || "Opening date not set"} → {phase.deadline || "Deadline not set"} · {phase.types} · {phase.maxSize} MB · {phase.resubmissions}</p></div>) : <p className="mt-2 text-sm text-muted-foreground">No submission phases configured.</p>}{preview.setup?.fields.payments === "Enabled" && <><h4 className="mt-5 font-semibold">Instalments</h4>{preview.setup.instalments.map((item,index) => <p key={index} className="mt-2 text-sm">{item.name} · ₹{item.amount || "Amount not set"} · {item.due || "Due date not set"}</p>)}</>}</section>
        <div className="flex flex-wrap gap-3"><Button variant="outline" onClick={() => edit(preview)}>Edit event</Button>{preview.status === "Draft" && <Button onClick={() => { save(events.map(item => item.id === preview.id ? { ...item, status: "Published" } : item)); setNotice("Event published to the public programmes page."); }}>Publish event</Button>}<Button asChild><Link to={"/workflows/events/" + preview.id + "/organizer-dashboard"}>Manage event →</Link></Button></div>
      </> : <>
        <section><div className="mb-3"><h2 className="text-lg font-black tracking-tight">At a glance</h2><p className="text-sm text-muted-foreground">Your published programmes and drafts at a glance.</p></div><div className="grid gap-4 sm:grid-cols-3"><StatCard icon={Calendar} label="All events" value={String(events.length)} /><StatCard icon={CalendarDays} label="Published events" value={String(events.filter(e => e.status === "Published").length)} /><StatCard icon={FileText} label="Draft events" value={String(events.filter(e => e.status === "Draft").length)} /></div></section>
        <section className="overflow-hidden rounded-2xl border bg-card shadow-sm">
          <div className="border-b p-5 sm:p-6">
            <div className="flex items-center gap-2"><CalendarDays className="h-5 w-5 text-primary" /><h2 className="text-xl font-black tracking-tight">Your events</h2><Badge variant="secondary">{filteredEvents.length}</Badge></div>
            <p className="mt-1 text-sm text-muted-foreground">Manage your programmes, registration forms and submission schedules.</p>
            <div className="mt-5 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
              <div className="relative w-full lg:max-w-sm"><Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><input aria-label="Search events" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search your events" className="h-10 w-full rounded-lg border border-input bg-background pl-9 pr-3 text-sm outline-none focus:border-primary focus:ring-2 focus:ring-primary/20" /></div>
              <div className="flex gap-1 overflow-x-auto rounded-lg bg-muted/60 p-1" aria-label="Filter events">{["All events","Published","Draft"].map(item => <button type="button" key={item} aria-pressed={filter === item} onClick={() => setFilter(item)} className={`whitespace-nowrap rounded-md px-3 py-1.5 text-sm font-semibold transition-colors ${filter === item ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"}`}>{item === "Draft" ? "Drafts" : item}</button>)}</div>
            </div>
          </div>
          <div className="grid gap-4 p-4 sm:p-5 xl:grid-cols-2">{filteredEvents.map(event => <article key={event.id} className="group overflow-hidden rounded-xl border bg-background transition-all hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-md">
            <div className="relative h-36 overflow-hidden bg-muted sm:h-40"><img src={event.setup?.fields.cover || motorsportHero} alt="" className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105" onError={e => { e.currentTarget.onerror = null; e.currentTarget.src = motorsportHero; }} /><div className="absolute inset-0 bg-gradient-to-t from-black/70 via-black/10 to-transparent" /><div className="absolute inset-x-3 bottom-3 flex items-center justify-between gap-2"><Badge className="border-white/20 bg-black/55 text-white">Motorsport</Badge><Badge variant={event.status === "Published" ? "default" : "secondary"}>{event.status}</Badge></div></div>
            <div className="p-4 sm:p-5"><h3 className="text-lg font-black tracking-tight">{event.name}</h3><div className="mt-2 space-y-1 text-sm text-muted-foreground"><p className="flex items-center gap-2"><Calendar className="h-3.5 w-3.5 shrink-0 text-primary" />{event.date || "Date to be announced"}</p><p className="flex items-center gap-2"><MapPin className="h-3.5 w-3.5 shrink-0 text-primary" />{event.venue || "Venue to be announced"}</p></div><p className="mt-4 line-clamp-2 text-sm leading-6 text-muted-foreground">{event.about}</p><div className="mt-5 flex flex-wrap gap-2"><Button variant="outline" className="flex-1" onClick={() => edit(event)}>Edit event</Button><Button asChild className="flex-1 gap-2"><Link to={"/workflows/events/" + event.id + "/organizer-dashboard"}><LayoutDashboard className="h-4 w-4" /> Manage <ArrowUpRight className="ml-auto h-4 w-4" /></Link></Button><Button variant="ghost" onClick={() => setParams({ preview: event.id })}>Preview</Button></div></div>
          </article>)}</div>
          {filteredEvents.length === 0 && <div className="p-12 text-center"><p className="font-semibold">No matching events</p><Button variant="ghost" onClick={() => { setSearch(""); setFilter("All events"); }}>Clear filters</Button></div>}
        </section>
      </>}
    </main>
  </div>;
}
