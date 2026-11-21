import { useSyncExternalStore } from "react";

const changeEvent = "workflow-approval-change";
export type ApprovalState = { registration: string; payments: string[] };
const defaults: Record<string, ApprovalState> = {
  apex: { registration: "Under review", payments: ["Awaiting review", "Not submitted"] },
  vjti: { registration: "Changes requested", payments: ["Not submitted", "Not submitted"] },
  nitk: { registration: "Approved", payments: ["Approved", "Approved"] },
};
const key = (eventId: string, teamId: string) => `sportpass_approvals_${eventId}_${teamId}`;
export function readApprovals(eventId: string, teamId: string): ApprovalState {
  const fallback = eventId === "ffs-india-2026" ? defaults[teamId] : undefined;
  try {
    const saved = JSON.parse(localStorage.getItem(key(eventId, teamId)) || "null");
    if (saved && typeof saved.registration === "string" && Array.isArray(saved.payments)) return saved;
  } catch { /* Use the sample state if browser storage is unavailable. */ }
  return fallback || { registration: "Under review", payments: ["Not submitted", "Not submitted"] };
}
export function saveApproval(eventId: string, teamId: string, change: Partial<ApprovalState>) {
  localStorage.setItem(key(eventId, teamId), JSON.stringify({ ...readApprovals(eventId, teamId), ...change }));
  window.dispatchEvent(new Event(changeEvent));
}
export function notifyRosterChange() { window.dispatchEvent(new Event(changeEvent)); }
function subscribe(callback: () => void) {
  window.addEventListener(changeEvent, callback);
  window.addEventListener("storage", callback);
  return () => { window.removeEventListener(changeEvent, callback); window.removeEventListener("storage", callback); };
}
export function useApprovalSnapshot(eventId: string, teamIds: string[]) {
  return JSON.parse(useSyncExternalStore(subscribe,
    () => JSON.stringify(teamIds.map(id => readApprovals(eventId, id))),
    () => "[]")) as ApprovalState[];
}
export function paymentSummary(payments: string[]) {
  if (payments.every(status => status === "Approved")) return "Approved";
  if (payments.includes("Rejected")) return "Action required";
  if (payments.includes("Awaiting review")) return "Awaiting review";
  if (payments.includes("Approved")) return "Partially approved";
  return "Not submitted";
}
export function useRosterSummary(teamId: string) {
  const raw = useSyncExternalStore(subscribe, () => {
    try { return localStorage.getItem(`sportpass_ffs_india_2026_${teamId}_roster_v1`) || ""; }
    catch { return ""; }
  }, () => "");
  try {
    const roster = JSON.parse(raw);
    if (Array.isArray(roster.submitted) && roster.submitted.length) return { status: "Submitted", detail: `V${roster.revision} · ${roster.submitted.length} members${roster.dirty ? " · Draft changes pending" : ""}` };
    return { status: "Draft", detail: "Not yet submitted to the organiser" };
  } catch {
    return teamId === "nitk" || teamId === "vjti"
      ? { status: "Submitted", detail: "V1 · Sample submitted roster" }
      : { status: "Draft", detail: "Not yet submitted to the organiser" };
  }
}
