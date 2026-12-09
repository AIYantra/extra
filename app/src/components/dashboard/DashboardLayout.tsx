import { Component, useState, useEffect, useRef, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle, Play, ShieldAlert, Check, X } from "lucide-react";
import { DashboardSidebar } from "./DashboardSidebar";
import { DashboardTopBar } from "./DashboardTopBar";
import { ReferenceDashboardView } from "./ReferenceDashboardView";
import { McpToolsView } from "./McpToolsView";
import { KuzuGraphSimulatorView } from "./KuzuGraphSimulatorView";
import { TaskSessionsView } from "./TaskSessionsView";
import { IntegrationsView } from "./IntegrationsView";
import { ReportsAndDoctorView } from "./ReportsAndDoctorView";
import { SettingsView } from "./SettingsView";
import { LivePilotGlass } from "./LivePilotGlass";
import { LineageVaultCard } from "./LineageVaultCard";
import { ProfileView } from "./ProfileView";
import { AboutView } from "./AboutView";
import { CommandPaletteModal } from "../CommandPaletteModal";
import { PanicSafetyModal } from "./PanicSafetyModal";
import { toast } from "sonner";
import { useEngineStore } from "../../store/useEngineStore";
import { soundEngine } from "../../utils/sound";
import { extraDataService, type CockpitPendingApproval } from "../../services/extraDataService";

class TabErrorBoundary extends Component<
  { tabKey: string; onRetry: () => void; children: ReactNode },
  { hasError: boolean; message: string }
> {
  constructor(props: { tabKey: string; onRetry: () => void; children: ReactNode }) {
    super(props);
    this.state = { hasError: false, message: "" };
  }
  static getDerivedStateFromError(error: Error) {
    return { hasError: true, message: error?.message || "Unexpected rendering error" };
  }
  componentDidUpdate(prevProps: { tabKey: string }) {
    if (prevProps.tabKey !== this.props.tabKey && this.state.hasError) {
      this.setState({ hasError: false, message: "" });
    }
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("[Cockpit] Tab view error:", error, info.componentStack);
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="rounded-xl border border-[#fecaca] bg-white p-6 text-center space-y-3 shadow-2xs">
          <div className="inline-flex items-center justify-center size-10 rounded-full bg-[#fef2f2] text-[#d93025]">
            <AlertTriangle className="size-5" />
          </div>
          <h3 className="text-sm font-semibold text-[#1a1a1c]">This panel ran into a display error</h3>
          <p className="text-xs text-[#525866] font-mono break-all">{this.state.message}</p>
          <button
            type="button"
            onClick={() => {
              this.setState({ hasError: false, message: "" });
              this.props.onRetry();
            }}
            className="px-3.5 py-1.5 rounded-lg bg-[#1677ff] hover:bg-[#0958d9] text-white text-xs font-medium cursor-pointer"
          >
            Return to Overview
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

export function DashboardLayout() {
  const [currentTab, setCurrentTab] = useState<string>("overview");
  const [collapsed, setCollapsed] = useState<boolean>(
    () => (typeof window !== "undefined" ? window.innerWidth < 768 : false)
  );
  const [isCommandOpen, setIsCommandOpen] = useState<boolean>(false);
  const [isPanicModalOpen, setIsPanicModalOpen] = useState<boolean>(false);
  const [pendingApprovals, setPendingApprovals] = useState<CockpitPendingApproval[]>([]);
  const [resolvingApprovalIds, setResolvingApprovalIds] = useState<Set<string>>(() => new Set());
  const [nowEpochSec, setNowEpochSec] = useState<number>(() => Math.floor(Date.now() / 1000));
  const pollSeqRef = useRef(0);
  const pollInFlightRef = useRef(false);
  const resolvedIdsRef = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onResize = () => {
      if (window.innerWidth < 768) {
        setCollapsed(true);
      }
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const isPanicActive = useEngineStore((state) => state.isPanicActive);
  const panicStop = useEngineStore((state) => state.panicStop);
  const resumePilot = useEngineStore((state) => state.resumePilot);

  useEffect(() => {
    let active = true;
    const pollApprovals = async () => {
      if (pollInFlightRef.current) return;
      pollInFlightRef.current = true;
      const reqSeq = ++pollSeqRef.current;
      try {
        const list = await extraDataService.fetchPendingApprovals();
        if (!active || reqSeq < pollSeqRef.current) return;
        const nowMs = Date.now();
        for (const [id, exp] of resolvedIdsRef.current.entries()) {
          if (exp <= nowMs) resolvedIdsRef.current.delete(id);
        }
        const filtered = list.filter((item) => !resolvedIdsRef.current.has(item.approval_id));
        setPendingApprovals(filtered);
        setNowEpochSec(Math.floor(nowMs / 1000));
      } catch {} finally {
        pollInFlightRef.current = false;
      }
    };
    void pollApprovals();
    const timer = setInterval(() => void pollApprovals(), 2500);
    return () => {
      active = false;
      pollInFlightRef.current = false;
      clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (pendingApprovals.length === 0) return;
    const tick = () => setNowEpochSec(Math.floor(Date.now() / 1000));
    const initTimer = window.setTimeout(tick, 0);
    const id = window.setInterval(tick, 1000);
    return () => {
      window.clearTimeout(initTimer);
      window.clearInterval(id);
    };
  }, [pendingApprovals.length]);

  const handleResolveBannerApproval = async (
    approvalId: string,
    decision: "approved" | "denied" | "solved"
  ) => {
    setResolvingApprovalIds((prev) => new Set(prev).add(approvalId));
    try {
      const res = await extraDataService.resolvePendingApproval(approvalId, decision);
      if (res.success) {
        resolvedIdsRef.current.set(approvalId, Date.now() + 20_000);
        pollSeqRef.current += 1;
        soundEngine.playSuccessChime();
        setPendingApprovals((prev) => prev.filter((item) => item.approval_id !== approvalId));
        toast.success(`Action ${decision}`);
      } else {
        toast.error(res.error || "Could not resolve approval");
      }
    } finally {
      setResolvingApprovalIds((prev) => {
        const next = new Set(prev);
        next.delete(approvalId);
        return next;
      });
    }
  };

  // Initialize Tauri IPC event listener on mount with StrictMode unmount guard
  useEffect(() => {
    let cancelled = false;
    let unlistenFn: (() => void) | undefined;
    useEngineStore.getState().init().then((fn) => {
      if (cancelled) {
        fn?.();
        return;
      }
      unlistenFn = fn;
    });

    return () => {
      cancelled = true;
      unlistenFn?.();
    };
  }, []);

  // Global keyboard shortcuts:
  // 1. Ctrl+K / Cmd+K to open Command Palette
  // 2. Ctrl+Alt+Esc for Emergency Hardware Panic Stop
  // 3. 1-9 Numeric Navigation (when not typing in inputs)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // 1a. Ctrl+Alt+Esc Emergency Hardware Panic Stop Hook
      if (e.ctrlKey && e.altKey && (e.key === "Escape" || e.code === "Escape")) {
        e.preventDefault();
        soundEngine.playPanicAlert();
        toast.error("Emergency Hardware Panic Stop Active — Actuators Severed", { duration: 5000 });
        panicStop();
        return;
      }

      // 1b. Contextual Escape Key: If mission is executing, immediate 1-key abort
      if ((e.key === "Escape" || e.code === "Escape") && !e.ctrlKey && !e.altKey && !e.metaKey) {
        const state = useEngineStore.getState();
        if (state.isExecuting) {
          e.preventDefault();
          soundEngine.playPanicAlert();
          toast.error("Mission Aborted via Escape — Actuators Severed", { duration: 4000 });
          panicStop();
          return;
        }
      }

      // Ctrl+K / Cmd+K Command Palette Hook
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        soundEngine.playTick();
        setIsCommandOpen((prev) => !prev);
        return;
      }

      // 1-9 Numeric Navigation Keys (when not typing inside inputs)
      const target = e.target as HTMLElement;
      const isInput =
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.isContentEditable);

      if (!isInput && !e.ctrlKey && !e.metaKey && !e.altKey && !isCommandOpen) {
        const tabMap: Record<string, string> = {
          "1": "overview",
          "2": "tools",
          "3": "memory",
          "4": "sessions",
          "5": "integrations",
          "6": "settings",
        };
        if (tabMap[e.key]) {
          e.preventDefault();
          setCurrentTab(tabMap[e.key]);
          soundEngine.playTick();
        }
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [panicStop, isCommandOpen]);

  const renderActiveView = () => {
    switch (currentTab) {
      case "tools":
      case "skills":
        return <McpToolsView />;
      case "memory":
      case "kuzu":
      case "graph":
        return <KuzuGraphSimulatorView />;
      case "sessions":
      case "history":
      case "automations":
        return <TaskSessionsView />;
      case "integrations":
      case "apps":
      case "connectors":
      case "plugins":
        return <IntegrationsView onNavigateTab={setCurrentTab} />;
      case "keys":
        return <SettingsView onNavigateTab={setCurrentTab} />;
      case "telemetry":
        return <ReportsAndDoctorView />;
      case "settings":
        return <SettingsView onNavigateTab={setCurrentTab} />;
      case "pilot":
        return <LivePilotGlass />;
      case "lineage":
        return <LineageVaultCard />;
      case "profile":
        return <ProfileView />;
      case "about":
        return <AboutView defaultTab="about" />;
      case "updates":
        return <AboutView defaultTab="updates" />;
      case "overview":
      default:
        return <ReferenceDashboardView onNavigateTab={setCurrentTab} />;
    }
  };

  return (
    <div className="fixed inset-0 h-screen w-screen max-h-screen max-w-screen overflow-hidden bg-station-canvas text-station-text-primary flex flex-row font-sans antialiased selection:bg-primary/20 selection:text-station-text-primary transition-colors duration-150">
      {/* App Sidebar */}
      <DashboardSidebar
        currentTab={currentTab}
        onSelectTab={setCurrentTab}
        collapsed={collapsed}
        onToggleCollapsed={() => setCollapsed(!collapsed)}
      />

      {/* Main Content Area */}
      <div className="flex-1 h-full flex flex-col min-w-0 overflow-hidden bg-station-canvas transition-colors duration-150">
        {/* Emergency Pause Active Banner (Unslopped & Crafted) */}
        {isPanicActive && (
          <div className="shrink-0 bg-[#fffbf0] dark:bg-[#1a1714] border-b border-[#f3d99e] dark:border-[#382b1d] px-4 sm:px-6 py-2.5 flex items-center justify-between gap-3 text-xs z-40 transition-colors duration-150 shadow-2xs">
            <div className="flex items-center gap-2.5 min-w-0">
              <span className="p-1 rounded-md bg-[#fef3c7] dark:bg-amber-950/60 text-[#b45309] dark:text-amber-400 border border-[#fde68a] dark:border-amber-800/40 shrink-0">
                <AlertTriangle className="w-3.5 h-3.5" />
              </span>
              <div className="min-w-0 flex items-center gap-1.5">
                <span className="font-semibold text-[#78350f] dark:text-amber-100 tracking-tight">
                  Extra is paused
                </span>
                <kbd className="inline-flex items-center px-1.5 py-0.5 rounded border border-[#f5d99b] dark:border-amber-800/60 bg-white dark:bg-zinc-800 text-[10px] font-mono text-[#b45309] dark:text-amber-300 shadow-2xs">
                  Esc
                </kbd>
                <span className="text-[#92400e]/80 dark:text-amber-300/70 hidden md:inline font-normal ml-1">
                  — All desktop actions are paused. You are in sovereign control.
                </span>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => setIsPanicModalOpen(true)}
                className="h-7 px-2.5 text-xs font-medium text-[#78350f] dark:text-amber-200 bg-white/80 dark:bg-zinc-900/80 hover:bg-white dark:hover:bg-zinc-800 border border-[#f5d99b] dark:border-amber-800/50 rounded-md transition-colors duration-150 cursor-pointer shadow-2xs"
              >
                Inspect State
              </button>
              <button
                type="button"
                onClick={() => {
                  soundEngine.playSuccessChime();
                  resumePilot();
                }}
                className="h-7 px-3 text-xs font-medium bg-[#0e8345] hover:bg-[#0b6b37] text-white rounded-md transition-colors duration-150 flex items-center gap-1.5 cursor-pointer shadow-2xs"
              >
                <Play className="w-3 h-3 fill-current" />
                <span>Resume</span>
              </button>
            </div>
          </div>
        )}

        {/* P3.2 Live Action Approval / CAPTCHA Handoff Banner */}
        {pendingApprovals.length > 0 && (() => {
          const top = pendingApprovals[0];
          const isHandoff = top.kind.includes("handoff") || top.kind.includes("secret");
          const secsLeft = Math.max(0, Math.round(top.expires_at - nowEpochSec));
          const busy = resolvingApprovalIds.has(top.approval_id);
          return (
            <div className="shrink-0 bg-[#eff6ff] border-b border-[#bfdbfe] px-4 sm:px-6 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs z-30">
              <div className="flex items-center gap-2.5 min-w-0">
                <span className="p-1 rounded-md bg-white text-[#1677ff] border border-[#bfdbfe] shrink-0">
                  <ShieldAlert className="w-3.5 h-3.5" />
                </span>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-semibold text-[#0a0d14] tracking-tight">
                      Approval Required
                    </span>
                    <span className="px-1.5 py-0.5 rounded bg-white border border-[#bfdbfe] font-mono text-[10px] text-[#1677ff] uppercase">
                      {top.risk_level}
                    </span>
                    {top.tool_name && (
                      <span className="font-mono text-[11px] text-[#525866]">
                        {top.tool_name}
                      </span>
                    )}
                    <span className="font-mono text-[11px] text-[#868c98] tabular-nums">
                      {secsLeft}s
                    </span>
                    {pendingApprovals.length > 1 && (
                      <span className="font-mono text-[10px] text-[#525866] tabular-nums">
                        +{pendingApprovals.length - 1} queued
                      </span>
                    )}
                  </div>
                  <p className="text-[11px] text-[#525866] truncate max-w-2xl">
                    {top.reason}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void handleResolveBannerApproval(top.approval_id, isHandoff ? "solved" : "approved")
                  }
                  className="h-7 px-3 rounded-md bg-[#1677ff] hover:bg-[#0958d9] text-white text-xs font-medium flex items-center gap-1 cursor-pointer transition-colors duration-150 disabled:opacity-50"
                >
                  <Check className="w-3.5 h-3.5" />
                  <span>{isHandoff ? "Solved — Resume" : "Approve"}</span>
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleResolveBannerApproval(top.approval_id, "denied")}
                  className="h-7 px-2.5 rounded-md bg-white hover:bg-[#f8f9fb] text-[#1a1a1c] border border-[#dfe4eb] text-xs font-medium flex items-center gap-1 cursor-pointer transition-colors duration-150 disabled:opacity-50"
                >
                  <X className="w-3.5 h-3.5" />
                  <span>Deny</span>
                </button>
              </div>
            </div>
          );
        })()}

        <div className="shrink-0 z-20">
          <DashboardTopBar
            currentTab={currentTab}
            onOpenCommandPalette={() => setIsCommandOpen(true)}
            onNavigateTab={setCurrentTab}
          />
        </div>

        <main className="flex-1 min-h-0 overflow-y-auto w-full">
          <div className="p-4 sm:p-6 lg:p-8 max-w-[1380px] w-full mx-auto">
            <TabErrorBoundary tabKey={currentTab} onRetry={() => setCurrentTab("overview")}>
              {renderActiveView()}
            </TabErrorBoundary>
          </div>
        </main>
      </div>

      {/* Hardware Panic Safety Modal */}
      <PanicSafetyModal
        isOpen={isPanicModalOpen}
        onClose={() => setIsPanicModalOpen(false)}
      />

      {/* Command Palette Modal */}
      <CommandPaletteModal
        isOpen={isCommandOpen}
        onClose={() => setIsCommandOpen(false)}
        onRunAction={(action) => {
          if (action === "panic" || action.includes("panic")) {
            soundEngine.playPanicAlert();
            toast.error("Emergency Hardware Panic Stop Active — Actuators Severed", { duration: 5000 });
            void panicStop();
          } else if (action.includes("pilot")) setCurrentTab("pilot");
          else if (action.includes("connectors") || action.includes("plugin") || action.includes("chatgpt") || action.includes("claude")) setCurrentTab("connectors");
          else if (action.includes("settings")) setCurrentTab("settings");
          else if (action.includes("sessions") || action.includes("history")) setCurrentTab("sessions");
          else if (action.includes("tools")) setCurrentTab("tools");
          else if (action.includes("lineage")) setCurrentTab("lineage");
          else if (action.includes("memory") || action.includes("kuzu") || action.includes("graph")) setCurrentTab("memory");
          else if (action.includes("macro") || action.includes("automation")) setCurrentTab("sessions");
          else if (action.includes("update") || action.includes("about")) setCurrentTab("about");
        }}
      />
    </div>
  );
}
