import { WorkflowWorkspaceHeader } from "@/components/WorkflowWorkspaceHeader";
import { WorkflowExtensionRequest, type WorkflowExtensionRequestData } from "@/components/WorkflowExtensionRequest";
import { WorkflowTeamRoster } from "@/components/WorkflowTeamRoster";
import { WorkflowApplicationStatus } from "@/components/WorkflowApplicationStatus";
import { WorkflowPaymentReview } from "@/components/WorkflowPaymentReview";
import { WorkflowOrganizerPayments } from "@/components/WorkflowOrganizerPayments";
import { paymentSummary, saveApproval, useApprovalSnapshot } from "@/lib/workflowApprovalState";
import { useEffect, useState, type FormEvent } from "react";
import { FileText, MessageSquare, Users, ArrowUpRight, ArrowLeft, LayoutDashboard, CalendarDays, CreditCard, Clock3 } from "lucide-react";
import { Link, useNavigate, useSearchParams, useParams } from "react-router-dom";
import { Button } from "@/components/ui/button";

import { readProgrammes } from "./WorkflowOrganizer";
import { readSubmissionState, readWorkflowMessages, writeSubmissionState, writeWorkflowMessages, type WorkflowMessage } from "@/lib/workflowDemoStore";

const navigation = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "teams", label: "Team registrations", icon: Users },
  { id: "submissions", label: "Submissions", icon: FileText },
  { id: "extensions", label: "Extensions", icon: Clock3 },
  { id: "messages", label: "Messages & announcements", icon: MessageSquare },
  { id: "schedule", label: "Programme schedule", icon: CalendarDays },
  { id: "payments", label: "Payments", icon: CreditCard },
];
const initialTeams = [
  { id: "apex", name: "Apex E-Motorsports", college: "Kumaraguru College of Technology", city: "Coimbatore", category: "Electric", members: 25, captain: "Aarav Menon", email: "aarav@apexemotorsports.in", manager: "Ishita Rao", advisor: "Dr. R. Kannan", status: "Under review", registrationId: "FFS7-APX-024", submittedAt: "12 Aug 2026 · 18:42 IST", lastUpdated: "12 Aug 2026 · 18:42 IST", paymentStatus: "Awaiting confirmation" },
  { id: "vjti", name: "VJTI Racing", college: "Veermata Jijabai Technological Institute", city: "Mumbai", category: "Combustion", members: 25, captain: "Rohan Desai", email: "rohan@example.com", manager: "Priya Shah", advisor: "Dr. S. Patil", status: "Changes requested", registrationId: "FFS7-VJT-018", submittedAt: "10 Aug 2026 · 12:15 IST", lastUpdated: "13 Aug 2026 · 09:20 IST", paymentStatus: "Pending" },
  { id: "nitk", name: "NITK Formula", college: "National Institute of Technology Karnataka", city: "Surathkal", category: "Electric", members: 22, captain: "Ananya Rao", email: "ananya@example.com", manager: "Arjun Kumar", advisor: "Dr. M. Rao", status: "Approved", registrationId: "FFS7-NIT-011", submittedAt: "07 Aug 2026 · 16:05 IST", lastUpdated: "09 Aug 2026 · 11:30 IST", paymentStatus: "Confirmed" },
];
const teamRosterSeed = (team: typeof initialTeams[number]) => [
  { name: team.captain, email: team.email, role: "Captain" },
  { name: team.manager, email: `${team.manager.toLowerCase().replace(/[^a-z]+/g, ".")}@team.example`, role: "Manager" },
  { name: team.advisor, email: `${team.id}.advisor@example.com`, role: "Faculty Advisor" },
  ...Array.from({ length: Math.max(0, team.members - 3) }, (_, index) => ({ name: `${team.name.split(" ")[0]} Member ${String(index + 1).padStart(2, "0")}`, email: `${team.id}.member${index + 1}@example.com`, role: index % 3 === 0 ? "Mechanical" : index % 3 === 1 ? "Electrical" : "Manufacturing" })),
];
const initialSchedule = [
  { title: "Fabricated & prefabricated parts", date: "2026-09-13" },
  { title: "SES & impact attenuator data", date: "2026-09-20" },
  { title: "Design report · DFMEA, DVP & project plan", date: "2026-09-27" },
  { title: "Final team member list", date: "2026-10-02" },
  { title: "Sales executive summary", date: "2026-10-04" },
  { title: "Cost report", date: "2026-10-11" },
  { title: "Running car video", date: "2026-10-18" },
];
type Comment = { author: string; role: string; body: string; time: string };
type Version = { version: string; filename: string; date: string; status: string; note: string };
type Submission = { id: string; teamId: string; phase: number; versions: Version[]; comments: Comment[] };
const initialSubmissions: Submission[] = [
  { id: "apex-parts", teamId: "apex", phase: 0, versions: [
    { version: "V2", filename: "fabricated-parts-list-v2.pdf", date: "08 Sep 2026 · 16:42 IST", status: "Awaiting review", note: "Updated supplier and material details." },
    { version: "V1", filename: "fabricated-parts-list-v1.pdf", date: "05 Sep 2026 · 11:18 IST", status: "Changes requested", note: "Initial parts inventory." },
  ], comments: [{ author: "FMAE organiser", role: "Organiser", body: "Please include supplier and material details in the next version.", time: "06 Sep 2026" }, { author: "Aarav Menon", role: "Captain", body: "The updated supplier sheet is included in V2.", time: "08 Sep 2026" }] },
  { id: "apex-ses", teamId: "apex", phase: 1, versions: [{ version: "V1", filename: "ses-impact-attenuator-data-v1.xlsx", date: "12 Sep 2026 · 09:30 IST", status: "Awaiting review", note: "Structural equivalency and impact attenuator workbook." }], comments: [] },
  { id: "nitk-ses", teamId: "nitk", phase: 1, versions: [{ version: "V1", filename: "nitk-ses-v1.xlsx", date: "15 Sep 2026 · 14:10 IST", status: "Awaiting review", note: "Initial technical workbook." }], comments: [] },
];
type ExtensionRequest = { id: string; teamId: string; phase: number; status: string; currentDeadline: string; requestedDeadline: string; effectiveDeadline: string; reason: string; requestedBy: string; requestedAt: string; requestKey: string; initialRequest: WorkflowExtensionRequestData };
const initialExtensionRequests: ExtensionRequest[] = [
  { id: "apex-ses-extension", teamId: "apex", phase: 1, status: "Requested", currentDeadline: "2026-09-20", requestedDeadline: "2026-09-23", effectiveDeadline: "2026-09-20", reason: "The impact attenuator test report is still awaited from our supplier.", requestedBy: "Aarav Menon · Captain", requestedAt: "17 Sep 2026, 10:30 IST", requestKey: "workflow-extension-ffs-apex-ses-v1", initialRequest: { status: "Requested", requested: "2026-09-23", effective: "2026-09-20", reason: "The impact attenuator test report is still awaited from our supplier.", history: [{ actor: "Aarav Menon · Captain", action: "Requested extension: 20 Sep → 23 Sep 2026", time: "17 Sep 2026, 10:30 IST", reason: "The impact attenuator test report is still awaited from our supplier." }] } },
  { id: "vjti-design-extension", teamId: "vjti", phase: 2, status: "Requested", currentDeadline: "2026-09-27", requestedDeadline: "2026-09-30", effectiveDeadline: "2026-09-27", reason: "The team needs additional time to validate the revised braking and suspension calculations.", requestedBy: "Rohan Desai · Captain", requestedAt: "24 Sep 2026, 15:20 IST", requestKey: "workflow-extension-ffs-vjti-design-v1", initialRequest: { status: "Requested", requested: "2026-09-30", effective: "2026-09-27", reason: "The team needs additional time to validate the revised braking and suspension calculations.", history: [{ actor: "Rohan Desai · Captain", action: "Requested extension: 27 Sep → 30 Sep 2026", time: "24 Sep 2026, 15:20 IST", reason: "The team needs additional time to validate the revised braking and suspension calculations." }] } },
  { id: "nitk-cost-extension", teamId: "nitk", phase: 5, status: "Approved", currentDeadline: "2026-10-11", requestedDeadline: "2026-10-14", effectiveDeadline: "2026-10-14", reason: "Supplier quotations for the battery enclosure were delayed.", requestedBy: "Ananya Rao · Captain", requestedAt: "08 Oct 2026, 09:45 IST", requestKey: "workflow-extension-ffs-nitk-cost-v1", initialRequest: { status: "Approved", requested: "2026-10-14", effective: "2026-10-14", reason: "Supplier quotations for the battery enclosure were delayed.", history: [{ actor: "Ananya Rao · Captain", action: "Requested extension: 11 Oct → 14 Oct 2026", time: "08 Oct 2026, 09:45 IST", reason: "Supplier quotations for the battery enclosure were delayed." }, { actor: "FMAE organiser", action: "Approved extension: 11 Oct 2026 → 14 Oct 2026", time: "08 Oct 2026, 13:10 IST", reason: "Approved for this team and phase." }] } },
];
const card = "rounded-xl border border-border bg-white";
const input = "mt-1 w-full rounded-lg border border-input bg-white px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-orange-300";
const stamp = () => new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }).format(new Date()) + " IST";
function Status({ value }: { value: string }) {
  return <span className={"rounded-full px-2.5 py-1 text-[11px] font-medium " + (value === "Approved" ? "bg-emerald-50 text-emerald-700" : value === "Changes requested" ? "bg-rose-50 text-rose-700" : "bg-amber-50 text-amber-700")}>{value}</span>;
}
function ExtensionStatus({ value }: { value: string }) {
  return <span className={"rounded-full px-2.5 py-1 text-[11px] font-medium " + (value === "Approved" ? "bg-emerald-50 text-emerald-700" : value === "Rejected" ? "bg-rose-50 text-rose-700" : "bg-amber-50 text-amber-700")}>{value === "Requested" ? "Awaiting response" : value}</span>;
}
function readExtensionRequest(item: ExtensionRequest): ExtensionRequest {
  try {
    const saved = localStorage.getItem(item.requestKey);
    if (!saved) return item;
    const request = JSON.parse(saved) as WorkflowExtensionRequestData;
    return { ...item, status: request.status, requestedDeadline: request.requested, effectiveDeadline: request.effective, reason: request.reason, initialRequest: request };
  } catch {
    return item;
  }
}
export default function FFSOrganizerDashboard() {
  const { eventId } = useParams();
  const programme = readProgrammes().find(event => event.id === eventId);
  const isFFS = eventId === "ffs-india-2026";
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const tab = navigation.find(item => item.id === params.get("tab"))?.id || "overview";
  const go = (next: string, id?: string) => { setParams(id ? { tab: next, id } : { tab: next }); setNote(""); setSearch(""); setFilter("All"); };
  const approvals = useApprovalSnapshot(eventId || "", isFFS ? initialTeams.map(team => team.id) : []);
  const teams = isFFS ? initialTeams.map((team, index) => ({ ...team, status: approvals[index].registration, paymentStatus: paymentSummary(approvals[index].payments) })) : [];
  const [submissions, setSubmissions] = useState(() => {
    if (!isFFS) return [];
    const shared = readSubmissionState({ versions: {}, comments: {} });
    const entries = [...initialSubmissions];
    Object.entries(shared.versions).forEach(([key, versions]) => {
      const [teamId, phaseText] = key.split(":");
      const phase = Number(phaseText);
      if (versions.length && initialTeams.some(team => team.id === teamId) && Number.isInteger(phase) && phase >= 0 && phase < initialSchedule.length && !entries.some(item => item.teamId === teamId && item.phase === phase)) {
        entries.push({ id: `${teamId}-phase-${phase}`, teamId, phase, versions: [], comments: [] });
      }
    });
    return entries.map(item => {
      const key = item.teamId + ":" + item.phase;
      const versions = shared.versions[key];
      const comments = shared.comments[key];
      return { ...item, versions: versions?.map(version => ({ version: version.version, filename: version.file, date: version.uploaded, status: version.status, note: version.note || "" })) || item.versions, comments: comments || item.comments };
    }).filter(item => item.versions.length > 0);
  });
  const [schedule, setSchedule] = useState(isFFS ? initialSchedule : initialSchedule.map(item => ({ ...item, date: "" })));
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("All");
  const [note, setNote] = useState("");
  const [notice, setNotice] = useState("");
  const [activity, setActivity] = useState(["Programme workspace opened"]);
  const [messages, setMessages] = useState<WorkflowMessage[]>(() => isFFS ? readWorkflowMessages() : []);
  useEffect(() => {
    const current = readSubmissionState({ versions: {}, comments: {} });
    submissions.forEach(submission => {
      const key = submission.teamId + ":" + submission.phase;
      current.versions[key] = submission.versions.map(version => ({ version: version.version, file: version.filename, uploaded: version.date, author: version.note ? "Aarav Menon" : "Team member", status: version.status, note: version.note }));
      current.comments[key] = submission.comments;
    });
    writeSubmissionState(current);
  }, [submissions]);
  useEffect(() => { if (isFFS) writeWorkflowMessages(messages); }, [isFFS, messages]);
  const log = (text: string) => { setNotice(text); setActivity(items => [text, ...items]); };
  const selectedTeam = teams.find(item => item.id === params.get("id"));
  const selectedSubmission = submissions.find(item => item.id === params.get("id"));
  const extensionRequests = initialExtensionRequests.map(readExtensionRequest);
  const selectedExtension = extensionRequests.find(item => item.id === params.get("extension"));
  const review = (status: string, kind: "team" | "submission") => {
    if (status === "Changes requested" && !note.trim()) { setNotice("Add a comment explaining the changes required."); return; }
    const entry = { author: "FMAE organiser", role: "Organiser", body: note.trim() || status, time: stamp() };
    if (kind === "team" && selectedTeam) {
      try { saveApproval(eventId!, selectedTeam.id, { registration: status }); }
      catch { setNotice("Could not save the registration decision. Please try again."); return; }
    }
    if (kind === "submission" && selectedSubmission) setSubmissions(items => items.map(item => item.id === selectedSubmission.id ? { ...item, versions: item.versions.map((version,index) => index === 0 ? { ...version, status } : version), comments: [...item.comments, entry] } : item));
    log(status + " — " + (kind === "team" ? selectedTeam?.name : schedule[selectedSubmission!.phase].title) + (note.trim() ? ": " + note.trim() : ""));
    setNote("");
  };
  const postComment = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!note.trim() || !selectedSubmission) return;
    setSubmissions(items => items.map(item => item.id === selectedSubmission.id ? { ...item, comments: [...item.comments, { author: "FMAE organiser", role: "Organiser", body: note.trim(), time: stamp() }] } : item));
    setNote(""); log("Comment added to the submission.");
  };
  const matchingTeams = teams.filter(item => (item.name + item.college).toLowerCase().includes(search.toLowerCase()) && (filter === "All" || item.status === filter));
  const matchingSubmissions = submissions.filter(item => (teams.find(team => team.id === item.teamId)!.name + schedule[item.phase].title).toLowerCase().includes(search.toLowerCase()) && (filter === "All" || item.versions[0].status === filter));
  const matchingExtensions = extensionRequests.filter(item => (teams.find(team => team.id === item.teamId)!.name + schedule[item.phase].title + item.reason).toLowerCase().includes(search.toLowerCase()) && (filter === "All" || item.status === filter));
  const submissionRows = (items: Submission[]) => items.map(item => <button key={item.id} onClick={() => go("submissions", item.id)} className="flex w-full flex-wrap items-center gap-4 border-b p-4 text-left last:border-0 hover:bg-muted/30"><FileText size={18} className="text-primary" /><div className="min-w-0 flex-1"><p className="text-sm font-semibold">{teams.find(team => team.id === item.teamId)?.name}</p><p className="mt-1 text-xs text-muted-foreground">{schedule[item.phase].title} · {item.versions[0].version}</p></div><Status value={item.versions[0].status} /><ArrowUpRight size={16} /></button>);
  if (!programme) return <main className="p-8">Event not found. <Link to="/workflows/organizer">Back to events</Link></main>;
  return <div className="min-h-screen bg-muted/30 text-foreground lg:grid lg:grid-cols-[288px_minmax(0,1fr)]">
    <aside className="bg-slate-950 p-4 text-slate-100 lg:sticky lg:top-0 lg:flex lg:h-screen lg:flex-col">
      <Link to="/workflows/events" className="mb-6 block rounded-xl px-3 py-2 hover:bg-white/10"><span className="block text-sm font-black tracking-tight">SportPass <span className="text-primary">India</span></span><span className="mt-0.5 block text-xs text-slate-400">Event management</span></Link>
      <div className="rounded-lg border border-white/10 bg-white/5 p-3"><p className="text-sm font-semibold">FMAE</p><p className="mt-1 text-xs text-slate-400">{programme.name}</p></div>
      <Link to="/workflows/organizer" className="mt-4 flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium text-slate-300 hover:bg-white/10 hover:text-white"><ArrowLeft size={16} />All events</Link>
      <nav aria-label="Organiser workspace" className="mt-5 flex gap-1 overflow-x-auto lg:flex-col">{navigation.map(({id,label,icon: Icon}) => <button key={id} onClick={() => go(id)} aria-current={tab === id ? "page" : undefined} className={"flex shrink-0 items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium " + (tab === id ? "bg-primary text-primary-foreground" : "text-slate-300 hover:bg-white/10")}><Icon size={16} />{label}</button>)}</nav>
      <Link to={"/workflows/organizer?preview=" + programme.id} className="mt-6 flex items-center gap-2 p-3 text-xs text-slate-400 lg:mt-auto">Preview event page <ArrowUpRight size={14} /></Link>
    </aside>
    <div className="min-w-0"><WorkflowWorkspaceHeader workspaceLabel="Event management" subtitle={programme.name} name="FMAE" role="Organiser" publicHref={"/workflows/events/" + eventId} onLogout={() => { sessionStorage.removeItem("sportpass_ffs_organizer_demo_authenticated"); navigate("/login", { replace: true }); }} />
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <div><p className="text-[10px] font-bold uppercase tracking-widest text-primary">FMAE · Event operations</p><h1 className="mt-1 text-lg font-black tracking-tight">{tab === "overview" ? "Event control" : navigation.find(item => item.id === tab)?.label}</h1><p className="mt-2 text-xs text-muted-foreground">Control team registrations, payments and technical submissions for this event.</p></div>
      {notice && <div role="status" className="flex justify-between gap-3 rounded-lg border border-orange-200 bg-orange-50 p-4 text-sm"><span>{notice}</span><button onClick={() => setNotice("")} className="text-xs underline">Dismiss</button></div>}
      {tab === "extensions" && !params.get("extension") && <>
        <div className="grid gap-3 sm:grid-cols-3"><div className={card + " p-5"}><p className="text-xs text-muted-foreground">Open requests</p><p className="mt-2 text-3xl font-bold">{extensionRequests.filter(item => item.status === "Requested").length}</p><p className="mt-1 text-xs text-muted-foreground">Awaiting organiser response</p></div><div className={card + " p-5"}><p className="text-xs text-muted-foreground">Approved extensions</p><p className="mt-2 text-3xl font-bold text-emerald-700">{extensionRequests.filter(item => item.status === "Approved").length}</p><p className="mt-1 text-xs text-muted-foreground">Effective deadlines updated</p></div><div className={card + " p-5"}><p className="text-xs text-muted-foreground">Teams affected</p><p className="mt-2 text-3xl font-bold">{new Set(extensionRequests.map(item => item.teamId)).size}</p><p className="mt-1 text-xs text-muted-foreground">Requests are team and phase specific</p></div></div>
        <section className={card + " overflow-hidden"}><div className="border-b p-5"><div className="flex flex-wrap items-end justify-between gap-4"><div><h2 className="font-semibold">Deadline extension requests</h2><p className="mt-1 text-xs text-muted-foreground">Review requests from teams and keep every decision in the audit trail.</p></div><span className="text-xs text-muted-foreground">{matchingExtensions.length} of {extensionRequests.length} requests</span></div><div className="mt-4 flex flex-wrap gap-3"><input aria-label="Search extension requests" className={input + " min-w-64 flex-1"} placeholder="Search team, phase or reason…" value={search} onChange={event => setSearch(event.target.value)} /><select aria-label="Filter extension status" className={input + " sm:w-52"} value={filter} onChange={event => setFilter(event.target.value)}><option>All</option><option>Requested</option><option>Approved</option><option>Rejected</option></select></div></div>{matchingExtensions.map(item => <button key={item.id} type="button" onClick={() => setParams({ tab: "extensions", extension: item.id })} className="flex w-full flex-wrap items-center gap-4 border-b p-5 text-left last:border-0 hover:bg-muted/30"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-orange-50 text-primary"><Clock3 size={18} /></span><div className="min-w-0 flex-1"><p className="font-semibold">{teams.find(team => team.id === item.teamId)?.name}</p><p className="mt-1 text-sm text-muted-foreground">{schedule[item.phase].title}</p><p className="mt-2 text-xs text-muted-foreground">Requested by {item.requestedBy} · {item.requestedAt}</p></div><div className="hidden text-right sm:block"><p className="text-xs text-muted-foreground">Requested until</p><p className="mt-1 text-sm font-semibold">{item.requestedDeadline}</p><p className="mt-1 text-xs text-muted-foreground">Current: {item.currentDeadline}</p></div><ExtensionStatus value={item.status} /><ArrowUpRight size={16} className="text-primary" /></button>)}{!matchingExtensions.length && <p className="p-6 text-sm text-muted-foreground">No extension requests match this filter.</p>}</section>
      </>}
      {tab === "extensions" && selectedExtension && <><Button variant="ghost" className="w-fit px-2 text-primary" onClick={() => go("extensions")}>← All extension requests</Button><WorkflowExtensionRequest organiser teamName={teams.find(team => team.id === selectedExtension.teamId)?.name} phaseName={schedule[selectedExtension.phase].title} currentDeadline={selectedExtension.currentDeadline} requestKey={selectedExtension.requestKey} initialRequest={selectedExtension.initialRequest} /></>}
      {tab === "overview" && <>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">{[["Registered teams",teams.length,"teams","Teams in this event"],["Registration approvals",teams.filter(item => item.status !== "Approved").length,"teams","Teams need a decision"],["Submission reviews",submissions.filter(item => item.versions[0].status === "Awaiting review").length,"submissions","Versions awaiting review"],["Extension requests",extensionRequests.filter(item => item.status === "Requested").length,"extensions","Awaiting organiser response"]].map(([label,value,target,hint]) => <button key={String(label)} onClick={() => go(String(target))} className={card + " p-5 text-left transition hover:-translate-y-0.5 hover:border-orange-300 hover:shadow-sm"}><p className="text-xs text-muted-foreground">{label}</p><p className="mt-2 text-3xl font-bold">{value}</p><p className="mt-1 text-xs text-muted-foreground">{hint}</p></button>)}</div>
        <div className="grid gap-5 xl:grid-cols-[1.15fr_.85fr]">
          <section className={card + " p-5"}><div className="flex items-center justify-between"><div><h2 className="font-semibold">Registration health</h2><p className="mt-1 text-xs text-muted-foreground">Current status across submitted teams.</p></div><Users size={19} className="text-primary" /></div><div className="mt-5 space-y-4">{[["Approved",teams.filter(item => item.status === "Approved").length,"bg-emerald-500"],["Under review",teams.filter(item => item.status === "Under review").length,"bg-amber-500"],["Changes requested",teams.filter(item => item.status === "Changes requested").length,"bg-rose-500"]].map(([label,value,color]) => <div key={String(label)}><div className="flex justify-between text-xs"><span>{label}</span><span className="font-semibold">{value} of {teams.length}</span></div><div className="mt-2 h-2 overflow-hidden rounded-full bg-muted"><div className={"h-full rounded-full " + color} style={{ width: `${teams.length ? Number(value) / teams.length * 100 : 0}%` }} /></div></div>)}</div></section>
          <section className={card + " p-5"}><div className="flex items-center justify-between"><div><h2 className="font-semibold">Next milestones</h2><p className="mt-1 text-xs text-muted-foreground">Upcoming programme deadlines.</p></div><CalendarDays size={19} className="text-primary" /></div><div className="mt-4 divide-y">{schedule.filter(item => item.date).slice(0, 3).map(item => <button key={item.title} onClick={() => go("schedule")} className="flex w-full items-center gap-3 py-3 text-left"><span className="rounded-lg bg-orange-50 px-2 py-1 text-center text-[10px] font-bold uppercase text-orange-700">{item.date.slice(8, 10)}<br />{item.date.slice(5, 7)}</span><span className="min-w-0 flex-1 truncate text-sm">{item.title}</span><ArrowUpRight size={14} className="text-primary" /></button>)}</div></section>
        </div>
        <section className={card + " p-5"}><div className="flex items-center justify-between"><div><p className="text-[10px] font-bold uppercase tracking-[0.16em] text-primary">Event control</p><h2 className="mt-1 font-semibold">Work queues</h2><p className="mt-1 text-xs text-muted-foreground">Open the next operational queue and keep the event moving.</p></div><ArrowUpRight size={18} className="text-primary" /></div><div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4"><button onClick={() => go("teams")} className="rounded-lg border p-4 text-left transition hover:border-primary/50 hover:bg-orange-50/30"><Users size={17} className="text-primary" /><p className="mt-3 text-sm font-semibold">Team registrations</p><p className="mt-1 text-xs text-muted-foreground">{teams.filter(item => item.status !== "Approved").length} need attention</p></button><button onClick={() => go("submissions")} className="rounded-lg border p-4 text-left transition hover:border-primary/50 hover:bg-orange-50/30"><FileText size={17} className="text-primary" /><p className="mt-3 text-sm font-semibold">Submission review</p><p className="mt-1 text-xs text-muted-foreground">{submissions.filter(item => item.versions[0].status === "Awaiting review").length} awaiting review</p></button><button onClick={() => go("extensions")} className="rounded-lg border p-4 text-left transition hover:border-primary/50 hover:bg-orange-50/30"><Clock3 size={17} className="text-primary" /><p className="mt-3 text-sm font-semibold">Deadline extensions</p><p className="mt-1 text-xs text-muted-foreground">{extensionRequests.filter(item => item.status === "Requested").length} awaiting response</p></button><button onClick={() => go("payments")} className="rounded-lg border p-4 text-left transition hover:border-primary/50 hover:bg-orange-50/30"><CreditCard size={17} className="text-primary" /><p className="mt-3 text-sm font-semibold">Payment verification</p><p className="mt-1 text-xs text-muted-foreground">Review instalment evidence</p></button></div></section>
        <section className={card}><div className="flex items-center justify-between border-b p-5"><div><h2 className="font-semibold">Team registrations</h2><p className="mt-1 text-xs text-muted-foreground">Teams submitted through the participant workspace.</p></div><Button size="sm" variant="ghost" onClick={() => go("teams")}>View all</Button></div>{teams.slice(0, 3).map(team => <button key={team.id} onClick={() => go("teams", team.id)} className="flex w-full flex-wrap items-center gap-4 border-b p-4 text-left last:border-0 hover:bg-muted/30"><Users size={18} className="text-primary" /><div className="min-w-0 flex-1"><p className="text-sm font-semibold">{team.name}</p><p className="mt-1 text-xs text-muted-foreground">{team.college} · {team.category} · {team.members} members</p></div><Status value={team.status} /><span className="text-xs font-semibold text-primary">View team <ArrowUpRight size={14} className="ml-1 inline" /></span></button>)}</section>
        <section className={card}><div className="flex items-center justify-between border-b p-5"><h2 className="font-semibold">Submission review queue</h2><Button size="sm" variant="ghost" onClick={() => go("submissions")}>View all</Button></div>{submissionRows(submissions.filter(item => item.versions[0].status === "Awaiting review"))}{submissions.every(item => item.versions[0].status !== "Awaiting review") && <p className="p-5 text-sm text-muted-foreground">Review queue is clear.</p>}</section>
        <section className={card + " p-5"}><h2 className="font-semibold">Activity & decisions</h2><ul className="mt-4 space-y-3">{activity.map((item,index) => <li key={index} className="text-sm text-muted-foreground">{item}</li>)}</ul></section>
      </>}
      {(tab === "teams" || tab === "submissions") && !params.get("id") && <div className="flex flex-wrap gap-3"><input aria-label="Search teams or submissions" className={input + " flex-1"} placeholder="Search team, institution or deliverable…" value={search} onChange={event => setSearch(event.target.value)} /><select aria-label="Filter status" className={input + " sm:w-52"} value={filter} onChange={event => setFilter(event.target.value)}>{["All",tab === "teams" ? "Under review" : "Awaiting review","Changes requested","Approved"].map(value => <option key={value}>{value}</option>)}</select></div>}
      {tab === "teams" && !params.get("id") && <section className={card}>{matchingTeams.map(team => <button key={team.id} onClick={() => go("teams",team.id)} className="flex w-full flex-wrap items-center gap-4 border-b p-5 text-left last:border-0 hover:bg-muted/30"><Users size={18} className="text-primary" /><div className="min-w-0 flex-1"><p className="font-semibold">{team.name}</p><p className="mt-1 text-xs text-muted-foreground">{team.college} · {team.category} · {team.members} members</p></div><Status value={team.status} /><span className="text-xs font-semibold text-primary">View team <ArrowUpRight size={14} className="ml-1 inline" /></span></button>)}{!matchingTeams.length && <p className="p-5">No matching teams.</p>}</section>}
      {tab === "teams" && selectedTeam && <>
        <WorkflowApplicationStatus teamId={selectedTeam.id} eventId={eventId} documentStatuses={submissions.filter(item => item.teamId === selectedTeam.id).flatMap(item => item.versions[0] ? [item.versions[0].status] : [])} requiredDocuments={schedule.length} />
        <Button variant="ghost" onClick={() => go("teams")}>← All teams</Button>
        <section className={card + " overflow-hidden"}><div className="border-b bg-slate-950 p-6 text-white"><div className="flex flex-wrap items-start justify-between gap-4"><div><p className="text-xs font-bold uppercase tracking-[0.18em] text-orange-300">Team registration review</p><h2 className="mt-2 text-2xl font-black">{selectedTeam.name}</h2><p className="mt-2 text-sm text-slate-300">{selectedTeam.college} · {selectedTeam.category} category</p></div><Status value={selectedTeam.status} /></div></div><div className="grid gap-px border-b bg-border sm:grid-cols-4"><div className="bg-white p-4"><p className="text-xs text-muted-foreground">Registration ID</p><p className="mt-1 text-sm font-semibold">{selectedTeam.registrationId}</p></div><div className="bg-white p-4"><p className="text-xs text-muted-foreground">Submitted</p><p className="mt-1 text-sm font-semibold">{selectedTeam.submittedAt}</p></div><div className="bg-white p-4"><p className="text-xs text-muted-foreground">Last updated</p><p className="mt-1 text-sm font-semibold">{selectedTeam.lastUpdated}</p></div><div className="bg-white p-4"><p className="text-xs text-muted-foreground">Payment</p><p className="mt-1 text-sm font-semibold">{selectedTeam.paymentStatus}</p></div></div><div className="p-6"><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Review status</p><div className="mt-4 flex flex-wrap items-center gap-3 text-sm"><span className="rounded-full bg-emerald-50 px-3 py-1.5 text-emerald-700">Registration submitted</span><span className="text-muted-foreground">→</span><span className={"rounded-full px-3 py-1.5 " + (selectedTeam.status === "Approved" ? "bg-emerald-50 text-emerald-700" : selectedTeam.status === "Changes requested" ? "bg-rose-50 text-rose-700" : "bg-amber-50 text-amber-700")}>{selectedTeam.status}</span></div></div></section>
        <section className={card + " p-6"}><div className="flex flex-wrap justify-between gap-3"><h2 className="text-xl font-bold">{selectedTeam.name}</h2><Status value={selectedTeam.status} /></div><p className="mt-2 text-sm text-muted-foreground">{selectedTeam.college} · {selectedTeam.city} · {selectedTeam.category}</p><dl className="mt-5 grid gap-4 sm:grid-cols-3">{[["Captain",selectedTeam.captain],["Manager",selectedTeam.manager],["Faculty advisor",selectedTeam.advisor],["Email",selectedTeam.email],["Declared participants",String(selectedTeam.members)]].map(([label,value]) => <div key={label}><dt className="text-xs text-muted-foreground">{label}</dt><dd className="mt-1 break-words text-sm font-medium">{value}</dd></div>)}</dl><label className="mt-6 block text-xs font-medium">Registration review note<textarea rows={3} value={note} onChange={event => setNote(event.target.value)} className={input} placeholder="Explain any corrections needed…" /></label><div className="mt-4 flex flex-wrap gap-3"><Button onClick={() => review("Approved","team")}>Approve registration</Button><Button variant="outline" onClick={() => review("Changes requested","team")}>Request changes</Button></div></section>
        <WorkflowPaymentReview key={selectedTeam.id + "-payment"} organiser teamId={selectedTeam.id} eventId={eventId} />
        <WorkflowTeamRoster key={selectedTeam.id} readOnly teamId={selectedTeam.id} seed={teamRosterSeed(selectedTeam)} />
        <section className={card}><h2 className="border-b p-5 font-semibold">Team submissions</h2>{submissionRows(submissions.filter(item => item.teamId === selectedTeam.id))}{!submissions.some(item => item.teamId === selectedTeam.id) && <p className="p-5 text-sm text-muted-foreground">No submissions received from this team.</p>}</section>
      </>}
      {tab === "submissions" && !params.get("id") && <section className={card}>{submissionRows(matchingSubmissions)}{!matchingSubmissions.length && <p className="p-5">No matching submissions.</p>}</section>}
      {tab === "submissions" && eventId === "ffs-india-2026" && params.get("id") === "apex-parts" && <Button variant="ghost" className="w-fit px-2 text-primary" onClick={() => go("submissions")}>← All submissions</Button>}
      {tab === "submissions" && selectedSubmission && <>
        {selectedSubmission.id !== "apex-parts" && <Button variant="ghost" className="w-fit px-2 text-muted-foreground" onClick={() => go("submissions")}>← All submissions</Button>}
        <section className={card + " overflow-hidden"}>
          <div className="border-b bg-white p-6 text-slate-950 sm:p-7">
            <div className="flex flex-wrap items-start justify-between gap-5">
              <div className="min-w-0">
                <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-primary">Submission review</p>
                <h2 className="mt-2 text-2xl font-black tracking-tight sm:text-3xl">{schedule[selectedSubmission.phase].title}</h2>
                <p className="mt-2 text-sm text-muted-foreground">{teams.find(item => item.id === selectedSubmission.teamId)?.name} · FFS India Season 7</p>
              </div>
              <div className="rounded-lg border border-border bg-slate-50 px-4 py-3 text-left sm:min-w-40 sm:text-right">
                <p className="text-[10px] font-bold uppercase tracking-widest text-muted-foreground">Deadline</p>
                <p className="mt-1 text-sm font-semibold">{selectedSubmission.versions[0]?.date ? schedule[selectedSubmission.phase].date : "Not scheduled"}</p>
                <p className="mt-1 text-xs text-muted-foreground">Latest version first</p>
              </div>
            </div>
          </div>
          <div className="grid gap-px border-b bg-border sm:grid-cols-3">
            <div className="bg-white p-4"><p className="text-[10px] font-bold uppercase tracking-widest text-muted-foreground">Versions</p><p className="mt-1 text-lg font-bold">{selectedSubmission.versions.length}</p></div>
            <div className="bg-white p-4"><p className="text-[10px] font-bold uppercase tracking-widest text-muted-foreground">Latest submitted</p><p className="mt-1 text-sm font-semibold">{selectedSubmission.versions[0]?.date || "Not submitted"}</p></div>
            <div className="bg-white p-4"><p className="text-[10px] font-bold uppercase tracking-widest text-muted-foreground">Current decision</p><div className="mt-1"><Status value={selectedSubmission.versions[0]?.status || "Not submitted"} /></div></div>
          </div>
        </section>
        <div className="grid gap-5 xl:grid-cols-[minmax(0,1.15fr)_minmax(320px,.85fr)]">
          <section className={card + " p-5 sm:p-6"}>
            <div className="flex items-start justify-between gap-3"><div><p className="text-[10px] font-bold uppercase tracking-[0.16em] text-primary">Document history</p><h2 className="mt-1 text-lg font-bold">Submitted versions</h2></div><FileText size={20} className="text-primary" /></div>
            <div className="mt-5 space-y-3">{selectedSubmission.versions.map((version,index) => <article key={version.version} className={"rounded-xl border p-4 " + (index === 0 ? "border-orange-200 bg-orange-50/50" : "bg-white")}><div className="flex flex-wrap items-start gap-3"><span className={"rounded-lg px-3 py-2 text-xs font-bold " + (index === 0 ? "bg-orange-100 text-orange-800" : "bg-muted text-muted-foreground")}>{version.version}</span><div className="min-w-0 flex-1"><p className="break-all text-sm font-semibold">{version.filename}</p><p className="mt-1 text-xs text-muted-foreground">Uploaded {version.date}</p></div><div className="flex items-center gap-2">{index === 0 && <span className="rounded-full bg-white px-2.5 py-1 text-[11px] font-semibold text-orange-700">Latest</span>}<Status value={version.status} /></div></div><p className="mt-4 border-t pt-3 text-sm leading-6 text-muted-foreground">{version.note}</p></article>)}</div>
          </section>
          <section className={card + " h-fit p-5 sm:p-6"}>
            <div><p className="text-[10px] font-bold uppercase tracking-[0.16em] text-primary">Organiser action</p><h2 className="mt-1 text-lg font-bold">Review latest version</h2><p className="mt-2 text-sm leading-6 text-muted-foreground">Leave a note for the team, then approve this version or request a correction.</p></div>
            <form onSubmit={postComment} className="mt-5"><label className="text-sm font-semibold">Comment or decision note<textarea required rows={5} maxLength={2000} className={input} value={note} onChange={event => setNote(event.target.value)} placeholder="Write clear feedback for the team…" /></label><div className="mt-4 grid gap-2"><Button type="submit" disabled={!note.trim()}>Add comment</Button><Button type="button" variant="outline" onClick={() => review("Approved","submission")}>Approve latest version</Button><Button type="button" variant="outline" onClick={() => review("Changes requested","submission")}>Request changes</Button></div></form>
          </section>
        </div>
        <section className={card + " p-5 sm:p-6"}><div className="flex items-center justify-between gap-3"><div><p className="text-[10px] font-bold uppercase tracking-[0.16em] text-primary">Review activity</p><h2 className="mt-1 text-lg font-bold">Comments & decisions</h2></div><span className="rounded-full bg-muted px-3 py-1 text-xs font-semibold text-muted-foreground">{selectedSubmission.comments.length} {selectedSubmission.comments.length === 1 ? "entry" : "entries"}</span></div><div className="mt-5 space-y-3">{selectedSubmission.comments.map((comment,index) => <article key={index} className="flex gap-3 rounded-xl border bg-muted/20 p-4"><div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-slate-950 text-xs font-bold text-white">{comment.author.split(" ").map(part => part[0]).join("").slice(0, 2)}</div><div className="min-w-0"><div className="flex flex-wrap items-center gap-x-2 gap-y-1"><p className="text-sm font-semibold">{comment.author}</p><span className="text-xs text-muted-foreground">{comment.role} · {comment.time}</span></div><p className="mt-2 whitespace-pre-wrap break-words text-sm leading-6 text-foreground/80">{comment.body}</p></div></article>)}{!selectedSubmission.comments.length && <p className="rounded-lg border border-dashed p-5 text-sm text-muted-foreground">No review activity yet. Add the first comment above.</p>}</div></section>
      </>}
      {(tab === "teams" || tab === "submissions") && params.get("id") && !(tab === "teams" ? selectedTeam : selectedSubmission) && <div className={card + " p-5"}>Record not found. <button className="underline" onClick={() => go(tab)}>Back to list</button></div>}
      {tab === "messages" && <>
        <form className={card + " p-6"} onSubmit={event => { event.preventDefault(); const form = new FormData(event.currentTarget); setMessages(items => [{ id: "message-" + crypto.randomUUID(), submission: -1, title: String(form.get("title")).trim(), message: String(form.get("body")).trim(), author: "FMAE organiser", audience: String(form.get("audience")), time: stamp(), status: "Information", tone: "blue", state: "Draft" }, ...items]); event.currentTarget.reset(); log("Announcement draft saved."); }}><h2 className="font-semibold">Write an organiser message</h2><div className="mt-4 grid gap-4"><label className="text-xs">Audience<select name="audience" className={input}><option>All teams</option>{teams.map(team => <option key={team.id}>{team.name}</option>)}</select></label><label className="text-xs">Title<input name="title" required maxLength={160} className={input} /></label><label className="text-xs">Message<textarea name="body" required rows={4} maxLength={4000} className={input} /></label></div><Button className="mt-4" type="submit">Save draft</Button></form>
        {messages.map((message,index) => <article key={message.id} className={card + " p-5"}><div className="flex flex-wrap justify-between gap-3"><h2 className="font-semibold">{message.title}</h2><Status value={message.state} /></div><p className="mt-2 whitespace-pre-wrap text-sm leading-6">{message.message}</p><p className="mt-3 text-xs text-muted-foreground">{message.audience} · {message.time}</p>{message.state === "Draft" && <Button variant="outline" className="mt-4" onClick={() => { setMessages(items => items.map((item,i) => i === index ? { ...item, state: "Published" } : item)); log("Announcement published for the selected audience."); }}>Publish announcement</Button>}</article>)}
      </>}
      {tab === "schedule" && <form className={card + " p-6"} onSubmit={event => { event.preventDefault(); log("Programme dates saved."); }}><h2 className="font-semibold">Submission deadlines</h2><p className="mt-2 text-xs text-muted-foreground">{programme.name} · Dates shown in IST. Configure the deadlines for this event.</p><div className="mt-4 divide-y">{schedule.map((item,index) => <label key={item.title} className="flex flex-wrap items-center justify-between gap-4 py-4 text-sm"><span className="flex-1">{item.title}</span><input type="date" required aria-label={item.title + " deadline"} value={item.date} onChange={event => setSchedule(items => items.map((entry,i) => i === index ? { ...entry, date: event.target.value } : entry))} className={input + " sm:w-48"} /></label>)}</div><Button type="submit" className="mt-4">Save programme dates</Button></form>}
      {tab === "payments" && <WorkflowOrganizerPayments eventId={eventId} teams={teams} />}
    </main></div>
  </div>;
}
