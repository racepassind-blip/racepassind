const CASHFREE_SDK_URL = "https://sdk.cashfree.com/js/v3/cashfree.js";

type CashfreeClient = {
  checkout(options: { paymentSessionId: string; redirectTarget: "_self" }): Promise<unknown>;
};

type CashfreeFactory = (options: { mode: "sandbox" | "production" }) => CashfreeClient;

declare global {
  interface Window {
    Cashfree?: CashfreeFactory;
  }
}

let sdkLoad: Promise<CashfreeFactory> | null = null;

export async function openCashfreeCheckout(paymentSessionId: string, environment: string | null): Promise<void> {
  if (!paymentSessionId) throw new Error("Payment session is not ready yet");
  const factory = await loadCashfreeSdk();
  const cashfree = factory({ mode: environment === "production" ? "production" : "sandbox" });
  await cashfree.checkout({ paymentSessionId, redirectTarget: "_self" });
}

function loadCashfreeSdk(): Promise<CashfreeFactory> {
  if (window.Cashfree) return Promise.resolve(window.Cashfree);
  if (sdkLoad) return sdkLoad;
  sdkLoad = new Promise<CashfreeFactory>((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>("script[data-sportpass-cashfree]");
    if (existing) {
      existing.addEventListener("load", () => window.Cashfree ? resolve(window.Cashfree) : reject(new Error("Cashfree SDK is unavailable")), { once: true });
      existing.addEventListener("error", () => reject(new Error("Cashfree SDK could not be loaded")), { once: true });
      return;
    }
    const script = document.createElement("script");
    script.src = CASHFREE_SDK_URL;
    script.async = true;
    script.dataset.sportpassCashfree = "true";
    script.onload = () => window.Cashfree ? resolve(window.Cashfree) : reject(new Error("Cashfree SDK is unavailable"));
    script.onerror = () => reject(new Error("Cashfree SDK could not be loaded"));
    document.head.appendChild(script);
  });
  return sdkLoad;
}
