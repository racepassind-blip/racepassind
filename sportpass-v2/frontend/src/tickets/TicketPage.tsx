import { useEffect, useState } from "react";
import { loadTicketAccess, type TicketAccess } from "../api/client";

export function TicketPage({ registrationId, authenticated, onSignIn }: { registrationId: string; authenticated: boolean; onSignIn: () => void }) {
  const [ticket, setTicket] = useState<TicketAccess | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!authenticated) return;
    void loadTicketAccess(registrationId).then(setTicket).catch((reason: Error) => setError(reason.message));
  }, [authenticated, registrationId]);

  if (!authenticated) return <div className="auth-card"><p className="eyebrow">PRIVATE TICKET</p><h1>Sign in to view your ticket</h1><p className="muted">Ticket links are owner-scoped and expire at download.</p><button onClick={onSignIn}>Sign in</button></div>;
  return <div className="auth-card"><p className="eyebrow">PRIVATE TICKET</p><h1>{ticket ? "Your ticket is ready" : "Preparing your ticket"}</h1>{ticket ? <><p className="muted">Your secure download link expires in {ticket.downloadUrlExpiresInSeconds} seconds.</p><button onClick={() => window.open(ticket.downloadUrl, "_blank", "noopener,noreferrer")}>Download PDF ticket</button></> : <p className="muted">{error || "The ticket worker is preparing the PDF. Refresh shortly."}</p>}</div>;
}
