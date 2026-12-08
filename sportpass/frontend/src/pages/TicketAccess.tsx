import { useEffect, useState } from "react";
import { AlertCircle, CheckCircle2, Download, QrCode } from "lucide-react";
import { useNavigate, useParams } from "react-router-dom";

import { Layout } from "@/components/Layout";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { useAuth } from "@/contexts/AuthContext";
import { ApiError, apiRequest } from "@/lib/api";

interface TicketAccessResponse {
  registrationId: string;
  registrationReference?: string;
  orderId: string;
  status: string;
  downloadUrl?: string;
  downloadUrlExpiresInSeconds?: number;
  qrDataUrl?: string;
  qrUrl?: string;
}

const TicketAccess = () => {
  const { registrationId } = useParams();
  const navigate = useNavigate();
  const { isInitialized, isParticipant } = useAuth();
  const [ticket, setTicket] = useState<TicketAccessResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isInitialized) return;
    if (registrationId && isParticipant) {
      window.history.replaceState(null, "", window.location.pathname);
      navigate(`/dashboard/registrations?registration=${encodeURIComponent(registrationId)}`, { replace: true });
      return;
    }
    const accessToken = new URLSearchParams(window.location.hash.slice(1)).get("access_token");
    if (!registrationId || !accessToken) {
      setError("This ticket link is incomplete. Please use the latest ticket email or download the attached PDF.");
      return;
    }

    let active = true;
    void apiRequest<TicketAccessResponse>(`/public/tickets/${encodeURIComponent(registrationId)}/access`, {
      method: "POST",
      body: JSON.stringify({ accessToken }),
      cacheClass: "mutation",
    }).then((result) => {
      if (!active) return;
      // The fragment is intentionally used so the bearer token is not sent in
      // HTTP requests or referrer headers. Remove it after the exchange.
      window.history.replaceState(null, "", window.location.pathname);
      setTicket(result);
    }).catch((loadError: unknown) => {
      if (!active) return;
      setError(loadError instanceof ApiError ? loadError.message : "This ticket link has expired or is no longer available.");
    });

    return () => {
      active = false;
    };
  }, [isInitialized, isParticipant, navigate, registrationId]);

  return (
    <Layout hideSupportButton>
      <div className="mx-auto flex min-h-[70vh] max-w-xl items-center px-4 py-12">
        <Card className="w-full overflow-hidden rounded-2xl shadow-sm">
          <div className="bg-primary px-6 py-7 text-primary-foreground">
            <p className="text-xs font-bold uppercase tracking-[0.2em] text-primary-foreground/70">SportPass India</p>
            <h1 className="mt-2 text-2xl font-black">Your event ticket</h1>
            <p className="mt-2 text-sm text-primary-foreground/80">Keep this QR code ready for check-in.</p>
          </div>
          <CardContent className="space-y-5 p-6 text-center">
            {error && <div className="flex items-start gap-3 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-left text-sm text-destructive"><AlertCircle className="mt-0.5 h-5 w-5 shrink-0" /><span>{error}</span></div>}
            {!error && !ticket && <p className="py-10 text-sm text-muted-foreground">{isParticipant ? "Opening your account tickets…" : "Preparing your ticket…"}</p>}
            {ticket && <>
              <div className="flex items-center justify-center gap-2 text-sm font-semibold text-accent"><CheckCircle2 className="h-5 w-5" /> Ticket ready</div>
              {(ticket.qrDataUrl || ticket.qrUrl) && <div className="rounded-xl border bg-white p-4"><img src={ticket.qrDataUrl || ticket.qrUrl} alt="SportPass event ticket QR" className="mx-auto h-64 w-64" /></div>}
              <p className="flex items-center justify-center gap-2 text-sm text-muted-foreground"><QrCode className="h-4 w-4" /> Registration: <span className="font-mono font-semibold text-foreground">{ticket.registrationReference || ticket.registrationId}</span></p>
              {ticket.downloadUrl && <Button asChild className="w-full gap-2"><a href={ticket.downloadUrl} target="_blank" rel="noreferrer"><Download className="h-4 w-4" /> Download ticket PDF</a></Button>}
              <p className="text-xs leading-5 text-muted-foreground">The PDF download link is temporary. Keep the PDF from your email for offline access at the venue.</p>
            </>}
          </CardContent>
        </Card>
      </div>
    </Layout>
  );
};

export default TicketAccess;
