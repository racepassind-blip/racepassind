import { Download, ShieldCheck, Trash2, UserRound } from "lucide-react";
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
      <div className="max-w-2xl space-y-6 p-6 lg:p-10">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight">Profile</h1>
          <p className="mt-1 text-sm text-muted-foreground">Account details from your authenticated SportPass session.</p>
        </div>
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2"><UserRound className="h-5 w-5 text-primary" />Your account</CardTitle>
            <CardDescription>Details associated with your authenticated SportPass account.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-5">
            <div>
              <p className="text-xs uppercase tracking-wide text-muted-foreground">Name</p>
              <p className="mt-1 font-medium">{user?.name ?? "—"}</p>
            </div>
            <div>
              <p className="text-xs uppercase tracking-wide text-muted-foreground">Email</p>
              <p className="mt-1 font-medium">{user?.email ?? "—"}</p>
            </div>
            <div>
              <p className="text-xs uppercase tracking-wide text-muted-foreground">Phone</p>
              <p className="mt-1 font-medium">{user?.phone || "Not provided"}</p>
            </div>
            <div>
              <p className="text-xs uppercase tracking-wide text-muted-foreground">Account role</p>
              <p className="mt-1 font-medium capitalize">{user?.role ?? "—"}</p>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><ShieldCheck className="h-5 w-5 text-primary" />Privacy and your data</CardTitle><CardDescription>Download the information linked to this account, or request account erasure.</CardDescription></CardHeader>
          <CardContent className="flex flex-wrap gap-3"><Button variant="outline" onClick={() => void exportData()}><Download className="mr-2 h-4 w-4" />Download my data</Button><Button variant="outline" onClick={() => document.getElementById("delete-account")?.scrollIntoView({ behavior: "smooth" })}>Manage account deletion</Button></CardContent>
        </Card>
        <Card id="delete-account" className="border-destructive/30">
          <CardHeader><CardTitle className="flex items-center gap-2 text-destructive"><Trash2 className="h-5 w-5" />Delete my account</CardTitle><CardDescription>This is permanent. Your account, linked personal registration answers, ticket QR/PDF access, claim links, and participant dashboard access will be erased or revoked. Required payment, refund, fraud, audit, and event-operation records may be retained in restricted or de-identified form.</CardDescription></CardHeader>
          <CardContent className="space-y-4">
            {user?.role === "participant" || user?.role === "user" ? <>
              <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-4 text-sm leading-6"><p className="font-semibold text-destructive">Before you continue</p><ul className="mt-2 list-disc space-y-1 pl-5 text-muted-foreground"><li>This cannot be undone.</li><li>It does not cancel or refund a payment automatically.</li><li>Download any ticket or data you need before deletion.</li><li>You will need to create a new account to use the participant dashboard again.</li>{deletionPreview && <><li>{deletionPreview.registrationCount} linked registration{deletionPreview.registrationCount === 1 ? "" : "s"} and ticket access will be revoked.</li>{deletionPreview.pendingPaymentCount > 0 && <li>{deletionPreview.pendingPaymentCount} payment{deletionPreview.pendingPaymentCount === 1 ? "" : "s"} still need{deletionPreview.pendingPaymentCount === 1 ? "s" : ""} review; deletion will not cancel or refund {deletionPreview.pendingPaymentCount === 1 ? "it" : "them"}.</li>}{deletionPreview.paymentAndAuditRecordsMayBeRetained && <li>Payment and audit records may be retained where required.</li>}</>}</ul></div>
              <label className="flex items-start gap-3 text-sm leading-6"><input type="checkbox" checked={acknowledge} onChange={(event) => setAcknowledge(event.target.checked)} className="mt-1 h-4 w-4 accent-destructive" /><span>I understand that deletion is permanent, ticket access will be revoked, and any legally required payment or audit records may be retained.</span></label>
              <div className="grid gap-4 sm:grid-cols-2"><div className="space-y-2"><Label htmlFor="delete-password">Password</Label><Input id="delete-password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" /></div><div className="space-y-2"><Label htmlFor="delete-confirmation">Type DELETE to confirm</Label><Input id="delete-confirmation" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} /></div></div>
              <Button variant="destructive" disabled={deleting || !password || confirmation !== "DELETE" || !acknowledge} onClick={() => void deleteAccount()}>{deleting ? "Erasing account…" : "Permanently delete my account"}</Button>
            </> : <p className="text-sm text-muted-foreground">Organizer and administrator accounts require a review because they may control event, settlement, or compliance records. <Link className="font-semibold text-primary underline" to="/privacy-request">Submit a privacy request</Link>.</p>}
          </CardContent>
        </Card>
      </div>
    </DashboardLayout>
  );
};

export default DashboardProfile;
