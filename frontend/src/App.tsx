import { Navigate, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import {
  Bell,
  BookOpen,
  Boxes,
  ChevronDown,
  ClipboardCheck,
  ClipboardList,
  Equal,
  FileBarChart,
  FileText,
  FlaskConical,
  Gavel,
  GitCompare,
  GraduationCap,
  Inbox,
  KeyRound,
  LayoutDashboard,
  Library,
  LogOut,
  Menu,
  Scale,
  ScrollText,
  Search,
  Settings,
  Sparkles,
  UserRound,
  Users,
  Workflow,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  api,
  authApi,
  AuthUser,
  onUnauthorized,
  studentsApi,
  StudentCase,
  SystemStatus,
} from "./lib/api";
import Login from "./pages/Login";
import Register from "./pages/Register";
import FirstSetup from "./pages/FirstSetup";
import Account from "./pages/Account";
import UsersPage from "./pages/Users";
import GuestCheck from "./pages/GuestCheck";
import StudentHome from "./pages/StudentHome";
import StudentResult from "./pages/StudentResult";
import { ToastHost } from "./components/ui";
import Dashboard from "./pages/Dashboard";
import Students from "./pages/Students";
import Applications from "./pages/Applications";
import Records from "./pages/Records";
import Analysis from "./pages/Analysis";
import Outcomes from "./pages/Outcomes";
import Equivalence from "./pages/Equivalence";
import Competencies from "./pages/Competencies";
import Recovery from "./pages/Recovery";
import Report from "./pages/Report";
import Curriculum from "./pages/Curriculum";
import Policies from "./pages/Policies";
import EvaluationLab from "./pages/EvaluationLab";
import EquationVerification from "./pages/EquationVerification";
import Methodology from "./pages/Methodology";
import SettingsPage from "./pages/Settings";
import Syllabus from "./pages/Syllabus";
import FacultyWorkspace from "./pages/FacultyWorkspace";
import Decisions from "./pages/Decisions";
import UpdatesPage from "./pages/Updates";
import ProfilePage from "./pages/Profile";

/* ---------------------------------------------------------------------------
 * Navigation is grouped by the decision pipeline (design doc §6):
 * Cases & Decisions → Equivalence Analysis → Curriculum & Policy →
 * Recovery → System. Item labels never change — the demo driver and users
 * rely on them.
 * ------------------------------------------------------------------------- */
type NavItem = {
  to: string;
  label: string;
  studentLabel?: string;
  icon: typeof Inbox;
  end?: boolean;
  adminOnly?: boolean;
  facultyOnly?: boolean;
  studentOnly?: boolean;
};

const NAV_GROUPS: { key: string; label: string; items: NavItem[] }[] = [
  {
    key: "cases",
    label: "Cases & Decisions",
    items: [
      { to: "/", label: "Dashboard", studentLabel: "Home", icon: LayoutDashboard, end: true },
      {
        to: "/applications",
        label: "Applications",
        studentLabel: "My Application",
        icon: Inbox,
      },
      // Student IA: exactly four destinations (Home, My Application,
      // Updates, My Profile). Result/decision screens remain reachable
      // as deep links from these pages, not as primary navigation.
      { to: "/updates", label: "Updates", icon: Bell, studentOnly: true },
      { to: "/profile", label: "My Profile", icon: UserRound, studentOnly: true },
      {
        to: "/decisions",
        label: "Final Decisions",
        studentLabel: "My Decision",
        icon: Gavel,
      },
      { to: "/report", label: "Case Report", icon: FileText },
      {
        to: "/my-result",
        label: "Eligibility Review",
        studentLabel: "My Result",
        icon: GraduationCap,
      },
    ],
  },
  {
    key: "analysis",
    label: "Equivalence Analysis",
    items: [
      { to: "/analysis", label: "Credit Transfer Analysis", icon: Workflow },
      { to: "/outcomes", label: "Learning Outcomes", icon: BookOpen },
      { to: "/equivalence", label: "Academic Equivalence", icon: Equal },
      { to: "/competencies", label: "Competency Gaps", icon: Boxes },
      {
        to: "/equations",
        label: "Equation Verification",
        icon: FlaskConical,
        adminOnly: true,
      },
      {
        to: "/evaluation",
        label: "Research Evaluation",
        icon: FileBarChart,
        adminOnly: true,
      },
    ],
  },
  {
    key: "curriculum",
    label: "Curriculum & Policy",
    items: [
      { to: "/records", label: "Academic Records", icon: Library },
      { to: "/curriculum", label: "Curriculum Intelligence", icon: GitCompare },
      { to: "/syllabus", label: "Detailed Syllabus", icon: ScrollText },
      {
        to: "/policies",
        label: "Policy Management",
        icon: Scale,
        adminOnly: true,
      },
    ],
  },
  {
    key: "recovery",
    label: "Recovery",
    items: [
      { to: "/recovery", label: "Recovery Plans", icon: ClipboardCheck },
      {
        to: "/faculty-workspace",
        label: "Faculty Workspace",
        icon: ClipboardList,
        facultyOnly: true,
      },
    ],
  },
  {
    key: "system",
    label: "System",
    items: [
      { to: "/students", label: "Student Profiles", icon: Users, adminOnly: true },
      { to: "/users", label: "User Accounts", icon: Users, adminOnly: true },
      { to: "/account", label: "My Account", icon: KeyRound },
      { to: "/methodology", label: "Methodology", icon: Sparkles },
      { to: "/settings", label: "Settings", icon: Settings, adminOnly: true },
    ],
  },
];

export default function App() {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [setupRequired, setSetupRequired] = useState(false);
  const [booting, setBooting] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<StudentCase[]>([]);
  const [searchOpen, setSearchOpen] = useState(false);
  const searchRef = useRef<HTMLDivElement>(null);
  const location = useLocation();
  const navigate = useNavigate();

  // Session bootstrap: a valid cookie/Bearer session restores the user.
  useEffect(() => {
    Promise.allSettled([
      authApi.me().then(setUser),
      authApi
        .setupStatus()
        .then((s) => setSetupRequired(s.setup_required))
        .catch(() => setSetupRequired(false)),
    ]).finally(() => setBooting(false));
  }, []);

  // Temporary credentials (admin-issued resets/creates) must be changed
  // before any other screen is usable.
  useEffect(() => {
    if (user?.must_change_password && location.pathname !== "/account") {
      navigate("/account", { replace: true });
    }
  }, [user, location.pathname, navigate]);

  // Any API 401 (expired/revoked session) drops back to the sign-in screen.
  useEffect(() => {
    onUnauthorized(() => setUser(null));
    return () => onUnauthorized(null);
  }, []);

  useEffect(() => {
    api
      .get<SystemStatus>("/system/status")
      .then(setStatus)
      .catch(() => setStatus(null));
  }, []);

  // Route change closes the mobile drawer (predictable navigation).
  useEffect(() => {
    setDrawerOpen(false);
  }, [location.pathname]);

  // Global case search: debounced client filter over the server-scoped list.
  useEffect(() => {
    const q = query.trim().toLowerCase();
    if (q.length < 2) {
      setResults([]);
      return;
    }
    const t = setTimeout(() => {
      studentsApi
        .list(false)
        .then((cases) =>
          setResults(
            cases
              .filter(
                (c) =>
                  c.case_code.toLowerCase().includes(q) ||
                  c.name_or_alias.toLowerCase().includes(q),
              )
              .slice(0, 6),
          ),
        )
        .catch(() => setResults([]));
    }, 250);
    return () => clearTimeout(t);
  }, [query]);

  // Close the search dropdown on outside click.
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (searchRef.current && !searchRef.current.contains(e.target as Node)) {
        setSearchOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, []);

  const signOut = async () => {
    try {
      await authApi.logout();
    } catch {
      /* session may already be gone */
    }
    setUser(null);
  };

  if (booting) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-navy text-paper">
        <p className="text-sm text-paper/60">Loading…</p>
      </div>
    );
  }

  if (!user) {
    // Phase 6: a genuinely uninitialized install shows First-Time Setup
    // instead of login (server re-enforces eligibility on submit).
    if (setupRequired && location.pathname !== "/check") {
      return (
        <FirstSetup
          onLogin={(u) => {
            setSetupRequired(false);
            setUser(u);
            navigate("/", { replace: true });
          }}
        />
      );
    }
    // Public student entry points (no account): guest pre-check + signup.
    if (location.pathname === "/check") {
      return <GuestCheck />;
    }
    if (location.pathname === "/register") {
      return (
        <Register
          onLogin={(u) => {
            setUser(u);
            navigate("/", { replace: true });
          }}
        />
      );
    }
    return <Login onLogin={setUser} />;
  }

  // Students get exactly four primary destinations: Home, My Application,
  // Updates, My Profile. Result/decision/account routes stay reachable as
  // deep links from those pages; technical pages stay admin/faculty only.
  const STUDENT_ALLOWED = new Set(["/", "/applications", "/updates", "/profile", "/decisions", "/my-result", "/account"]);
  const STUDENT_NAV = new Set(["/", "/applications", "/updates", "/profile"]);
  const visible = (item: NavItem) =>
    user.role === "student"
      ? STUDENT_NAV.has(item.to)
      : !item.studentOnly && (!item.adminOnly || user.role === "admin");

  const label = (item: NavItem) =>
    user.role === "student" && item.studentLabel ? item.studentLabel : item.label;

  const activeGroup = NAV_GROUPS.find((g) =>
    g.items.some((i) => visible(i) && location.pathname === i.to),
  );

  const goCase = (c: StudentCase) => {
    setSearchOpen(false);
    setQuery("");
    navigate(`/applications?case_id=${c.id}`);
  };

  return (
    <div className="min-h-screen flex">
      {/* Mobile drawer overlay */}
      {drawerOpen && (
        <div
          className="fixed inset-0 bg-ink/40 z-30 lg:hidden"
          onClick={() => setDrawerOpen(false)}
          aria-hidden
        />
      )}

      {/* Sidebar — grouped, collapsible, becomes a drawer under lg (1024).
          Breakpoint must be lg, not md: at 768px the static 256px sidebar
          would leave only ~512px for md: layouts built for the full width. */}
      <aside
        className={`fixed lg:static inset-y-0 left-0 z-40 w-64 bg-navy text-paper flex flex-col shrink-0 transform transition-transform duration-200 ${
          drawerOpen ? "translate-x-0" : "-translate-x-full lg:translate-x-0"
        }`}
      >
        <div className="px-5 py-4 border-b border-white/10 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <GraduationCap className="w-5 h-5 text-violet-soft shrink-0" aria-hidden />
            <div className="min-w-0">
              <p className="font-display text-base leading-tight truncate">
                Academic Recovery
              </p>
              <p className="text-[10px] tracking-[0.14em] text-paper/50 uppercase">
                Credit transfer &amp; re-entry
              </p>
            </div>
          </div>
          <button
            onClick={() => setDrawerOpen(false)}
            className="lg:hidden p-1.5 rounded-sm text-paper/70 hover:bg-white/10"
            aria-label="Close navigation"
          >
            <X className="w-4 h-4" aria-hidden />
          </button>
        </div>

        <nav className="flex-1 overflow-y-auto py-2" aria-label="Main">
          {NAV_GROUPS.map((group) => {
            const items = group.items.filter(visible);
            if (items.length === 0) return null;
            const isActive = activeGroup?.key === group.key;
            const isCollapsed = collapsed[group.key] && !isActive;
            return (
              <div key={group.key} className="border-b border-white/5 last:border-b-0">
                <button
                  type="button"
                  onClick={() =>
                    setCollapsed((c) => ({ ...c, [group.key]: !c[group.key] }))
                  }
                  aria-expanded={!isCollapsed}
                  className="w-full flex items-center justify-between gap-2 px-5 py-2 text-[10px] font-semibold tracking-[0.14em] uppercase text-paper/40 hover:text-paper/70 transition-colors cursor-pointer"
                >
                  {group.label}
                  <ChevronDown
                    className={`w-3 h-3 transition-transform duration-200 ${
                      isCollapsed ? "-rotate-90" : ""
                    }`}
                    aria-hidden
                  />
                </button>
                {!isCollapsed &&
                  items.map((item) => (
                    <NavLink
                      key={item.to}
                      to={item.to}
                      end={item.end}
                      className={({ isActive }) =>
                        `flex items-center gap-3 pl-5 pr-4 py-2 min-h-[44px] text-[13px] transition-colors border-l-2 ${
                          isActive
                            ? "bg-wine/25 text-white border-violet-soft font-semibold"
                            : "text-paper/70 border-transparent hover:bg-white/5 hover:text-paper"
                        }`
                      }
                    >
                      <item.icon className="w-4 h-4 shrink-0 opacity-80" aria-hidden />
                      {label(item)}
                    </NavLink>
                  ))}
              </div>
            );
          })}
        </nav>

        {user.role !== "student" && (
          <div className="px-5 py-3 border-t border-white/10 text-[11px] text-paper/55 space-y-1.5">
            {status ? (
              <p className="truncate">
                Semantic mode: <span className="text-violet-soft mono">{status.semantic_method}</span>
              </p>
            ) : (
              <p className="text-paper/40">API status unavailable</p>
            )}
            <p className="text-paper/40">Decision support only — not credit approval.</p>
          </div>
        )}
      </aside>

      {/* Content column */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Top bar: menu trigger, case search, user */}
        <header className="sticky top-0 z-20 bg-white border-b border-rule px-4 md:px-6 py-2.5 flex items-center gap-3">
          <button
            onClick={() => setDrawerOpen(true)}
            className="lg:hidden p-2 -ml-2 rounded-sm text-ink-soft hover:bg-paper-deep"
            aria-label="Open navigation"
          >
            <Menu className="w-5 h-5" aria-hidden />
          </button>

          <div ref={searchRef} className="relative flex-1 max-w-md">
            <Search
              className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint pointer-events-none"
              aria-hidden
            />
            <input
              type="search"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setSearchOpen(true);
              }}
              onFocus={() => setSearchOpen(true)}
              placeholder="Search cases by code or name…"
              aria-label="Search cases"
              className="w-full border border-rule bg-paper rounded-sm pl-9 pr-3 py-2 text-sm text-ink placeholder:text-ink-faint hover:border-ink-faint transition-colors"
            />
            {searchOpen && query.trim().length >= 2 && (
              <div className="absolute top-full left-0 right-0 mt-1 bg-white border border-rule rounded-sm shadow-pop overflow-hidden z-30">
                {results.length === 0 ? (
                  <p className="px-3 py-3 text-sm text-ink-faint">No cases match “{query}”.</p>
                ) : (
                  results.map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => goCase(c)}
                      className="w-full text-left px-3 py-2.5 text-sm hover:bg-paper transition-colors cursor-pointer border-b border-rule last:border-b-0"
                    >
                      <span className="mono text-xs text-wine font-semibold">{c.case_code}</span>
                      <span className="text-ink"> — {c.name_or_alias}</span>
                    </button>
                  ))
                )}
              </div>
            )}
          </div>

          <div className="ml-auto flex items-center gap-3">
            <div className="flex items-center gap-2 pl-3 border-l border-rule">
              <span className="hidden sm:flex w-7 h-7 rounded-full bg-navy text-white text-[11px] font-bold items-center justify-center uppercase">
                {user.username.slice(0, 1)}
              </span>
              <div className="leading-tight">
                <p className="text-[13px] font-semibold text-ink">{user.username}</p>
                <p className="hidden sm:block text-[10px] uppercase tracking-[0.12em] text-wine font-semibold">
                  {user.role}
                </p>
              </div>
            </div>
            <button
              onClick={signOut}
              title="Sign out"
              className="p-2 rounded-sm text-ink-faint hover:bg-paper-deep hover:text-ink transition-colors"
            >
              <LogOut className="w-4 h-4" aria-hidden />
              <span className="sr-only">Sign out</span>
            </button>
          </div>
        </header>

        {user.role !== "student" && (
          <div className="bg-navy/5 border-b border-rule px-4 md:px-6 py-2.5 text-xs text-ink-soft flex flex-wrap gap-x-6 gap-y-1">
            <span className="font-semibold text-wine">Research prototype</span>
            <span>
              Brainware University curriculum (2023–2026) imported from official PDFs —
              illustrative fixtures are removed and flagged per record.
            </span>
          </div>
        )}

        <main className="flex-1">
          <div className="p-6 md:p-8 max-w-7xl page-enter">
            {user.role === "student" && !STUDENT_ALLOWED.has(location.pathname) ? (
              <Navigate to="/" replace />
            ) : (
            <Routes>
              <Route
                path="/"
                element={user.role === "student" ? <StudentHome user={user} /> : <Dashboard />}
              />
              <Route path="/my-result" element={<StudentResult user={user} />} />
              <Route path="/updates" element={<UpdatesPage user={user} />} />
              <Route path="/profile" element={<ProfilePage user={user} />} />
              <Route path="/applications" element={<Applications user={user} />} />
              <Route path="/students" element={<Students />} />
              <Route path="/records" element={<Records user={user} />} />
              <Route path="/analysis" element={<Analysis />} />
              <Route
                path="/faculty-workspace"
                element={<FacultyWorkspace user={user} />}
              />
              <Route path="/outcomes" element={<Outcomes />} />
              <Route path="/equivalence" element={<Equivalence />} />
              <Route path="/competencies" element={<Competencies />} />
              <Route path="/recovery" element={<Recovery user={user} />} />
              <Route path="/decisions" element={<Decisions user={user} />} />
              <Route path="/report" element={<Report />} />
              <Route path="/curriculum" element={<Curriculum user={user} />} />
              <Route path="/syllabus" element={<Syllabus />} />
              <Route path="/policies" element={<Policies />} />
              <Route path="/evaluation" element={<EvaluationLab />} />
              <Route path="/equations" element={<EquationVerification />} />
              <Route path="/methodology" element={<Methodology />} />
              <Route path="/settings" element={<SettingsPage />} />
              <Route path="/account" element={<Account user={user} />} />
              <Route path="/users" element={<UsersPage />} />
            </Routes>
            )}
          </div>
        </main>
      </div>
      <ToastHost />
    </div>
  );
}
