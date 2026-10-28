import { BadgeCheck, CircleAlert, Download, LockKeyhole, Mail, Phone, ShieldCheck, Trash2, UserRound } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { DashboardLayout } from "@/components/DashboardLayout";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAuth } from "@/contexts/AuthContext";
import { apiRequest } from "@/lib/api";

type DeletionPreview = {
  registrationCount: number;
  pendingPaymentCount: number;
  ticketAccessWillBeRevoked: boolean;
  paymentAndAuditRecordsMayBeRetained: boolean;
  warning: string;
};

const DashboardProfile = () => {
  const { user } = useAuth();
  const navigate = useNavigate();
  const { logout } = useAuth();
  const [deleting, setDeleting] = useState(false);
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [acknowledge, setAcknowledge] = useState(false);
  const [deletionPreview, setDeletionPreview] = useState<DeletionPreview | null>(null);
  const initials = user?.name?.split(" ").filter(Boolean).map((part) => part[0]).join("").slice(0, 2).toUpperCase() || "SP";

  useEffect(() => {
    if (!user || !["participant", "user"].includes(user.role)) return;
    void apiRequest<DeletionPreview>("/auth/deletion-preview").then(setDeletionPreview).catch(() => undefined);
  }, [user]);

  const exportData = async () => {
    try {
      const data = await apiRequest<unknown>("/auth/data-export");
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "sportpass-personal-data.json";
      link.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not prepare your data export.");
    }
  };

  const deleteAccount = async () => {
    try {
      setDeleting(true);
      await apiRequest("/auth/me", { method: "DELETE", body: JSON.stringify({ password, confirmation, acknowledge }) });
      await logout().catch(() => undefined);
      toast.success("Your account has been erased.");
      navigate("/", { replace: true });
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not erase your account.");
    } finally {
      setDeleting(false);
    }
  };

  return (
    <DashboardLayout>
      <div className="mx-auto w-full max-w-6xl space-y-8 p-4 sm:p-6 lg:p-10">
        <div className="flex flex-col justify-between gap-5 border-b pb-7 sm:flex-row sm:items-end">
          <div>
            <p className="text-xs font-bold uppercase tracking-[0.2em] text-primary">Account settings</p>
            <h1 className="mt-2 text-3xl font-extrabold tracking-tight sm:text-4xl">Profile</h1>
            <p className="mt-2 max-w-xl text-sm leading-6 text-muted-foreground">Manage your account details, personal data, and access to your SportPass participant workspace.</p>
          </div>
          <div className="flex w-fit items-center gap-2 rounded-full border bg-card px-3 py-2 text-sm shadow-sm">
            <span className="h-2 w-2 rounded-full bg-emerald-500" aria-hidden="true" />
            <span className="font-medium">Account active</span>
          </div>
        </div>

        <div className="grid gap-6 xl:grid-cols-[minmax(0,1.2fr)_minmax(300px,0.8fr)]">
          <Card className="overflow-hidden border-primary/15 shadow-md">
            <div className="h-2 bg-gradient-to-r from-primary via-orange-400 to-amber-300" />
            <CardHeader className="pb-5">
              <div className="flex items-start gap-4">
                <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-primary text-lg font-bold text-primary-foreground shadow-sm" aria-hidden="true">{initials}</div>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <CardTitle className="text-2xl">{user?.name ?? "Your account"}</CardTitle>
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-1 text-xs font-semibold text-emerald-700"><BadgeCheck className="h-3.5 w-3.5" /> Verified session</span>
                  </div>
                  <CardDescription className="mt-2">Your authenticated SportPass participant account.</CardDescription>
                </div>
              </div>
            </CardHeader>
            <CardContent className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-xl border bg-muted/20 p-4"><div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><UserRound className="h-4 w-4 text-primary" />Name</div><p className="mt-2 break-words font-semibold">{user?.name ?? "—"}</p></div>
              <div className="rounded-xl border bg-muted/20 p-4"><div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><Mail className="h-4 w-4 text-primary" />Email</div><p className="mt-2 break-all font-semibold">{user?.email ?? "—"}</p></div>
              <div className="rounded-xl border bg-muted/20 p-4"><div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><Phone className="h-4 w-4 text-primary" />Phone</div><p className="mt-2 break-words font-semibold">{user?.phone || "Not provided"}</p></div>
              <div className="rounded-xl border bg-muted/20 p-4"><div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground"><ShieldCheck className="h-4 w-4 text-primary" />Account role</div><p className="mt-2 font-semibold capitalize">{user?.role ?? "—"}</p></div>
            </CardContent>
          </Card>

          <Card className="flex flex-col border-primary/15 shadow-md">
            <CardHeader>
              <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-primary/10 text-primary"><ShieldCheck className="h-5 w-5" /></div>
              <CardTitle className="mt-4 text-xl">Privacy &amp; data</CardTitle>
              <CardDescription className="leading-6">You control the information linked to your account.</CardDescription>
            </CardHeader>
            <CardContent className="mt-auto space-y-3">
              <Button className="w-full justify-start" onClick={() => void exportData()}><Download className="mr-2 h-4 w-4" />Download my data</Button>
              <Button variant="outline" className="w-full justify-start" onClick={() => document.getElementById("delete-account")?.scrollIntoView({ behavior: "smooth" })}><Trash2 className="mr-2 h-4 w-4" />Manage account deletion</Button>
              <div className="flex gap-2 rounded-lg bg-muted/50 p-3 text-xs leading-5 text-muted-foreground"><LockKeyhole className="mt-0.5 h-4 w-4 shrink-0 text-primary" /><span>Exports contain only data associated with your authenticated account.</span></div>
            </CardContent>
          </Card>
        </div>

        <Card id="delete-account" className="scroll-mt-24 overflow-hidden border-destructive/30 shadow-sm">
          <div className="border-b border-destructive/20 bg-destructive/[0.04] px-6 py-5 sm:px-8">
            <div className="flex items-start gap-3"><div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-destructive/10 text-destructive"><Trash2 className="h-5 w-5" /></div><div><CardTitle className="text-xl text-destructive">Delete my account</CardTitle><CardDescription className="mt-1 max-w-3xl leading-6">This permanently erases your account and revokes participant access. Required payment, refund, fraud, audit, and event-operation records may be retained in restricted or de-identified form.</CardDescription></div></div>
          </div>
          <CardContent className="space-y-6 p-6 sm:p-8">
            {user?.role === "participant" || user?.role === "user" ? <>
              <div className="grid gap-3 sm:grid-cols-3">
                <div className="rounded-xl border bg-muted/20 p-4"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Registrations</p><p className="mt-2 text-2xl font-bold">{deletionPreview ? deletionPreview.registrationCount : "—"}</p><p className="mt-1 text-xs text-muted-foreground">linked to this account</p></div>
                <div className="rounded-xl border bg-muted/20 p-4"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Pending payments</p><p className="mt-2 text-2xl font-bold">{deletionPreview ? deletionPreview.pendingPaymentCount : "—"}</p><p className="mt-1 text-xs text-muted-foreground">not cancelled automatically</p></div>
                <div className="rounded-xl border bg-muted/20 p-4"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Ticket access</p><p className="mt-2 text-lg font-bold">Revoked</p><p className="mt-1 text-xs text-muted-foreground">when deletion completes</p></div>
              </div>
              <div className="rounded-xl border border-destructive/25 bg-destructive/5 p-4 text-sm leading-6"><div className="flex gap-3"><CircleAlert className="mt-0.5 h-5 w-5 shrink-0 text-destructive" /><div><p className="font-semibold text-destructive">Please review before continuing</p><ul className="mt-2 list-disc space-y-1 pl-5 text-muted-foreground"><li>This action cannot be undone.</li><li>It does not cancel or refund a payment automatically.</li><li>Download any ticket or data you need first.</li><li>You will need to create a new account to use the participant dashboard again.</li>{deletionPreview && <>{deletionPreview.pendingPaymentCount > 0 && <li>{deletionPreview.pendingPaymentCount} payment{deletionPreview.pendingPaymentCount === 1 ? "" : "s"} still need{deletionPreview.pendingPaymentCount === 1 ? "s" : ""} review.</li>}{deletionPreview.paymentAndAuditRecordsMayBeRetained && <li>Payment and audit records may be retained where required.</li>}</>}</ul></div></div></div>
              <label className="flex items-start gap-3 rounded-lg border p-4 text-sm leading-6"><input type="checkbox" checked={acknowledge} onChange={(event) => setAcknowledge(event.target.checked)} className="mt-1 h-4 w-4 accent-destructive" /><span>I understand that deletion is permanent, ticket access will be revoked, and legally required payment or audit records may be retained.</span></label>
              <div className="grid gap-4 rounded-xl border bg-muted/20 p-4 sm:grid-cols-2"><div className="space-y-2"><Label htmlFor="delete-password">Current password</Label><Input id="delete-password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" placeholder="Enter your password" /></div><div className="space-y-2"><Label htmlFor="delete-confirmation">Type DELETE to confirm</Label><Input id="delete-confirmation" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} placeholder="DELETE" autoComplete="off" /></div></div>
              <div className="flex flex-col gap-3 border-t pt-5 sm:flex-row sm:items-center sm:justify-between"><p className="text-xs text-muted-foreground">Deletion requires your password and explicit confirmation.</p><Button variant="destructive" disabled={deleting || !password || confirmation !== "DELETE" || !acknowledge} onClick={() => void deleteAccount()}>{deleting ? "Erasing account…" : "Permanently delete my account"}</Button></div>
            </> : <p className="text-sm leading-6 text-muted-foreground">Organizer and administrator accounts require a review because they may control event, settlement, or compliance records. <Link className="font-semibold text-primary underline" to="/privacy-request">Submit a privacy request</Link>.</p>}
          </CardContent>
        </Card>
      </div>
    </DashboardLayout>
  );
};

export default DashboardProfile;
