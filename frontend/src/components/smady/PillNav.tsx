import { useState, useEffect, useRef } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { motion, AnimatePresence } from "framer-motion";
import { Mail, Bell, ChevronDown, Menu, X, Calendar, FileText } from "lucide-react";
import { cn, slug } from "@/lib/utils";
import { useAuth } from "@/context/AuthContext";
import { useAppData } from "@/context/AppDataContext";
import { Logo } from "./Logo";
import { AvatarInitial } from "./AvatarStack";

const appNavItems = [
  { label: "Dashboard", path: "/dashboard" },
  { label: "ICP Engine", path: "/icp" },
  { label: "Leads", path: "/leads" },
  { label: "Outreach", path: "/outreach" },
  { label: "Meetings", path: "/meetings" },
  { label: "Proposals", path: "/proposals" },
  { label: "Reports", path: "/reports" },
  { label: "Billing", path: "/billing" },
];

export function AppPillNav() {
  // Frosted glass dropdown nav - cache bust
  const location = useLocation();
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const { meetings = [], proposals = [], reviewQueue = [] } = useAppData();
  const [profileOpen, setProfileOpen] = useState(false);
  const [mailOpen, setMailOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [scrolled, setScrolled] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const upcomingMeetings = meetings.filter(m => new Date(m.meeting_date) > new Date());
  const pendingProposals = reviewQueue.filter(p => p.final_status === "Needs Review" || p.final_status === "needs_review");

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 40);
    window.addEventListener("scroll", onScroll);
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setMailOpen(false);
        setNotificationsOpen(false);
        setProfileOpen(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  return (
    <div className="sticky top-4 z-40 mx-auto max-w-7xl px-4" ref={containerRef}>
      <motion.header
        className={cn(
          "flex items-center justify-between rounded-full border border-border bg-surface px-5 shadow-nav transition-all",
          scrolled ? "py-2" : "py-3"
        )}
        data-testid="app-pill-nav"
      >
        <Link to="/dashboard" className="flex items-center gap-2 pl-2">
          <Logo />
        </Link>
        <nav className="hidden items-center gap-1 lg:flex">
          {appNavItems.map((item) => {
            const active = location.pathname === item.path;
            return (
              <Link
                key={item.path}
                to={item.path}
                data-testid={`nav-link-${slug(item.label)}`}
                className={cn(
                  "rounded-full px-4 py-2 text-sm font-medium transition-all duration-300",
                  active
                    ? "bg-primary-500/10 text-primary-700 font-semibold"
                    : "text-body hover:text-ink hover:bg-secondary"
                )}
              >
                {item.label}
              </Link>
            );
          })}
        </nav>
        <div className="flex items-center gap-2 pr-1">
          <div className="relative">
            <button onClick={() => { setMailOpen(!mailOpen); setProfileOpen(false); setNotificationsOpen(false); }} className="relative rounded-full p-2 text-body hover:bg-secondary transition-colors" data-testid="nav-mail-icon">
              <Mail className="h-5 w-5" strokeWidth={1.5} />
              {pendingProposals.length > 0 && (
                <span className="absolute -right-0.5 -top-0.5 flex h-4 w-4 items-center justify-center rounded-full bg-primary-500 text-[10px] font-semibold text-white">{pendingProposals.length}</span>
              )}
            </button>
            <AnimatePresence>
              {mailOpen && (
                <motion.div
                  initial={{ opacity: 0, y: -8 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -8 }}
                  className="absolute right-0 top-12 w-80 max-h-96 rounded-2xl border border-border bg-popover shadow-nav p-2 overflow-y-auto"
                  data-testid="nav-mail-dropdown"
                >
                  <div className="px-3 py-2 text-xs font-semibold text-muted uppercase tracking-wider">Pending Proposals ({pendingProposals.length})</div>
                  {pendingProposals.length > 0 ? (
                    pendingProposals.map(p => (
                      <div key={p.id} className="flex items-start gap-2 rounded-lg px-3 py-2 hover:bg-secondary transition-colors text-sm">
                        <FileText className="h-4 w-4 text-primary-500 mt-0.5 flex-shrink-0" />
                        <div className="flex-1 min-w-0">
                          <p className="font-medium text-ink truncate">{p.lead_name || "Proposal"}</p>
                          <p className="text-xs text-muted truncate">{p.lead_email}</p>
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="px-3 py-4 text-center text-sm text-muted">No pending proposals</div>
                  )}
                  <Link to="/proposals" onClick={() => setMailOpen(false)} className="block w-full rounded-lg px-3 py-2 text-left text-sm text-primary-500 hover:bg-secondary transition-colors font-medium mt-2 border-t border-border">
                    View All Proposals
                  </Link>
                </motion.div>
              )}
            </AnimatePresence>
          </div>
          <div className="relative">
            <button onClick={() => { setNotificationsOpen(!notificationsOpen); setProfileOpen(false); setMailOpen(false); }} className="relative rounded-full p-2 text-body hover:bg-secondary transition-colors" data-testid="nav-bell-icon">
              <Bell className="h-5 w-5" strokeWidth={1.5} />
              {upcomingMeetings.length > 0 && (
                <span className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-primary-500" />
              )}
            </button>
            <AnimatePresence>
              {notificationsOpen && (
                <motion.div
                  initial={{ opacity: 0, y: -8 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -8 }}
                  className="absolute right-0 top-12 w-80 max-h-96 rounded-2xl border border-border bg-popover shadow-nav p-2 overflow-y-auto"
                  data-testid="nav-notifications-dropdown"
                >
                  <div className="px-3 py-2 text-xs font-semibold text-muted uppercase tracking-wider">Upcoming Meetings ({upcomingMeetings.length})</div>
                  {upcomingMeetings.length > 0 ? (
                    upcomingMeetings.map(m => (
                      <div key={m.id} className="flex items-start gap-2 rounded-lg px-3 py-2 hover:bg-secondary transition-colors text-sm">
                        <Calendar className="h-4 w-4 text-primary-500 mt-0.5 flex-shrink-0" />
                        <div className="flex-1 min-w-0">
                          <p className="font-medium text-ink truncate">{m.lead_name}</p>
                          <p className="text-xs text-muted truncate">{new Date(m.meeting_date).toLocaleString()}</p>
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="px-3 py-4 text-center text-sm text-muted">No upcoming meetings</div>
                  )}
                  <Link to="/meetings" onClick={() => setNotificationsOpen(false)} className="block w-full rounded-lg px-3 py-2 text-left text-sm text-primary-500 hover:bg-secondary transition-colors font-medium mt-2 border-t border-border">
                    View All Meetings
                  </Link>
                </motion.div>
              )}
            </AnimatePresence>
          </div>
          <div className="hidden h-6 w-px bg-border/30 sm:block" />
          <div className="relative">
            <button aria-expanded={profileOpen} onClick={() => { setProfileOpen((o) => !o); setMailOpen(false); setNotificationsOpen(false); }} data-testid="nav-profile-dropdown-toggle" className="flex items-center gap-2 rounded-full py-1 pl-1 pr-2 hover:bg-secondary transition-colors">
              <AvatarInitial name={user?.name || "Alex Morgan"} size={32} />
              <span className="hidden text-sm font-medium text-ink sm:inline">{user?.name || "Alex Morgan"}</span>
              <ChevronDown className="h-4 w-4 text-muted" strokeWidth={1.5} />
            </button>
            <AnimatePresence>
              {profileOpen && (
                <motion.div
                  initial={{ opacity: 0, y: -8 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -8 }}
                  className="absolute right-0 top-12 w-44 rounded-2xl border border-border bg-popover shadow-nav p-2"
                  data-testid="nav-profile-dropdown-menu"
                >
                  <Link to="/profile" onClick={() => setProfileOpen(false)} className="block w-full rounded-lg px-3 py-2 text-left text-sm text-ink hover:bg-secondary transition-colors" data-testid="nav-profile-link">Profile</Link>
                  <button onClick={logout} data-testid="nav-logout-button" className="block w-full rounded-lg px-3 py-2 text-left text-sm text-danger hover:bg-secondary transition-colors">
                    Logout
                  </button>
                </motion.div>
              )}
            </AnimatePresence>
          </div>
          <button className="rounded-full p-2 text-ink hover:bg-secondary transition-colors lg:hidden" onClick={() => setMobileOpen((o) => !o)} data-testid="app-mobile-menu-toggle">
            {mobileOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
          </button>
        </div>
      </motion.header>
      <AnimatePresence>
        {mobileOpen && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            className="mt-2 overflow-hidden rounded-2xl border border-border bg-popover shadow-nav p-3 lg:hidden"
          >
            {appNavItems.map((item) => (
              <Link
                key={item.path}
                to={item.path}
                onClick={() => { setMobileOpen(false); setMailOpen(false); setNotificationsOpen(false); }}
                data-testid={`mobile-nav-link-${slug(item.label)}`}
                className={cn(
                  "block rounded-lg px-3 py-2 text-sm font-medium transition-all duration-300",
                  location.pathname === item.path
                    ? "bg-primary-500/10 text-primary-700 font-semibold"
                    : "text-body hover:text-ink"
                )}
              >
                {item.label}
              </Link>
            ))}
            <div className="my-2 border-t border-border" />
            <Link
              to="/what-we-offer"
              onClick={() => setMobileOpen(false)}
              data-testid="mobile-nav-link-what-we-offer"
              className="flex min-h-11 items-center rounded-lg px-3 py-2 text-sm font-medium text-body transition-colors hover:bg-secondary hover:text-ink"
            >
              What We Offer
            </Link>
            <Link
              to="/pricing"
              onClick={() => setMobileOpen(false)}
              data-testid="mobile-nav-link-pricing"
              className="flex min-h-11 items-center rounded-lg px-3 py-2 text-sm font-medium text-body transition-colors hover:bg-secondary hover:text-ink"
            >
              Pricing
            </Link>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
