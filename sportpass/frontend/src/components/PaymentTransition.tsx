import { Shield } from "lucide-react";
import { Button } from "@/components/ui/button";

export function PaymentTransition({ confirming = false, timedOut = false, loading = false, onAction, title: customTitle, message: customMessage, actionLabel }: { confirming?: boolean; timedOut?: boolean; loading?: boolean; onAction?: () => void; title?: string; message?: string; actionLabel?: string }) {
  const title = timedOut
    ? confirming ? "Payment confirmation is taking longer" : "Payment setup is taking longer"
    : confirming ? "Confirming payment with Cashfree" : "Connecting to secure payment";
  const message = timedOut
    ? confirming ? "Your registration is saved. We’re still checking Cashfree. Do not pay again; try checking once more in a moment."
      : "Your registration is saved. We can safely retry the payment setup without creating another registration."
    : confirming ? "Your ticket will open automatically once payment is verified. Please don’t pay again."
      : "Cashfree will open automatically. Just a moment.";
  return <main className="grid min-h-dvh place-items-center bg-background px-6">
    <section role="status" aria-live="polite" className="max-w-sm text-center">
      <p className="mb-12 text-lg font-bold">SportPass <span className="text-primary">India</span></p>
      <div className="relative mx-auto mb-7 grid h-16 w-16 place-items-center rounded-full bg-primary/5">
        <span aria-hidden="true" className={`absolute inset-0 rounded-full border-2 border-primary/15 ${timedOut ? "border-t-amber-500" : "animate-spin border-t-primary motion-reduce:animate-none"}`} />
        <Shield aria-hidden="true" className="h-6 w-6 text-primary" />
      </div>
      <h1 className="text-2xl font-semibold tracking-tight">{customTitle ?? title}</h1>
      <p className="mt-3 text-sm leading-6 text-muted-foreground">{customMessage ?? message}</p>
      {timedOut && onAction && <Button variant="outline" className="mt-7" onClick={onAction} disabled={loading}>{loading ? "Checking…" : actionLabel ?? (confirming ? "Check payment status" : "Retry secure payment")}</Button>}
    </section>
  </main>;
}
