import { useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";

const key = "workflow-extension-ffs-apex-ses-v1";
const change = "workflow-extension-change";
type Entry = { actor: string; action: string; time: string; reason: string };
export type WorkflowExtensionRequestData = { status: string; requested: string; effective: string; reason: string; history: Entry[] };
const initial: WorkflowExtensionRequestData = { status: "Requested", requested: "2026-09-23", effective: "2026-09-20", reason: "The impact attenuator test report is still awaited from our supplier.", history: [{ actor: "Aarav Menon · Captain", action: "Requested extension: 20 Sep → 23 Sep 2026", time: "17 Sep 2026, 10:30 IST", reason: "The impact attenuator test report is still awaited from our supplier." }] };
const dateLabel = (date: string) => new Date(date + "T12:00:00+05:30").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "Asia/Kolkata" });

export function WorkflowExtensionRequest({ organiser = false, phaseName = "SES & impact attenuator data", currentDeadline = "2026-09-20", teamName = "Apex E-Motorsports", requestKey = key, initialRequest = initial }: { organiser?: boolean; phaseName?: string; currentDeadline?: string; teamName?: string; requestKey?: string; initialRequest?: WorkflowExtensionRequestData }) {
  const fallback = JSON.stringify(initialRequest);
  const snapshot = () => localStorage.getItem(requestKey) || fallback;
  const subscribe = (callback: () => void) => { const eventKey = change + ":" + requestKey; window.addEventListener(eventKey, callback); window.addEventListener("storage", callback); return () => { window.removeEventListener(eventKey, callback); window.removeEventListener("storage", callback); }; };
  const raw = useSyncExternalStore(subscribe, snapshot, () => fallback);
  const request: WorkflowExtensionRequestData = JSON.parse(raw);
  const [date, setDate] = useState(request.requested);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const pending = request.status === "Requested";
  const update = (status: string) => {
    if (!reason.trim()) { setError("Please add a reason or response."); return; }
    if (status !== "Rejected" && (!date || date <= request.effective)) { setError("Choose a date after the current deadline."); return; }
    const effective = status === "Approved" ? date : request.effective;
    const action = status === "Rejected" ? "Rejected extension; deadline unchanged" : `${status === "Approved" ? "Approved extension" : "Requested extension"}: ${dateLabel(request.effective)} → ${dateLabel(date)}`;
    const next: WorkflowExtensionRequestData = { ...request, status, effective, requested: status === "Requested" ? date : request.requested, reason: status === "Requested" ? reason.trim() : request.reason, history: [...request.history, { actor: organiser ? "FMAE organiser" : "Aarav Menon · Captain", action, reason: reason.trim(), time: new Date().toLocaleString("en-IN", { timeZone: "Asia/Kolkata" }) + " IST" }] };
    try { localStorage.setItem(requestKey, JSON.stringify(next)); window.dispatchEvent(new Event(change + ":" + requestKey)); setReason(""); setError(""); } catch { setError("Could not save this request. Please try again."); }
  };
  return <section className="rounded-xl border bg-card p-5 text-card-foreground sm:p-6">
    <div className="flex flex-wrap items-start justify-between gap-3"><div><h2 className="text-lg font-bold">Request a deadline extension</h2><p className="mt-1 text-sm text-muted-foreground">{teamName} · {phaseName}</p></div><span className="rounded-full bg-muted px-3 py-1 text-xs font-medium">{pending ? "Awaiting organiser response" : request.status}</span></div>
    <dl className="my-5 grid gap-4 rounded-lg bg-muted/30 p-4 sm:grid-cols-3">{[["Current deadline", currentDeadline], ["Requested deadline", request.requested], ["Effective deadline", request.effective]].map(([label, value]) => <div key={label}><dt className="text-xs text-muted-foreground">{label}</dt><dd className="mt-1 text-sm font-semibold">{dateLabel(value)}<span className="block text-xs font-normal text-muted-foreground">23:59 IST</span></dd></div>)}</dl>
    <p className="text-sm leading-6"><span className="font-semibold">Request reason: </span>{request.reason}</p>
    <p className="mt-2 text-xs text-muted-foreground">Applies to this team and phase only. Pending requests do not change the effective deadline.</p>
    {((organiser && pending) || (!organiser && !pending)) && <form className="mt-5 space-y-4 border-t pt-5" onSubmit={event => { event.preventDefault(); update(organiser ? "Approved" : "Requested"); }}>
      <label className="block text-sm font-medium">{organiser ? "Approve until (you can choose a different date)" : "Requested deadline"}<input required type="date" min={request.effective} value={date} onChange={event => setDate(event.target.value)} className="mt-2 block rounded-lg border bg-background px-3 py-2" /></label>
      <label className="block text-sm font-medium">{organiser ? "Response to team" : "Reason for extension"}<textarea required maxLength={2000} rows={3} value={reason} onChange={event => setReason(event.target.value)} className="mt-2 w-full rounded-lg border bg-background p-3 text-sm" placeholder={organiser ? "Explain your decision…" : "Explain why you need more time…"} /></label>
      <div className="flex flex-wrap gap-2"><Button type="submit">{organiser ? "Approve extension" : "Request extension"}</Button>{organiser && <Button type="button" variant="outline" onClick={() => update("Rejected")}>Reject request</Button>}</div>
    </form>}
    {!organiser && pending && <p className="mt-4 rounded-lg border border-orange-100 bg-orange-50 p-3 text-sm">Your request is with FMAE. The current deadline applies until an extension is approved.</p>}
    {error && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}
    <details className="mt-5 border-t pt-4" open><summary className="cursor-pointer text-sm font-semibold">Extension history · {request.history.length}</summary><ol className="mt-4 space-y-4">{request.history.map((entry, index) => <li key={index} className="border-l-2 border-primary/20 pl-4"><p className="text-sm font-medium">{entry.action}</p><p className="mt-1 text-xs text-muted-foreground">{entry.actor} · {entry.time}</p><p className="mt-2 whitespace-pre-wrap text-sm">{entry.reason}</p></li>)}</ol></details>
  </section>;
}
