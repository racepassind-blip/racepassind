import { FormEvent, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, BadgeCheck, Ban, CheckCircle2, CircleAlert, Clock, FileCheck2, ShieldCheck, XCircle } from "lucide-react";
import { Link } from "react-router-dom";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import { apiRequest } from "@/lib/api";

type PaidVerificationStatus = "NOT_SUBMITTED" | "UNDER_REVIEW" | "VERIFIED" | "REJECTED" | "SUSPENDED";

type PaidVerification = {
  organizationId: string;
  paidVerificationStatus: PaidVerificationStatus;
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
  suspensionReason?: string | null;
  requestedPaymentMethods: Array<"DIRECT_UPI" | "CASHFREE">;
  upiId: string | null;
  payeeName: string | null;
  directUpiDestinationStatus: string | null;
  allowDirectUpi: boolean;
  allowCashfree: boolean;
};

type VerificationDocument = { id: string; documentType: string; filename: string };

interface PaidVerificationProps {
  organizationId: string;
  organizationName?: string;
  onStatusChange?: (status: string) => void;
  onStatusDetailsChange?: (details: { status: string; rejectionReason: string | null; suspensionReason: string | null; submittedAt: string | null }) => void;
}

const PAN_PATTERN = /^[A-Z]{5}[0-9]{4}[A-Z]$/;
const PIN_PATTERN = /^[0-9]{6}$/;

const STATUS_META: Record<PaidVerificationStatus, { label: string; icon: typeof ShieldCheck; className: string }> = {
  NOT_SUBMITTED: { label: "Not Submitted", icon: ShieldCheck, className: "border-muted-foreground/30 text-muted-foreground" },
  UNDER_REVIEW: { label: "Under Review", icon: Clock, className: "border-amber-300 text-amber-700" },
  VERIFIED: { label: "Verified", icon: BadgeCheck, className: "border-emerald-300 text-emerald-700" },
  REJECTED: { label: "Rejected", icon: XCircle, className: "border-destructive/40 text-destructive" },
  SUSPENDED: { label: "Suspended", icon: Ban, className: "border-destructive/40 text-destructive" },
};

function formatDate(value: string | null) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

const emptyForm = {
  panNumber: "",
  nameAsPerPan: "",
  gstRegistered: "no" as "yes" | "no",
  gstNumber: "",
  billingName: "",
  billingAddress: "",
  billingCity: "",
  billingState: "",
  billingPincode: "",
  acceptTerms: false,
  directUpi: false,
  cashfree: false,
  upiId: "",
  payeeName: "",
};

const PaidVerification = ({ organizationId, organizationName = "Your organization", onStatusChange, onStatusDetailsChange }: PaidVerificationProps) => {
  const queryClient = useQueryClient();
  const [verification, setVerification] = useState<PaidVerification | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({ ...emptyForm });
  const [documents, setDocuments] = useState<VerificationDocument[]>([]);
  const [panCard, setPanCard] = useState<File | null>(null);
  const [requestMethod, setRequestMethod] = useState<"DIRECT_UPI" | "CASHFREE" | null>(null);
  const [requestUpiId, setRequestUpiId] = useState("");
  const [requestPayeeName, setRequestPayeeName] = useState("");

  const update = <K extends keyof typeof form>(field: K, value: (typeof form)[K]) => {
    setForm((current) => ({ ...current, [field]: value }));
  };

  const load = async () => {
    setError(null);
    try {
      const [data, uploadedDocuments] = await Promise.all([
        apiRequest<PaidVerification>(`/organizer/organizations/${organizationId}/paid-verification`),
        apiRequest<VerificationDocument[]>(`/organizer/organizations/${organizationId}/paid-verification/documents`),
      ]);
      setVerification(data);
      // Keep the form usable if an older backend or a malformed test response
      // returns an object instead of the documented document array.
      setDocuments(Array.isArray(uploadedDocuments) ? uploadedDocuments : []);
      onStatusChange?.(data.paidVerificationStatus);
      onStatusDetailsChange?.({ status: data.paidVerificationStatus, rejectionReason: data.rejectionReason ?? null, suspensionReason: data.suspensionReason ?? null, submittedAt: data.submittedAt ?? null });
      setForm({
        panNumber: data.panNumber ?? "",
        nameAsPerPan: data.nameAsPerPan ?? "",
        gstRegistered: data.gstRegistered ? "yes" : "no",
        gstNumber: data.gstNumber ?? "",
        billingName: data.billingName ?? "",
        billingAddress: data.billingAddress ?? "",
        billingCity: data.billingCity ?? "",
        billingState: data.billingState ?? "",
        billingPincode: data.billingPincode ?? "",
        acceptTerms: false,
        directUpi: data.requestedPaymentMethods?.includes("DIRECT_UPI") ?? false,
        cashfree: data.requestedPaymentMethods?.includes("CASHFREE") ?? false,
        upiId: data.upiId ?? "",
        payeeName: data.payeeName ?? "",
      });
    } catch (loadError) {
      onStatusChange?.("UNAVAILABLE");
      onStatusDetailsChange?.({ status: "UNAVAILABLE", rejectionReason: null, suspensionReason: null, submittedAt: null });
      setError(loadError instanceof Error ? loadError.message : "Could not load verification status.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setLoading(true);
    setError(null);
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [organizationId]);

  const gstYes = form.gstRegistered === "yes";
  const pan = form.panNumber.trim().toUpperCase();
  const requestedMethods = [form.directUpi ? "DIRECT_UPI" : null, form.cashfree ? "CASHFREE" : null].filter(Boolean) as Array<"DIRECT_UPI" | "CASHFREE">;

  const uploadPanCard = async (file: File) => {
    const upload = new FormData();
    upload.append("document_type", "PAN_CARD");
    upload.append("file", file);
    const uploaded = await apiRequest<VerificationDocument>(`/organizer/organizations/${organizationId}/paid-verification/documents`, { method: "POST", body: upload, timeoutMs: 60_000 });
    setDocuments((current) => [...current.filter((document) => document.documentType !== "PAN_CARD"), uploaded]);
    setPanCard(null);
  };

  // Button enables once every required field is filled and terms are accepted.
  // Format checks (PAN/GSTIN/PIN shape) are enforced on submit with a clear message,
  // so the button never sits disabled without the user knowing why.
  const allFilled =
    form.panNumber.trim().length > 0 &&
    form.nameAsPerPan.trim().length > 0 &&
    (!gstYes || form.gstNumber.trim().length > 0) &&
    form.billingName.trim().length > 0 &&
    form.billingAddress.trim().length > 0 &&
    form.billingCity.trim().length > 0 &&
    form.billingState.trim().length > 0 &&
    form.billingPincode.trim().length > 0 &&
    form.acceptTerms &&
    (documents.some((document) => document.documentType === "PAN_CARD") || panCard !== null) &&
    (form.directUpi || form.cashfree);

  const getValidationError = (): string | null => {
    if (!PAN_PATTERN.test(pan)) return "Enter a valid 10-character PAN (e.g. ABCDE1234F).";
    if (!documents.some((document) => document.documentType === "PAN_CARD") && !panCard) return "Upload the PAN card for paid payment access.";
    if (!form.directUpi && !form.cashfree) return "Select at least one payment method.";
    if (form.directUpi && (!form.upiId.trim() || !form.payeeName.trim())) return "Enter the UPI ID and payee name for Direct UPI.";
    if (form.nameAsPerPan.trim().length < 2) return "Enter the name as printed on the PAN.";
    if (gstYes && form.gstNumber.trim().length !== 15) return "Enter a valid 15-character GSTIN.";
    if (form.billingName.trim().length < 2) return "Enter the billing / legal name.";
    if (form.billingAddress.trim().length < 5) return "Enter the billing address.";
    if (form.billingCity.trim().length < 2) return "Enter the billing city.";
    if (form.billingState.trim().length < 2) return "Enter the billing state.";
    if (!PIN_PATTERN.test(form.billingPincode.trim())) return "Enter a valid 6-digit PIN code.";
    return null;
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const validationError = getValidationError();
    if (validationError) {
      setError(validationError);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      if (panCard) {
        await uploadPanCard(panCard);
      }
      await apiRequest(`/organizer/organizations/${organizationId}/paid-verification`, {
        method: "POST",
        body: JSON.stringify({
          pan_number: pan,
          name_as_per_pan: form.nameAsPerPan.trim(),
          gst_registered: gstYes,
          gst_number: gstYes ? form.gstNumber.trim().toUpperCase() : null,
          billing_name: form.billingName.trim(),
          billing_address: form.billingAddress.trim(),
          billing_city: form.billingCity.trim(),
          billing_state: form.billingState.trim(),
          billing_pincode: form.billingPincode.trim(),
          accept_terms: form.acceptTerms,
          terms_accepted_at: new Date().toISOString(),
          requested_payment_methods: requestedMethods,
          upi_id: form.directUpi ? form.upiId.trim() : null,
          payee_name: form.directUpi ? form.payeeName.trim() : null,
        }),
      });
      toast.success("Verification submitted. We'll review it shortly.");
      await queryClient.invalidateQueries({ queryKey: ["organizer-paid-verification", organizationId] });
      setLoading(true);
      await load();
    } catch (submitError) {
      setError(submitError instanceof Error ? submitError.message : "Could not submit verification.");
    } finally {
      setSaving(false);
    }
  };

  const requestAdditionalMethod = async () => {
    if (!requestMethod) return;
    if (requestMethod === "DIRECT_UPI" && (!requestUpiId.trim() || !requestPayeeName.trim())) {
      setError("Enter the UPI ID and payee name for Direct UPI.");
      return;
    }
    if (requestMethod === "CASHFREE" && !documents.some((document) => document.documentType === "PAN_CARD") && !panCard) {
      setError("Upload the PAN card before requesting the payment gateway.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      if (requestMethod === "CASHFREE" && panCard) {
        await uploadPanCard(panCard);
      }
      await apiRequest(`/organizer/organizations/${organizationId}/payment-methods/request`, {
        method: "POST",
        body: JSON.stringify({ requested_payment_methods: [requestMethod], upi_id: requestMethod === "DIRECT_UPI" ? requestUpiId.trim() : null, payee_name: requestMethod === "DIRECT_UPI" ? requestPayeeName.trim() : null }),
      });
      toast.success("Payment method request submitted for review.");
      setRequestMethod(null); setRequestUpiId(""); setRequestPayeeName(""); setLoading(true); await load();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Could not request this payment method.");
    } finally { setSaving(false); }
  };

  if (loading) {
    return <Card><CardContent className="p-6 text-sm text-muted-foreground">Loading verification status…</CardContent></Card>;
  }

  if (!verification) {
    return <Card><CardContent className="space-y-3 p-6"><p role="alert" className="text-sm text-destructive">{error ?? "Could not load verification status."}</p><Button variant="outline" onClick={() => { setLoading(true); void load(); }}>Retry loading verification</Button></CardContent></Card>;
  }

  const status = verification?.paidVerificationStatus ?? "NOT_SUBMITTED";
  const meta = STATUS_META[status];
  const StatusIcon = meta.icon;
  const isEditable = status === "NOT_SUBMITTED" || status === "REJECTED" || status === "SUSPENDED";
  const headerDescription = status === "REJECTED"
    ? "Action needed: update the requested details below and resubmit for review."
    : status === "SUSPENDED"
      ? "Action needed: resolve the payment access issue below before collecting paid registrations."
      : status === "UNDER_REVIEW"
        ? "Your submission is with SportPass for review. No further action is needed right now."
        : "Set up only when you want to collect paid registrations. Free events can be published without it.";

  return (
    <Card id="paid-verification" className={status === "REJECTED" || status === "SUSPENDED" ? "border-2 border-destructive/40" : status === "UNDER_REVIEW" ? "border-amber-300" : undefined}>
      <CardHeader>
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <CardTitle className="flex items-center gap-2"><FileCheck2 className="h-5 w-5 text-primary" /> Payment access</CardTitle>
            <CardDescription>{headerDescription}</CardDescription>
          </div>
          <Badge variant="outline" className={`w-fit gap-1.5 ${meta.className}`}><StatusIcon className="h-3.5 w-3.5" /> {meta.label}</Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-5">
        {status === "VERIFIED" && (
          <div className="overflow-hidden rounded-2xl border border-emerald-200 bg-emerald-50/70 text-emerald-950 dark:border-emerald-900/50 dark:bg-emerald-950/20 dark:text-emerald-100">
            <div className="flex flex-col gap-4 border-b border-emerald-200/80 p-5 sm:flex-row sm:items-center sm:justify-between dark:border-emerald-900/50">
              <div className="flex items-start gap-3"><div className="rounded-full bg-emerald-100 p-2 text-emerald-700 dark:bg-emerald-900/60 dark:text-emerald-200"><CheckCircle2 className="h-5 w-5" /></div><div><p className="font-semibold">Paid event access is approved</p><p className="mt-1 text-sm leading-5 text-emerald-800/80 dark:text-emerald-100/80">{organizationName} can collect paid registrations using the enabled methods below.{verification?.reviewedAt ? ` Reviewed ${formatDate(verification.reviewedAt)}.` : ""}</p></div></div>
              <Button asChild size="sm" className="shrink-0 bg-emerald-700 text-white hover:bg-emerald-800"><Link to="/organizer/events/new">Create paid event <ArrowRight className="ml-2 h-4 w-4" /></Link></Button>
            </div>
            <div className="grid gap-3 p-5 sm:grid-cols-2">
              {[{ label: "Direct UPI", enabled: verification.allowDirectUpi, detail: verification.allowDirectUpi ? `${verification.upiId || "UPI destination"}${verification.payeeName ? ` · ${verification.payeeName}` : ""}` : "Not enabled for this organization" }, { label: "Payment gateway", enabled: verification.allowCashfree, detail: verification.allowCashfree ? "Ready for event-level setup" : "Not enabled for this organization" }].map((method) => <div key={method.label} className={`rounded-xl border p-4 ${method.enabled ? "border-emerald-200 bg-white/80 dark:border-emerald-800/60 dark:bg-emerald-950/30" : "border-emerald-200/60 bg-emerald-50/40 dark:border-emerald-900/50"}`}><div className="flex items-center justify-between gap-3"><p className="font-semibold">{method.label}</p><span className={`inline-flex items-center gap-1 rounded-full px-2 py-1 text-xs font-semibold ${method.enabled ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/70 dark:text-emerald-100" : "bg-emerald-100/50 text-emerald-800/70 dark:bg-emerald-900/40 dark:text-emerald-100/70"}`}><CheckCircle2 className="h-3.5 w-3.5" />{method.enabled ? "Enabled" : "Unavailable"}</span></div><p className="mt-2 text-sm text-emerald-800/75 dark:text-emerald-100/75">{method.detail}</p></div>)}
            </div>
            <div className="px-5 pb-5 text-xs leading-5 text-emerald-800/75 dark:text-emerald-100/75">Payment approval allows paid events. You still need to choose an enabled method and finish payment setup inside each event before publishing.</div>
          </div>
        )}

        {status === "VERIFIED" && (!verification.allowDirectUpi || !verification.allowCashfree) && (
          <div className="rounded-xl border bg-muted/20 p-4">
            <p className="font-semibold">Request another payment method</p>
            <p className="mt-1 text-sm text-muted-foreground">Your approved methods stay active while SportPass reviews this additional request.</p>
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              {!verification.allowDirectUpi && <button type="button" onClick={() => setRequestMethod("DIRECT_UPI")} className={`rounded-lg border p-3 text-left ${requestMethod === "DIRECT_UPI" ? "border-primary bg-primary/5" : "bg-background"}`}><span className="block text-sm font-semibold">Direct UPI</span><span className="mt-1 block text-xs text-muted-foreground">Add a UPI ID and payee name for review.</span></button>}
              {!verification.allowCashfree && <button type="button" onClick={() => setRequestMethod("CASHFREE")} className={`rounded-lg border p-3 text-left ${requestMethod === "CASHFREE" ? "border-primary bg-primary/5" : "bg-background"}`}><span className="block text-sm font-semibold">Payment gateway</span><span className="mt-1 block text-xs text-muted-foreground">Uses your approved PAN and legal details.</span></button>}
            </div>
            {requestMethod === "DIRECT_UPI" && <div className="mt-3 grid gap-3 sm:grid-cols-2"><div className="space-y-2"><Label htmlFor="additional-upi">UPI ID</Label><Input id="additional-upi" value={requestUpiId} onChange={(event) => setRequestUpiId(event.target.value)} placeholder="club@bank" /></div><div className="space-y-2"><Label htmlFor="additional-payee">UPI payee name</Label><Input id="additional-payee" value={requestPayeeName} onChange={(event) => setRequestPayeeName(event.target.value)} placeholder="Name shown on your UPI account" /></div></div>}
            {requestMethod === "CASHFREE" && !documents.some((document) => document.documentType === "PAN_CARD") && <div className="mt-3 space-y-2"><Label htmlFor="additional-pan-card">PAN card</Label><Input id="additional-pan-card" type="file" accept="application/pdf,image/png,image/jpeg,image/webp" onChange={(event) => setPanCard(event.target.files?.[0] ?? null)} /><p className="text-xs text-muted-foreground">A PAN card is required before SportPass can review the payment gateway request.</p></div>}
            {requestMethod && <div className="mt-4 flex justify-end"><Button type="button" onClick={() => void requestAdditionalMethod()} disabled={saving}>Request {requestMethod === "DIRECT_UPI" ? "Direct UPI" : "payment gateway"}</Button></div>}
          </div>
        )}

        {status === "UNDER_REVIEW" && (
          <div className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/20 dark:text-amber-100">
            <p className="font-semibold">Your verification is under review.</p>
            <p className="mt-1">We'll notify you once it's approved.{verification?.submittedAt ? ` Submitted on ${formatDate(verification.submittedAt)}.` : ""}</p>
          </div>
        )}

        {status === "REJECTED" && (
          <div role="alert" className="flex items-start gap-3 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive">
            <CircleAlert className="mt-0.5 h-5 w-5 shrink-0" />
            <div><p className="font-semibold">Action needed: your verification was rejected.</p>
            {verification?.rejectionReason && <p className="mt-1">Reason: {verification.rejectionReason}</p>}
            <p className="mt-1">Update the details below and resubmit. Paid registrations remain unavailable until approval.</p></div>
          </div>
        )}

        {status === "SUSPENDED" && (
          <div role="alert" className="flex items-start gap-3 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive">
            <CircleAlert className="mt-0.5 h-5 w-5 shrink-0" />
            <div><p className="font-semibold">Action needed: paid registration access is suspended.</p>
            {verification?.suspensionReason && <p className="mt-1">Reason: {verification.suspensionReason}</p>}
            <p className="mt-1">Review the reason, update your details below and resubmit for admin review. Paid registrations remain blocked until approval. Contact SportPass support if you need help.</p></div>
          </div>
        )}

        {isEditable ? (
          <form onSubmit={submit} className="space-y-5">
            <div className="grid gap-5 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="pv-pan">PAN <span className="font-normal text-muted-foreground">(required for paid events)</span></Label>
                <Input id="pv-pan" value={form.panNumber} onChange={(event) => update("panNumber", event.target.value.toUpperCase())} maxLength={10} placeholder="ABCDE1234F" autoComplete="off" required />
                <p className="text-xs leading-5 text-muted-foreground">No PAN? You can continue running free events. Paid-event access requires a valid PAN or an approved alternative; contact SportPass support before submitting.</p>
              </div>
              <div className="space-y-2">
                <Label htmlFor="pv-pan-name">Name as per PAN</Label>
                <Input id="pv-pan-name" value={form.nameAsPerPan} onChange={(event) => update("nameAsPerPan", event.target.value)} minLength={2} maxLength={200} placeholder="Name printed on the PAN card" required />
              </div>
            </div>

            <div className="space-y-2 rounded-xl border bg-muted/20 p-4">
              <Label htmlFor="pv-pan-card">PAN card <span className="font-normal text-muted-foreground">(required for paid payment access)</span></Label>
              <Input id="pv-pan-card" type="file" accept="application/pdf,image/png,image/jpeg,image/webp" onChange={(event) => setPanCard(event.target.files?.[0] ?? null)} required={!documents.some((document) => document.documentType === "PAN_CARD")} />
              <p className="text-xs text-muted-foreground">Upload a clear PAN card as PDF, PNG, JPG, or WebP. It is visible only to authorized SportPass reviewers.</p>
              {documents.some((document) => document.documentType === "PAN_CARD") && <p className="text-xs font-medium text-emerald-700">PAN card on file: {documents.find((document) => document.documentType === "PAN_CARD")?.filename}</p>}
            </div>

            <div className="space-y-3 rounded-xl border bg-muted/20 p-4">
              <div><p className="font-semibold">Payment methods you want to request</p><p className="mt-1 text-xs leading-5 text-muted-foreground">Request one or both. SportPass will review each method separately; selecting a method does not enable it automatically.</p></div>
              <div className="grid gap-3 sm:grid-cols-2"><label className="flex items-start gap-3 rounded-lg border bg-background p-3"><Checkbox checked={form.directUpi} onCheckedChange={(checked) => update("directUpi", checked === true)} /><span><span className="block text-sm font-semibold">Direct UPI</span><span className="text-xs text-muted-foreground">Requires your UPI ID and payee name.</span></span></label><label className="flex items-start gap-3 rounded-lg border bg-background p-3"><Checkbox checked={form.cashfree} onCheckedChange={(checked) => update("cashfree", checked === true)} /><span><span className="block text-sm font-semibold">Payment gateway</span><span className="text-xs text-muted-foreground">Uses your PAN card and legal verification. SportPass activates it after review.</span></span></label></div>
              {form.directUpi && <div className="grid gap-4 border-t pt-3 sm:grid-cols-2"><div className="space-y-2"><Label htmlFor="pv-upi">UPI ID</Label><Input id="pv-upi" value={form.upiId} onChange={(event) => update("upiId", event.target.value)} placeholder="club@bank" required /></div><div className="space-y-2"><Label htmlFor="pv-payee">UPI payee name</Label><Input id="pv-payee" value={form.payeeName} onChange={(event) => update("payeeName", event.target.value)} placeholder="Name shown on your UPI account" required /></div></div>}
            </div>

            <div className="space-y-2">
              <Label>GST Registered?</Label>
              <RadioGroup value={form.gstRegistered} onValueChange={(value) => update("gstRegistered", value as "yes" | "no")} className="flex gap-6">
                <div className="flex items-center gap-2"><RadioGroupItem value="yes" id="pv-gst-yes" /><Label htmlFor="pv-gst-yes" className="font-normal">Yes</Label></div>
                <div className="flex items-center gap-2"><RadioGroupItem value="no" id="pv-gst-no" /><Label htmlFor="pv-gst-no" className="font-normal">No</Label></div>
              </RadioGroup>
            </div>

            {gstYes && (
              <div className="space-y-2">
                <Label htmlFor="pv-gst">GSTIN</Label>
                <Input id="pv-gst" value={form.gstNumber} onChange={(event) => update("gstNumber", event.target.value.toUpperCase())} maxLength={15} placeholder="27ABCDE1234F1Z5" autoComplete="off" required />
              </div>
            )}

            <div className="space-y-2">
              <Label htmlFor="pv-billing-name">Billing / Legal Name</Label>
              <Input id="pv-billing-name" value={form.billingName} onChange={(event) => update("billingName", event.target.value)} minLength={2} maxLength={200} placeholder="Registered legal name" required />
            </div>
            <div className="space-y-2">
              <Label htmlFor="pv-billing-address">Billing Address</Label>
              <Textarea id="pv-billing-address" value={form.billingAddress} onChange={(event) => update("billingAddress", event.target.value)} minLength={5} maxLength={1000} rows={3} placeholder="Street address" required />
            </div>
            <div className="grid gap-5 sm:grid-cols-3">
              <div className="space-y-2">
                <Label htmlFor="pv-city">City</Label>
                <Input id="pv-city" value={form.billingCity} onChange={(event) => update("billingCity", event.target.value)} minLength={2} maxLength={120} placeholder="e.g. Mysuru" required />
              </div>
              <div className="space-y-2">
                <Label htmlFor="pv-state">State</Label>
                <Input id="pv-state" value={form.billingState} onChange={(event) => update("billingState", event.target.value)} minLength={2} maxLength={120} placeholder="e.g. Karnataka" required />
              </div>
              <div className="space-y-2">
                <Label htmlFor="pv-pin">PIN Code</Label>
                <Input id="pv-pin" value={form.billingPincode} onChange={(event) => update("billingPincode", event.target.value.replace(/[^0-9]/g, ""))} maxLength={6} inputMode="numeric" placeholder="570001" required />
              </div>
            </div>

            <div className="flex items-start gap-3 rounded-lg border p-4">
              <Checkbox id="pv-terms" checked={form.acceptTerms} onCheckedChange={(checked) => update("acceptTerms", checked === true)} className="mt-0.5" />
              <Label htmlFor="pv-terms" className="text-sm font-normal leading-6 text-muted-foreground">
                I accept the <Link to="/terms-of-service" target="_blank" className="font-semibold text-primary hover:underline">Organizer Terms</Link> and the current SportPass pricing (4%, with a ₹20 minimum and ₹60 maximum per paid registration).
              </Label>
            </div>

            {error && <p className="text-sm text-destructive" role="alert">{error}</p>}

            <div className="flex justify-end">
              <Button type="submit" disabled={saving || !allFilled}>{saving ? "Submitting…" : status === "REJECTED" ? "Resubmit Verification" : "Submit Verification"}</Button>
            </div>
          </form>
        ) : status === "VERIFIED" ? (
          <details className="rounded-lg border bg-muted/20 p-4">
            <summary className="cursor-pointer text-sm font-semibold text-foreground">View submitted verification details</summary>
            <p className="mt-1 text-xs text-muted-foreground">Your PAN, billing, and tax details are shown only to authorized organizers and SportPass administrators.</p>
            <dl className="mt-4 grid gap-4 sm:grid-cols-2">
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">PAN</dt><dd className="mt-1 font-medium">{verification?.panNumber ?? "—"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">Name as per PAN</dt><dd className="mt-1 font-medium">{verification?.nameAsPerPan ?? "—"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">GST Registered</dt><dd className="mt-1 font-medium">{verification?.gstRegistered ? "Yes" : "No"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">GSTIN</dt><dd className="mt-1 font-medium">{verification?.gstNumber ?? "—"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">Billing / Legal Name</dt><dd className="mt-1 font-medium">{verification?.billingName ?? "—"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">Billing Address</dt><dd className="mt-1 whitespace-pre-line font-medium">{verification?.billingAddress ?? "—"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">City</dt><dd className="mt-1 font-medium">{verification?.billingCity ?? "—"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">State</dt><dd className="mt-1 font-medium">{verification?.billingState ?? "—"}</dd></div>
              <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">PIN Code</dt><dd className="mt-1 font-medium">{verification?.billingPincode ?? "—"}</dd></div>
            </dl>
          </details>
        ) : (
          <dl className="grid gap-4 sm:grid-cols-2">
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">PAN</dt><dd className="mt-1 font-medium">{verification?.panNumber ?? "—"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">Name as per PAN</dt><dd className="mt-1 font-medium">{verification?.nameAsPerPan ?? "—"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">GST Registered</dt><dd className="mt-1 font-medium">{verification?.gstRegistered ? "Yes" : "No"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">GSTIN</dt><dd className="mt-1 font-medium">{verification?.gstNumber ?? "—"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">Billing / Legal Name</dt><dd className="mt-1 font-medium">{verification?.billingName ?? "—"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">Billing Address</dt><dd className="mt-1 whitespace-pre-line font-medium">{verification?.billingAddress ?? "—"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">City</dt><dd className="mt-1 font-medium">{verification?.billingCity ?? "—"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">State</dt><dd className="mt-1 font-medium">{verification?.billingState ?? "—"}</dd></div>
            <div><dt className="text-xs uppercase tracking-wide text-muted-foreground">PIN Code</dt><dd className="mt-1 font-medium">{verification?.billingPincode ?? "—"}</dd></div>
          </dl>
        )}
      </CardContent>
    </Card>
  );
};

export default PaidVerification;
