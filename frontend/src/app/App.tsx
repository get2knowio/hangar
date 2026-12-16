/* App shell + routes for the five screens (T022).
   In oidc mode the shell is gated behind a session: the /auth/info probe decides whether to
   render the login screen. In forward-auth/disabled mode the probe always reports
   authenticated, so behavior is unchanged. */

import { useEffect, useRef } from "react";
import { Route, Routes, useLocation } from "react-router-dom";
import { Catalog } from "../screens/Catalog";
import { Overview } from "../screens/Overview";
import { Providers } from "../screens/Providers";
import { RepoDetail } from "../screens/RepoDetail";
import { Scorecard } from "../screens/Scorecard";
import { Login } from "./Login";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";
import { ToastHost } from "./state";
import { AccessBanner } from "../components/AccessNotice";
import { DemoBanner } from "../components/DemoBanner";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { useAuthInfo } from "../lib/api";

const SCREEN_TITLES: Record<string, string> = {
  "/": "Fleet overview",
  "/scorecard": "Hygiene scorecard",
  "/catalog": "Catalog & policy",
  "/providers": "Providers & access",
};

function screenTitle(pathname: string): string {
  if (pathname.startsWith("/repos/")) return "Repository";
  return SCREEN_TITLES[pathname] ?? "Hangar";
}

/** Keyboard + screen-reader navigation (spec 014 FR-011): name the document after the screen,
    and move focus to the main region when the route changes (not on the first load), so a
    keyboard user lands on the new screen instead of the link they activated. A hash in the URL
    is left to the screen, which focuses the element it names. */
function useRouteFocus(main: React.RefObject<HTMLElement | null>) {
  const { pathname, hash } = useLocation();
  const first = useRef(true);
  useEffect(() => {
    document.title = `${screenTitle(pathname)} · Hangar`;
    if (first.current) {
      first.current = false;
      return;
    }
    if (!hash) main.current?.focus({ preventScroll: false });
  }, [pathname, hash, main]);
}

export function App() {
  const auth = useAuthInfo();
  const main = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  useRouteFocus(main);

  // Gate only when the backend says OIDC is active and there's no session yet. While the
  // probe is in flight, render nothing (avoids a flash of the shell or the login screen).
  if (auth.isLoading) return null;
  if (auth.data?.mode === "oidc" && !auth.data.authenticated) {
    return <Login loginUrl={auth.data.login_url} />;
  }

  return (
    <div className="hg-app" style={{ height: "100vh", display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <a
        href="#main"
        className="hg-skip"
        onClick={(e) => {
          e.preventDefault();
          main.current?.focus();
        }}
      >
        Skip to main content
      </a>
      <Topbar />
      <AccessBanner />
      <DemoBanner />
      <div className="hg-body" style={{ flex: 1, display: "flex", minHeight: 0 }}>
        <Sidebar />
        <main
          id="main"
          ref={main}
          tabIndex={-1}
          aria-label={screenTitle(pathname)}
          className="hg-main"
          style={{ flex: 1, overflow: "auto", minWidth: 0, outline: "none" }}
        >
          <ErrorBoundary>
            <Routes>
              <Route path="/" element={<Overview />} />
              <Route path="/scorecard" element={<Scorecard />} />
              <Route path="/catalog" element={<Catalog />} />
              <Route path="/providers" element={<Providers />} />
              <Route path="/repos/:connectionId/:id" element={<RepoDetail />} />
            </Routes>
          </ErrorBoundary>
        </main>
      </div>
      <ToastHost />
    </div>
  );
}
