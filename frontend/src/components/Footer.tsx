import { Link } from "react-router-dom";
import { createWhatsAppUrl, WHATSAPP_MESSAGES } from "@/lib/whatsapp";

export function Footer() {
  const whatsappUrl = createWhatsAppUrl(WHATSAPP_MESSAGES.generalSupport);

  return (
    <footer className="border-t bg-card">
      <div className="mx-auto max-w-7xl px-5 pb-24 pt-8 sm:px-6 sm:py-12 lg:px-8">
        <div className="grid grid-cols-[1fr_1.4fr_1fr] items-start gap-x-4 gap-y-6 sm:grid-cols-2 sm:gap-8 lg:grid-cols-5 xl:flex xl:justify-between">
          {/* Brand */}
          <div className="order-1 col-span-3 min-w-0 space-y-2 sm:col-span-2 sm:space-y-3 lg:col-span-1 xl:max-w-xs xl:shrink-0">
            <Link to="/" className="brand-lockup inline-flex items-center gap-1 text-lg font-black tracking-tight">
              SportPass <span className="text-primary">India</span>
            </Link>
            <p className="max-w-sm text-sm leading-relaxed text-muted-foreground">
              Discover sports. Register with ease. <span className="whitespace-nowrap">Show up ready.</span>
            </p>
          </div>

          {/* About */}
          <div className="order-3 min-w-0 space-y-2 sm:order-2 sm:space-y-3 xl:shrink-0">
            <h4 className="font-semibold text-sm">About</h4>
            <ul className="space-y-1.5 text-sm text-muted-foreground sm:space-y-2">
              <li><Link to="/our-story" className="hover:text-foreground transition-colors">Our Story</Link></li>
            </ul>
          </div>

          {/* Contact */}
          <div className="order-2 col-span-3 min-w-0 space-y-3 border-y py-5 sm:order-3 sm:col-span-1 sm:border-0 sm:py-0 xl:shrink-0">
            <h4 className="font-semibold text-sm">Contact</h4>
            <ul className="min-w-0 space-y-1.5 text-sm text-muted-foreground sm:space-y-2">
              <li><a href={whatsappUrl} target="_blank" rel="noopener noreferrer" className="inline-flex min-w-0 items-start gap-2 hover:text-foreground transition-colors">
                <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[#25D366] text-[10px] font-bold text-slate-950">WA</span>
                <span className="leading-5">Chat with us on WhatsApp</span>
              </a></li>
              <li><a href="mailto:sportpassind@gmail.com" className="break-words hover:text-foreground transition-colors">sportpassind@gmail.com</a></li>
              <li><a href="mailto:sportpassind@gmail.com" className="hover:text-foreground transition-colors">Partner with us</a></li>
            </ul>
          </div>

          {/* Legal */}
          <div className="order-4 min-w-0 space-y-2 sm:space-y-3 xl:shrink-0">
            <h4 className="font-semibold text-sm">Legal</h4>
            <ul className="space-y-1.5 text-sm text-muted-foreground sm:space-y-2">
              <li><Link to="/terms-of-service" className="hover:text-foreground transition-colors">Terms of Service</Link></li>
              <li><Link to="/privacy-policy" className="hover:text-foreground transition-colors">Privacy Policy</Link></li>
            </ul>
          </div>

          {/* Social */}
          <div className="order-5 min-w-0 space-y-2 sm:space-y-3 xl:shrink-0">
            <h4 className="font-semibold text-sm">Social</h4>
            <ul className="space-y-1.5 text-sm text-muted-foreground sm:space-y-2">
              <li>
                <a
                  href="https://www.instagram.com/sportpassindia/"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="hover:text-foreground transition-colors"
                >
                  Instagram
                </a>
              </li>
            </ul>
          </div>
        </div>

        <div className="mt-6 border-t pt-5 text-xs leading-6 text-muted-foreground sm:mt-10 sm:pt-6 sm:text-sm">
          <span className="block sm:inline">© 2026 SportPass India.</span>{" "}
          <span className="block sm:inline">Built for India, built in Mysuru.</span>
        </div>
      </div>
    </footer>
  );
}
