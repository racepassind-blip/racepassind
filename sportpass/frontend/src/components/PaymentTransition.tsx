import { Shield } from "lucide-react";

export function PaymentTransition({ confirming = false }: { confirming?: boolean }) {
  return <main className="grid min-h-dvh place-items-center bg-background px-6">
    <section role="status" aria-live="polite" className="max-w-sm text-center">
      <p className="mb-12 text-lg font-bold">SportPass <span className="text-primary">India</span></p>
      <div className="relative mx-auto mb-7 grid h-16 w-16 place-items-center rounded-full bg-primary/5">
        <span aria-hidden="true" className="absolute inset-0 animate-spin rounded-full border-2 border-primary/15 border-t-primary motion-reduce:animate-none" />
        <Shield aria-hidden="true" className="h-6 w-6 text-primary" />
      </div>
      <h1 className="text-2xl font-semibold tracking-tight">{confirming ? "Confirming payment with Cashfree" : "Connecting to secure payment"}</h1>
      <p className="mt-3 text-sm leading-6 text-muted-foreground">{confirming ? "Your ticket will open automatically once payment is verified. Please don’t pay again." : "Cashfree will open automatically. Just a moment."}</p>
    </section>
  </main>;
}
