export function EventLoading() {
  return (
    <div role="status" aria-live="polite" className="mx-auto w-full max-w-7xl px-4 py-8 sm:px-6 sm:py-12 lg:px-10">
      <div className="mb-8 flex items-center gap-4 sm:mb-10 sm:gap-6">
        <div aria-hidden="true" className="flex h-20 w-24 shrink-0 items-center justify-center rounded-2xl border border-primary/15 bg-primary/[0.035] sm:h-24 sm:w-32">
          <svg viewBox="0 0 120 80" className="w-20 text-primary sm:w-28" fill="none">
            <g transform="rotate(-18 60 40)">
              <rect x="10" y="12" width="100" height="56" rx="28" stroke="currentColor" opacity=".12" />
              <rect x="16" y="18" width="88" height="44" rx="22" stroke="currentColor" opacity=".22" />
              <rect x="22" y="24" width="76" height="32" rx="16" stroke="currentColor" opacity=".12" />
              <path d="M60 12v12m5-12v12" stroke="currentColor" opacity=".35" />
              <rect x="16" y="18" width="88" height="44" rx="22" pathLength="100" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeDasharray="15 85" className="event-loading-lap" />
            </g>
          </svg>
        </div>
        <div className="min-w-0">
          <p className="mb-2 text-[10px] font-bold uppercase tracking-[0.22em] text-primary sm:text-xs">SportPass India</p>
          <h1 className="text-xl font-bold tracking-tight sm:text-3xl">Your next starting line.</h1>
          <p className="mt-2 text-sm text-muted-foreground">Loading your event details…</p>
        </div>
      </div>
      <div aria-hidden="true" className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="overflow-hidden rounded-2xl border bg-card">
          <div className="event-loading-surface relative aspect-[2.4/1] overflow-hidden bg-muted/60 sm:aspect-[2.8/1]">
            <div className="absolute -right-10 -top-20 h-80 w-80 rotate-[-25deg] rounded-[100px] border-[24px] border-background/35 sm:h-[420px] sm:w-[420px]" />
            <div className="absolute bottom-5 left-5 h-6 w-24 rounded-full bg-background/60" />
          </div>
          <div className="space-y-5 p-5 sm:p-7">
            <div className="h-6 w-3/4 rounded bg-muted/70" />
            <div className="flex gap-4"><div className="h-4 w-28 rounded bg-muted/60" /><div className="h-4 w-36 rounded bg-muted/60" /></div>
            <div className="space-y-3 border-t pt-5"><div className="h-3 w-full rounded bg-muted/50" /><div className="h-3 w-5/6 rounded bg-muted/50" /></div>
          </div>
        </div>
        <div className="hidden rounded-2xl border bg-card p-6 lg:block">
          <div className="mb-7 h-5 w-36 rounded bg-muted/70" />
          {[0, 1].map((item) => <div key={item} className="mb-4 space-y-5 rounded-xl border p-4"><div className="h-4 w-3/4 rounded bg-muted/60" /><div className="h-3 w-1/2 rounded bg-muted/50" /><div className="ml-auto h-8 w-20 rounded-lg bg-muted/60" /></div>)}
          <div className="mt-7 h-11 rounded-lg bg-primary/10" />
        </div>
      </div>
    </div>
  );
}
