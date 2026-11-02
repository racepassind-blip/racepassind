import { useState, type FormEvent } from "react";
import { Flag, Plus, Pencil, Trash2, Users } from "lucide-react";
import { Button } from "@/components/ui/button";
import { notifyRosterChange } from "@/lib/workflowApprovalState";

type Member = { id: string; name: string; email: string; role: string };
type Roster = { draft: Member[]; submitted: Member[] | null; submittedAt: string | null; revision: number; dirty: boolean };
const defaultKey = "sportpass_ffs_india_2026_apex_roster_v1";
const roles = ["Captain", "Manager", "Faculty Advisor", "Driver", "Mechanical", "Electrical", "Aerodynamics", "Manufacturing", "Operations", "Member"];
const field = "mt-1 w-full rounded-lg border border-input bg-background px-3 py-2 text-sm";

function readRoster(seed: Member[], storageKey = defaultKey, submittedSample = false): Roster {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey) || "null");
    if (value && Array.isArray(value.draft)) return value;
  } catch { /* Start with the registration roster when storage is unavailable. */ }
  return { draft: seed, submitted: submittedSample ? seed : null, submittedAt: submittedSample ? "2026-08-12T18:42:00+05:30" : null, revision: submittedSample ? 1 : 0, dirty: !submittedSample };
}

export function WorkflowTeamRoster({ seed = [], readOnly = false, teamId = "apex" }: { seed?: Array<{ name: string; email: string; role: string }>; readOnly?: boolean; teamId?: string }) {
  const storageKey = `sportpass_ffs_india_2026_${teamId}_roster_v1`;
  const [roster, setRoster] = useState(() => readRoster(seed.map((member, index) => ({ ...member, id: String(index) })), storageKey, teamId !== "apex" && readOnly));
  const [editing, setEditing] = useState<Member | null>(null);
  const [search, setSearch] = useState("");
  const [confirmSubmit, setConfirmSubmit] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const persist = (next: Roster) => {
    try { localStorage.setItem(storageKey, JSON.stringify(next)); setRoster(next); notifyRosterChange(); setError(""); return true; }
    catch { setError("Could not save the roster. Please try again."); return false; }
  };
  const saveMember = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!editing) return;
    const member = { ...editing, name: editing.name.trim(), email: editing.email.trim().toLowerCase() };
    if (!member.name || !member.email || !member.role) { setError("Name, email and team role are required."); return; }
    if (roster.draft.some(item => item.id !== member.id && item.email.toLowerCase() === member.email)) { setError("This email is already on the team list."); return; }
    const draft = roster.draft.some(item => item.id === member.id) ? roster.draft.map(item => item.id === member.id ? member : item) : [...roster.draft, member];
    if (persist({ ...roster, draft, dirty: true })) { setEditing(null); setNotice("Member saved. Submit the updated team list when it is ready."); }
  };
  const members = readOnly ? roster.submitted || [] : roster.draft;
  const visible = members.filter(member => `${member.name} ${member.email} ${member.role}`.toLowerCase().includes(search.toLowerCase()));
  const submit = () => {
    if (!roster.draft.length || roster.draft.some(member => !member.name.trim() || !member.email.trim() || !member.role)) { setError("Complete each member’s name, email and role before submitting."); return; }
    if (persist({ ...roster, submitted: roster.draft.map(member => ({ ...member })), submittedAt: new Date().toISOString(), revision: roster.revision + 1, dirty: false })) {
      setConfirmSubmit(false); setNotice("Team list submitted. The organiser can now view this version.");
    }
  };
  return <section className="overflow-hidden rounded-xl border bg-card shadow-sm">
    <div className="flex flex-wrap items-center justify-between gap-4 border-b p-5">
      <div><div className="flex items-center gap-2"><Flag className="h-5 w-5 text-primary" /><h2 className="text-lg font-semibold">Team members</h2><span className="rounded-full bg-muted px-2.5 py-1 text-xs">{members.length}</span></div><p className="mt-2 text-sm text-muted-foreground">{readOnly ? "Submitted team list for organiser review." : "Build your crew, assign team roles and submit the final member list."}</p></div>
      {!readOnly && <div className="flex gap-2"><Button variant="outline" onClick={() => { setEditing({ id: crypto.randomUUID(), name: "", email: "", role: "Member" }); setError(""); setConfirmSubmit(false); }}><Plus className="mr-2 h-4 w-4" />Add member</Button><Button disabled={!roster.dirty || !members.length || !!editing} onClick={() => setConfirmSubmit(true)}>Submit team list</Button></div>}
    </div>
    <div className="flex flex-wrap items-center justify-between gap-3 border-b bg-muted/20 px-5 py-3 text-xs text-muted-foreground"><span>{readOnly ? roster.submitted ? `Submitted · Version ${roster.revision}` : "No team list submitted yet" : roster.dirty ? roster.submitted ? "Unsubmitted changes · organiser sees the previous version" : "Draft · ready to complete" : `Submitted · Version ${roster.revision}`}</span>{roster.submittedAt && <span>{new Date(roster.submittedAt).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })} IST</span>}</div>
    {error && <p role="alert" className="px-5 pt-4 text-sm text-destructive">{error}</p>}
    {notice && <p role="status" className="px-5 pt-4 text-sm text-emerald-700">{notice}</p>}
    {editing && !readOnly && <form onSubmit={saveMember} className="m-5 rounded-lg border bg-muted/20 p-4"><h3 className="font-semibold">{roster.draft.some(item => item.id === editing.id) ? "Edit member" : "Add team member"}</h3><div className="mt-4 grid gap-4 md:grid-cols-3"><label className="text-sm">Full name *<input required maxLength={120} className={field} value={editing.name} onChange={e => setEditing({ ...editing, name: e.target.value })} /></label><label className="text-sm">Email *<input required type="email" className={field} value={editing.email} onChange={e => setEditing({ ...editing, email: e.target.value })} /></label><label className="text-sm">Team role *<select required className={field} value={editing.role} onChange={e => setEditing({ ...editing, role: e.target.value })}>{roles.map(role => <option key={role}>{role}</option>)}</select></label></div><div className="mt-4 flex gap-2"><Button type="submit">Save member</Button><Button type="button" variant="outline" onClick={() => { setEditing(null); setError(""); }}>Cancel</Button></div></form>}
    {confirmSubmit && <div className="m-5 rounded-lg border border-primary/30 bg-primary/5 p-4"><h3 className="font-semibold">Submit {members.length} team members?</h3><p className="mt-1 text-sm text-muted-foreground">FMAE will see this roster with every member’s name, email and team role. Later edits stay in your draft until you submit again.</p><div className="mt-3 flex gap-2"><Button onClick={submit}>Confirm submission</Button><Button variant="outline" onClick={() => setConfirmSubmit(false)}>Keep editing</Button></div></div>}
    <div className="p-5"><input aria-label="Search team members" type="search" className={field} placeholder="Search member name, email or role" value={search} onChange={e => setSearch(e.target.value)} /></div>
    <div className="grid gap-4 p-5 sm:grid-cols-2">{visible.map((member, index) => <article key={member.id} className="group relative overflow-hidden rounded-2xl border bg-background p-5 transition hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md"><div className="absolute inset-y-0 left-0 w-1 bg-gradient-to-b from-orange-400 via-primary to-slate-900" /><div className="flex items-center gap-4"><div className="flex h-16 w-16 shrink-0 items-center justify-center rounded-full border-4 border-orange-100 bg-[#101b35] text-base font-bold text-orange-300 shadow-sm">{member.name.split(" ").slice(0, 2).map(part => part[0]).join("")}</div><div className="min-w-0 flex-1"><div className="flex items-start justify-between gap-3"><div className="min-w-0"><p className="truncate font-semibold">{member.name}</p><div className="my-2 h-px bg-border" /><p className="truncate text-xs font-semibold uppercase tracking-[0.12em] text-primary">{member.role}</p><p className="mt-2 truncate text-xs text-muted-foreground">{member.email}</p></div><span className="shrink-0 text-[10px] font-bold tracking-[0.18em] text-muted-foreground/60">{String(index + 1).padStart(2, "0")}</span></div></div>{!readOnly && <div className="flex shrink-0 flex-col gap-1 border-l pl-2"><Button size="sm" variant="ghost" aria-label={`Edit ${member.name}`} onClick={() => { setEditing({ ...member }); setConfirmSubmit(false); }}><Pencil className="h-4 w-4" /></Button><Button size="sm" variant="ghost" aria-label={`Remove ${member.name}`} onClick={() => { if (window.confirm(`Remove ${member.name} from the draft roster?`)) persist({ ...roster, draft: roster.draft.filter(item => item.id !== member.id), dirty: true }); }}><Trash2 className="h-4 w-4 text-destructive" /></Button></div>}</div></article>)}</div>
    {!visible.length && <div className="p-8 text-center text-sm text-muted-foreground"><Users className="mx-auto mb-2 h-6 w-6" />{search ? "No members match your search." : readOnly ? "The team has not submitted its member list." : "Add your first team member to get started."}</div>}
    {!readOnly && <p className="border-t px-5 py-4 text-xs text-muted-foreground">Team roles describe each member’s responsibility. Manage login invitations and permissions under Access.</p>}
  </section>;
}
