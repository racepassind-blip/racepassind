import { FormEvent, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AlertCircle, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, ClipboardList } from "lucide-react";

import { DashboardLayout } from "@/components/DashboardLayout";
import { ParticipantRegistrationCard } from "@/components/ParticipantRegistrationCard";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useClaimParticipantRegistration, useParticipantRegistrations } from "@/hooks/useParticipantRegistrations";

const ParticipantRegistrations = () => {
  const [searchParams] = useSearchParams();
  const { data: registrations = [], isLoading, isError, error } = useParticipantRegistrations();
  const claimMutation = useClaimParticipantRegistration();
  const [registrationReference, setRegistrationReference] = useState("");
  const [claimCode, setClaimCode] = useState("");
  const [claimSuccess, setClaimSuccess] = useState<string | null>(null);
  const [claimFormOpen, setClaimFormOpen] = useState(false);
  const [page, setPage] = useState(1);
  const pageSize = 12;
  const pageCount = Math.max(1, Math.ceil(registrations.length / pageSize));
  const safePage = Math.min(page, pageCount);
  const visibleRegistrations = registrations.slice((safePage - 1) * pageSize, safePage * pageSize);
  const focusedRegistrationId = searchParams.get("registration");

  useEffect(() => {
    if (!focusedRegistrationId || isLoading || isError) return;
    const target = registrations.find((registration) => registration.id === focusedRegistrationId || registration.registrationReference === focusedRegistrationId);
    if (!target) return;
    const frame = window.requestAnimationFrame(() => {
      document.getElementById(`registration-${target.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [focusedRegistrationId, isError, isLoading, registrations]);

  const handleClaim = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setClaimSuccess(null);
    try {
      const claimed = await claimMutation.mutateAsync({
        registration_reference: registrationReference.trim(),
        claim_code: claimCode.trim(),
      });
      setRegistrationReference("");
      setClaimCode("");
      setClaimSuccess(`Registration ${claimed.registrationReference} is now linked to your account.`);
    } catch {
      // The mutation error is rendered below using the backend's safe detail message.
    }
  };

  const loadError = error instanceof Error ? error.message : "Could not load your registrations";
  const claimError = claimMutation.error instanceof Error ? claimMutation.error.message : "Registration could not be claimed";

  return (
    <DashboardLayout>
      <div className="mx-auto max-w-7xl space-y-5 p-4 sm:space-y-8 sm:p-6 lg:p-10">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight sm:text-3xl">My registrations</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted-foreground">Keep your tickets, payment details, and check-in QR codes together.</p>
        </div>

        <Card className="overflow-hidden rounded-lg border-primary/10">
          <CardHeader className="p-4 sm:p-6">
            <div className="flex items-start justify-between gap-3">
              <CardTitle className="flex items-center gap-2 text-base sm:text-lg"><ClipboardList className="h-5 w-5 shrink-0 text-primary" />Claim a guest registration</CardTitle>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="-mr-2 -mt-2 shrink-0 gap-1 sm:hidden"
                aria-expanded={claimFormOpen}
                onClick={() => setClaimFormOpen((open) => !open)}
              >
                {claimFormOpen ? "Hide" : "Open"}<ChevronDown className={`h-4 w-4 transition-transform ${claimFormOpen ? "rotate-180" : ""}`} />
              </Button>
            </div>
            <CardDescription className="max-w-3xl text-xs leading-5 sm:text-sm">Enter the registration reference and private claim code from your confirmation. Never share the claim code publicly.</CardDescription>
          </CardHeader>
          <CardContent className={`${claimFormOpen ? "block" : "hidden"} p-4 pt-0 sm:block sm:p-6 sm:pt-0`}>
            <form onSubmit={handleClaim} className="grid gap-4 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
              <div className="space-y-2">
                <Label htmlFor="registration-reference">Registration reference</Label>
                <Input id="registration-reference" value={registrationReference} onChange={(event) => setRegistrationReference(event.target.value)} placeholder="SP-ABCD-2345" required maxLength={160} autoComplete="off" />
              </div>
              <div className="space-y-2">
                <Label htmlFor="claim-code">Claim code</Label>
                <Input id="claim-code" value={claimCode} onChange={(event) => setClaimCode(event.target.value)} placeholder="Private claim code" required maxLength={128} autoComplete="off" />
              </div>
              <Button type="submit" disabled={claimMutation.isPending} className="sm:min-w-28">{claimMutation.isPending ? "Claiming…" : "Claim registration"}</Button>
            </form>
            {(claimMutation.isError || claimSuccess) && (
              <div className={`mt-4 flex items-start gap-2 rounded-md border p-3 text-sm ${claimMutation.isError ? "border-destructive/40 bg-destructive/10 text-destructive" : "border-accent/40 bg-accent/10 text-accent-foreground"}`}>
                {claimMutation.isError ? <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" /> : <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />}
                <span>{claimMutation.isError ? claimError : claimSuccess}</span>
              </div>
            )}
          </CardContent>
        </Card>

        <section className="space-y-4">
          <div>
            <h2 className="text-xl font-bold">Linked registrations</h2>
            <p className="text-sm text-muted-foreground">Only registrations belonging to your authenticated account are shown.</p>
          </div>

          {isLoading && <Card><CardContent className="py-10 text-center text-sm text-muted-foreground">Loading your registrations…</CardContent></Card>}
          {!isLoading && isError && (
            <Card><CardContent className="flex items-start gap-2 py-6 text-sm text-destructive"><AlertCircle className="mt-0.5 h-4 w-4 shrink-0" /><span>{loadError}</span></CardContent></Card>
          )}
          {!isLoading && !isError && registrations.length === 0 && (
            <Card><CardContent className="py-10 text-center"><ClipboardList className="mx-auto mb-3 h-8 w-8 text-muted-foreground" /><p className="font-medium">No linked registrations yet</p><p className="mt-1 text-sm text-muted-foreground">Use the claim form above to link a guest registration.</p></CardContent></Card>
          )}
          {!isLoading && !isError && registrations.length > 0 && (
            <div className="grid gap-5 xl:grid-cols-2">
              {visibleRegistrations.map((registration) => <div key={registration.id} id={`registration-${registration.id}`} className={focusedRegistrationId === registration.id || focusedRegistrationId === registration.registrationReference ? "scroll-mt-24 rounded-xl ring-2 ring-primary ring-offset-4" : "scroll-mt-24 rounded-xl"}><ParticipantRegistrationCard registration={registration} /></div>)}
            </div>
          )}
          {!isLoading && !isError && registrations.length > pageSize && <div className="flex items-center justify-between gap-3 border-t pt-4"><p className="text-sm text-muted-foreground">Page {safePage} of {pageCount} · {registrations.length} registrations</p><div className="flex gap-2"><Button variant="outline" size="sm" disabled={safePage <= 1} onClick={() => setPage((current) => Math.max(1, current - 1))}><ChevronLeft className="mr-1 h-4 w-4" />Previous</Button><Button variant="outline" size="sm" disabled={safePage >= pageCount} onClick={() => setPage((current) => Math.min(pageCount, current + 1))}>Next<ChevronRight className="ml-1 h-4 w-4" /></Button></div></div>}
        </section>
      </div>
    </DashboardLayout>
  );
};

export default ParticipantRegistrations;
