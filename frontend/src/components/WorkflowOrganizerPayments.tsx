import { useState } from "react";
import { Check, CreditCard, FileCheck2, IndianRupee, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { paymentSummary, saveApproval, useApprovalSnapshot, type ApprovalState } from "@/lib/workflowApprovalState";

type PaymentTeam = { id: string; name: string; college: string; category: string; members: number };
const card = "rounded-xl border border-border bg-white";

function PaymentStatus({ value }: { value: string }) {
  const tone = value === "Approved" ? "bg-emerald-50 text-emerald-700" : value === "Action required" ? "bg-rose-50 text-rose-700" : value === "Partially approved" ? "bg-blue-50 text-blue-700" : value === "Awaiting review" ? "bg-amber-50 text-amber-700" : "bg-muted text-muted-foreground";
  return <span className={`rounded-full px-2.5 py-1 text-[11px] font-medium ${tone}`}>{value}</span>;
}

function PaymentRow({ eventId, team, state }: { eventId: string; team: PaymentTeam; state: ApprovalState }) {
  const [error, setError] = useState("");
  const decide = (index: number, status: string) => {
    try { saveApproval(eventId, team.id, { payments: state.payments.map((value, i) => i === index ? status : value) }); setError(""); }
    catch { setError("Could not save the payment decision. Please try again."); }
  };
  const approved = state.payments.filter(value => value === "Approved").length;
  const awaiting = state.payments.filter(value => value === "Awaiting review").length;
  return <article className="border-b p-5 last:border-0 sm:p-6">
    <div className="flex flex-wrap items-start gap-4">
      <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-orange-50 text-sm font-bold text-primary">{team.name.split(" ").map(word => word[0]).join("").slice(0, 2)}</div>
      <div className="min-w-0 flex-1"><div className="flex flex-wrap items-center gap-3"><h3 className="font-semibold">{team.name}</h3><PaymentStatus value={paymentSummary(state.payments)} /></div><p className="mt-1 text-sm text-muted-foreground">{team.college} · {team.category} · {team.members} members</p><div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground"><span>{approved} of {state.payments.length} instalments approved</span><span>₹64,900 registration value</span>{awaiting > 0 && <span className="font-medium text-amber-700">{awaiting} awaiting review</span>}</div></div>
      <div className="hidden items-center gap-2 text-xs text-muted-foreground sm:flex"><CreditCard size={15} className="text-primary" /> Payment evidence</div>
    </div>
    <div className="mt-5 overflow-hidden rounded-lg border bg-muted/20">
      {state.payments.map((status, index) => <div key={index} className="flex flex-wrap items-center gap-3 border-b p-3.5 last:border-0"><div className="flex min-w-0 flex-1 items-center gap-3"><span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white text-xs font-semibold text-muted-foreground">{index + 1}</span><div><p className="text-sm font-medium">Instalment {index + 1}</p><p className="mt-0.5 text-xs text-muted-foreground">Receipt {team.id.toUpperCase()}-PAY-0{index + 1} · Evidence submitted</p></div></div><PaymentStatus value={status} />{status === "Awaiting review" && <div className="flex gap-2"><Button size="sm" onClick={() => decide(index, "Approved")}><Check size={14} className="mr-1.5" />Approve</Button><Button size="sm" variant="outline" onClick={() => decide(index, "Rejected")}>Reject</Button></div>}{status === "Rejected" && <Button size="sm" variant="outline" onClick={() => decide(index, "Awaiting review")}>Review replacement</Button>}</div>)}
    </div>
    {error && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}
  </article>;
}

export function WorkflowOrganizerPayments({ eventId = "ffs-india-2026", teams }: { eventId?: string; teams: PaymentTeam[] }) {
  const states = useApprovalSnapshot(eventId, teams.map(team => team.id));
  const awaiting = states.reduce((total, state) => total + state.payments.filter(value => value === "Awaiting review").length, 0);
  const approved = states.reduce((total, state) => total + state.payments.filter(value => value === "Approved").length, 0);
  const actionRequired = states.reduce((total, state) => total + state.payments.filter(value => value === "Rejected").length, 0);
  return <div className="space-y-5">
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4"><div className={card + " p-5"}><div className="flex items-center justify-between"><p className="text-xs text-muted-foreground">Registered teams</p><CreditCard size={18} className="text-primary" /></div><p className="mt-2 text-3xl font-bold">{teams.length}</p><p className="mt-1 text-xs text-muted-foreground">Payment accounts in this event</p></div><div className={card + " border-amber-200 p-5"}><div className="flex items-center justify-between"><p className="text-xs text-muted-foreground">Awaiting review</p><ShieldAlert size={18} className="text-amber-600" /></div><p className="mt-2 text-3xl font-bold text-amber-700">{awaiting}</p><p className="mt-1 text-xs text-muted-foreground">Evidence needs a decision</p></div><div className={card + " border-emerald-200 p-5"}><div className="flex items-center justify-between"><p className="text-xs text-muted-foreground">Approved instalments</p><FileCheck2 size={18} className="text-emerald-600" /></div><p className="mt-2 text-3xl font-bold text-emerald-700">{approved}</p><p className="mt-1 text-xs text-muted-foreground">Across all registered teams</p></div><div className={card + " p-5"}><div className="flex items-center justify-between"><p className="text-xs text-muted-foreground">Action required</p><IndianRupee size={18} className="text-rose-600" /></div><p className="mt-2 text-3xl font-bold text-rose-600">{actionRequired}</p><p className="mt-1 text-xs text-muted-foreground">Rejected or returned evidence</p></div></div>
    {awaiting > 0 && <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-amber-200 bg-amber-50 p-4"><div><p className="font-semibold text-amber-950">{awaiting} payment {awaiting === 1 ? "reference needs" : "references need"} review</p><p className="mt-1 text-sm text-amber-900/70">Confirm the receipt before marking the instalment as approved.</p></div><span className="rounded-full bg-white px-3 py-1 text-xs font-medium text-amber-800">Finance queue</span></div>}
    <section className={card + " overflow-hidden"}><div className="border-b p-5 sm:p-6"><div className="flex flex-wrap items-end justify-between gap-3"><div><p className="text-[10px] font-bold uppercase tracking-[0.16em] text-primary">Finance operations</p><h2 className="mt-1 text-lg font-bold">Payment review queue</h2><p className="mt-1 text-sm text-muted-foreground">Review instalment evidence separately from registration, roster and document approvals.</p></div><span className="text-xs text-muted-foreground">{teams.length} teams · 2 instalments each</span></div></div>{teams.map((team, index) => <PaymentRow key={team.id} eventId={eventId} team={team} state={states[index]} />)}{!teams.length && <p className="p-6 text-sm text-muted-foreground">No team payments to review.</p>}</section>
  </div>;
}
