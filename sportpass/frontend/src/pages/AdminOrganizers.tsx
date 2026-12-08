import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { BadgeCheck, Building2, ChevronLeft, ChevronRight, CircleDollarSign, Clock, RefreshCw, Search, ShieldCheck, Users, XCircle, Banknote } from "lucide-react";
import { toast } from "sonner";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { AdminDashboardLayout } from "@/components/AdminDashboardLayout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { apiRequest } from "@/lib/api";

type VerificationStatus = "NOT_SUBMITTED" | "UNDER_REVIEW" | "VERIFIED" | "REJECTED" | "SUSPENDED";

interface OrganizerOverview {
  organizationId: string;
  organizationName: string;
  responsiblePerson: string | null;
  email: string | null;
  phone: string | null;
  city: string | null;
  state: string | null;
  status: string;
  createdAt: string | null;
  eventsTotal: number;
  eventsPublished: number;
  totalParticipants: number;
  approvedRevenuePaise: number;
  paidVerificationStatus: VerificationStatus;
  allowDirectUpi: boolean;
  allowCashfree: boolean;
}

interface VerificationDetail {
  organizationId: string;
  organizationName: string;
  organizationType: string | null;
  city: string | null;
  state: string | null;
  paidVerificationStatus: VerificationStatus;
  panNumber: string | null;
  nameAsPerPan: string | null;
  gstRegistered: boolean;
  gstNumber: string | null;
  billingName: string | null;
  billingAddress: string | null;
  billingCity: string | null;
  billingState: string | null;
  billingPincode: string | null;
  submittedAt: string | null;
  reviewedAt: string | null;
  rejectionReason: string | null;
  requestedPaymentMethods: Array<"DIRECT_UPI" | "CASHFREE">;
  upiId: string | null;
  payeeName: string | null;
  directUpiDestinationStatus: string | null;
}

interface DirectUpiAuditEntry {
  id: string;
  allowDirectUpi: boolean;
  previousValue: boolean;
  adminName: string | null;
  changedAt: string;
}

interface PaymentDestination {
  id: string;
  upiId: string;
  payeeName: string;
  status: "UNDER_REVIEW" | "APPROVED" | "REJECTED" | "LEGACY_APPROVED";
  submittedAt: string;
  reviewedAt: string | null;
  rejectionReason: string | null;
}

interface VerificationDocument { id: string; documentType: string; filename: string; readUrl: string; }

const VERIF_META: Record<VerificationStatus, { label: string; className: string }> = {
  NOT_SUBMITTED: { label: "Not submitted", className: "border-muted-foreground/30 text-muted-foreground" },
  UNDER_REVIEW: { label: "Under review", className: "border-amber-300 text-amber-700" },
  VERIFIED: { label: "Verified", className: "border-emerald-300 text-emerald-700" },
  REJECTED: { label: "Rejected", className: "border-destructive/40 text-destructive" },
  SUSPENDED: { label: "Suspended", className: "border-destructive/40 text-destructive" },
};

const VERIF_FILTERS: Array<{ value: "all" | VerificationStatus; label: string }> = [
  { value: "all", label: "All" },
  { value: "UNDER_REVIEW", label: "Under review" },
  { value: "VERIFIED", label: "Verified" },
  { value: "REJECTED", label: "Rejected" },
  { value: "SUSPENDED", label: "Suspended" },
  { value: "NOT_SUBMITTED", label: "Not submitted" },
];

function formatINR(paise: number) {
  return `₹${(paise / 100).toLocaleString("en-IN")}`;
}
function formatDate(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}
function formatDateTime(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("en-IN", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

const AdminOrganizers = ({ embedded = false, operations = false }: { embedded?: boolean; operations?: boolean }) => {
  const navigate = useNavigate();
  const Wrapper = embedded ? Fragment : AdminDashboardLayout;
  const reviewing = embedded && !operations;
  const [searchParams] = useSearchParams();
  const requestedOrganization = searchParams.get("organization");
  const [rows, setRows] = useState<OrganizerOverview[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [verifFilter, setVerifFilter] = useState<"all" | VerificationStatus>("all");
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [totals, setTotals] = useState({ organizers: 0, participants: 0, revenue: 0, pendingVerification: 0 });
  const pageSize = 24;

  // Verification review dialog
  const [reviewOrg, setReviewOrg] = useState<OrganizerOverview | null>(null);
  const [detail, setDetail] = useState<VerificationDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const [enableDirectUpi, setEnableDirectUpi] = useState(false);
  const [enableCashfree, setEnableCashfree] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [verificationDocuments, setVerificationDocuments] = useState<VerificationDocument[]>([]);

  // Direct UPI manage dialog
  const [manageOrg, setManageOrg] = useState<OrganizerOverview | null>(null);
  const [upiAudit, setUpiAudit] = useState<DirectUpiAuditEntry[]>([]);
  const [upiAuditLoading, setUpiAuditLoading] = useState(false);
  const [upiToggleBusy, setUpiToggleBusy] = useState(false);
  const [upiWarningEvents, setUpiWarningEvents] = useState<Array<{ id: string; name: string }>>([]);
  const [destinations, setDestinations] = useState<PaymentDestination[]>([]);
  const [destinationReason, setDestinationReason] = useState("");
  const openedRequestedOrganization = useRef<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
      if (search.trim()) params.set("q", search.trim());
      if (verifFilter !== "all") params.set("verification_status", verifFilter);
      if (reviewing && requestedOrganization) params.set("organization_id", requestedOrganization);
      const response = await apiRequest<{ items: OrganizerOverview[]; total: number; summary: { organizers: number; pendingVerification: number; participants: number; approvedRevenuePaise: number } }>(`/admin/organizers/overview?${params}`);
      setRows(response.items);
      setTotal(response.total);
      setTotals({ organizers: response.summary.organizers, participants: response.summary.participants, revenue: response.summary.approvedRevenuePaise, pendingVerification: response.summary.pendingVerification });
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "Could not load organizers.");
    } finally {
      setLoading(false);
    }
  }, [page, search, verifFilter, reviewing, requestedOrganization]);

  useEffect(() => { const timer = window.setTimeout(() => void load(), 250); return () => window.clearTimeout(timer); }, [load]);

  const filtered = rows;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  // ── Verification review ──────────────────────────────────────────────────
  const openReview = async (org: OrganizerOverview) => {
    closeManage();
    setReviewOrg(org);
    setDetail(null);
    setRejectReason("");
    setEnableDirectUpi(false); setEnableCashfree(false);
    setVerificationDocuments([]);
    setDetailLoading(true);
    try {
      const [verification, documents] = await Promise.all([
        apiRequest<VerificationDetail>(`/organizer/organizations/${org.organizationId}/paid-verification`),
        apiRequest<VerificationDocument[]>(`/organizer/organizations/${org.organizationId}/paid-verification/documents`),
      ]);
      setDetail(verification);
      setVerificationDocuments(documents);
    } catch (detailError) {
      toast.error(detailError instanceof Error ? detailError.message : "Could not load verification details.");
    } finally {
      setDetailLoading(false);
    }
  };

  const closeReview = () => { setReviewOrg(null); setDetail(null); setRejectReason(""); setVerificationDocuments([]); };

  const review = async (decision: "VERIFIED" | "REJECTED") => {
    if (!reviewOrg) return;
    if (decision === "REJECTED" && !rejectReason.trim()) { toast.error("Add a reason for rejection."); return; }
    setActionBusy(true);
    try {
      await apiRequest(`/admin/organizations/${reviewOrg.organizationId}/paid-verification/review`, {
        method: "POST",
        body: JSON.stringify({ status: decision, rejection_reason: decision === "REJECTED" ? rejectReason.trim() : null, enable_direct_upi: decision === "VERIFIED" && enableDirectUpi, enable_cashfree: decision === "VERIFIED" && enableCashfree }),
      });
      toast.success(decision === "VERIFIED" ? "Organizer verified." : "Verification rejected.");
      closeReview();
      await load();
      if (reviewing && decision === "VERIFIED") {
        await openManage({ ...reviewOrg, paidVerificationStatus: "VERIFIED" });
      }
    } catch (reviewError) {
      toast.error(reviewError instanceof Error ? reviewError.message : "Could not submit the review.");
    } finally {
      setActionBusy(false);
    }
  };

  const suspendVerification = async () => {
    if (!reviewOrg || !rejectReason.trim()) { toast.error("Add a reason before suspending paid access."); return; }
    setActionBusy(true);
    try {
      await apiRequest(`/admin/organizations/${reviewOrg.organizationId}/paid-verification/suspend`, {
        method: "POST", body: JSON.stringify({ reason: rejectReason.trim() }),
      });
      toast.success("Paid verification suspended. New paid transactions are blocked.");
      closeReview();
      await load();
    } catch (suspendError) {
      toast.error(suspendError instanceof Error ? suspendError.message : "Could not suspend paid verification.");
    } finally {
      setActionBusy(false);
    }
  };

  // ── Direct UPI manage dialog ─────────────────────────────────────────────
  const openManage = async (org: OrganizerOverview) => {
    setManageOrg(org);
    setUpiAudit([]);
    setUpiWarningEvents([]);
    setDestinations([]);
    setDestinationReason("");
    setUpiAuditLoading(true);
    try {
      const [audit, paymentDestinations] = await Promise.all([
        apiRequest<DirectUpiAuditEntry[]>(`/admin/organizations/${org.organizationId}/direct-upi/audit`),
        apiRequest<PaymentDestination[]>(`/admin/organizations/${org.organizationId}/payment-destinations`),
      ]);
      setUpiAudit(audit);
      setDestinations(paymentDestinations);
    } catch {
      // Non-blocking; audit history is informational only
    } finally {
      setUpiAuditLoading(false);
    }
  };

  const closeManage = () => { setManageOrg(null); setUpiAudit([]); setUpiWarningEvents([]); setDestinations([]); setDestinationReason(""); };

  // Deep links from an organizer detail page should open the actionable review
  // panel rather than sending the admin back to the detail page again.
  useEffect(() => {
    if (!reviewing || !requestedOrganization || loading || openedRequestedOrganization.current === requestedOrganization) return;
    const requestedOrg = rows.find((row) => row.organizationId === requestedOrganization);
    if (!requestedOrg) return;
    openedRequestedOrganization.current = requestedOrganization;
    if (requestedOrg.paidVerificationStatus === "VERIFIED") void openManage(requestedOrg);
    else void openReview(requestedOrg);
  }, [loading, requestedOrganization, reviewing, rows]);

  const reviewDestination = async (destination: PaymentDestination, decision: "APPROVED" | "REJECTED") => {
    if (!manageOrg) return;
    if (decision === "REJECTED" && !destinationReason.trim()) { toast.error("Add a reason before rejecting the destination."); return; }
    setUpiToggleBusy(true);
    try {
      await apiRequest(`/admin/organizations/${manageOrg.organizationId}/payment-destinations/${destination.id}/review`, {
        method: "POST",
        body: JSON.stringify({ status: decision, rejection_reason: decision === "REJECTED" ? destinationReason.trim() : null }),
      });
      setDestinations(await apiRequest<PaymentDestination[]>(`/admin/organizations/${manageOrg.organizationId}/payment-destinations`));
      setDestinationReason("");
      toast.success(decision === "APPROVED" ? "Payment destination approved." : "Payment destination rejected.");
    } catch (actionError) {
      toast.error(actionError instanceof Error ? actionError.message : "Could not review the destination.");
    } finally {
      setUpiToggleBusy(false);
    }
  };

  const toggleDirectUpi = async (allow: boolean) => {
    if (!manageOrg) return;
    setUpiToggleBusy(true);
    try {
      const result = await apiRequest<{ allowDirectUpi: boolean; activeDirectUpiEvents: Array<{ id: string; name: string }> }>(
        `/admin/organizations/${manageOrg.organizationId}/direct-upi`,
        { method: "PUT", body: JSON.stringify({ allow }) },
      );
      // Surface warning if disabling with live events
      if (!allow && result.activeDirectUpiEvents.length > 0) {
        setUpiWarningEvents(result.activeDirectUpiEvents);
      }
      toast.success(allow ? "Direct UPI enabled for this organizer." : "Direct UPI access removed.");
      // Update local row without full reload
      setRows((prev) => prev.map((r) => r.organizationId === manageOrg.organizationId ? { ...r, allowDirectUpi: result.allowDirectUpi } : r));
      setManageOrg((prev) => prev ? { ...prev, allowDirectUpi: result.allowDirectUpi } : null);
      // Refresh audit trail
      const freshAudit = await apiRequest<DirectUpiAuditEntry[]>(`/admin/organizations/${manageOrg.organizationId}/direct-upi/audit`);
      setUpiAudit(freshAudit);
    } catch (toggleError) {
      toast.error(toggleError instanceof Error ? toggleError.message : "Could not update Direct UPI access.");
    } finally {
      setUpiToggleBusy(false);
    }
  };

  const toggleCashfree = async (allow: boolean) => {
    if (!manageOrg) return;
    setUpiToggleBusy(true);
    try {
      const result = await apiRequest<{ allowCashfree: boolean; activeCashfreeEvents: Array<{ id: string; name: string }> }>(
        `/admin/organizations/${manageOrg.organizationId}/cashfree`,
        { method: "PUT", body: JSON.stringify({ allow }) },
      );
      setRows((previous) => previous.map((row) => row.organizationId === manageOrg.organizationId ? { ...row, allowCashfree: result.allowCashfree } : row));
      setManageOrg((previous) => previous ? { ...previous, allowCashfree: result.allowCashfree } : null);
      if (!allow && result.activeCashfreeEvents.length) {
        toast.warning(`New paid registrations blocked for: ${result.activeCashfreeEvents.map((event) => event.name).join(", ")}. Existing checkouts can still complete.`);
      }
      toast.success(allow ? "Cashfree enabled for this organizer." : "Cashfree access removed for new registrations.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not update Cashfree access.");
    } finally {
      setUpiToggleBusy(false);
    }
  };

  return (
    <Wrapper>
      <div className={`mx-auto max-w-[1500px] px-4 sm:px-6 lg:px-8 ${embedded ? "pb-10" : "space-y-8 py-8 lg:py-10"}`}>
        {!embedded && <div className="mb-8 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Organizer management</p>
            <h1 className="mt-2 text-3xl font-black tracking-tight sm:text-4xl">{reviewing ? "Verification & payment access" : "Organizers"}</h1>
            <p className="mt-2 max-w-2xl text-muted-foreground">{reviewing ? "Review documents, approve verification, and enable payment access here. After verification approval, payment controls open automatically." : "View events, pricing, Credits, and account status. Use Verification & payments for approvals."}</p>
            {!reviewing && <Button asChild variant="outline" className="mt-3"><Link to="/admin/organizers?stage=payments">Review verification & payments</Link></Button>}
          </div>
          <Button variant="outline" onClick={() => void load()} disabled={loading} className="w-fit gap-2"><RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} /> Refresh</Button>
        </div>}

        {error ? (
          <Card><CardContent className="flex flex-col gap-4 p-6"><p role="alert" className="text-sm text-destructive">{error}</p><Button onClick={() => void load()} className="w-fit">Try again</Button></CardContent></Card>
        ) : (
          <>
            {!reviewing && !embedded && <section className="mb-8 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard icon={Building2} tone="primary" label="Organizers" value={totals.organizers.toLocaleString("en-IN")} sub={`${totals.pendingVerification} awaiting verification`} />
              <StatCard icon={Users} tone="blue" label="Total participants" value={totals.participants.toLocaleString("en-IN")} sub="Confirmed across all events" />
              <StatCard icon={CircleDollarSign} tone="green" label="Approved sales" value={formatINR(totals.revenue)} sub="Participant registration value" />
            </section>}

            <section className="overflow-hidden rounded-2xl border bg-card shadow-sm">
              <div className="flex flex-col gap-3 border-b p-5 lg:flex-row lg:items-center lg:justify-between">
                <div className="relative w-full lg:max-w-sm">
                  <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                  <input aria-label="Search organizers" value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} placeholder="Search by name, person, email, or location" className="h-10 w-full rounded-lg border border-input bg-background pl-9 pr-3 text-sm outline-none transition-colors placeholder:text-muted-foreground focus:border-primary focus:ring-2 focus:ring-primary/20" />
                </div>
                <div className="flex gap-1 overflow-x-auto rounded-lg bg-muted/60 p-1" role="tablist" aria-label="Filter by verification">
                  {VERIF_FILTERS.map((filter) => (
                    <button key={filter.value} type="button" role="tab" aria-selected={verifFilter === filter.value} onClick={() => { setVerifFilter(filter.value); setPage(1); }} className={`whitespace-nowrap rounded-md px-3 py-1.5 text-sm font-semibold transition-colors ${verifFilter === filter.value ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"}`}>{filter.label}</button>
                  ))}
                </div>
              </div>

              {loading && rows.length === 0 ? (
                <div className="ui-stagger space-y-3 p-5">{Array.from({ length: 4 }).map((_, index) => <div key={index} className="ui-skeleton h-14 rounded-lg" />)}</div>
              ) : filtered.length === 0 ? (
                <div className="p-12 text-center"><Building2 className="mx-auto h-8 w-8 text-muted-foreground" /><p className="mt-4 font-semibold">No organizers found</p><p className="mt-1 text-sm text-muted-foreground">Try a different search or filter.</p></div>
              ) : (
                <div className="grid gap-4 p-5 lg:grid-cols-2">
                  {filtered.map((row) => {
                    const meta = VERIF_META[row.paidVerificationStatus];
                    const nextStep = row.paidVerificationStatus === "NOT_SUBMITTED"
                      ? "Waiting for organizer: submit payment verification."
                      : row.paidVerificationStatus === "UNDER_REVIEW"
                      ? "Your action: review submitted documents."
                      : row.paidVerificationStatus === "REJECTED"
                      ? "Waiting for organizer: correct details and resubmit."
                      : row.paidVerificationStatus === "SUSPENDED"
                      ? "Access suspended: review the reason and follow up."
                      : !row.allowDirectUpi && !row.allowCashfree
                      ? "Your action: enable the appropriate payment method."
                      : "Verification approved. Check receiving-account approval and event payment setup.";
                    return <button key={row.organizationId} type="button" onClick={() => void (reviewing ? (row.paidVerificationStatus === "VERIFIED" ? openManage(row) : openReview(row)) : navigate(`/admin/organizers/${row.organizationId}`))} className="group rounded-2xl border bg-background p-5 text-left transition hover:border-primary/40 hover:shadow-md">
                      <div className="flex items-start justify-between gap-4"><div className="min-w-0"><h3 className="truncate text-lg font-bold">{row.organizationName}</h3><p className="truncate text-sm text-muted-foreground">{row.responsiblePerson ?? "Responsible person not set"}{row.email ? ` · ${row.email}` : ""}</p><p className="text-xs text-muted-foreground">{[row.city, row.state].filter(Boolean).join(", ") || "Location not set"}</p></div><span className="rounded-lg border px-3 py-1.5 text-xs font-semibold transition group-hover:border-primary group-hover:text-primary">Manage</span></div>
                      {reviewing ? <p className="mt-4 rounded-lg bg-muted/40 p-3 text-sm font-medium">{nextStep}</p> : <div className="mt-5 grid grid-cols-3 gap-2"><div><p className="text-xs text-muted-foreground">Events</p><p className="font-bold">{row.eventsTotal}</p></div><div><p className="text-xs text-muted-foreground">Participants</p><p className="font-bold">{row.totalParticipants}</p></div><div><p className="text-xs text-muted-foreground">Sales</p><p className="font-bold">{formatINR(row.approvedRevenuePaise)}</p></div></div>}
                      <div className="mt-4 flex flex-wrap gap-2"><Badge variant="outline" className={`gap-1 ${meta.className}`}>{row.paidVerificationStatus === "VERIFIED" ? <BadgeCheck className="h-3.5 w-3.5" /> : row.paidVerificationStatus === "UNDER_REVIEW" ? <Clock className="h-3.5 w-3.5" /> : row.paidVerificationStatus === "REJECTED" ? <XCircle className="h-3.5 w-3.5" /> : <ShieldCheck className="h-3.5 w-3.5" />}{meta.label}</Badge><Badge variant="outline" className={row.allowDirectUpi ? "border-emerald-300 text-emerald-700" : "text-muted-foreground"}><Banknote className="mr-1 h-3 w-3" />UPI {row.allowDirectUpi ? "allowed" : "restricted"}</Badge><Badge variant="outline" className={row.allowCashfree ? "border-emerald-300 text-emerald-700" : "text-muted-foreground"}>Cashfree {row.allowCashfree ? "allowed" : "restricted"}</Badge></div>
                    </button>;
                  })}
                </div>
              )}
              {total > pageSize && <div className="flex items-center justify-between gap-3 border-t px-5 py-4"><p className="text-sm text-muted-foreground">Page {page} of {totalPages} · {total.toLocaleString("en-IN")} organizers</p><div className="flex gap-2"><Button variant="outline" size="sm" disabled={page <= 1 || loading} onClick={() => setPage((current) => Math.max(1, current - 1))}><ChevronLeft className="mr-1 h-4 w-4" />Previous</Button><Button variant="outline" size="sm" disabled={page >= totalPages || loading} onClick={() => setPage((current) => Math.min(totalPages, current + 1))}>Next<ChevronRight className="ml-1 h-4 w-4" /></Button></div></div>}
            </section>
          </>
        )}
      </div>

      {/* ── Verification review dialog ───────────────────────────────────── */}
      <Dialog open={reviewOrg !== null} onOpenChange={(open) => { if (!open) closeReview(); }}>
        <DialogContent className="flex max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-2xl flex-col gap-0 overflow-hidden p-0 sm:rounded-xl">
          <DialogHeader className="shrink-0 border-b px-6 py-5 pr-12">
            <DialogTitle>Paid verification — {reviewOrg?.organizationName}</DialogTitle>
            <DialogDescription>Review the submitted details and approve or reject.</DialogDescription>
          </DialogHeader>

          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-6 py-5">
            {detailLoading ? (
              <p className="py-6 text-sm text-muted-foreground">Loading details…</p>
            ) : detail ? (
              <div className="space-y-4">
                <dl className="grid gap-3 text-sm sm:grid-cols-2">
                  <Field label="Organization" value={detail.organizationName} />
                  <Field label="Organization type" value={detail.organizationType?.replaceAll("_", " ") ?? null} />
                  <Field label="City / State" value={[detail.city, detail.state].filter(Boolean).join(", ")} />
                  <Field label="PAN" value={detail.panNumber} />
                  <Field label="Name as per PAN" value={detail.nameAsPerPan} />
                  <Field label="GST registered" value={detail.gstRegistered ? "Yes" : "No"} />
                  <Field label="GSTIN" value={detail.gstNumber} />
                  <Field label="Billing / legal name" value={detail.billingName} />
                  <Field label="PIN code" value={detail.billingPincode} />
                  <div className="sm:col-span-2"><Field label="Billing address" value={[detail.billingAddress, detail.billingCity, detail.billingState].filter(Boolean).join(", ")} /></div>
                  <Field label="Submitted" value={formatDate(detail.submittedAt)} />
                  <Field label="Current status" value={VERIF_META[detail.paidVerificationStatus].label} />
                  <Field label="Requested payment methods" value={detail.requestedPaymentMethods.length ? detail.requestedPaymentMethods.map(method => method === "DIRECT_UPI" ? "Direct UPI" : "Cashfree").join(", ") : "None"} />
                  {detail.requestedPaymentMethods.includes("DIRECT_UPI") && <><Field label="UPI ID" value={detail.upiId} /><Field label="Payee name" value={detail.payeeName} /></>}
                </dl>

                <div><p className="text-xs font-bold uppercase tracking-wide text-muted-foreground">Supporting documents</p>{verificationDocuments.length === 0 ? <p className="mt-1 text-sm text-muted-foreground">No documents submitted.</p> : <div className="mt-2 flex flex-wrap gap-2">{verificationDocuments.map((document) => <Button key={document.id} asChild size="sm" variant="outline"><a href={document.readUrl} target="_blank" rel="noreferrer">{document.documentType.replaceAll("_", " ")}: {document.filename}</a></Button>)}</div>}</div>

                {detail.paidVerificationStatus === "REJECTED" && detail.rejectionReason && (
                  <p className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">Previous rejection: {detail.rejectionReason}</p>
                )}

                {detail.paidVerificationStatus === "UNDER_REVIEW" && (
                  <div className="space-y-2">
                    <div className="rounded-xl border bg-muted/20 p-4"><p className="text-sm font-semibold">Payment methods to enable after approval</p><p className="mt-1 text-xs text-muted-foreground">Only methods requested by the organizer and ready for review can be selected.</p><div className="mt-3 space-y-2"><label className={`flex items-start gap-3 rounded-lg border p-3 ${detail.requestedPaymentMethods.includes("DIRECT_UPI") && detail.directUpiDestinationStatus === "UNDER_REVIEW" ? "bg-background" : "bg-muted/40 opacity-60"}`}><input type="checkbox" checked={enableDirectUpi} onChange={event => setEnableDirectUpi(event.target.checked)} disabled={!detail.requestedPaymentMethods.includes("DIRECT_UPI") || detail.directUpiDestinationStatus !== "UNDER_REVIEW"} /><span><span className="block text-sm font-medium">Direct UPI</span><span className="text-xs text-muted-foreground">{detail.requestedPaymentMethods.includes("DIRECT_UPI") ? detail.directUpiDestinationStatus === "UNDER_REVIEW" ? "UPI details ready for review." : `Destination status: ${detail.directUpiDestinationStatus ?? "missing"}.` : "Not requested."}</span></span></label><label className={`flex items-start gap-3 rounded-lg border p-3 ${detail.requestedPaymentMethods.includes("CASHFREE") ? "bg-background" : "bg-muted/40 opacity-60"}`}><input type="checkbox" checked={enableCashfree} onChange={event => setEnableCashfree(event.target.checked)} disabled={!detail.requestedPaymentMethods.includes("CASHFREE")} /><span><span className="block text-sm font-medium">Cashfree Payment Gateway</span><span className="text-xs text-muted-foreground">{detail.requestedPaymentMethods.includes("CASHFREE") ? "PAN and legal details submitted." : "Not requested."}</span></span></label></div></div>
                    <Label htmlFor="reject-reason">Rejection reason <span className="font-normal text-muted-foreground">(required to reject)</span></Label>
                    <Textarea id="reject-reason" value={rejectReason} onChange={(event) => setRejectReason(event.target.value)} rows={3} maxLength={2000} placeholder="Explain what needs to be corrected" />
                  </div>
                )}
                {detail.paidVerificationStatus === "VERIFIED" && (
                  <div className="space-y-2"><Label htmlFor="suspend-reason">Suspension reason</Label><Textarea id="suspend-reason" value={rejectReason} onChange={(event) => setRejectReason(event.target.value)} rows={3} maxLength={2000} placeholder="Required before suspending paid registrations" /></div>
                )}
              </div>
            ) : (
              <p className="py-6 text-sm text-muted-foreground">No details available.</p>
            )}
          </div>

          <DialogFooter className="shrink-0 border-t bg-background px-6 py-4">
            {detail?.paidVerificationStatus === "UNDER_REVIEW" ? (
              <>
                <Button variant="outline" onClick={() => void review("REJECTED")} disabled={actionBusy} className="text-destructive hover:text-destructive">Reject</Button>
                <Button onClick={() => void review("VERIFIED")} disabled={actionBusy}>{actionBusy ? "Saving…" : "Verify"}</Button>
              </>
            ) : detail?.paidVerificationStatus === "VERIFIED" ? (
              <><Button variant="destructive" onClick={() => void suspendVerification()} disabled={actionBusy}>Suspend paid access</Button><Button variant="outline" onClick={closeReview}>Close</Button></>
            ) : (
              <Button variant="outline" onClick={closeReview}>Close</Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ── Direct UPI manage dialog ─────────────────────────────────────── */}
      <Dialog open={manageOrg !== null} onOpenChange={(open) => { if (!open) closeManage(); }}>
        <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Manage — {manageOrg?.organizationName}</DialogTitle>
            <DialogDescription>{reviewing ? "Review verification, enable the appropriate payment method, and approve the receiving account." : "Manage events, pricing, and Credits. Review approvals in the Verification & payments tab."}</DialogDescription>
          </DialogHeader>

          <div className="space-y-5">
            <section className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-xl border bg-muted/20 p-3"><p className="text-xs text-muted-foreground">Events</p><p className="text-xl font-bold">{manageOrg?.eventsTotal ?? 0}</p></div>
              <div className="rounded-xl border bg-muted/20 p-3"><p className="text-xs text-muted-foreground">Published</p><p className="text-xl font-bold">{manageOrg?.eventsPublished ?? 0}</p></div>
              <div className="rounded-xl border bg-muted/20 p-3"><p className="text-xs text-muted-foreground">Participants</p><p className="text-xl font-bold">{manageOrg?.totalParticipants ?? 0}</p></div>
              <div className="rounded-xl border bg-muted/20 p-3"><p className="text-xs text-muted-foreground">UPI status</p><p className="text-sm font-bold">{manageOrg?.allowDirectUpi ? "Allowed" : "Restricted"}</p></div>
            </section>
            {reviewing ? <Button variant="outline" onClick={() => void openReview(manageOrg!)}>Review verification & documents</Button> : <section className="rounded-xl border p-4"><p className="font-semibold">Organizer operations</p><div className="mt-3 flex flex-wrap gap-2"><Button asChild size="sm"><Link to={`/admin/organizers/${manageOrg?.organizationId}/events`}>View events</Link></Button><Button asChild variant="outline" size="sm"><Link to="/admin/organizer-pricing">Pricing</Link></Button><Button asChild variant="outline" size="sm"><Link to="/admin/credits">Credits ledger</Link></Button></div></section>}
            {!reviewing && <Button asChild className="w-full"><Link to={`/admin/organizers?stage=payments&organization=${manageOrg?.organizationId}`}>Review verification & payments</Link></Button>}
            {reviewing && <>
            {manageOrg && manageOrg.paidVerificationStatus !== "VERIFIED" && (
              <section id="payment-verification-required" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
                <p className="font-semibold">Verification required to enable payments</p>
                <p className="mt-1">Current status: {VERIF_META[manageOrg.paidVerificationStatus].label}. Open Verification details to review the organizer before enabling Direct UPI or Cashfree.</p>
              </section>
            )}
            {/* Payment Access section */}
            <section className="rounded-xl border p-4 space-y-3">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <p className="font-semibold text-sm">Allow Direct UPI Payments</p>
                  <p className="text-xs text-muted-foreground mt-1">
                    Direct UPI sends participant registration payments directly to the organizer.
                    SportPass platform fees are deducted from organizer Credits when registrations are approved.
                    Verify the organizer before enabling Direct UPI.
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-label="Allow Direct UPI Payments"
                  aria-describedby={manageOrg?.paidVerificationStatus !== "VERIFIED" ? "payment-verification-required" : undefined}
                  aria-checked={manageOrg?.allowDirectUpi ?? false}
                  disabled={upiToggleBusy || (!manageOrg?.allowDirectUpi && manageOrg?.paidVerificationStatus !== "VERIFIED")}
                  onClick={() => void toggleDirectUpi(!(manageOrg?.allowDirectUpi ?? false))}
                  className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 ${(manageOrg?.allowDirectUpi ?? false) ? "bg-emerald-500" : "bg-muted-foreground/30"}`}
                >
                  <span className={`pointer-events-none inline-block h-5 w-5 rounded-full bg-white shadow-lg ring-0 transition-transform ${(manageOrg?.allowDirectUpi ?? false) ? "translate-x-5" : "translate-x-0"}`} />
                </button>
              </div>
              <div className={`rounded-md px-3 py-2 text-xs font-semibold ${(manageOrg?.allowDirectUpi ?? false) ? "bg-emerald-50 text-emerald-700 border border-emerald-200" : "bg-muted text-muted-foreground"}`}>
                {(manageOrg?.allowDirectUpi ?? false) ? "Direct UPI: Allowed" : "Direct UPI: Restricted"}
              </div>
            </section>

            <section className="rounded-xl border p-4 space-y-3">
              <div className="flex items-center justify-between gap-3">
                <div><p className="font-semibold text-sm">Allow Cashfree Payments</p><p className="mt-1 text-xs text-muted-foreground">Admin approval is required before this organizer can collect new registrations through Cashfree. Existing payments and refunds can still be reconciled.</p></div>
                <button type="button" role="switch" aria-label="Allow Cashfree Payments" aria-checked={manageOrg?.allowCashfree ?? false} aria-describedby={manageOrg?.paidVerificationStatus !== "VERIFIED" ? "payment-verification-required" : undefined} disabled={upiToggleBusy || (!manageOrg?.allowCashfree && manageOrg?.paidVerificationStatus !== "VERIFIED")} onClick={() => void toggleCashfree(!(manageOrg?.allowCashfree ?? false))} className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 ${manageOrg?.allowCashfree ? "bg-emerald-500" : "bg-muted-foreground/30"}`}><span className={`pointer-events-none inline-block h-5 w-5 rounded-full bg-white shadow-lg ring-0 transition-transform ${manageOrg?.allowCashfree ? "translate-x-5" : "translate-x-0"}`} /></button>
              </div>
            </section>

            <section className="rounded-xl border p-4 space-y-3">
              <div><p className="font-semibold text-sm">Payment destinations</p><p className="mt-1 text-xs text-muted-foreground">Only an approved destination can receive new Direct UPI registrations or merchandise orders.</p></div>
              {destinations.length === 0 ? <p className="text-xs text-muted-foreground">No UPI destination submitted.</p> : destinations.map((destination) => (
                <div key={destination.id} className="rounded-lg border bg-muted/20 p-3 text-sm">
                  <div className="flex flex-wrap items-start justify-between gap-2"><div><p className="font-semibold">{destination.upiId}</p><p className="text-xs text-muted-foreground">{destination.payeeName} · submitted {formatDate(destination.submittedAt)}</p></div><Badge variant="outline">{destination.status.replaceAll("_", " ")}</Badge></div>
                  {destination.rejectionReason && <p className="mt-2 text-xs text-destructive">Reason: {destination.rejectionReason}</p>}
                  {(destination.status === "UNDER_REVIEW" || destination.status === "LEGACY_APPROVED") && (
                    <div className="mt-3 space-y-2"><Textarea value={destinationReason} onChange={(event) => setDestinationReason(event.target.value)} rows={2} maxLength={2000} placeholder="Reason required only when rejecting" /><div className="flex gap-2"><Button size="sm" onClick={() => void reviewDestination(destination, "APPROVED")} disabled={upiToggleBusy || manageOrg?.paidVerificationStatus !== "VERIFIED"}>Approve destination</Button><Button size="sm" variant="outline" className="text-destructive" onClick={() => void reviewDestination(destination, "REJECTED")} disabled={upiToggleBusy}>Reject</Button></div></div>
                  )}
                </div>
              ))}
            </section>

            {/* Warning: active Direct UPI events */}
            {upiWarningEvents.length > 0 && (
              <section className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900 space-y-2">
                <p className="font-semibold">⚠ This organizer has {upiWarningEvents.length} active event{upiWarningEvents.length > 1 ? "s" : ""} using Direct UPI.</p>
                <p className="text-xs">Access has been removed. New paid registrations on these events will be blocked. Existing payments remain reconcilable. If registrations already exist, the event cannot switch payment methods; re-enable access or create a new event.</p>
                <ul className="mt-1 space-y-1 text-xs">
                  {upiWarningEvents.map((ev) => <li key={ev.id} className="font-medium">• {ev.name}</li>)}
                </ul>
              </section>
            )}

            </>}
            {/* Audit history */}
            <section>
              <p className="text-xs font-bold uppercase tracking-widest text-muted-foreground mb-2">Change history</p>
              {upiAuditLoading ? (
                <p className="text-xs text-muted-foreground">Loading…</p>
              ) : upiAudit.length === 0 ? (
                <p className="text-xs text-muted-foreground">No changes recorded yet.</p>
              ) : (
                <div className="space-y-2">
                  {upiAudit.map((entry) => (
                    <div key={entry.id} className="rounded-lg border bg-muted/20 p-3 text-xs space-y-0.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className={`font-semibold ${entry.allowDirectUpi ? "text-emerald-700" : "text-muted-foreground"}`}>
                          {entry.allowDirectUpi ? "Enabled" : "Disabled"}
                        </span>
                        <span className="text-muted-foreground">{formatDateTime(entry.changedAt)}</span>
                      </div>
                      {entry.adminName && <p className="text-muted-foreground">By: {entry.adminName}</p>}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={closeManage}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Wrapper>
  );
};

function Field({ label, value }: { label: string; value: string | null }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 font-medium">{value || "—"}</dd>
    </div>
  );
}

function StatCard({ icon: Icon, label, value, sub, tone }: { icon: typeof Users; label: string; value: string; sub: string; tone: "primary" | "blue" | "green" | "orange" }) {
  const toneClass = tone === "orange" ? "bg-orange-100 text-orange-700" : tone === "green" ? "bg-emerald-100 text-emerald-700" : tone === "blue" ? "bg-blue-100 text-blue-700" : "bg-primary/10 text-primary";
  return (
    <Card className="h-full"><CardContent className="flex items-start justify-between gap-4 p-5">
      <div><p className="text-sm font-medium text-muted-foreground">{label}</p><p className="mt-3 text-3xl font-black tracking-tight">{value}</p><p className="mt-1 text-xs text-muted-foreground">{sub}</p></div>
      <span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${toneClass}`}><Icon className="h-5 w-5" /></span>
    </CardContent></Card>
  );
}

export default AdminOrganizers;
