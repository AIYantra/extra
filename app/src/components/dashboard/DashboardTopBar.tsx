import { useState, useEffect, useRef } from "react";
import {
  Search,
  Laptop,
  KeyRound,
  ChevronRight,
  ChevronDown,
  ExternalLink,
  LogOut,
  Copy,
  Check,
  Globe,
  User,
  RefreshCw,
  Shield,
  ShieldCheck,
} from "lucide-react";
import { Tooltip, TooltipTrigger, TooltipContent } from "@/components/ui/tooltip";
import { DesktopWindowControls } from "./DesktopWindowControls";
import { ExtraAvatar } from "../ExtraAvatar";
import { useEngineStore } from "../../store/useEngineStore";
import { useAuthStore } from "../../store/useAuthStore";
import { useUpdateStore } from "../../store/useUpdateStore";
import { soundEngine } from "../../utils/sound";
import { toast } from "sonner";
import { telemetryClient } from "../../services/telemetryClient";
import {
  extraDataService,
  type LiveRelayStatus,
} from "../../services/extraDataService";
import { getRelayRejectInfo } from "../../utils/relayReject";
import { getStatusIndicators, type StatusIndicator } from "../../utils/statusIndicators";
import type { EngineElevationStatus } from "../../services/telemetryClient";
import { EngineElevationPrompt } from "./EngineElevationPrompt";

const INDICATOR_TONE_CLASSES: Record<StatusIndicator["tone"], { pill: string; dot: string }> = {
  ok: { pill: "bg-[#f8f9fb] border-[#dfe4eb]", dot: "bg-[#0e8345]" },
  warn: { pill: "bg-[#fff8e6] border-[#f5dfa8] hover:border-[#e3b008]", dot: "bg-amber-500" },
  neutral: { pill: "bg-[#f8f9fb] border-[#dfe4eb]", dot: "bg-[#868c98]" },
};

interface DashboardTopBarProps {
  currentTab?: string;
  onOpenCommandPalette: () => void;
  onLaunchNewPilot?: () => void;
  onNavigateTab?: (tab: string) => void;
}

const TAB_TITLES: Record<string, string> = {
  overview: "Dashboard",
  tools: "Tools & Skills",
  skills: "Tools & Skills",
  memory: "Knowledge Graph",
  kuzu: "Knowledge Graph",
  graph: "Knowledge Graph",
  sessions: "Execution History",
  history: "Execution History",
  automations: "Execution History",
  integrations: "AI Integrations",
  apps: "AI Integrations",
  connectors: "AI Integrations",
  plugins: "AI Integrations",
  keys: "API Keys & Billing",
  telemetry: "Health & Telemetry",
  settings: "Settings & Health",
  pilot: "Live Pilot Glass",
  lineage: "Lineage Vault",
  profile: "Profile",
  about: "About",
  updates: "Software Updates",
};

export function DashboardTopBar({
  currentTab = "overview",
  onOpenCommandPalette,
  onNavigateTab,
}: DashboardTopBarProps) {
  const isServerOnline = useEngineStore((state) => state.isServerOnline);
  const isPanicActive = useEngineStore((state) => state.isPanicActive);
  const resumePilot = useEngineStore((state) => state.resumePilot);

  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const isLocalOfflineMode = useAuthStore((state) => state.isLocalOfflineMode);
  const user = useAuthStore((state) => state.user);
  const relayToken = useAuthStore((state) => state.relayToken);
  const openAuthModal = useAuthStore((state) => state.openAuthModal);
  const logout = useAuthStore((state) => state.logout);
  const setLocalOffline = useAuthStore((state) => state.setLocalOffline);

  const updateAvailable = useUpdateStore((state) => state.updateAvailable);
  const latestTag = useUpdateStore((state) => state.latestTag);
  const installedVersionLabel = useUpdateStore((state) => state.installedVersionLabel);

  const [isMac, setIsMac] = useState(false);
  const [isAccountDropdownOpen, setIsAccountDropdownOpen] = useState(false);
  const [copiedRelay, setCopiedRelay] = useState(false);
  const [restartingEngine, setRestartingEngine] = useState(false);
  const [relayStatus, setRelayStatus] = useState<LiveRelayStatus | null>(null);
  const [isElevated, setIsElevated] = useState<boolean | null>(null);
  const [togglingOffline, setTogglingOffline] = useState(false);
  const [elevation, setElevation] = useState<EngineElevationStatus | null>(null);
  const [isElevationPromptOpen, setIsElevationPromptOpen] = useState(false);
  const [restartingElevated, setRestartingElevated] = useState(false);
  const [reconnectingRelay, setReconnectingRelay] = useState(false);
  const elevationPromptShownRef = useRef(false);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const accountTriggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let mounted = true;
    const updateStatus = async () => {
      try {
        const [stat, op, elev] = await Promise.all([
          extraDataService.fetchRelayStatus(),
          extraDataService.fetchOperator(),
          telemetryClient.fetchEngineElevation(),
        ]);
        if (mounted) {
          setRelayStatus(stat);
          if (op && op.is_elevated !== undefined) {
            setIsElevated(op.is_elevated);
          }
          setElevation(elev);
          // Ask once per app session; the top-bar pill reopens the prompt afterwards.
          if (elev?.offer_restart && !elevationPromptShownRef.current) {
            elevationPromptShownRef.current = true;
            setIsElevationPromptOpen(true);
          }
        }
      } catch {}
    };
    void updateStatus();
    const interval = setInterval(() => void updateStatus(), 4000);
    return () => {
      mounted = false;
      clearInterval(interval);
    };
  }, []);

  const handleRestartEngine = async () => {
    if (restartingEngine) return;
    setRestartingEngine(true);
    soundEngine.playTick();
    const result = await telemetryClient.restartEngine();
    setRestartingEngine(false);
    if (result.ok) {
      soundEngine.playSuccessChime();
      toast.success(result.message);
    } else {
      toast.error(result.message, { duration: 5000 });
    }
  };

  const handleRestartEngineElevated = async () => {
    if (restartingElevated) return;
    setRestartingElevated(true);
    soundEngine.playTick();
    const result = await telemetryClient.restartEngineElevated();
    setRestartingElevated(false);
    if (result.ok) {
      soundEngine.playSuccessChime();
      toast.success(result.message);
      setIsElevationPromptOpen(false);
    } else {
      toast.error(result.message, { duration: 6000 });
    }
    const elev = await telemetryClient.fetchEngineElevation();
    setElevation(elev);
  };

  const handleReconnectRelay = async () => {
    if (reconnectingRelay) return;
    setReconnectingRelay(true);
    soundEngine.playTick();
    const res = await extraDataService
      .startRelay(relayToken || user?.relay_token || undefined)
      .catch(() => ({ success: false, error: "Could not start Cloud Relay." }));
    const stat = await extraDataService.fetchRelayStatus().catch(() => null);
    if (stat) setRelayStatus(stat);
    setReconnectingRelay(false);
    if (!res.success) {
      toast.error((res as { error?: string }).error || "Could not start Cloud Relay.", { duration: 5000 });
    }
  };

  const runIndicatorAction = (indicator: StatusIndicator) => {
    if (indicator.action === "restart_engine") void handleRestartEngine();
    if (indicator.action === "reconnect_relay") void handleReconnectRelay();
  };

  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        setIsAccountDropdownOpen(false);
      }
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setIsAccountDropdownOpen(false);
        accountTriggerRef.current?.focus();
      }
    }
    if (isAccountDropdownOpen) {
      document.addEventListener("mousedown", handleClickOutside);
      document.addEventListener("keydown", handleKeyDown);
    }
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isAccountDropdownOpen]);

  useEffect(() => {
    if (typeof navigator !== "undefined") {
      setIsMac(navigator.platform?.toUpperCase().includes("MAC") || false);
    }
  }, []);

  const relayReject = getRelayRejectInfo(relayStatus);
  const indicators = getStatusIndicators({
    engineOnline: isServerOnline,
    restartingEngine,
    reconnectingRelay,
    relayStatus,
    isAuthenticated,
    isLocalOfflineMode,
  });
  // The badge describes the engine (it sends the input); fall back to the app's level for engines that don't report it.
  const badgeElevated =
    elevation && elevation.engine_elevated !== null && elevation.engine_elevated !== undefined
      ? elevation.engine_elevated
      : isElevated;
  const activeTitle = TAB_TITLES[currentTab] || "Dashboard";
  const shortcutLabel = isMac ? "⌘K" : "Ctrl+K";

  return (
    <header
      data-tauri-drag-region
      className="h-14 shrink-0 border-b border-[#dfe4eb] bg-white px-4 sm:px-5 flex items-center justify-between gap-4 select-none shadow-[0_1px_2px_0_rgba(0,0,0,0.02)]"
    >
      {/* Left: Clean Breadcrumb & Engine Port Status (Unslop Pass 1 & 4) */}
      <div className="flex items-center gap-2 sm:gap-3 min-w-0" data-tauri-drag-region>
        <div className="flex items-center gap-1.5 text-xs min-w-0">
          <span className="hidden sm:inline text-[#868c98] font-normal hover:text-[#1a1a1c] transition-colors duration-150 cursor-default shrink-0">
            Extra
          </span>
          <ChevronRight className="hidden sm:inline size-3 text-[#c2c7d0] shrink-0" />
          <span className="text-[#1a1a1c] font-medium tracking-tight truncate max-w-[100px] sm:max-w-[130px] lg:max-w-none">
            {activeTitle}
          </span>
        </div>

        {/* Two separate status pills: Local engine (this computer) and Cloud relay (what ChatGPT sees) */}
        {[indicators.engine, indicators.relay].map((indicator, idx) => {
          const tone = INDICATOR_TONE_CLASSES[indicator.tone];
          const clickable = indicator.action !== null;
          const busy = idx === 0 ? restartingEngine : reconnectingRelay;
          return (
            <Tooltip key={idx === 0 ? "engine" : "relay"}>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  aria-label={idx === 0 ? "Local engine status" : "Cloud relay status"}
                  onClick={clickable ? () => runIndicatorAction(indicator) : undefined}
                  disabled={busy}
                  className={`hidden sm:inline-flex items-center gap-1.5 px-2 py-1 rounded-md border transition-colors duration-150 disabled:opacity-60 whitespace-nowrap shrink-0 ${tone.pill} ${
                    clickable ? "cursor-pointer" : "cursor-default"
                  }`}
                >
                  <span className={`size-1.5 rounded-full shrink-0 ${tone.dot}`} />
                  <span className="text-[11px] font-mono text-[#525866] tabular-nums">{indicator.label}</span>
                  {clickable && (
                    <RefreshCw className={`size-3 text-[#b7791f] shrink-0 ${busy ? "animate-spin" : ""}`} />
                  )}
                </button>
              </TooltipTrigger>
              <TooltipContent side="bottom" className="text-xs max-w-xs">
                {indicator.tooltip}
              </TooltipContent>
            </Tooltip>
          );
        })}

        {/* Elevated app + standard-user engine: reopen the restart prompt */}
        {elevation?.offer_restart && (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                onClick={() => setIsElevationPromptOpen(true)}
                className="hidden sm:inline-flex items-center gap-1.5 px-2 py-1 rounded-md bg-[#fff8e6] border border-[#f5dfa8] hover:border-[#e3b008] transition-colors duration-150 cursor-pointer whitespace-nowrap shrink-0"
              >
                <Shield className="size-3 text-[#b7791f] shrink-0" />
                <span className="text-[11px] font-mono text-[#525866]">Engine not elevated</span>
              </button>
            </TooltipTrigger>
            <TooltipContent side="bottom" className="text-xs max-w-xs">
              {elevation.message}
            </TooltipContent>
          </Tooltip>
        )}
      </div>

      <EngineElevationPrompt
        isOpen={isElevationPromptOpen && !!elevation?.offer_restart}
        isRestarting={restartingElevated}
        message={elevation?.message || ""}
        onConfirm={() => void handleRestartEngineElevated()}
        onClose={() => setIsElevationPromptOpen(false)}
      />

      {/* Center: Command Palette Trigger with Platform-Aware Keycap (Unslop Pass 4 & 7) */}
      <div className="sm:flex-1 sm:max-w-xs md:max-w-md shrink-0">
        <button
          type="button"
          onClick={() => {
            soundEngine.playTick();
            onOpenCommandPalette();
          }}
          aria-label="Search commands"
          className="w-8 sm:w-full h-8.5 flex items-center justify-center sm:justify-between gap-2 px-2 sm:px-2.5 rounded-lg border border-[#dfe4eb] bg-[#f8f9fb] hover:bg-white hover:border-[#ccd2dc] transition-colors duration-150 text-left text-xs cursor-pointer group shadow-2xs"
        >
          <div className="flex items-center gap-2 min-w-0">
            <Search className="size-3.5 text-[#868c98] group-hover:text-[#1677ff] transition-colors duration-150 shrink-0" />
            <span className="hidden sm:inline truncate text-[#868c98] group-hover:text-[#1a1a1c] font-normal text-xs">
              Search commands...
            </span>
          </div>
          <kbd className="hidden sm:inline-flex items-center px-1.5 py-0.5 rounded border border-[#dfe4eb] bg-white text-[10px] font-mono text-[#868c98] shadow-2xs group-hover:border-[#ccd2dc] group-hover:text-[#1a1a1c] transition-colors duration-150 shrink-0">
            {shortcutLabel}
          </kbd>
        </button>
      </div>

      {/* Right: Account Status & Calm Emergency Pause */}
      <div className="flex items-center gap-2 shrink-0">
        {/* Elevation / UIPI Status Badge */}
        {badgeElevated !== null && (
          <Tooltip>
            <TooltipTrigger asChild>
              <div
                className={`hidden md:inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg border text-xs font-medium cursor-default select-none shadow-2xs transition-colors duration-150 ${
                  badgeElevated
                    ? "bg-[#edfcf2] border-[#bbf0cf] text-[#0e8345]"
                    : "bg-[#f8f9fb] border-[#dfe4eb] text-[#525866]"
                }`}
              >
                {badgeElevated ? (
                  <ShieldCheck className="size-3.5 text-[#0e8345]" />
                ) : (
                  <Shield className="size-3.5 text-[#868c98]" />
                )}
                <span className="font-mono text-[11px]">
                  {badgeElevated ? "Admin (UIPI Full)" : "Standard Mode"}
                </span>
              </div>
            </TooltipTrigger>
            <TooltipContent side="bottom" className="text-xs max-w-xs">
              {badgeElevated
                ? "Administrator Elevation Active: Extra has full Win32 UIPI privileges and can automate standard, elevated, and ERP applications."
                : "Standard User Mode: Windows UIPI blocks clicks into elevated apps (Task Manager, ERPs). To automate elevated apps, launch terminal as Administrator or run 'extra elevate connect'."}
            </TooltipContent>
          </Tooltip>
        )}

        {/* Subtle Update Available Pill */}
        {updateAvailable && (
          <button
            type="button"
            onClick={() => {
              soundEngine.playTick();
              onNavigateTab?.("about");
            }}
            className="hidden sm:inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg bg-[#edfcf2] hover:bg-[#dcfce7] border border-[#bbf0cf] text-[#0e8345] text-xs font-medium transition-colors cursor-pointer shadow-2xs"
            title="A newer version of Extra is available — click to view release notes"
          >
            <span className="size-1.5 rounded-full bg-[#0e8345] animate-pulse" />
            <span>Update Available</span>
            {latestTag && (
              <span className="font-mono text-[10px] tabular-nums font-semibold px-1 py-0.5 rounded bg-white text-[#0e8345] border border-[#bbf0cf]">
                {latestTag}
              </span>
            )}
          </button>
        )}

        {/* Account / Cloud Status */}
        {isAuthenticated && user ? (
          <div className="relative" ref={dropdownRef}>
            <button
              ref={accountTriggerRef}
              type="button"
              aria-expanded={isAccountDropdownOpen}
              aria-haspopup="menu"
              onClick={() => {
                soundEngine.playTick();
                setIsAccountDropdownOpen((prev) => !prev);
              }}
              className="h-8 px-2.5 rounded-lg border border-[#dfe4eb] bg-white hover:bg-[#f8f9fb] transition-colors duration-150 flex items-center gap-2 text-xs text-[#1a1a1c] cursor-pointer shadow-2xs"
            >
              <ExtraAvatar seed={user.email} size={22} showBorder={false} />
              <span className="font-medium text-xs max-w-[100px] truncate">
                {user.username || user.email.split("@")[0]}
              </span>
              <span
                className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${
                  isLocalOfflineMode ||
                  relayStatus?.status === "disabled" ||
                  (!relayStatus?.connected && relayStatus?.status === "stopped")
                    ? "bg-zinc-100 text-zinc-600 border-zinc-200"
                    : "bg-[#f8f9fb] text-[#525866] border-[#dfe4eb]"
                }`}
              >
                {isLocalOfflineMode || relayStatus?.status === "disabled" ? "offline" : (user.plan || "Free")}
              </span>
              <ChevronDown className="size-3 text-[#868c98]" />
            </button>

            {/* Account Dropdown Card */}
            {isAccountDropdownOpen && (
              <div
                role="menu"
                aria-label="Account actions"
                className="absolute right-0 top-10 w-72 rounded-xl bg-white border border-[#dfe4eb] shadow-[0_12px_32px_rgba(0,0,0,0.08)] z-50 p-3 select-none text-left animate-in fade-in zoom-in-95 duration-100"
              >
                {/* User Identity Header */}
                <div className="flex items-center gap-2.5 pb-2.5 border-b border-[#dfe4eb]">
                  <ExtraAvatar seed={user.email} size={32} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-semibold text-xs text-[#0a0d14] truncate">
                        {user.username || user.email.split("@")[0]}
                      </span>
                      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#1677ff]/10 text-[#1677ff] border border-[#1677ff]/20 font-medium shrink-0">
                        {user.plan || "Free"}
                      </span>
                    </div>
                    <span className="text-[11px] text-[#525866] truncate block">
                      {user.email}
                    </span>
                  </div>
                </div>

                {/* Cloud & Device Status Pill */}
                <div className="my-2 p-2 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb] text-[11px] space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="text-[#868c98]">Cloud Relay</span>
                    {relayStatus?.connected && !isLocalOfflineMode ? (
                      <span className="inline-flex items-center gap-1 font-medium text-[#0e8345]">
                        <span className="size-1.5 rounded-full bg-[#0e8345] animate-pulse" />
                        Active (ap-south-1)
                      </span>
                    ) : relayStatus?.status === "stopping" ? (
                      <span className="inline-flex items-center gap-1 font-medium text-amber-600">
                        <span className="size-1.5 rounded-full bg-amber-500 animate-pulse" />
                        Stopping...
                      </span>
                    ) : relayReject && !isLocalOfflineMode ? (
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <span className="inline-flex items-center gap-1 font-medium text-amber-600 cursor-default">
                            <span className="size-1.5 rounded-full bg-amber-500" />
                            {relayReject.label}
                          </span>
                        </TooltipTrigger>
                        <TooltipContent side="bottom" className="text-xs max-w-xs">
                          {relayReject.nextStep}
                        </TooltipContent>
                      </Tooltip>
                    ) : (relayStatus?.status === "connecting" || relayStatus?.status === "reconnecting") && !isLocalOfflineMode ? (
                      <span className="inline-flex items-center gap-1 font-medium text-amber-600">
                        <span className="size-1.5 rounded-full bg-amber-500 animate-pulse" />
                        {relayStatus?.status === "reconnecting" ? "Reconnecting..." : "Connecting..."}
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 font-medium text-[#525866]">
                        <span className="size-1.5 rounded-full bg-[#868c98]" />
                        Sovereign Offline
                      </span>
                    )}
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[#868c98]">Workstation</span>
                    <span className="font-mono text-[#1a1a1c] text-[10px] truncate max-w-[140px]" title={relayStatus?.device_name || "Windows PC"}>
                      {relayStatus?.device_name || "Windows PC"}
                    </span>
                  </div>
                </div>

                {/* Dropdown Menu Items */}
                <div className="space-y-1">
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      soundEngine.playTick();
                      setIsAccountDropdownOpen(false);
                      onNavigateTab?.("profile");
                    }}
                    className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-md hover:bg-[#f8f9fb] text-xs text-[#1a1a1c] transition-colors cursor-pointer"
                  >
                    <span className="flex items-center gap-2">
                      <User className="size-3.5 text-[#868c98]" />
                      <span>View Profile</span>
                    </span>
                    <ChevronRight className="size-3 text-[#868c98]" />
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      soundEngine.playTick();
                      setIsAccountDropdownOpen(false);
                      onNavigateTab?.("about");
                    }}
                    className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-md hover:bg-[#f8f9fb] text-xs text-[#1a1a1c] transition-colors cursor-pointer"
                  >
                    <span className="flex items-center gap-2">
                      <RefreshCw className="size-3.5 text-[#868c98]" />
                      <span>Software Updates</span>
                    </span>
                    <span className="text-[10px] font-mono text-[#868c98]">
                      {installedVersionLabel || "v0.4.7"}
                    </span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      soundEngine.playTick();
                      setIsAccountDropdownOpen(false);
                      void extraDataService.openBrowserUrl("https://extra.yantraos.com/dashboard");
                    }}
                    className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-md hover:bg-[#f8f9fb] text-xs text-[#1a1a1c] transition-colors cursor-pointer"
                  >
                    <span className="flex items-center gap-2">
                      <Globe className="size-3.5 text-[#868c98]" />
                      <span>Cloud Fleet Dashboard</span>
                    </span>
                    <ExternalLink className="size-3 text-[#868c98]" />
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      const tokenToCopy = relayToken || user.relay_token || "";
                      if (!tokenToCopy) {
                        toast.error("No active Cloud Relay token");
                        return;
                      }
                      soundEngine.playTick();
                      void navigator.clipboard
                        .writeText(tokenToCopy)
                        .then(() => {
                          setCopiedRelay(true);
                          toast.success("Cloud Relay passkey copied to clipboard");
                          setTimeout(() => setCopiedRelay(false), 2000);
                        })
                        .catch(() => {
                          toast.error("Clipboard write blocked");
                        });
                    }}
                    className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-md hover:bg-[#f8f9fb] text-xs text-[#1a1a1c] transition-colors cursor-pointer"
                  >
                    <span className="flex items-center gap-2">
                      {copiedRelay ? (
                        <Check className="size-3.5 text-[#0e8345]" />
                      ) : (
                        <Copy className="size-3.5 text-[#868c98]" />
                      )}
                      <span>Copy Relay Passkey</span>
                    </span>
                    <span className="text-[10px] font-mono text-[#868c98]">
                      {copiedRelay ? "Copied" : "ext_live_..."}
                    </span>
                  </button>

                  {isLocalOfflineMode || (!relayStatus?.connected && relayStatus?.status === "stopped") ? (
                    <button
                      disabled={togglingOffline}
                      onClick={async () => {
                        setTogglingOffline(true);
                        soundEngine.playTick();
                        setRelayStatus((prev) => prev ? { ...prev, running: true, status: "connecting", connected: false } : null);
                        try {
                          await setLocalOffline(false);
                          let finalStat: LiveRelayStatus | null = null;
                          for (let i = 0; i < 10; i++) {
                            await new Promise((r) => setTimeout(r, 400));
                            finalStat = await extraDataService.fetchRelayStatus();
                            setRelayStatus(finalStat);
                            if (finalStat.connected) break;
                          }
                          soundEngine.playSuccessChime();
                          if (finalStat?.connected) {
                            toast.success("Cloud Relay connected. Live agent commands enabled.");
                          } else {
                            toast.info("Cloud Relay is reconnecting in the background...");
                          }
                        } catch {
                          toast.error("Failed to connect Cloud Relay");
                        } finally {
                          setTogglingOffline(false);
                          setIsAccountDropdownOpen(false);
                        }
                      }}
                      className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-md hover:bg-[#f8f9fb] text-xs text-[#1677ff] font-medium transition-colors cursor-pointer"
                    >
                      <span className="flex items-center gap-2">
                        <Globe className={`size-3.5 text-[#1677ff] ${togglingOffline ? "animate-spin" : ""}`} />
                        <span>{togglingOffline ? "Connecting Cloud Relay..." : "Switch to Online (Cloud Relay)"}</span>
                      </span>
                      <ChevronRight className="size-3 text-[#1677ff]" />
                    </button>
                  ) : (
                    <button
                      disabled={togglingOffline}
                      onClick={async () => {
                        setTogglingOffline(true);
                        soundEngine.playTick();
                        try {
                          await setLocalOffline(true);
                          const updated = await extraDataService.fetchRelayStatus();
                          setRelayStatus(updated);
                          soundEngine.playSuccessChime();
                          toast.info("Operating in Sovereign Offline Mode. Cloud Relay tunnel closed.");
                        } catch {
                          toast.error("Failed to disconnect Cloud Relay");
                        } finally {
                          setTogglingOffline(false);
                          setIsAccountDropdownOpen(false);
                        }
                      }}
                      className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-md hover:bg-[#f8f9fb] text-xs text-[#525866] hover:text-[#1a1a1c] transition-colors cursor-pointer"
                    >
                      <Laptop className="size-3.5 text-[#868c98]" />
                      <span>{togglingOffline ? "Disconnecting..." : "Switch to Offline Mode"}</span>
                    </button>
                  )}

                  <div className="pt-1 border-t border-[#dfe4eb]">
                    <button
                      onClick={() => {
                        soundEngine.playTick();
                        logout();
                        setIsAccountDropdownOpen(false);
                        toast.success("Disconnected from Extra Cloud");
                      }}
                      className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-md hover:bg-rose-50 text-xs text-rose-600 transition-colors cursor-pointer"
                    >
                      <LogOut className="size-3.5 text-rose-500" />
                      <span>Sign Out</span>
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        ) : isLocalOfflineMode ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                onClick={() => {
                  soundEngine.playTick();
                  openAuthModal();
                }}
                aria-label="Local Engine"
                className="h-8 px-2 sm:px-2.5 rounded-lg border border-[#dfe4eb] bg-white hover:bg-[#f8f9fb] hover:border-[#ccd2dc] transition-colors duration-150 flex items-center gap-1.5 text-xs text-[#525866] hover:text-[#1a1a1c] cursor-pointer shadow-2xs"
              >
                <Laptop className="size-3.5 text-[#868c98]" />
                <span className="hidden sm:inline text-xs font-medium">Local Engine</span>
              </button>
            </TooltipTrigger>
            <TooltipContent side="bottom" className="text-xs">
              Operating 100% on-device (~/.extra) • Click to link with Cloud Relay
            </TooltipContent>
          </Tooltip>
        ) : (
          <button
            onClick={() => {
              soundEngine.playTick();
              openAuthModal();
            }}
            className="h-8 px-3 rounded-lg border border-[#1677ff]/30 bg-[#1677ff]/10 text-[#1677ff] hover:bg-[#1677ff] hover:text-white transition-colors duration-150 text-xs font-medium flex items-center gap-1.5 shadow-2xs cursor-pointer"
          >
            <KeyRound className="size-3.5" />
            <span>Connect Cloud</span>
          </button>
        )}

        {/* Emergency Panic Pause: Quiet and only visible when pilot is actually paused */}
        {isPanicActive && (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                onClick={() => {
                  soundEngine.playSuccessChime();
                  resumePilot();
                }}
                className="h-8 px-2.5 rounded-lg border border-[#f5d99b] bg-[#fffbf0] hover:bg-[#fef3c7] text-[#78350f] transition-colors duration-150 flex items-center gap-1.5 text-xs font-medium cursor-pointer shadow-2xs"
              >
                <span className="size-2 rounded-full bg-[#d97706] animate-pulse" />
                <span className="font-medium text-xs">Pilot Paused</span>
                <kbd className="hidden sm:inline-flex items-center px-1.5 py-0.5 rounded border border-[#f5d99b] bg-white text-[10px] font-mono text-[#b45309]">
                  Esc
                </kbd>
              </button>
            </TooltipTrigger>
            <TooltipContent side="bottom" className="text-xs">
              Pilot Paused: Click or press Esc to resume
            </TooltipContent>
          </Tooltip>
        )}

        {/* Frameless Tauri Desktop Window Controls (hidden in normal window mode) */}
        <DesktopWindowControls />
      </div>
    </header>
  );
}
