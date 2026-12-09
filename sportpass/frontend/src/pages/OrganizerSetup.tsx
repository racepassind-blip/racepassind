import { FormEvent, useEffect, useState } from "react";
import { ArrowRight, Building2, CheckCircle2, CircleAlert, Clock3, ImagePlus, ShieldCheck } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";

import { OrganizerOnboardingLayout } from "@/components/OrganizerOnboardingLayout";
import { WorkspacePageHeader } from "@/components/WorkspacePageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import PaidVerification from "@/components/PaidVerification";
import { apiRequest, uploadFile } from "@/lib/api";

type Organization = {
  id: string;
  name: string;
  organizationType: string | null;
  city: string | null;
  state: string | null;
  description: string | null;
  website: string | null;
  logoUrl: string | null;
  status: string;
  allowDirectUpi: boolean;
  allowCashfree: boolean;
};

type UploadedLogo = {
  logoUrl: string;
};

const ORGANIZATION_TYPES = [
  { value: "sports_club", label: "Sports club" },
  { value: "individual_organizer", label: "Individual organizer" },
  { value: "school_college", label: "School / college" },
  { value: "company", label: "Company" },
  { value: "sole_proprietorship", label: "Sole proprietorship" },
  { value: "partnership", label: "Partnership" },
  { value: "llp", label: "LLP" },
  { value: "association", label: "Association" },
  { value: "federation", label: "Federation" },
  { value: "ngo_trust", label: "NGO / trust" },
  { value: "running_club", label: "Running club" },
  { value: "cycling_club", label: "Cycling club" },
  { value: "other", label: "Other" },
];

interface OrganizerSetupProps {
  embedded?: boolean;
}

const OrganizerSetup = ({ embedded = false }: OrganizerSetupProps) => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [section, setSection] = useState<"profile" | "verification">(window.location.hash === "#paid-verification" ? "verification" : "profile");
  const [organization, setOrganization] = useState<Organization | null>(null);
  const [logoFile, setLogoFile] = useState<File | null>(null);
  const [failedLogoUrl, setFailedLogoUrl] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [logoPreviewUrl, setLogoPreviewUrl] = useState<string | null>(null);
  const [form, setForm] = useState({ name: "", organizationType: "", city: "", state: "", description: "", website: "" });
  const [loading, setLoading] = useState(true);
  const [verificationStatus, setVerificationStatus] = useState<string>("LOADING");
  const [verificationReason, setVerificationReason] = useState<string | null>(null);
  const [verificationSubmittedAt, setVerificationSubmittedAt] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!logoFile) { setLogoPreviewUrl(null); return; }
    const url = URL.createObjectURL(logoFile);
    setLogoPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [logoFile]);

  useEffect(() => {
    const loadOrganization = async () => {
      try {
        const organizations = await apiRequest<Organization[]>("/organizer/organizations");
        const firstOrganization = organizations[0];
        if (!firstOrganization) throw new Error("No organizer organization is available for this account.");
        const profile = await apiRequest<Organization>(`/organizer/organizations/${firstOrganization.id}`);
        setOrganization(profile);
        setForm({
          name: profile.name,
          organizationType: profile.organizationType ?? "",
          city: profile.city ?? "",
          state: profile.state ?? "",
          description: profile.description ?? "",
          website: profile.website ?? "",
        });
      } catch (loadError) {
        setError(loadError instanceof Error ? loadError.message : "Could not load your organization profile.");
      } finally {
        setLoading(false);
      }
    };
    void loadOrganization();
  }, []);

  useEffect(() => {
    if (section !== "verification") return;
    const timer = window.setTimeout(() => {
      document.getElementById("organization-panel-verification")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 120);
    return () => window.clearTimeout(timer);
  }, [section]);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!organization) return;
    if (!form.organizationType || !form.city.trim() || !form.state.trim()) {
      setError("Organization type, city, and state are required to complete onboarding.");
      return;
    }
    setSaved(false);
    setSaving(true);
    setError(null);
    try {
      const profile = await apiRequest<Organization>(`/organizer/organizations/${organization.id}`, {
        method: "PUT",
        body: JSON.stringify({
          name: form.name,
          organization_type: form.organizationType,
          city: form.city,
          state: form.state,
          description: form.description || null,
          website: form.website || null,
        }),
      });
      const updatedProfile = logoFile
        ? { ...profile, logoUrl: (await uploadFile<UploadedLogo>(`/organizer/organizations/${organization.id}/logo`, logoFile)).logoUrl }
        : profile;
      setOrganization(updatedProfile);
      setLogoFile(null);
      setForm({
        name: updatedProfile.name,
        organizationType: updatedProfile.organizationType ?? "",
        city: updatedProfile.city ?? "",
        state: updatedProfile.state ?? "",
        description: updatedProfile.description ?? "",
        website: updatedProfile.website ?? "",
      });
      setSaved(true);
      await queryClient.invalidateQueries({ queryKey: ["organizer-organizations"] });
      await queryClient.invalidateQueries({ queryKey: ["organizer-paid-verification", organization.id] });
      if (!embedded) navigate("/organizer");
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "Could not save your organization profile.");
    } finally {
      setSaving(false);
    }
  };

  const displayedLogo = logoPreviewUrl || organization?.logoUrl;
  const paymentMethods = [organization?.allowDirectUpi && "Direct UPI", organization?.allowCashfree && "Gateway"].filter(Boolean).join(", ");
  const paymentAccessApproved = verificationStatus === "VERIFIED" && Boolean(paymentMethods);
  const verificationNeedsAttention = verificationStatus === "REJECTED" || verificationStatus === "SUSPENDED";
  const verificationStatusLabel = verificationStatus === "REJECTED" || verificationStatus === "SUSPENDED"
    ? "Action needed"
    : verificationStatus === "UNDER_REVIEW"
      ? "Under review"
      : verificationStatus === "VERIFIED"
        ? "Approved"
        : verificationStatus === "NOT_SUBMITTED"
          ? "Not started"
          : "Checking status";
  const verificationStepTitle = verificationStatus === "REJECTED"
    ? "Update paid-event verification"
    : verificationStatus === "SUSPENDED"
      ? "Resolve payment verification"
      : verificationStatus === "UNDER_REVIEW"
        ? "Paid-event verification under review"
        : "Complete paid-event verification";
  const verificationStepDetail = verificationStatus === "REJECTED"
    ? verificationReason ? `Rejected: ${verificationReason}` : "SportPass requested changes to your verification details."
    : verificationStatus === "SUSPENDED"
      ? verificationReason ? `Suspended: ${verificationReason}` : "Your payment access is suspended and needs review."
      : verificationStatus === "UNDER_REVIEW"
        ? verificationSubmittedAt ? `Submitted ${new Date(verificationSubmittedAt).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}. SportPass is reviewing it.` : "SportPass is reviewing your submitted details."
        : "Submit PAN and billing details once to collect paid registrations.";
  const verificationActionLabel = verificationStatus === "NOT_SUBMITTED" ? "Start setup" : verificationStatus === "UNDER_REVIEW" ? "View status" : "Review and resubmit";
  const verificationSummary = verificationStatus === "VERIFIED"
    ? paymentMethods ? `Your verification is approved. Enabled payment methods: ${paymentMethods}. Complete payment setup for each event; Direct UPI also requires an approved payment destination.` : "Your paid-event verification is approved, but no payment method is enabled. Contact SportPass if you need payment access."
    : verificationStatus === "UNDER_REVIEW" ? "Your paid-event verification is submitted and awaiting review."
    : verificationStatus === "REJECTED" ? verificationReason ? `Action needed: ${verificationReason}` : "Action needed: review and update your verification details."
    : verificationStatus === "SUSPENDED" ? verificationReason ? `Action needed: ${verificationReason}` : "Action needed: review your suspended payment access."
    : verificationStatus === "NOT_SUBMITTED" ? "Complete paid-event verification before collecting paid registrations."
    : verificationStatus === "LOADING" ? "Loading your current verification status…"
    : "Could not confirm your verification status. Open verification details to retry.";

  const onboardingSteps = [
    { title: verificationStepTitle, detail: verificationStepDetail, done: verificationStatus === "VERIFIED", action: ["NOT_SUBMITTED", "UNDER_REVIEW", "REJECTED", "SUSPENDED"].includes(verificationStatus), actionLabel: verificationActionLabel },
    { title: "Payment method enabled", detail: "SportPass confirms Direct UPI, Cashfree, or both as part of verification approval.", done: paymentAccessApproved, action: false, actionLabel: undefined },
  ];

  const openVerification = () => setSection("verification");
  const handleVerificationDetailsChange = (details: { status: string; rejectionReason: string | null; suspensionReason: string | null; submittedAt: string | null }) => {
    setVerificationStatus(details.status);
    setVerificationReason(details.status === "SUSPENDED" ? details.suspensionReason : details.rejectionReason);
    setVerificationSubmittedAt(details.submittedAt);
  };

  const content = (
    <div className="mx-auto min-w-0 max-w-7xl space-y-6 px-4 py-6 sm:px-6 sm:py-8 lg:px-8">
        <WorkspacePageHeader eyebrow="Organizer settings" title="Your organization" description="Manage the public details participants see and the payment access used for paid events." actions={paymentAccessApproved && <div className="flex w-fit items-center gap-2 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-sm font-semibold text-emerald-800"><CheckCircle2 className="h-4 w-4" /> Payment access ready</div>} />

        {verificationStatus !== "LOADING" && !paymentAccessApproved && <Card className={`shadow-sm ${verificationNeedsAttention ? "border-2 border-destructive/40" : verificationStatus === "UNDER_REVIEW" ? "border-amber-300" : "border-primary/20"}`}>
          <CardHeader className="pb-4">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div><CardTitle>Set up paid registrations</CardTitle><CardDescription>Your organizer account is approved. Complete these steps only when you want to collect paid registrations.</CardDescription></div>
              <span className={`inline-flex w-fit items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold ${verificationNeedsAttention ? "border-destructive/30 bg-destructive/10 text-destructive" : verificationStatus === "UNDER_REVIEW" ? "border-amber-300 bg-amber-50 text-amber-800" : "border-primary/30 bg-primary/5 text-primary"}`}>
                {verificationNeedsAttention ? <CircleAlert className="h-3.5 w-3.5" /> : verificationStatus === "UNDER_REVIEW" ? <Clock3 className="h-3.5 w-3.5" /> : verificationStatus === "VERIFIED" ? <CheckCircle2 className="h-3.5 w-3.5" /> : <ShieldCheck className="h-3.5 w-3.5" />} {verificationStatusLabel}
              </span>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {verificationNeedsAttention && <div role="alert" className="flex flex-col gap-4 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-destructive sm:flex-row sm:items-center sm:justify-between">
              <div className="flex items-start gap-3"><CircleAlert className="mt-0.5 h-5 w-5 shrink-0" /><div><p className="font-semibold">Action needed before you can collect paid registrations</p><p className="mt-1 text-sm leading-5">{verificationReason ? `Reason: ${verificationReason}` : "SportPass requested changes to your verification details."} Update the details and resubmit for review.</p></div></div>
              <Button size="sm" variant="outline" className="w-full shrink-0 border-destructive/40 bg-background text-destructive hover:bg-destructive/10 sm:w-fit" onClick={openVerification}>Review and resubmit <ArrowRight className="ml-2 h-4 w-4" /></Button>
            </div>}
            {verificationStatus === "UNDER_REVIEW" && <div role="status" className="flex flex-col gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-amber-950 sm:flex-row sm:items-center sm:justify-between"><div className="flex items-start gap-3"><Clock3 className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" /><div><p className="font-semibold">No action needed right now</p><p className="mt-1 text-sm leading-5">Your details are with SportPass for review. We’ll update this page when a decision is made.</p></div></div><Button size="sm" variant="outline" className="w-full shrink-0 border-amber-300 bg-white text-amber-950 hover:bg-amber-100 sm:w-fit" onClick={openVerification}>View submission</Button></div>}
            {onboardingSteps.map((step, index) => <div key={step.title} className={`flex flex-col gap-3 rounded-lg border p-3 sm:flex-row sm:items-center ${step.action ? verificationNeedsAttention && index === 0 ? "border-destructive/40 bg-destructive/[0.03]" : verificationStatus === "UNDER_REVIEW" && index === 0 ? "border-amber-300 bg-amber-50/50" : "border-primary/40 bg-primary/5" : ""}`}>
              <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-bold ${step.done ? "bg-emerald-100 text-emerald-700" : verificationNeedsAttention && index === 0 ? "bg-destructive text-destructive-foreground" : verificationStatus === "UNDER_REVIEW" && index === 0 ? "bg-amber-500 text-white" : step.action ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground"}`}>{step.done ? <CheckCircle2 className="h-4 w-4" /> : index + 1}</span>
              <div className="min-w-0 flex-1"><p className="font-semibold">{step.title}</p><p className={`mt-0.5 text-xs leading-5 ${verificationNeedsAttention && index === 0 ? "text-destructive/80" : "text-muted-foreground"}`}>{step.done ? "Approved" : step.detail}</p></div>
              {step.action && <Button size="sm" variant={verificationNeedsAttention && index === 0 ? "destructive" : "default"} className="w-full shrink-0 sm:w-fit" onClick={openVerification}>{step.actionLabel}</Button>}
            </div>)}
            <p className="pt-1 text-xs text-muted-foreground">{verificationSummary} Free events do not need paid verification.</p>
          </CardContent>
        </Card>}

        <div className="grid grid-cols-2 gap-2 rounded-xl border bg-muted/40 p-1.5" role="tablist" aria-label="Organization settings">
          {([{ id: "profile", title: "Public profile", detail: "Logo and organization details", icon: Building2 }, { id: "verification", title: "Payment access", detail: paymentAccessApproved ? "Verified and ready" : verificationNeedsAttention ? "Action needed — review details" : verificationStatus === "UNDER_REVIEW" ? "Under review — no action needed" : "Required for paid events", icon: ShieldCheck }] as const).map((item) => <button key={item.id} id={`organization-tab-${item.id}`} type="button" role="tab" aria-selected={section === item.id} aria-controls={`organization-panel-${item.id}`} onClick={() => setSection(item.id)} className={`flex items-start gap-3 rounded-lg p-3 text-left transition-colors sm:p-4 ${section === item.id ? "bg-background text-foreground shadow-sm ring-1 ring-border" : item.id === "verification" && verificationNeedsAttention ? "bg-destructive/5 text-destructive hover:bg-destructive/10" : item.id === "verification" && verificationStatus === "UNDER_REVIEW" ? "bg-amber-50/70 text-amber-950 hover:bg-amber-100" : "text-muted-foreground hover:bg-background/60"}`}><item.icon className={`mt-0.5 hidden h-5 w-5 shrink-0 sm:block ${section === item.id ? "text-primary" : item.id === "verification" && verificationNeedsAttention ? "text-destructive" : ""}`} /><span><span className="block text-sm font-semibold">{item.title}</span><span className="mt-1 hidden text-xs sm:block">{item.detail}</span></span>{item.id === "verification" && (paymentAccessApproved ? <CheckCircle2 className="ml-auto h-4 w-4 shrink-0 text-emerald-600" /> : verificationNeedsAttention ? <CircleAlert className="ml-auto h-4 w-4 shrink-0" /> : null)}</button>)}
        </div>
        <div id="organization-panel-profile" role="tabpanel" aria-labelledby="organization-tab-profile" hidden={section !== "profile"}>
        {loading ? (
          <Card><CardContent className="p-6 text-sm text-muted-foreground">Loading your organization…</CardContent></Card>
        ) : error && !organization ? (
          <Card><CardContent className="p-6 text-sm text-destructive">{error}</CardContent></Card>
        ) : organization ? (
          <form onSubmit={submit} className="grid min-w-0 gap-6 xl:grid-cols-[minmax(0,1fr)_20rem]">
            <div className="min-w-0 space-y-6">
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2"><Building2 className="h-5 w-5 text-primary" /> Organization profile</CardTitle>
                <CardDescription>Your public identity. You can update these details whenever they change.</CardDescription>
              </CardHeader>
              <CardContent className="space-y-5">
                <div className="rounded-xl border bg-muted/25 p-4 sm:p-5">
                  <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
                    <div className="flex h-24 w-24 shrink-0 items-center justify-center overflow-hidden rounded-xl border bg-white">
                      {displayedLogo && displayedLogo !== failedLogoUrl ? <img src={displayedLogo} alt="Organization logo preview" onError={() => setFailedLogoUrl(displayedLogo)} className="h-full w-full object-contain p-2" /> : <ImagePlus className="h-8 w-8 text-slate-400" />}
                    </div>
                    <div className="min-w-0 flex-1 space-y-2">
                      <Label htmlFor="organization-logo" className="text-base font-semibold">Organization logo <span className="text-sm font-normal text-muted-foreground">(optional)</span></Label>
                      <p className="text-sm text-muted-foreground">Shown alongside your name on the public event registration page.</p>
                      <Input id="organization-logo" type="file" accept="image/png,image/jpeg,image/webp" disabled={saving} onChange={(event) => { setLogoFile(event.target.files?.[0] ?? null); setSaved(false); }} className="min-w-0 max-w-full bg-background text-xs sm:text-sm" />
                      <p className="text-xs text-muted-foreground">PNG, JPEG, or WebP. Use a clear logo with some space around it.</p>
                      {logoFile && <p className="text-xs font-medium text-primary">{logoFile.name} · Save changes to upload</p>}
                      {displayedLogo && displayedLogo === failedLogoUrl && <p role="alert" className="text-xs text-destructive">The logo could not load. Choose a replacement or try reloading the page.</p>}
                    </div>
                  </div>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="organization-name">Organization name</Label>
                  <Input id="organization-name" value={form.name} onChange={(event) => setForm((current) => ({ ...current, name: event.target.value }))} required minLength={2} maxLength={160} />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="organization-type">Organization type</Label>
                  <Select value={form.organizationType || undefined} onValueChange={(value) => setForm((current) => ({ ...current, organizationType: value }))}>
                    <SelectTrigger id="organization-type" aria-required="true"><SelectValue placeholder="Select organization type" /></SelectTrigger>
                    <SelectContent>{ORGANIZATION_TYPES.map((type) => <SelectItem key={type.value} value={type.value}>{type.label}</SelectItem>)}</SelectContent>
                  </Select>
                </div>
                <div>
                  <p className="text-sm font-semibold">Primary location</p>
                  <p className="mt-1 text-xs text-muted-foreground">Where your organization is based.</p>
                </div>
                <div className="grid gap-5 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="organization-city">City</Label>
                    <Input id="organization-city" value={form.city} onChange={(event) => setForm((current) => ({ ...current, city: event.target.value }))} required minLength={2} maxLength={120} placeholder="e.g. Mysuru" />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="organization-state">State</Label>
                    <Input id="organization-state" value={form.state} onChange={(event) => setForm((current) => ({ ...current, state: event.target.value }))} required minLength={2} maxLength={100} placeholder="e.g. Karnataka" />
                  </div>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="organization-description">Short description <span className="font-normal text-muted-foreground">(optional)</span></Label>
                  <Textarea id="organization-description" value={form.description} onChange={(event) => setForm((current) => ({ ...current, description: event.target.value }))} maxLength={2000} placeholder="Tell participants what your club or organization does." rows={5} />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="organization-website">Website <span className="font-normal text-muted-foreground">(optional)</span></Label>
                  <Input id="organization-website" type="url" value={form.website} onChange={(event) => setForm((current) => ({ ...current, website: event.target.value }))} maxLength={320} placeholder="https://your-organization.example" />
                  <p className="text-xs text-muted-foreground">Use a complete URL beginning with https:// or http://.</p>
                </div>
              </CardContent>
            </Card>

            {error && <p className="rounded-lg border border-destructive/20 bg-destructive/5 p-3 text-sm text-destructive" role="alert">{error}</p>}
            {saved && <p role="status" className="flex items-center gap-2 text-sm text-emerald-700"><CheckCircle2 className="h-4 w-4" /> Organization profile saved.</p>}

            <div className="flex flex-col gap-3 sm:flex-row sm:justify-end">
              {!embedded && <Button asChild type="button" variant="outline"><Link to="/organizer">Back to events</Link></Button>}
              <Button type="submit" disabled={saving}>{saving ? "Saving changes…" : embedded ? "Save changes" : "Save and view events"} <ArrowRight className="ml-2 h-4 w-4" /></Button>
            </div>
            </div>
            <aside className="min-w-0 space-y-4 xl:sticky xl:top-24 xl:self-start">
              <Card className="border-primary/15 bg-primary/[0.025] shadow-sm">
                <CardHeader className="pb-3"><CardTitle className="text-base">Setup status</CardTitle><CardDescription>Keep these details ready before publishing paid events.</CardDescription></CardHeader>
                <CardContent className="space-y-3">
                  {onboardingSteps.map((step, index) => <div key={step.title} className="flex items-start gap-3"><span className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[11px] font-bold ${step.done ? "bg-emerald-100 text-emerald-700" : verificationNeedsAttention && index === 0 ? "bg-destructive text-destructive-foreground" : verificationStatus === "UNDER_REVIEW" && index === 0 ? "bg-amber-500 text-white" : step.action ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground"}`}>{step.done ? <CheckCircle2 className="h-3.5 w-3.5" /> : index + 1}</span><div className="min-w-0"><p className="text-sm font-semibold">{step.title}</p><p className={`mt-0.5 text-xs leading-5 ${verificationNeedsAttention && index === 0 ? "text-destructive" : "text-muted-foreground"}`}>{step.done ? "Approved" : step.detail}</p></div></div>)}
                  <div className={`rounded-lg border p-3 text-xs leading-5 ${verificationNeedsAttention ? "border-destructive/30 bg-destructive/5 text-destructive" : verificationStatus === "UNDER_REVIEW" ? "border-amber-200 bg-amber-50 text-amber-900" : "bg-background/80 text-muted-foreground"}`}><span className="font-semibold">Payment access:</span> {verificationSummary}{verificationNeedsAttention && <Button type="button" size="sm" variant="outline" className="mt-3 w-full border-destructive/40 bg-background text-destructive hover:bg-destructive/10" onClick={openVerification}>Review and resubmit <ArrowRight className="ml-2 h-3.5 w-3.5" /></Button>}</div>
                </CardContent>
              </Card>
              <Card className="shadow-sm">
                <CardHeader className="pb-3"><CardTitle className="text-base">Public profile preview</CardTitle><CardDescription>This is how participants will recognize your organization.</CardDescription></CardHeader>
                <CardContent className="space-y-3"><div className="flex items-center gap-3"><div className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-xl border bg-muted/30">{displayedLogo && displayedLogo !== failedLogoUrl ? <img src={displayedLogo} alt="" className="h-full w-full object-contain p-1" /> : <Building2 className="h-5 w-5 text-muted-foreground" />}</div><div className="min-w-0"><p className="truncate font-semibold">{form.name || "Your organization"}</p><p className="truncate text-xs text-muted-foreground">{[form.city, form.state].filter(Boolean).join(", ") || "Add your location"}</p></div></div><p className="text-sm leading-6 text-muted-foreground">{form.description || "Add a short description to help participants understand who runs your events."}</p>{form.website && <p className="truncate text-xs font-medium text-primary">{form.website}</p>}</CardContent>
              </Card>
            </aside>
          </form>
        ) : null}

        </div>
        <div id="organization-panel-verification" role="tabpanel" aria-labelledby="organization-tab-verification" hidden={section !== "verification"}>
          {organization ? <PaidVerification organizationId={organization.id} organizationName={organization.name} onStatusChange={setVerificationStatus} onStatusDetailsChange={handleVerificationDetailsChange} /> : <p className="p-6 text-sm text-muted-foreground">{loading ? "Loading organization…" : "Organization details could not be loaded. Reload to try again."}</p>}
        </div>
      </div>
  );

  return embedded ? content : <OrganizerOnboardingLayout>{content}</OrganizerOnboardingLayout>;
};

export default OrganizerSetup;
