import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Clock3, Download, MapPin, MessageCircle, QrCode, Trophy, X } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { participantRegistrationsQueryKey, type ParticipantRegistration } from "@/hooks/useParticipantRegistrations";
import { apiRequest, downloadPrivateTicket } from "@/lib/api";
import { formatRegistrationAmount, formatRegistrationDate, registrationStatusDetails } from "@/lib/registration-format";

export function RegistrationStatusBadge({ status }: { status: string }) {
  const details = registrationStatusDetails[status] ?? { label: status, variant: "outline" as const, icon: Clock3 };
  const StatusIcon = details.icon;
  return (
    <Badge variant={details.variant} className="gap-1.5">
      <StatusIcon className="h-3.5 w-3.5" />
      {details.label}
    </Badge>
  );
}

export function TicketPreviewDialog({
  registration,
  open,
  onOpenChange,
}: {
  registration: ParticipantRegistration;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [downloadingTicket, setDownloadingTicket] = useState(false);
  const participantNames = registration.participants?.map((member) => member.participant.name).join(" · ") || registration.participantName;
  const canDownload = ["confirmed", "checked_in"].includes(registration.status);

  const downloadTicket = async () => {
    setDownloadingTicket(true);
    try {
      await downloadPrivateTicket(registration.id, `sportpass-ticket-${registration.registrationReference}.pdf`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not download the ticket PDF");
    } finally {
      setDownloadingTicket(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto rounded-t-2xl rounded-b-none border-primary/20 bg-background p-5 sm:max-w-lg sm:rounded-xl sm:p-6 max-sm:bottom-0 max-sm:top-auto max-sm:translate-y-0">
        <DialogHeader className="border-b border-border pb-4">
          <div className="flex items-start justify-between gap-3 pr-6">
            <div className="min-w-0">
              <DialogTitle className="break-words text-xl">{registration.event.name}</DialogTitle>
              <DialogDescription className="mt-1">{formatRegistrationDate(registration.event.date)} · {registration.event.location}</DialogDescription>
            </div>
            <RegistrationStatusBadge status={registration.status} />
          </div>
        </DialogHeader>

        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-x-4 gap-y-4 rounded-xl border bg-card p-4 text-sm">
            <div><p className="text-xs uppercase tracking-wide text-muted-foreground">Registration reference</p><p className="mt-1 break-words font-mono font-semibold">{registration.registrationReference}</p></div>
            <div><p className="text-xs uppercase tracking-wide text-muted-foreground">Participants</p><p className="mt-1 break-words font-medium">{participantNames}</p></div>
            <div><p className="text-xs uppercase tracking-wide text-muted-foreground">Ticket</p><p className="mt-1 font-medium">{registration.ticketType.name}</p></div>
            <div><p className="text-xs uppercase tracking-wide text-muted-foreground">Payment</p><p className="mt-1 font-medium capitalize">{registration.paymentStatus.replaceAll("_", " ")}</p></div>
            <div><p className="text-xs uppercase tracking-wide text-muted-foreground">Amount</p><p className="mt-1 font-semibold text-primary">{formatRegistrationAmount(registration.amountPaise, registration.currency)}</p></div>
            <div><p className="text-xs uppercase tracking-wide text-muted-foreground">Check-in</p><p className="mt-1 font-medium">{registration.checkInStatus === "checked_in" ? "Checked in" : "Not checked in"}</p></div>
          </div>

          {registration.ticket && registration.paymentStatus !== "refunded" ? (
            <div className="rounded-xl border-2 border-primary/20 bg-white p-5 text-center">
              <p className="mb-3 flex items-center justify-center gap-2 text-sm font-semibold text-foreground"><QrCode className="h-4 w-4 text-primary" />Show this QR code at check-in</p>
              <img src={registration.ticket.qrDataUrl} alt={`QR ticket for ${registration.event.name}`} className="mx-auto h-auto w-56 max-w-full rounded-lg" />
              <p className="mt-3 text-xs text-muted-foreground">Keep this QR private and show it only at event check-in.</p>
            </div>
          ) : (
            <div className="rounded-xl border border-accent/20 bg-accent/5 p-4 text-center text-sm text-muted-foreground">Your QR ticket will appear here once the registration is confirmed.</div>
          )}

          <div className="flex flex-col gap-2 sm:flex-row">
            <Button asChild variant="outline" className="h-11 flex-1"><Link to={`/event/${encodeURIComponent(registration.event.id)}`}>View event details</Link></Button>
            {canDownload && <Button onClick={() => void downloadTicket()} disabled={downloadingTicket} className="h-11 flex-1 gap-2"><Download className="h-4 w-4" />{downloadingTicket ? "Preparing PDF…" : "Download ticket PDF"}</Button>}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

const REFUND_REASONS = [
  "Cannot attend",
  "Injury or medical reason",
  "Personal emergency",
  "Duplicate registration",
  "Event change",
  "Other",
];

function formatPaise(paise: number) {
  return `₹${(paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2 })}`;
}

function refundStatusLabel(status: string) {
  const map: Record<string, { label: string; color: string }> = {
    REQUESTED: { label: "Refund requested", color: "text-amber-700" },
    APPROVED: { label: "Refund approved", color: "text-blue-700" },
    PROCESSING: { label: "Refund processing", color: "text-purple-700" },
    NEEDS_REVIEW: { label: "Refund needs review", color: "text-amber-700" },
    REJECTED: { label: "Refund declined", color: "text-red-700" },
    REFUND_SENT: { label: "Refund sent", color: "text-purple-700" },
    REFUNDED: { label: "Refund confirmed", color: "text-green-700" },
    FAILED: { label: "Refund failed", color: "text-red-700" },
    CANCELLED: { label: "Refund cancelled", color: "text-slate-600" },
  };
  return map[status] ?? { label: status, color: "text-muted-foreground" };
}

interface RefundResult {
  id: string;
  status: string;
  requestedRefundAmount: number;
  approvedRefundAmount: number | null;
  refundUtr: string | null;
  refundedAt: string | null;
  confirmedAt: string | null;
}

export function ParticipantRegistrationCard({
  registration,
  onRefundUpdated,
}: {
  registration: ParticipantRegistration;
  onRefundUpdated?: (registrationId: string, refund: RefundResult) => void;
}) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [resuming, setResuming] = useState(false);
  const [downloadingTicket, setDownloadingTicket] = useState(false);
  const resumePayment = async () => {
    setResuming(true);
    try {
      const saved = await apiRequest<{ confirmationToken?: string; retryState?: string; retryAfterSeconds?: number; [key: string]: unknown }>(`/registrations/${registration.id}/resume`, { method: "POST" });
      if (!saved.confirmationToken) {
        const wait = Math.max(1, saved.retryAfterSeconds ?? 15);
        toast(saved.retryState === "limited"
          ? "Your registration is saved. Please wait before retrying the payment session."
          : `Your registration is saved. The payment session will be retried in about ${wait} seconds; do not register again.`);
        void queryClient.invalidateQueries({ queryKey: participantRegistrationsQueryKey });
        return;
      }
      sessionStorage.setItem(`sportpass_cashfree_checkout_${registration.event.id}`, JSON.stringify(saved));
      // `resume` rotates the bearer token. Keep the newly issued token in the
      // address bar too, so Cashfree's return URL and a page refresh continue
      // to use the same credential instead of the previous private link.
      const query = new URLSearchParams({
        confirmation_token: saved.confirmationToken,
        cashfree_return: "1",
      });
      navigate(`/checkout/${encodeURIComponent(registration.event.id)}?${query.toString()}`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not reopen your booking");
    } finally { setResuming(false); }
  };
  const downloadTicket = async () => {
    setDownloadingTicket(true);
    try {
      await downloadPrivateTicket(registration.id, `sportpass-ticket-${registration.registrationReference}.pdf`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not download the ticket PDF");
    } finally { setDownloadingTicket(false); }
  };
  const checkedInLabel =
    registration.checkInStatus === "checked_in"
      ? `Checked in${registration.checkedInAt ? ` · ${new Date(registration.checkedInAt).toLocaleString("en-IN")}` : ""}`
      : "Not checked in";

  const [showRefundForm, setShowRefundForm] = useState(false);
  const [ticketDialogOpen, setTicketDialogOpen] = useState(false);
  const [refundReason, setRefundReason] = useState("");
  const [refundComments, setRefundComments] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [confirmingReceipt, setConfirmingReceipt] = useState(false);

  const refund = registration.refund;
  const eligible = registration.refundEligible;

  const submitRefundRequest = async () => {
    if (!refundReason) { toast.error("Please select a reason for your refund request"); return; }
    setSubmitting(true);
    try {
      const result = await apiRequest<{ refund: RefundResult }>(`/registrations/${registration.id}/refund-request`, {
        method: "POST",
        body: JSON.stringify({ refund_reason: refundReason, participant_comments: refundComments.trim() || null }),
      });
      toast.success("Refund request submitted. The organizer will review it shortly.");
      setShowRefundForm(false);
      onRefundUpdated?.(registration.id, result.refund ?? result as unknown as RefundResult);
      void queryClient.invalidateQueries({ queryKey: participantRegistrationsQueryKey });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not submit refund request");
    } finally {
      setSubmitting(false);
    }
  };

  const confirmRefundReceived = async () => {
    if (!refund) return;
    setConfirmingReceipt(true);
    try {
      const result = await apiRequest<RefundResult>(`/refunds/${refund.id}/confirm-received`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      toast.success("Refund receipt confirmed. Thank you!");
      onRefundUpdated?.(registration.id, result);
      void queryClient.invalidateQueries({ queryKey: participantRegistrationsQueryKey });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not confirm refund receipt");
    } finally {
      setConfirmingReceipt(false);
    }
  };

  return (
    <>
      <Card className="overflow-hidden rounded-lg">
      <CardHeader className="space-y-3 p-4 sm:p-6">
        <div className="flex flex-col items-start gap-4 sm:flex-row sm:flex-wrap sm:justify-between sm:gap-3">
          <div className="min-w-0">
            <CardTitle className="break-words text-base leading-snug sm:text-xl">
              <Link to={`/event/${encodeURIComponent(registration.event.id)}`} className="transition-colors hover:text-primary hover:underline">
                {registration.event.name}
              </Link>
            </CardTitle>
            <CardDescription className="mt-2 flex flex-wrap items-center gap-1.5">
              {formatRegistrationDate(registration.event.date)}
              <span aria-hidden="true">·</span>
              <MapPin className="h-3.5 w-3.5" />
              {registration.event.location}
            </CardDescription>
          </div>
          <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row sm:items-center sm:justify-end">
            <RegistrationStatusBadge status={["refunded", "partially_refunded"].includes(registration.paymentStatus) ? registration.paymentStatus : registration.status} />
            <div className="grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto sm:justify-end">
              {registration.ticketType?.name && <Button size="sm" className="col-span-2 gap-1.5 sm:col-span-1" onClick={() => setTicketDialogOpen(true)}><QrCode className="h-3.5 w-3.5" /> View ticket</Button>}
              <Button asChild size="sm" variant="outline" className="w-full gap-1.5 sm:w-auto">
                <Link to={`/event/${encodeURIComponent(registration.event.id)}`}>View event</Link>
              </Button>
              <Button asChild size="sm" variant="outline" className="w-full gap-1.5 sm:w-auto">
                <Link to={`/event/${encodeURIComponent(registration.event.id)}/results`}>
                  <Trophy className="h-3.5 w-3.5" /> View results
                </Link>
              </Button>
            </div>
          </div>
        </div>
      </CardHeader>

      <CardContent className="space-y-3 p-4 sm:space-y-5 sm:p-6">
        {registration.status === "pending_approval" && <p className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm leading-6 text-blue-950">Your registration is awaiting organizer approval. No payment is required. We’ll email your ticket and QR code once approved.</p>}
        {registration.paymentStatus === "refunded" && <p className="rounded-lg bg-muted p-3 text-sm">Fully refunded. This ticket is no longer valid for check-in.</p>}
        {registration.paymentStatus === "partially_refunded" && <p className="rounded-lg bg-muted p-3 text-sm">Part of your payment has been refunded. Your registration remains active.</p>}
        <div className="grid grid-cols-2 gap-x-4 gap-y-3 border-y bg-muted/20 p-3 text-sm [&_p]:break-words sm:gap-4 sm:border sm:rounded-lg sm:p-4">
          <div>
            <p className="text-[11px] uppercase tracking-wide text-muted-foreground sm:text-xs">Registration reference</p>
            <p className="mt-1 break-words text-sm font-mono font-semibold sm:text-base">{registration.registrationReference}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wide text-muted-foreground sm:text-xs">Participants</p>
            <p className="mt-1 text-sm font-medium sm:text-base">
              {registration.participants?.map((m) => m.participant.name).join(" · ") || registration.participantName}
            </p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wide text-muted-foreground sm:text-xs">Ticket</p>
            <p className="mt-1 text-sm font-medium sm:text-base">{registration.ticketType.name}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wide text-muted-foreground sm:text-xs">Payment</p>
            <p className="mt-1 text-sm font-medium capitalize sm:text-base">{registration.paymentStatus.replaceAll("_", " ")}</p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wide text-muted-foreground sm:text-xs">Amount</p>
            <p className="mt-1 text-sm font-semibold text-primary sm:text-base">
              {formatRegistrationAmount(registration.amountPaise, registration.currency)}
            </p>
          </div>
          <div>
            <p className="text-[11px] uppercase tracking-wide text-muted-foreground sm:text-xs">Check-in</p>
            <p className="mt-1 text-sm font-medium sm:text-base">{checkedInLabel}</p>
          </div>
        </div>

        {/* QR ticket */}
        {["awaiting_payment", "pending"].includes(registration.status) && (
          <Button onClick={() => void resumePayment()} disabled={resuming}>
            {resuming ? "Opening booking…" : "Resume booking / check payment"}
          </Button>
        )}
        {["confirmed", "checked_in"].includes(registration.status) && (
          <Button onClick={() => void downloadTicket()} disabled={downloadingTicket} variant="outline" className="w-full sm:w-auto">
            {downloadingTicket ? "Preparing ticket PDF…" : "Download ticket PDF"}
          </Button>
        )}
        {registration.ticket && registration.paymentStatus !== "refunded" && (
          <div className="border-t pt-5 text-center">
            <p className="mb-3 flex items-center justify-center gap-2 text-sm font-semibold">
              <QrCode className="h-4 w-4 text-accent" />Event ticket QR
            </p>
            <img
              src={registration.ticket.qrDataUrl}
              alt={`Ticket QR for ${registration.event.name}`}
              className="mx-auto h-auto w-36 max-w-full rounded-lg bg-white p-2 sm:w-52"
            />
            <p className="mt-3 text-xs text-muted-foreground">
              This QR contains only an opaque ticket credential. Keep it private and show it at check-in.
            </p>
            {registration.event.whatsappGroupUrl && (
              <Button asChild size="sm" variant="outline" className="mt-4 gap-2">
                <a href={registration.event.whatsappGroupUrl} target="_blank" rel="noreferrer">
                  <MessageCircle className="h-4 w-4" /> Join WhatsApp group
                </a>
              </Button>
            )}
          </div>
        )}

        {/* ── Refund section ─────────────────────────────────────── */}

        {/* Existing refund status */}
        {refund && (
          <div className="border-t pt-4">
            <div className="rounded-xl border bg-muted/20 p-4 space-y-3 text-sm">
              <div className="flex items-center justify-between gap-2">
                <p className={`font-semibold ${refundStatusLabel(refund.status).color}`}>
                  {refundStatusLabel(refund.status).label}
                </p>
                {refund.approvedRefundAmount != null && (
                  <span className="font-bold text-primary">{formatPaise(refund.approvedRefundAmount)}</span>
                )}
              </div>

              {refund.status === "REFUND_SENT" && (
                <>
                  <p className="text-muted-foreground">
                    Your refund of{" "}
                    <span className="font-semibold text-foreground">
                      {formatPaise(refund.approvedRefundAmount ?? refund.requestedRefundAmount)}
                    </span>{" "}
                    has been processed by the organizer.
                  </p>
                  {refund.refundUtr && (
                    <p className="text-muted-foreground">
                      Reference / UTR: <span className="font-mono font-semibold text-foreground">{refund.refundUtr}</span>
                    </p>
                  )}
                  {refund.refundedAt && (
                    <p className="text-muted-foreground text-xs">
                      Sent on {new Date(refund.refundedAt).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}
                    </p>
                  )}
                  <Button
                    size="sm"
                    variant="outline"
                    className="w-full gap-2 mt-1"
                    onClick={() => void confirmRefundReceived()}
                    disabled={confirmingReceipt}
                  >
                    {confirmingReceipt ? "Confirming…" : "Confirm refund received"}
                  </Button>
                </>
              )}

              {refund.status === "REFUNDED" && refund.confirmedAt && (
                <p className="text-muted-foreground text-xs">
                  Receipt confirmed on{" "}
                  {new Date(refund.confirmedAt).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}
                </p>
              )}
            </div>
          </div>
        )}

        {/* Request refund button — only when eligible and no active refund */}
        {!refund && eligible && !showRefundForm && (
          <div className="border-t pt-4">
            <button
              type="button"
              onClick={() => setShowRefundForm(true)}
              className="flex w-full items-center justify-center gap-2 rounded-lg border-2 border-dashed border-muted-foreground/30 py-3 text-sm font-semibold text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
            >
              Request Refund
            </button>
          </div>
        )}

        {/* Refund request form */}
        {showRefundForm && (
          <div className="border-t pt-4">
            <div className="rounded-xl border bg-muted/20 p-4 space-y-4">
              <div className="flex items-center justify-between">
                <p className="font-semibold text-sm">Request a refund</p>
                <button
                  type="button"
                  onClick={() => setShowRefundForm(false)}
                  className="text-xs text-muted-foreground hover:text-foreground"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                Refund requests are reviewed by the organizer. Processing times may vary.
              </div>

              <div className="space-y-2">
                <Label className="text-xs">Reason for cancellation *</Label>
                <Select value={refundReason} onValueChange={setRefundReason}>
                  <SelectTrigger><SelectValue placeholder="Select a reason…" /></SelectTrigger>
                  <SelectContent>
                    {REFUND_REASONS.map((r) => (
                      <SelectItem key={r} value={r}>{r}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label className="text-xs">Additional comments (optional)</Label>
                <Textarea
                  value={refundComments}
                  onChange={(e) => setRefundComments(e.target.value)}
                  placeholder="Any additional details..."
                  maxLength={1000}
                  className="min-h-[70px] text-sm"
                />
              </div>

              <div className="flex gap-2">
                <Button
                  variant="outline"
                  className="flex-1"
                  onClick={() => setShowRefundForm(false)}
                  disabled={submitting}
                >
                  Cancel
                </Button>
                <Button
                  className="flex-1"
                  onClick={() => void submitRefundRequest()}
                  disabled={submitting || !refundReason}
                >
                  {submitting ? "Submitting…" : "Submit refund request"}
                </Button>
              </div>
            </div>
          </div>
        )}
        </CardContent>
      </Card>
      <TicketPreviewDialog registration={registration} open={ticketDialogOpen} onOpenChange={setTicketDialogOpen} />
    </>
  );
}
