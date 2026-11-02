import { useState } from "react";
import { Button } from "@/components/ui/button";
import { saveApproval, useApprovalSnapshot } from "@/lib/workflowApprovalState";

export function WorkflowPaymentReview({ teamId, organiser = false, eventId = "ffs-india-2026" }: { teamId: string; organiser?: boolean; eventId?: string }) {
  const [state] = useApprovalSnapshot(eventId, [teamId]);
  const [error, setError] = useState("");
  function decide(index: number, status: string) {
    try {
      saveApproval(eventId, teamId, { payments: state.payments.map((value, i) => i === index ? status : value) });
      setError("");
    } catch { setError("Could not save the payment decision. Please try again."); }
  }
  return <section className="rounded-xl border bg-card p-5">
    <h2 className="font-semibold">Payment verification</h2>
    <p className="mt-1 text-xs text-muted-foreground">Sample instalment evidence for this demo. Finance decisions are separate from registration and document reviews.</p>
    {error && <p role="alert" className="mt-3 text-sm text-destructive">{error}</p>}
    <div className="mt-4 divide-y">{state.payments.map((status, index) => <div key={index} className="flex flex-wrap items-center justify-between gap-3 py-4">
      <div><p className="text-sm font-semibold">Instalment {index + 1} · {status}</p><p className="mt-1 text-xs text-muted-foreground">{status === "Not submitted" ? "No payment evidence submitted" : `Sample receipt: ${teamId.toUpperCase()}-PAY-0${index + 1}`}</p></div>
      <div className="flex gap-2">{organiser && status === "Awaiting review" && <><Button size="sm" onClick={() => decide(index, "Approved")}>Approve payment</Button><Button size="sm" variant="outline" onClick={() => decide(index, "Rejected")}>Reject evidence</Button></>}
      {!organiser && (status === "Not submitted" || status === "Rejected") && <Button size="sm" variant="outline" onClick={() => decide(index, "Awaiting review")}>Submit sample evidence</Button>}</div>
    </div>)}</div>
  </section>;
}
