import { WorkflowTeamRoster } from "@/components/WorkflowTeamRoster";
import { WorkflowExtensionRequest } from "@/components/WorkflowExtensionRequest";
import { WorkflowApplicationStatus } from "@/components/WorkflowApplicationStatus";
import { WorkflowPaymentReview } from "@/components/WorkflowPaymentReview";
import { WorkflowWorkspaceHeader } from "@/components/WorkflowWorkspaceHeader";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowUpRight, ArrowRight, LayoutDashboard, Users, FileText, MessageSquare, CreditCard, Settings, Flag, Plus, Check, Clock, Mail, LogOut, ExternalLink, CarFront } from "lucide-react";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { readRegistration, readSubmissionState, readWorkflowMessages, writeSubmissionState, type WorkflowComment } from "@/lib/workflowDemoStore";

const tabs = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "team", label: "Team", icon: CarFront },
  { id: "people", label: "Access", icon: Users },
  { id: "submissions", label: "Submissions", icon: FileText },
  { id: "feedback", label: "Organiser messages", icon: MessageSquare },
  { id: "payments", label: "Payments", icon: CreditCard },
];
const schedule = [
  ["Fabricated & prefabricated parts", "13 Sep 2026"],
  ["SES & impact attenuator data", "20 Sep 2026"],
  ["Design report · DFMEA, DVP & project plan", "27 Sep 2026"],
  ["Final team member list", "02 Oct 2026"],
  ["Sales executive summary", "04 Oct 2026"],
  ["Cost report", "11 Oct 2026"],
  ["Running car video", "18 Oct 2026"],
];
type SubmissionVersion = { version: string; file: string; uploaded: string; author: string; status: string; note?: string; attachment?: File };
const initialVersions: Record<number, SubmissionVersion[]> = {
  0: [
    { version: "V2", file: "fabricated-parts-list-v2.pdf", uploaded: "08 Sep 2026, 16:42", author: "Aarav Menon", status: "Awaiting review" },
    { version: "V1", file: "fabricated-parts-list-v1.pdf", uploaded: "05 Sep 2026, 11:18", author: "Aarav Menon", status: "Changes requested" },
  ],
  1: [{ version: "V1", file: "ses-impact-attenuator-data-v1.xlsx", uploaded: "12 Sep 2026, 09:30", author: "Ishita Rao", status: "Awaiting review" }],
};
type SubmissionComment = WorkflowComment;
const initialComments: Record<number, SubmissionComment[]> = {
  0: [
    { author: "FMAE organiser", role: "Organiser", body: "Please include the supplier and material details in the next version.", time: "08 Sep 2026 · 17:05" },
    { author: "Aarav Menon", role: "Captain", body: "We will attach the updated supplier sheet with Version 2.", time: "08 Sep 2026 · 17:12" },
  ],
};
type Person = { name: string; email: string; role: string; invited: boolean };
const initialPeople: Person[] = [
  { name: "Aarav Menon", email: "aarav@apexemotorsports.in", role: "Captain", invited: true },
  { name: "Ishita Rao", email: "ishita@apexemotorsports.in", role: "Manager", invited: false },
  { name: "Dr. R. Kannan", email: "kannan@kct.ac.in", role: "Faculty Advisor", invited: false },
  ...[
    "Arjun Nair", "Diya Sharma", "Rohan Patel", "Ananya Iyer", "Vikram Singh",
    "Meera Krishnan", "Aditya Kumar", "Sneha Reddy", "Karthik Raj", "Priya Menon",
    "Rahul Verma", "Nisha Thomas", "Siddharth Rao", "Kavya Nair", "Varun Shah",
    "Aditi Joshi", "Pranav Desai", "Shreya Pillai", "Akash Gupta", "Tara Bose",
    "Dev Malhotra", "Sanjana Das", "Nikhil Suresh",
  ].map((name): Person => ({ name, email: name.toLowerCase().replaceAll(" ", ".") + "@example.com", role: "Member", invited: false })),
];
const card = "rounded-xl border bg-card text-card-foreground";
const input = "mt-2 w-full rounded-lg border border-input bg-background px-3 py-2.5 text-sm outline-none transition-colors placeholder:text-muted-foreground focus:border-primary focus:ring-2 focus:ring-primary/20";
const permission: Record<string, string> = {
  Captain: "Team settings, access, submissions and payments",
  Manager: "Team details, member information and submissions",
  "Faculty Advisor": "View progress, review documents and comment",
  Member: "Own profile and assigned submissions",
};

export default function FFSParticipantDashboard() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const tab = tabs.find(item => item.id === params.get("tab"))?.id || "overview";
  const go = (id: string) => { resetUpload(); setSelectedSubmission(null); setParams({ tab: id }); };
  const [team, setTeam] = useState(() => {
    const registration = readRegistration();
    return { name: registration?.team || "Apex E-Motorsports", college: registration?.college || "Kumaraguru College of Technology", category: registration?.category || "Electric", city: registration?.city || "Coimbatore", members: registration?.members || "25" };
  });
  const [selectedSubmission, setSelectedSubmission] = useState<number | null>(() => {
    const value = params.has("submission") ? Number(params.get("submission")) : -1;
    return Number.isInteger(value) && value >= 0 && value < schedule.length ? value : null;
  });
  const sharedState = readSubmissionState({ versions: {}, comments: {} });
  const [submissionVersions, setSubmissionVersions] = useState(() => Object.fromEntries(schedule.map((_, index) => [index, sharedState.versions["apex:" + index] || initialVersions[index] || []])) as Record<number, SubmissionVersion[]>);
  const [uploading, setUploading] = useState(false);
  const [draftFile, setDraftFile] = useState<File | null>(null);
  const [versionNote, setVersionNote] = useState("");
  const [uploadError, setUploadError] = useState("");
  const resetUpload = () => { setUploading(false); setDraftFile(null); setVersionNote(""); setUploadError(""); };
  const submitVersion = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (selectedSubmission === null || !draftFile) return;
    const existing = submissionVersions[selectedSubmission] || [];
    const version = "V" + (Math.max(0, ...existing.map(item => Number(item.version.slice(1)))) + 1);
    const entry: SubmissionVersion = {
      version, file: draftFile.name, attachment: draftFile, note: versionNote.trim(),
      author: "Aarav Menon", status: "Awaiting review",
      uploaded: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }).format(new Date()) + " IST",
    };
    setSubmissionVersions(current => ({ ...current, [selectedSubmission]: [entry, ...(current[selectedSubmission] || [])] }));
    log(version + " submitted and is awaiting organiser review.");
    resetUpload();
  };
  const downloadVersion = (version: SubmissionVersion) => {
    if (!version.attachment) return;
    const url = URL.createObjectURL(version.attachment);
    const anchor = document.createElement("a");
    anchor.href = url; anchor.download = version.file; anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const [comment, setComment] = useState("");
  const [comments, setComments] = useState<Record<number, SubmissionComment[]>>(() => Object.fromEntries(Object.entries(initialComments).map(([index, values]) => [Number(index), sharedState.comments["apex:" + index] || values])) as Record<number, SubmissionComment[]>);
  const [messages] = useState(() => readWorkflowMessages().filter(message => message.state === "Published" && (message.audience === "All teams" || message.audience === "Apex E-Motorsports")));
  useEffect(() => {
    const current = readSubmissionState({ versions: {}, comments: {} });
    Object.entries(submissionVersions).forEach(([index, versions]) => {
      current.versions["apex:" + index] = versions.map(({ attachment: _attachment, ...version }) => version);
    });
    Object.entries(comments).forEach(([index, values]) => { current.comments["apex:" + index] = values; });
    writeSubmissionState(current);
  }, [comments, submissionVersions]);
  const [people, setPeople] = useState(initialPeople);
  const [peopleSearch, setPeopleSearch] = useState("");
  const visiblePeople = people.filter(person => (person.name + " " + person.email + " " + person.role).toLowerCase().includes(peopleSearch.trim().toLowerCase()));
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState("");
  const [activity, setActivity] = useState(["Team registration added to workspace"]);
  const log = (message: string) => { setActivity(items => [message, ...items]); setNotice(message); };
  const invite = (email: string) => {
    setPeople(items => items.map(person => person.email === email ? { ...person, invited: true } : person));
    log("Invitation queued for " + email + ".");
  };
  const addPerson = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email")).trim().toLowerCase();
    if (people.some(person => person.email.toLowerCase() === email)) { setNotice("This email is already on your team."); return; }
    setPeople(items => [...items, { name: String(form.get("name")).trim(), email, role: String(form.get("role")), invited: false }]);
    setAdding(false);
    log("Added " + email + " to the team access list");
  };
  const pending = people.filter(person => !person.invited).length;
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  const dates = ["2026-09-13", "2026-09-20", "2026-09-27", "2026-10-02", "2026-10-04", "2026-10-11", "2026-10-18"];
  const deadlines = schedule.map(([name, date], index) => ({
    name, date, index,
    days: Math.round((Date.parse(dates[index] + "T00:00:00Z") - Date.parse(today + "T00:00:00Z")) / 86400000),
    latest: submissionVersions[index]?.[0],
  }));
  const outstanding = deadlines.filter(item => !item.latest);
  const overdue = outstanding.filter(item => item.days < 0);
  const nearest = outstanding.find(item => item.days >= 0);
  // Keep the dashboard focused on the next piece of work for the demo, even
  // when the seeded calendar dates are before today's date.
  const spotlight = nearest || outstanding[0];
  const submitted = deadlines.filter(item => item.latest).length;
  const reviewed = deadlines.filter(item => item.latest?.status === "Awaiting review").length;
  const dueLabel = (days: number) => days < 0 ? Math.abs(days) + " days overdue" : days === 0 ? "Due today" : "Due in " + days + " days";
  const openSubmission = (index: number) => {
    resetUpload();
    setSelectedSubmission(index);
    setParams({ tab: "submissions", submission: String(index) });
  };
  const closeSubmission = () => {
    resetUpload();
    setSelectedSubmission(null);
    setParams({ tab: "submissions" });
  };
  const addComment = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (selectedSubmission === null || !comment.trim()) return;
    setComments(current => ({ ...current, [selectedSubmission]: [...(current[selectedSubmission] || []), { author: "Aarav Menon", role: "Captain", body: comment.trim(), time: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }).format(new Date()) + " IST" }] }));
    setComment("");
    log("Comment added to " + schedule[selectedSubmission][0]);
  };

  return (
    <div className="min-h-screen bg-muted/30 text-foreground lg:grid lg:grid-cols-[288px_minmax(0,1fr)]">
      <aside className="border-b border-border bg-slate-950 text-slate-100 lg:sticky lg:top-0 p-4 lg:flex lg:h-screen lg:flex-col lg:border-b-0">
        <Link to="/workflows/events" className="mb-6 flex items-center rounded-xl px-3 py-2 text-white transition-colors hover:bg-white/10">
          <span><span className="block text-sm font-black tracking-tight">SportPass <span className="text-primary">India</span></span><span className="mt-0.5 block text-xs text-slate-400">Team workspace</span></span>
        </Link>
        <nav aria-label="Team workspace" className="flex gap-1 overflow-x-auto pb-3 lg:flex-col lg:space-y-1">
          {tabs.map(({ id, label, icon: Icon }) => <button key={id} onClick={() => go(id)} aria-current={tab === id ? "page" : undefined} className={"flex shrink-0 items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium transition-colors " + (tab === id ? "bg-primary text-primary-foreground shadow-sm" : "text-slate-300 hover:bg-white/10 hover:text-white")}><Icon size={17} />{label}{id === "people" && pending > 0 && <span className="ml-auto rounded bg-white/10 px-1.5 text-xs">{pending}</span>}</button>)}
        </nav>
        <div className="hidden px-6 pb-6 pt-8 lg:mt-auto lg:block"><p className="text-xs leading-5 text-slate-400">FFS India Season 7<br />Hosted by FMAE</p><Link to="/workflows/events/ffs-india-2026" className="mt-3 inline-flex items-center gap-2 text-xs text-white">Public event page <ArrowUpRight size={14} /></Link></div>
      </aside>
      <div className="min-w-0">
        <WorkflowWorkspaceHeader workspaceLabel="Team workspace" subtitle="FFS India Season 7" name="Aarav Menon" role="Captain · Team Lead" publicHref="/workflows/events/ffs-india-2026" onLogout={() => { sessionStorage.removeItem("sportpass_ffs_demo_authenticated"); navigate("/login"); }} />
        <main className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
          <section className={card + " overflow-hidden p-4 sm:p-5"}>
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div className="min-w-0">
                <p className="text-xs font-bold uppercase tracking-[0.18em] text-primary">{team.name}</p>
                <h1 className="mt-1 text-2xl font-black tracking-tight sm:text-3xl">{tabs.find(item => item.id === tab)?.label}</h1>
                <p className="mt-1 text-sm text-muted-foreground">FFS India Season 7 · {team.college}</p>
              </div>
              {tab === "people" && <Button onClick={() => { go("people"); setAdding(true); }} className="gap-2"><Plus size={16} /> Invite teammate</Button>}
            </div>
            <div className="mt-4 flex flex-wrap gap-x-5 gap-y-1 border-t pt-3 text-xs text-muted-foreground">
              <span>Hosted by FMAE</span><span>{team.category} category</span><span>{team.city}</span><span>November 2026</span>
            </div>
          </section>
          {notice && <div role="status" className="flex items-center justify-between gap-4 rounded-lg border border-orange-200 bg-orange-50 px-4 py-3 text-sm text-orange-900">{notice}<button onClick={() => setNotice("")} className="text-xs underline">Dismiss</button></div>}

          {tab === "overview" && <WorkflowApplicationStatus teamId="apex" documentStatuses={Object.values(submissionVersions).flatMap(versions => versions[0] ? [versions[0].status] : [])} requiredDocuments={schedule.length} />}
          {tab === "payments" && <WorkflowPaymentReview teamId="apex" />}
          {tab === "overview" && <>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              {[
                ["Submissions", submitted + " / " + schedule.length, "Deliverables uploaded", "submissions"],
                ["Overdue", String(overdue.length), "Deliverables still missing", "submissions"],
                ["In review", String(reviewed), "Latest versions awaiting FMAE", "submissions"],
                ["Team access", "1 active", pending + " invitations to prepare", "people"],
              ].map(([label,value,hint,target]) => <button key={label} onClick={() => go(target)} className={card + " p-5 text-left transition hover:border-primary/40"}><p className="text-sm text-muted-foreground">{label}</p><p className={"mt-2 text-2xl font-bold tracking-tight " + (label === "Overdue" && overdue.length ? "text-rose-600" : "")}>{value}</p><p className="mt-1 text-xs text-muted-foreground">{hint}</p></button>)}
            </div>
            <div className="grid gap-5 xl:grid-cols-[minmax(0,1.6fr)_minmax(280px,1fr)]">
              <section className={card + " border-l-4 border-l-primary p-6"}>
                <div className="flex flex-wrap items-center justify-between gap-3"><p className="text-xs font-semibold uppercase tracking-widest text-primary">{spotlight ? "Next submission" : "All deliverables uploaded"}</p><span className="text-xs text-muted-foreground">Programme route · {today} · IST</span></div>
                {spotlight ? <><h2 className="mt-5 text-lg font-semibold">{spotlight.name}</h2><div className="mt-3 flex flex-wrap items-center gap-3"><span className="text-sm text-muted-foreground">Scheduled for {spotlight.date}</span><span className="rounded-full bg-orange-50 px-3 py-1 text-xs font-semibold text-primary">Next in your route</span></div><p className="mt-4 text-sm leading-6 text-muted-foreground">Prepare this deliverable and check the submission requirements before uploading a version.</p><Button className="mt-5 gap-2" onClick={() => openSubmission(spotlight.index)}>Open submission <ArrowRight size={15} /></Button></> : <p className="mt-5 text-sm text-muted-foreground">Track the organiser’s review of your latest versions below.</p>}
              </section>
              <section className={card + " p-5"}>
                <h2 className="text-lg font-semibold">Submission progress</h2><div className="mt-5 flex items-end justify-between"><p className="text-3xl font-bold">{Math.round(submitted / schedule.length * 100)}<span className="text-base text-slate-400">%</span></p><p className="text-xs text-muted-foreground">uploaded</p></div>
                <div role="progressbar" aria-label="Deliverables uploaded" aria-valuemin={0} aria-valuemax={schedule.length} aria-valuenow={submitted} className="mt-3 h-2 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary" style={{width: submitted / schedule.length * 100 + "%"}} /></div>
                <dl className="mt-5 space-y-3 text-sm"><div className="flex justify-between"><dt className="text-muted-foreground">Awaiting review</dt><dd className="font-semibold">{reviewed}</dd></div><div className="flex justify-between"><dt className="text-muted-foreground">Not submitted</dt><dd className="font-semibold">{outstanding.length}</dd></div><div className="flex justify-between"><dt className="text-muted-foreground">Approved</dt><dd className="font-semibold">{deadlines.filter(item => item.latest?.status === "Approved").length}</dd></div></dl><p className="mt-4 border-t pt-3 text-xs text-slate-400">Uploading a version does not mean it is approved.</p>
              </section>
            </div>
            <div className="grid gap-5 xl:grid-cols-[minmax(0,1.6fr)_minmax(280px,1fr)]">
              <section className={card}>
                <div className="flex items-center justify-between border-b p-5"><h2 className="font-semibold">Submission tracker</h2><button onClick={() => go("submissions")} className="text-xs font-semibold text-primary">View all →</button></div>
                {deadlines.map(item => <button key={item.index} onClick={() => openSubmission(item.index)} className="flex w-full flex-wrap items-center gap-3 border-b px-5 py-3.5 text-left last:border-0 hover:bg-muted/40"><div className="min-w-0 flex-1 basis-40"><p className="text-sm font-medium">{item.name}</p><p className="mt-1 text-xs text-muted-foreground">{item.date}{item.latest ? " · " + item.latest.version : ""}</p></div><span className={"rounded-full px-2.5 py-1 text-[11px] " + (item.latest ? "bg-blue-50 text-blue-700" : item.days < 0 ? "bg-rose-50 text-rose-700" : "bg-orange-50 text-primary")}>{item.latest?.status || dueLabel(item.days)}</span><ArrowUpRight size={14} className="text-slate-400" /></button>)}
              </section>
              <div className="space-y-5">
                <section className={card + " p-5"}><h2 className="text-lg font-semibold">Team to-do</h2><div className="mt-3 divide-y">
                  <button onClick={() => go("people")} className="flex w-full items-center justify-between gap-3 py-3 text-left"><div><p className="text-sm font-medium">{pending ? "Invite your team" : "Track team invitations"}</p><p className="mt-1 text-xs text-muted-foreground">{pending ? pending + " people need an invitation" : "Invited people still need to accept"}</p></div><ArrowRight size={15} /></button>
                  <button onClick={() => go("team")} className="flex w-full items-center justify-between gap-3 py-3 text-left"><div><p className="text-sm font-medium">Review registration details</p><p className="mt-1 text-xs text-muted-foreground">{team.members} declared participants · {team.category}</p></div><ArrowRight size={15} /></button>
                  <button onClick={() => go("payments")} className="flex w-full items-center justify-between gap-3 py-3 text-left"><div><p className="text-sm font-medium">Payment instructions</p><p className="mt-1 text-xs text-muted-foreground">2 instalments · Dates to be confirmed</p></div><ArrowRight size={15} /></button>
                </div></section>
                <section className={card + " p-5"}><div className="flex items-center gap-2"><Flag size={16} className="text-primary" /><h2 className="text-lg font-semibold">Event details</h2></div><p className="mt-3 text-sm font-medium">FFS India Season 7</p><p className="mt-1 text-xs leading-5 text-muted-foreground">Kari Motor Speedways, Coimbatore<br />November 2026 · Exact date to be confirmed</p><Link to="/workflows/events/ffs-india-2026" className="mt-3 inline-flex items-center gap-2 text-xs font-semibold text-primary">View programme<ArrowUpRight size={14} /></Link></section>
              </div>
            </div>
            <section className={card + " p-5"}><h2 className="text-lg font-semibold">Workspace activity</h2><ul className="mt-4 space-y-3">{activity.slice(0,5).map((item,index) => <li key={index} className="flex items-start gap-3 text-sm text-muted-foreground"><Clock size={15} className="mt-0.5 shrink-0 text-slate-400" />{item}</li>)}</ul></section>
          </>}

          {tab === "team" && <WorkflowTeamRoster seed={initialPeople} />}

          {tab === "submissions" && selectedSubmission === 1 && <><button type="button" onClick={closeSubmission} className="w-fit text-sm font-semibold text-primary hover:text-orange-800">← Back to submissions</button><WorkflowExtensionRequest phaseName={schedule[1][0]} currentDeadline="2026-09-20" /></>}
          {tab === "people" && <>
            {adding && <form className={card + " p-5"} onSubmit={addPerson}><h2 className="font-semibold">Add a person to your team</h2><div className="mt-4 grid gap-4 md:grid-cols-3"><label className="text-xs">Full name<input name="name" required className={input} /></label><label className="text-xs">Personal email<input name="email" type="email" required className={input} /></label><label className="text-xs">Role<select name="role" className={input}>{["Member","Manager","Faculty Advisor"].map(role => <option key={role}>{role}</option>)}</select></label></div><div className="mt-4 flex gap-2"><Button type="submit">Add person</Button><Button type="button" variant="outline" onClick={() => setAdding(false)}>Cancel</Button></div></form>}
            <section className={card}><div className="flex flex-wrap items-center justify-between gap-3 border-b p-5"><div><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Workspace access</p><h2 className="mt-1 font-semibold">People with access</h2><p className="mt-1 text-xs text-muted-foreground">Access for {team.name} is managed separately from the team registration.</p></div><span className="text-xs text-muted-foreground">{people.filter(person => person.role !== "Faculty Advisor").length} participants · {people.filter(person => person.role === "Faculty Advisor").length} advisor</span></div><div className="border-b px-5 py-4"><label className="text-xs font-medium">Find a teammate<input type="search" value={peopleSearch} onChange={event => setPeopleSearch(event.target.value)} className={input} placeholder="Search name, email or role…" /></label><p className="mt-2 text-xs text-muted-foreground">Each person receives their own login. The Captain never assigns or sees anyone’s password.</p></div>{visiblePeople.length === 0 && <p className="p-5 text-sm text-muted-foreground">No teammates match your search.</p>}{visiblePeople.map(person => <div key={person.email} className="flex flex-wrap items-center gap-4 border-b p-5 last:border-0"><div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-bold">{person.name.split(" ").slice(0,2).map(part => part[0]).join("")}</div><div className="min-w-0 flex-1 basis-48"><h3 className="text-sm font-semibold">{person.name}</h3><p className="break-all text-xs text-muted-foreground">{person.email}</p><p className="mt-2 text-xs text-slate-400">{permission[person.role]}</p></div><span className="rounded-md bg-muted/40 px-3 py-1 text-xs font-medium">{person.role}</span>{person.role === "Captain" ? <span className="flex items-center gap-1 text-xs text-emerald-700"><Check size={14} />Active</span> : <Button size="sm" variant="outline" onClick={() => invite(person.email)} disabled={person.invited}><Mail size={14} className="mr-2" />{person.invited ? "Invitation queued" : "Invite teammate"}</Button>}</div>)}</section>
            <p className="text-xs text-muted-foreground">Invitees will verify their own email to join the same team. The Captain never assigns or sees their passwords.</p>
          </>}

          {tab === "submissions" && (selectedSubmission === null ? <section className={card}><div className="border-b p-5"><h2 className="font-semibold">Technical submission schedule</h2><p className="mt-1 text-xs leading-5 text-muted-foreground">Open a submission to view the latest version, older versions and organiser comments.</p></div>{schedule.map(([name,date],index) => <button type="button" key={name} onClick={() => openSubmission(index)} className="flex w-full flex-wrap items-center gap-4 border-b px-5 py-4 text-left transition hover:bg-muted/40 last:border-0"><span className="w-6 font-mono text-xs text-slate-400">{String(index+1).padStart(2,"0")}</span><div className="min-w-0 flex-1 basis-48"><h3 className="text-sm font-medium">{name}</h3><p className="mt-1 text-xs text-muted-foreground">{date}</p></div><span className="rounded-full bg-muted px-3 py-1 text-[11px] text-muted-foreground">{submissionVersions[index]?.length || 0} versions</span><ArrowRight size={16} className="text-primary" /></button>)}</section> : <section className="space-y-5"><button type="button" onClick={closeSubmission} className="text-sm font-semibold text-primary hover:text-orange-800">← Back to submissions</button><div className={card + " p-6"}><div className="flex flex-wrap items-start justify-between gap-4"><div><p className="text-[10px] font-bold uppercase tracking-[.16em] text-primary">Submission {String(selectedSubmission + 1).padStart(2, "0")}</p><h2 className="mt-2 text-xl font-bold">{schedule[selectedSubmission][0]}</h2><p className="mt-1 text-sm text-muted-foreground">Due {schedule[selectedSubmission][1]} · Latest version shown first</p></div><Button onClick={() => setUploading(true)} className="gap-2"><Plus size={16} />{submissionVersions[selectedSubmission]?.length ? "Upload new version" : "Add first submission"}</Button></div>{uploading && <form onSubmit={submitVersion} className="mt-6 space-y-4 rounded-xl border border-orange-200 bg-orange-50/40 p-5">
  <div><h3 className="font-semibold">Prepare your submission</h3><p className="mt-1 text-xs leading-5 text-muted-foreground">Choose a file, explain what changed, then submit for review. Earlier versions remain available.</p></div>
  <label className="block rounded-lg border border-dashed border-orange-300 bg-white p-4 text-sm font-medium">Submission file
    <input type="file" className="mt-3 block w-full text-xs" accept=".pdf,.xlsx,.xls,.csv,.docx,.zip,.mp4,.mov" onChange={event => {
      const file = event.target.files?.[0];
      setDraftFile(null); setUploadError("");
      if (!file) return;
      if (!file.size || file.size > 25 * 1024 * 1024 || !/\.(pdf|xlsx|xls|csv|docx|zip|mp4|mov)$/i.test(file.name)) { setUploadError("Choose a supported, non-empty file under 25 MB."); return; }
      setDraftFile(file);
    }} />
    <span className="mt-2 block text-xs font-normal text-muted-foreground">PDF, spreadsheet, DOCX, ZIP or video · Up to 25 MB</span>
  </label>
  {draftFile && <p className="break-all text-sm text-emerald-700"><Check size={15} className="mr-1 inline" />Ready to submit: {draftFile.name} · {(draftFile.size / 1024 / 1024).toFixed(2)} MB</p>}
  {uploadError && <p role="alert" className="text-sm text-red-600">{uploadError}</p>}
  <label className="block text-xs font-medium">Version notes (optional)<textarea rows={3} maxLength={2000} value={versionNote} onChange={event => setVersionNote(event.target.value)} className={input} placeholder="Describe the updates in this version…" /></label>
  <div className="flex flex-wrap gap-2"><Button type="submit" disabled={!draftFile}>Submit for review</Button><Button type="button" variant="outline" onClick={resetUpload}>Cancel</Button></div>
</form>}
{!uploading && submissionVersions[selectedSubmission]?.length > 0 && <div className="mt-5 flex items-start gap-3 rounded-lg border border-blue-100 bg-blue-50 p-4"><Check size={18} className="mt-0.5 text-blue-700" /><div><p className="text-sm font-semibold text-blue-900">{submissionVersions[selectedSubmission][0].version} submitted · Awaiting review</p><p className="mt-1 text-xs text-blue-700">Submitted by {submissionVersions[selectedSubmission][0].author} · {submissionVersions[selectedSubmission][0].uploaded}</p></div></div>}
<div className="mt-6 divide-y rounded-lg border">{(submissionVersions[selectedSubmission] || []).length === 0 ? <div className="p-6 text-center"><FileText className="mx-auto h-7 w-7 text-slate-400" /><p className="mt-3 text-sm font-semibold">No version uploaded</p><p className="mt-1 text-xs text-muted-foreground">Version 1 will appear here when the team uploads the first file.</p></div> : submissionVersions[selectedSubmission].map((version, index) => <div key={version.version} className="flex flex-wrap items-center gap-4 p-4"><span className={"flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-xs font-bold " + (index === 0 ? "bg-orange-100 text-primary" : "bg-muted text-muted-foreground")}>{version.version}</span><div className="min-w-0 flex-1"><div className="flex flex-wrap items-center gap-2"><p className="truncate text-sm font-semibold">{version.file}</p>{index === 0 && <span className="rounded-full bg-orange-50 px-2 py-0.5 text-[10px] font-bold text-primary">Latest</span>}</div><p className="mt-1 text-xs text-muted-foreground">Uploaded by {version.author} · {version.uploaded}</p>{version.note && <p className="mt-2 whitespace-pre-wrap break-words text-xs text-muted-foreground">{version.note}</p>}</div><span className="rounded-full bg-muted px-3 py-1 text-[11px] text-muted-foreground">{version.status}</span><Button variant="outline" size="sm" disabled={!version.attachment} onClick={() => downloadVersion(version)}>{version.attachment ? "Download" : "File on record"}</Button></div>)}</div></div><div className={card + " p-6"}><div className="flex items-center gap-2"><MessageSquare size={18} className="text-primary" /><h3 className="font-semibold">Comments</h3></div><div className="mt-4 space-y-3">{(comments[selectedSubmission] || []).length === 0 ? <p className="text-sm text-muted-foreground">No comments yet. The organiser’s review notes will appear here.</p> : comments[selectedSubmission].map((item, index) => <div key={index} className="rounded-lg bg-muted/40 p-4 text-sm text-foreground"><p className="text-xs font-semibold text-muted-foreground">{item.author}</p><p className="mt-2 leading-6">{item.body}</p><p className="mt-2 text-[11px] text-slate-400">{item.role}</p></div>)}</div><form onSubmit={addComment} className="mt-5 flex flex-col gap-3 border-t pt-5 sm:flex-row"><input value={comment} onChange={event => setComment(event.target.value)} className={input + " mt-0 flex-1"} placeholder="Reply to the organiser or add a note…" /><Button type="submit" disabled={!comment.trim()}>Add comment</Button></form></div></section>)}
          {tab === "payments" && <section className={card + " max-w-3xl p-6"}><h2 className="font-semibold">Registration fees</h2><p className="mt-2 text-sm text-muted-foreground">Standard fee for a 25-member team.</p><p className="mt-5 text-3xl font-bold">₹64,900 <span className="text-xs font-normal text-muted-foreground">including 18% GST</span></p><p className="mt-5 text-xs leading-5 text-muted-foreground">Instalment amounts and due dates will be confirmed by FMAE. Payment evidence is reviewed separately for each instalment.</p></section>}
          {tab === "feedback" && <section className="space-y-5"><div className={card + " p-5"}><p className="text-[10px] font-bold uppercase tracking-[.16em] text-primary">Organiser messages</p><h2 className="mt-2 text-xl font-bold">Messages & announcements</h2><p className="mt-1 text-sm text-muted-foreground">Updates from FMAE, including announcements, review notes and actions linked to your team submissions.</p></div><div className="space-y-3">{messages.length ? messages.map(item => <article key={item.id} className={card + " p-5"}><div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-xs font-semibold text-muted-foreground">{item.author}</p><h3 className="mt-2 text-base font-semibold">{item.title}</h3><p className="mt-2 text-sm leading-6 text-muted-foreground">{item.message}</p></div><span className={"rounded-full px-3 py-1 text-[11px] font-semibold " + (item.tone === "rose" ? "bg-rose-50 text-rose-700" : item.tone === "amber" ? "bg-amber-50 text-amber-700" : "bg-blue-50 text-blue-700")}>{item.status}</span></div><div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t pt-3 text-xs text-muted-foreground"><span>{item.time} · FFS India Season 7</span><button onClick={() => openSubmission(item.submission)} className="font-semibold text-primary">Open submission <ArrowRight size={14} className="ml-1 inline" /></button></div></article>) : <div className={card + " p-8 text-center text-sm text-muted-foreground"}>No organiser messages yet.</div>}</div></section>}
        </main>
      </div>
    </div>
  );
}
