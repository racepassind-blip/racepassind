import { ClipboardList, CreditCard, Users, FileCheck } from "lucide-react";
import { paymentSummary, useApprovalSnapshot, useRosterSummary } from "@/lib/workflowApprovalState";

export function WorkflowApplicationStatus({ teamId, documentStatuses, requiredDocuments, eventId = "ffs-india-2026" }: {
  teamId: string; documentStatuses: string[]; requiredDocuments: number; eventId?: string;
}) {
  const [approval] = useApprovalSnapshot(eventId, [teamId]);
  const roster = useRosterSummary(teamId);
  const approved = documentStatuses.filter(status => status === "Approved").length;
  const pending = documentStatuses.filter(status => status === "Awaiting review").length;
  const changes = documentStatuses.filter(status => status === "Changes requested").length;
  const documents = approved === requiredDocuments && requiredDocuments > 0 ? "Approved" : changes ? "Changes requested" : pending ? "Awaiting review" : documentStatuses.length ? "Incomplete" : "Not submitted";
  const items = [
    { label: "Registration approval", value: approval.registration, detail: "Entry eligibility only", icon: ClipboardList },
    { label: "Payment approval", value: paymentSummary(approval.payments), detail: `${approval.payments.filter(status => status === "Approved").length} / ${approval.payments.length} instalments approved`, icon: CreditCard },
    { label: "Roster submission", value: roster.status, detail: roster.detail, icon: Users },
    { label: "Document approval", value: documents, detail: `${approved} / ${requiredDocuments} approved · ${pending} in review · ${Math.max(0, requiredDocuments - documentStatuses.length)} missing`, icon: FileCheck },
  ];
  return <section aria-label="Application statuses" className="space-y-2">
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">{items.map(({ label, value, detail, icon: Icon }) => <div key={label} className="rounded-xl border bg-card p-4">
      <div className="flex items-center justify-between gap-2"><p className="text-xs text-muted-foreground">{label}</p><Icon size={17} className="text-primary" /></div>
      <p className={"mt-3 text-base font-semibold " + (value === "Approved" ? "text-emerald-700" : value === "Changes requested" || value === "Action required" ? "text-rose-700" : "text-foreground")}>{value}</p>
      <p className="mt-1 text-xs leading-5 text-muted-foreground">{detail}</p>
    </div>)}</div>
    <p className="text-xs text-muted-foreground">Each status is tracked separately. Registration approval does not approve payments, the roster or documents.</p>
  </section>;
}
