import { Navbar } from "./Navbar";
import { Footer } from "./Footer";
import { WhatsAppSupportButton } from "./WhatsAppSupportButton";

export function Layout({ children, raisedSupportButton = false, hideSupportButton = false, workflows = false, focusedCheckout = false }: { children: React.ReactNode; raisedSupportButton?: boolean; hideSupportButton?: boolean; workflows?: boolean; focusedCheckout?: boolean }) {
  return (
    <div className={`public-layout min-h-screen flex flex-col ${focusedCheckout ? "public-layout--checkout" : ""}`}>
      <Navbar workflows={workflows} />
      <main id="main-content" tabIndex={-1} className="flex-1 outline-none">{children}</main>
      <div className={focusedCheckout ? "hidden sm:block" : undefined}><Footer /></div>
      {!hideSupportButton && <WhatsAppSupportButton raisedOnMobile={raisedSupportButton} />}
    </div>
  );
}
