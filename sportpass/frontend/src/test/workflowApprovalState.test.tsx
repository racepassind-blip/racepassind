import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { WorkflowApplicationStatus } from "../components/WorkflowApplicationStatus";
import { WorkflowPaymentReview } from "../components/WorkflowPaymentReview";
import { WorkflowTeamRoster } from "../components/WorkflowTeamRoster";
import { readApprovals, saveApproval } from "../lib/workflowApprovalState";

beforeEach(() => { localStorage.clear(); });
afterEach(cleanup);
const summary = () => render(<WorkflowApplicationStatus teamId="apex" documentStatuses={["Awaiting review", "Approved"]} requiredDocuments={7} />);

describe("Independent workflow statuses", () => {
  it("persists registration approval without changing finance, roster or document status", () => {
    summary();
    act(() => saveApproval("ffs-india-2026", "apex", { registration: "Approved" }));
    const region = screen.getByRole("region", { name: "Application statuses" });
    expect(within(region).getByText("Approved")).toBeInTheDocument();
    expect(within(region).getByText("Draft")).toBeInTheDocument();
    expect(within(region).getByText("1 / 7 approved · 1 in review · 5 missing")).toBeInTheDocument();
    expect(readApprovals("ffs-india-2026", "apex")).toEqual({ registration: "Approved", payments: ["Awaiting review", "Not submitted"] });
    expect(readApprovals("ffs-india-2026", "vjti").registration).toBe("Changes requested");
    expect(readApprovals("another-event", "apex").registration).toBe("Under review");
  });

  it("approves only the selected instalment and reports partial approval", () => {
    summary();
    render(<WorkflowPaymentReview teamId="apex" organiser />);
    fireEvent.click(screen.getByRole("button", { name: "Approve payment" }));
    expect(screen.getByText("Partially approved")).toBeInTheDocument();
    expect(readApprovals("ffs-india-2026", "apex")).toEqual({ registration: "Under review", payments: ["Approved", "Not submitted"] });
    expect(screen.getByText("1 / 7 approved · 1 in review · 5 missing")).toBeInTheDocument();
  });

  it("keeps new rosters in draft and updates the summary on explicit submission", () => {
    summary();
    render(<WorkflowTeamRoster seed={[{ name: "Test Captain", email: "captain@example.com", role: "Captain" }]} />);
    expect(screen.getByText("Draft")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Submit team list" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm submission" }));
    expect(screen.getByText("Submitted", { exact: true })).toBeInTheDocument();
    expect(screen.getByText("V1 · 1 members")).toBeInTheDocument();
    expect(readApprovals("ffs-india-2026", "apex").registration).toBe("Under review");
    expect(readApprovals("ffs-india-2026", "apex").payments).toEqual(["Awaiting review", "Not submitted"]);
  });
});
