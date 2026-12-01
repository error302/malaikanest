import { Component, ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, Analytics, Category, Product } from "./api";
import { Login } from "./Login";
import { Dashboard } from "./Dashboard";
import { Products } from "./Products";
import { Payments } from "./Payments";
import { Orders } from "./Orders";
import { Categories } from "./Categories";
import { StorefrontSettings } from "./StorefrontSettings";

const views = { dashboard: "Overview", orders: "Orders", payments: "Payments", products: "Products", categories: "Categories", settings: "Shop settings", "products/new": "Add a product" };
type View = keyof typeof views;
function currentView(): View {
  const hash = location.hash.slice(1);
  return Object.prototype.hasOwnProperty.call(views, hash) ? hash as View : "dashboard";
}
class PageBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed ? <div className="error" role="alert">This page could not be displayed. <button className="btn ghost" onClick={() => location.reload()}>Reload manager</button></div> : this.props.children;
  }
}
export function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [sessionError, setSessionError] = useState("");
  const [view, setView] = useState<View>(currentView);
  const [menu, setMenu] = useState(false);
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem("manager_sidebar_collapsed") === "true"; }
    catch { return false; }
  });
  const [offline, setOffline] = useState(!navigator.onLine);
  const [signingOut, setSigningOut] = useState(false);
  const main = useRef<HTMLElement>(null);
  const current = useRef(view);
  const checkSession = useCallback(() => {
    setSessionError("");
    api.session().then(() => setAuthed(true)).catch((error) => {
      if (error instanceof ApiError && [401, 403].includes(error.status)) setAuthed(false);
      else setSessionError(error.message || "Cannot connect to the store. Please retry.");
    });
  }, []);
  useEffect(checkSession, [checkSession]);
  useEffect(() => {
    const network = () => setOffline(!navigator.onLine);
    const navigate = () => {
      if (location.hash && !Object.prototype.hasOwnProperty.call(views, location.hash.slice(1))) return;
      if (!window.dispatchEvent(new Event("manager:before-navigate", { cancelable: true }))) {
        history.replaceState(null, "", `#${current.current}`); return;
      }
      current.current = currentView(); setView(current.current); setMenu(false); main.current?.focus();
    };
    window.addEventListener("online", network);
    window.addEventListener("offline", network);
    window.addEventListener("hashchange", navigate);
    return () => { window.removeEventListener("online", network); window.removeEventListener("offline", network); window.removeEventListener("hashchange", navigate); };
  }, []);
  useEffect(() => { document.title = `${views[view]} - Malaika Nest`; }, [view]);
  useEffect(() => {
    try { localStorage.setItem("manager_sidebar_collapsed", String(collapsed)); } catch { /* ignore */ }
  }, [collapsed]);
  async function logout() {
    if (signingOut || !window.dispatchEvent(new Event("manager:before-navigate", { cancelable: true }))) return;
    setSigningOut(true);
    try { await api.logout(); setAuthed(false); setMenu(false); }
    catch (error) { setSessionError(error instanceof Error ? error.message : "Sign out failed. Please retry."); }
    finally { setSigningOut(false); }
  }
  if (authed === null) return <main className="login-wrap">{sessionError ? <div className="error" role="alert">{sessionError} <button className="btn" onClick={checkSession}>Retry connection</button></div> : <p role="status">Connecting to your store…</p>}</main>;
  if (!authed) return <Login onDone={() => { setAuthed(true); setSessionError(""); }} />;
  return <>
    <a className="skip-link" href="#manager-content">Skip to content</a>
    <div className="shell">
      <aside className={`side ${collapsed ? "side-collapsed" : ""}`}>
        <div className="brand">
          <img src="/static/nest-home/original-malaika-logo.webp" alt="" width={42} height={48} />
          {!collapsed && <div>Malaika Nest<small>Store manager</small></div>}
        </div>
        <button className="sidebar-toggle" onClick={() => setCollapsed(!collapsed)} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d={collapsed ? "M9 18l6-6-6-6" : "M15 18l-6-6 6-6"}/></svg>
        </button>
        <button className="menu-toggle" aria-expanded={menu} aria-controls="manager-navigation" onClick={() => setMenu(!menu)}>{menu ? "Close menu" : "Menu"}</button>
        <nav id="manager-navigation" aria-label="Store management" className={menu ? "manager-navigation open" : "manager-navigation"}>
          {Object.entries(views).filter(([key]) => key !== "products/new").map(([key, label]) => (
            <a key={key} href={`#${key}`} aria-current={view === key || (key === "products" && view === "products/new") ? "page" : undefined} onClick={() => setMenu(false)}>
              <svg className="nav-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                {key === "dashboard" && <><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></>}
                {key === "orders" && <><path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="9" y="3" width="6" height="4" rx="1"/><path d="M9 12h6M9 16h4"/></>}
                {key === "payments" && <><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20"/><path d="M6 15h4M14 15h.01"/></>}
                {key === "products" && <><path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><circle cx="7" cy="7" r="1.5"/></>}
                {key === "categories" && <><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></>}
                {key === "settings" && <><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></>}
              </svg>
              <span className="nav-label">{label}</span>
            </a>
          ))}
          <a href="/manage/security/" target="_blank" rel="noopener noreferrer">Security</a>
          <a href="/" target="_blank" rel="noopener noreferrer">View shop →</a>
          <button className="logout" disabled={signingOut} onClick={logout}>{signingOut ? "Signing out…" : "Sign out"}</button>
        </nav>
      </aside>
      <div className="shell-main">
      <div className="topbar">
        <div className="topbar-left">
          <button className="mobile-menu-toggle" onClick={() => setMenu(!menu)} aria-label="Toggle navigation">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></svg>
          </button>
          <nav className="breadcrumbs" aria-label="Breadcrumb">
            <a href="#dashboard">Overview</a>
            <span>/</span>
            <span>{views[view]}</span>
          </nav>
        </div>
        <div className="topbar-right">
          <span className="topbar-user">Store Manager</span>
        </div>
      </div>
      <main ref={main} id="manager-content" className="main" tabIndex={-1}>
        {offline && <p className="error" role="status">You are offline. Reconnect before saving. Unsaved fields stay on this page.</p>}
        {sessionError && <div className="error" role="alert">{sessionError}</div>}
        <PageBoundary key={view}>
          {view === "dashboard" && <Dashboard />}
          {view === "orders" && <Orders />}
          {view === "payments" && <Payments />}
          {(view === "products" || view === "products/new") && <Products startNew={view === "products/new"} />}
          {view === "categories" && <Categories />}
          {view === "settings" && <StorefrontSettings />}
        </PageBoundary>
      </main>
      </div>
    </div>
  </>;
}
export type { Analytics, Category, Product };
export { api, ApiError };
