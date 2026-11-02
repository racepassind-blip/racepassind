import { Component, type ErrorInfo, type ReactNode } from "react";

type Props = { children: ReactNode };
type State = { hasError: boolean };

/** Render a recoverable, non-sensitive error page instead of a blank SPA shell. */
export class AppErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false };

  static getDerivedStateFromError(): State {
    return { hasError: true };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo) {
    // Do not print the error or component stack: production browser consoles
    // are not an appropriate place for application details.
  }

  render() {
    if (!this.state.hasError) return this.props.children;

    return (
      <main className="flex min-h-screen items-center justify-center bg-muted px-6">
        <section className="max-w-md text-center">
          <p className="text-sm font-semibold uppercase tracking-[0.18em] text-muted-foreground">SportPass</p>
          <h1 className="mt-3 text-3xl font-bold">Something went wrong</h1>
          <p className="mt-3 text-muted-foreground">This page could not be loaded. Try again, or return to the home page.</p>
          <div className="mt-6 flex justify-center gap-3">
            <button type="button" className="rounded-md bg-primary px-4 py-2 text-primary-foreground" onClick={() => window.location.reload()}>
              Try again
            </button>
            <a className="rounded-md border px-4 py-2" href="/">
              Home
            </a>
          </div>
        </section>
      </main>
    );
  }
}
