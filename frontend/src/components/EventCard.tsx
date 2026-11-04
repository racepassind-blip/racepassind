import { Link } from "react-router-dom";
import { Calendar, MapPin } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { SportEvent } from "@/data/mockEvents";

const categoryColors: Record<string, string> = {
  running: "bg-accent text-accent-foreground",
  cycling: "bg-primary text-primary-foreground",
  marathon: "bg-accent text-accent-foreground",
  triathlon: "bg-primary/80 text-primary-foreground",
  trail: "bg-accent/80 text-accent-foreground",
};

export function EventCard({ event }: { event: SportEvent }) {
  const availableTiers = event.tiers.filter((tier) => tier.available > 0);
  const lowestPrice = availableTiers.length > 0 ? Math.min(...availableTiers.map((tier) => tier.price)) : null;
  const eventEnded = new Date(`${event.endDate || event.date}T23:59:59`).getTime() < Date.now();
  const statusLabel = eventEnded ? "Past event" : event.registrationStatus === "closed" ? "Registration closed" : event.tiers.length > 0 && availableTiers.length === 0 ? null : event.registrationStatus === "open" ? "Registration open" : null;
  const priceLabel = event.tiers.length === 0 ? "Details soon" : lowestPrice === null ? "Sold out" : lowestPrice === 0 ? "Free" : `From ₹${lowestPrice.toLocaleString("en-IN")}`;
  const sportLabel = event.category.replaceAll("_", " ");
  const locationName = event.locationDetails?.name || event.location;
  const cityState = [event.locationDetails?.city, event.locationDetails?.state].filter(Boolean).join(", ");
  const eventDateLabel = event.endDate && event.endDate !== event.date
    ? `${new Date(`${event.date}T00:00:00`).toLocaleDateString("en-IN", { month: "short", day: "numeric" })} – ${new Date(`${event.endDate}T00:00:00`).toLocaleDateString("en-IN", { month: "short", day: "numeric", year: "numeric" })}`
    : new Date(`${event.date}T00:00:00`).toLocaleDateString("en-IN", { month: "short", day: "numeric", year: "numeric" });

  return (
    <Link
      to={`/event/${event.id}`}
      className="event-card group block overflow-hidden rounded-2xl border border-border/80 bg-card shadow-sm transition-all duration-300 hover:-translate-y-1 hover:shadow-xl"
    >
      <div className="event-card__image-wrap relative aspect-[16/10] overflow-hidden bg-secondary">
        <img
          src={event.image}
          alt={event.title}
          className="event-card__image h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
          loading="lazy"
        />
        <div className="absolute inset-0 bg-gradient-to-t from-black/25 to-transparent opacity-70" />
        <Badge className={`absolute left-4 top-4 ${categoryColors[event.category] ?? "bg-slate-800 text-white"} capitalize shadow-sm`}>
          {sportLabel}
        </Badge>
      </div>

      <div className="event-card__body space-y-3 p-5">
        <h3 className="text-lg font-bold tracking-tight transition-colors group-hover:text-primary">
          {event.title}
        </h3>
        {statusLabel && <span className={`inline-flex rounded-full px-2.5 py-1 text-xs font-semibold ${statusLabel === "Registration open" ? "bg-emerald-100 text-emerald-800" : "bg-muted text-muted-foreground"}`}>{statusLabel}</span>}

        <div className="flex flex-col gap-1.5 text-sm text-muted-foreground">
          <span className="flex items-center gap-2">
            <Calendar className="h-4 w-4" />
            {eventDateLabel}
          </span>
          <span className="flex items-center gap-2">
            <MapPin className="h-4 w-4" />
            <span className="font-medium">{locationName}</span>
          </span>
          {cityState && (
            <span className="flex items-center gap-2 pl-6 text-xs text-muted-foreground">
              <span className="h-1 w-1 rounded-full bg-muted-foreground" />
              {cityState}
            </span>
          )}
        </div>
        <div className="flex items-center justify-between pt-2 border-t">
          <span className="text-sm text-muted-foreground">{event.distance}</span>
          <span className="font-bold text-primary">{priceLabel}</span>
        </div>
      </div>
    </Link>
  );
}
