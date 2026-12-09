import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { Layout } from "@/components/Layout";
import { Button } from "@/components/ui/button";
import { PaymentTransition } from "@/components/PaymentTransition";

export const CASHFREE_RETURN_EVENT_KEY = "sportpass_cashfree_return_event_id";
export const CASHFREE_CHECKOUT_PREFIX = "sportpass_cashfree_checkout_";
const V2_CONFIRMATION_KEY = "sportpass_v2_confirmation";

/** Remove a completed checkout so a later event visit starts a fresh booking. */
export function clearCashfreeCheckout(eventId: string, storage: Storage = sessionStorage): void {
  storage.removeItem(`${CASHFREE_CHECKOUT_PREFIX}${eventId}`);
  if (storage.getItem(CASHFREE_RETURN_EVENT_KEY) === eventId) {
    storage.removeItem(CASHFREE_RETURN_EVENT_KEY);
  }
}

function safeEventId(value: string | null | undefined): string | null {
  const trimmed = value?.trim();
  if (!trimmed || trimmed.length > 200 || /[/?#]/.test(trimmed)) return null;
  return trimmed;
}

export function findCashfreeReturnEventId(storage: Storage = sessionStorage): string | null {
  try {
    const savedEventId = safeEventId(storage.getItem(CASHFREE_RETURN_EVENT_KEY));
    if (savedEventId && storage.getItem(`${CASHFREE_CHECKOUT_PREFIX}${savedEventId}`)) return savedEventId;

    const confirmation = JSON.parse(storage.getItem(V2_CONFIRMATION_KEY) ?? "null") as {
      event?: { id?: string };
      v2RegistrationId?: string;
    } | null;
    const confirmationEventId = safeEventId(confirmation?.event?.id);
    if (confirmationEventId && confirmation?.v2RegistrationId) return confirmationEventId;

    for (let index = storage.length - 1; index >= 0; index -= 1) {
      const key = storage.key(index);
      if (!key?.startsWith(CASHFREE_CHECKOUT_PREFIX)) continue;
      const eventId = safeEventId(key.slice(CASHFREE_CHECKOUT_PREFIX.length));
      if (!eventId) continue;
      const saved = JSON.parse(storage.getItem(key) ?? "null") as { v2RegistrationId?: string; paymentCollectionMethod?: string } | null;
      if (saved?.v2RegistrationId || saved?.paymentCollectionMethod === "CASHFREE_MANAGED") return eventId;
    }
  } catch {
    // Storage can be unavailable in private browsing. The recovery screen below
    // is safer than guessing a booking or creating another registration.
  }
  return null;
}

export default function CashfreeReturn() {
  const navigate = useNavigate();
  const [restored, setRestored] = useState(false);

  useEffect(() => {
    const eventId = findCashfreeReturnEventId();
    if (eventId) {
      navigate(`/checkout/${encodeURIComponent(eventId)}?cashfree_return=1`, { replace: true });
      return;
    }
    setRestored(true);
  }, [navigate]);

  if (!restored) {
    return <PaymentTransition confirming />;
  }

  return (
    <Layout>
      <main className="mx-auto max-w-2xl px-4 py-12 sm:py-20">
        <div role="alert" className="rounded-2xl border border-amber-300 bg-amber-50 p-6 text-amber-950 shadow-sm sm:p-8">
          <h1 className="text-xl font-semibold">We could not reopen this payment</h1>
          <p className="mt-3 leading-6">Your payment return arrived without the saved checkout in this browser. If money was debited, do not pay again; contact SportPass support with your payment reference.</p>
          <Button className="mt-6" onClick={() => navigate("/")}>Back to events</Button>
        </div>
      </main>
    </Layout>
  );
}
