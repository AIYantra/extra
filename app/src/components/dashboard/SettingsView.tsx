import { useState, useEffect } from "react";
import {
  RefreshCw,
  Volume2,
  Play,
  Eye,
  FolderOpen,
  Copy,
  Check,
  LogOut,
  Key,
  Shield,
  Lock,
  Zap,
  Gauge,
  Radio,
  Cloud,
  Power,
} from "lucide-react";
import { useEngineStore } from "../../store/useEngineStore";
import { useAuthStore } from "../../store/useAuthStore";
import { soundEngine } from "../../utils/sound";
import {
  extraDataService,
  type LiveRelayStatus,
  type AutostartInfo,
} from "../../services/extraDataService";
import { telemetryClient } from "../../services/telemetryClient";
import { toast } from "sonner";
import type { SpeedMode } from "../../services/ipc";
import { SPEED_MODE_META } from "../../utils/speedModes";
import { APP_VERSION_LABEL } from "../../utils/appMeta";
import { useUpdateStore } from "../../store/useUpdateStore";
import { SoftwareUpdateCard } from "./SoftwareUpdateCard";

interface SettingsViewProps {
  onNavigateTab?: (tab: string) => void;
}

export function SettingsView({ onNavigateTab }: SettingsViewProps = {}) {
  const speedMode = useEngineStore((state) => state.speedMode);
  const setSpeedMode = useEngineStore((state) => state.setSpeedMode);
  const isPanicActive = useEngineStore((state) => state.isPanicActive);
  const panicStop = useEngineStore((state) => state.panicStop);
  const resumePilot = useEngineStore((state) => state.resumePilot);

  const {
    isAuthenticated,
    user,
    relayToken,
    isLocalOfflineMode,
    setLocalOffline,
    openAuthModal,
    logout,
    refreshProfile,
    rotatePasskey,
  } = useAuthStore();

  const [testingPing, setTestingPing] = useState(false);
  const [pingResult, setPingResult] = useState<string | null>(null);
  const [testingSound, setTestingSound] = useState(false);
  const [testingIndicators, setTestingIndicators] = useState(false);
  const [copiedToken, setCopiedToken] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);
  const [rotatingKey, setRotatingKey] = useState(false);
  const [armRotateKey, setArmRotateKey] = useState(false);
  const [refreshingProfile, setRefreshingProfile] = useState(false);
  const [workspacePath, setWorkspacePath] = useState("~/.extra/workspace");
  const [engineState, setEngineState] = useState<string | null>(null);
  const [enginePid, setEnginePid] = useState<number | null>(null);
  const [engineLogTail, setEngineLogTail] = useState<string[]>([]);
  const [restartingEngine, setRestartingEngine] = useState(false);
  const [autostartInfo, setAutostartInfo] = useState<AutostartInfo | null>(null);
  const [loadingAutostart, setLoadingAutostart] = useState(false);
  const [relayStatus, setRelayStatus] = useState<LiveRelayStatus | null>(null);
  const [loadingRelayAction, setLoadingRelayAction] = useState(false);
  const [testingCloudPing, setTestingCloudPing] = useState(false);
  const [cloudPingResult, setCloudPingResult] = useState<string | null>(null);
  const [copiedCloudMcpUrl, setCopiedCloudMcpUrl] = useState(false);
  const [privacyShield, setPrivacyShield] = useState<"standard" | "strict" | "off">("standard");
  const [keepAwake, setKeepAwake] = useState<boolean>(true);
  const [keepAwakeMode, setKeepAwakeMode] = useState<"running" | "presenting">("running");
  const [keepAwakeRelay, setKeepAwakeRelay] = useState<boolean>(false);
  const [fwMode, setFwMode] = useState<"enforce" | "audit" | "off">("enforce");
  const [fwProcesses, setFwProcesses] = useState<string>("");
  const [fwTitles, setFwTitles] = useState<string>("");
  const [fwDomains, setFwDomains] = useState<string>("");
  const [fwDeleteThreshold, setFwDeleteThreshold] = useState<number>(5);
  const [savingFirewall, setSavingFirewall] = useState<boolean>(false);

  useEffect(() => {
    extraDataService.fetchDoctor().then((doc) => {
      if (doc?.controlled_folder_access?.safe_workspace) {
        setWorkspacePath(doc.controlled_folder_access.safe_workspace);
      }
    }).catch(() => {});
    telemetryClient.fetchEngineStatus().then((s) => {
      if (s) {
        setEngineState(s.state);
        setEnginePid(s.pid);
        setEngineLogTail(s.log_tail || []);
      }
    }).catch(() => {});
    extraDataService.fetchAutostartStatus().then((info) => {
      setAutostartInfo(info);
    }).catch(() => {});
    extraDataService.fetchRelayStatus().then((rStat) => {
      setRelayStatus(rStat);
    }).catch(() => {});
    extraDataService.fetchConfig().then((cfg) => {
      const mode = String(cfg?.privacy_shield || "standard").toLowerCase();
      if (mode === "standard" || mode === "strict" || mode === "off") {
        setPrivacyShield(mode);
      }
      if (typeof cfg?.keep_awake === "boolean") {
        setKeepAwake(cfg.keep_awake);
      }
      const wMode = String(cfg?.keep_awake_mode || "running").toLowerCase();
      if (wMode === "running" || wMode === "presenting") {
        setKeepAwakeMode(wMode);
      }
      if (typeof cfg?.keep_awake_relay === "boolean") {
        setKeepAwakeRelay(cfg.keep_awake_relay);
      }
    }).catch(() => {});
    extraDataService.fetchFirewallConfig().then((fw) => {
      if (fw) {
        setFwMode(fw.mode || "enforce");
        setFwProcesses((fw.blocked_processes || []).join(", "));
        setFwTitles((fw.blocked_title_patterns || []).join(", "));
        setFwDomains((fw.blocked_domains || []).join(", "));
        setFwDeleteThreshold(fw.confirm_delete_threshold || 5);
      }
    }).catch(() => {});
  }, []);

  const testPing = async () => {
    setTestingPing(true);
    soundEngine.playTick();
    const t0 = performance.now();
    try {
      const res = await fetch("http://127.0.0.1:8000/health", { method: "GET" });
      const elapsed = Math.round(performance.now() - t0);
      if (res.ok) {
        setPingResult(`${elapsed}ms loopback`);
        soundEngine.playSuccessChime();
        toast.success(`Loopback verified in ${elapsed}ms`);
      } else {
        setPingResult(`HTTP ${res.status}`);
      }
    } catch {
      setPingResult("unreachable");
      toast.error("Engine unreachable — restart the engine daemon below", { duration: 5000 });
    } finally {
      setTestingPing(false);
      setTimeout(() => setPingResult(null), 3000);
    }
  };

  const handleSpeedModeChange = async (mode: SpeedMode) => {
    soundEngine.playTick();
    setSpeedMode(mode);
    await extraDataService.updateConfig({ speed_mode: mode });
    toast.success(`Speed mode set to ${mode.toUpperCase()}`);
  };

  const handlePrivacyShieldChange = async (mode: "standard" | "strict" | "off") => {
    soundEngine.playTick();
    const prev = privacyShield;
    setPrivacyShield(mode);
    const ok = await extraDataService.updateConfig({ privacy_shield: mode });
    if (ok) {
      toast.success(`On-Device Privacy Shield set to ${mode.toUpperCase()}`);
    } else {
      setPrivacyShield(prev);
      toast.error("Failed to save Privacy Shield setting");
    }
  };

  const handleWakeGuardSave = async (
    nextEnabled: boolean,
    nextMode: "running" | "presenting",
    nextRelay: boolean
  ) => {
    soundEngine.playTick();
    const prev = { keepAwake, keepAwakeMode, keepAwakeRelay };
    setKeepAwake(nextEnabled);
    setKeepAwakeMode(nextMode);
    setKeepAwakeRelay(nextRelay);
    const ok = await extraDataService.updateConfig({
      keep_awake: nextEnabled,
      keep_awake_mode: nextMode,
      keep_awake_relay: nextRelay,
    });
    if (ok) {
      toast.success(
        nextEnabled
          ? `Wake Guard active (${nextMode === "presenting" ? "CPU + Screen" : "CPU Awake"})`
          : "Wake Guard disabled (normal OS sleep policy)"
      );
    } else {
      setKeepAwake(prev.keepAwake);
      setKeepAwakeMode(prev.keepAwakeMode);
      setKeepAwakeRelay(prev.keepAwakeRelay);
      toast.error("Failed to save Wake Guard setting");
    }
  };

  const handleSaveFirewall = async (nextMode?: "enforce" | "audit" | "off") => {
    soundEngine.playTick();
    const targetMode = nextMode || fwMode;
    const prevMode = fwMode;
    if (nextMode) setFwMode(nextMode);
    setSavingFirewall(true);
    const parseCsv = (raw: string) =>
      raw
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
    const res = await extraDataService.saveFirewallConfig({
      mode: targetMode,
      blocked_processes: parseCsv(fwProcesses),
      blocked_title_patterns: parseCsv(fwTitles),
      blocked_domains: parseCsv(fwDomains),
      confirm_delete_threshold: Math.max(1, Number(fwDeleteThreshold) || 5),
    });
    setSavingFirewall(false);
    if (res.ok && res.firewall) {
      setFwMode(res.firewall.mode);
      setFwProcesses((res.firewall.blocked_processes || []).join(", "));
      setFwTitles((res.firewall.blocked_title_patterns || []).join(", "));
      setFwDomains((res.firewall.blocked_domains || []).join(", "));
      setFwDeleteThreshold(res.firewall.confirm_delete_threshold || 5);
      toast.success(`App Firewall saved (${res.firewall.mode.toUpperCase()})`);
    } else {
      setFwMode(prevMode);
      toast.error(res.error || "Failed to save App Firewall policy");
    }
  };

  const handleTestChimes = async () => {
    setTestingSound(true);
    soundEngine.playSuccessChime();
    try {
      await extraDataService.triggerSystemBeep();
      toast.success("Hardware speaker & acoustic chime verified");
    } catch {
      toast.success("Acoustic feedback verified");
    } finally {
      setTimeout(() => setTestingSound(false), 500);
    }
  };

  const handleTestIndicators = async () => {
    setTestingIndicators(true);
    soundEngine.playTick();
    const result = await telemetryClient.testIndicators();
    setTestingIndicators(false);
    if (result.ok) {
      soundEngine.playSuccessChime();
      toast.success("Halo verified: screen edge pulse and cursor ring fired", { duration: 3500 });
    } else {
      toast.error(`Halo test failed: ${result.error}`, { duration: 5000 });
    }
  };

  const handleRestartEngine = async () => {
    setRestartingEngine(true);
    soundEngine.playTick();
    const result = await telemetryClient.restartEngine();
    const status = await telemetryClient.fetchEngineStatus();
    if (status) {
      setEngineState(status.state);
      setEnginePid(status.pid);
      setEngineLogTail(status.log_tail || []);
    }
    setRestartingEngine(false);
    if (result.ok) {
      soundEngine.playSuccessChime();
      toast.success(result.message || "Engine daemon restarted");
    } else {
      toast.error(result.message || "Engine restart failed", { duration: 5000 });
    }
  };

  const handleCopyPasskey = () => {
    if (relayToken) {
      navigator.clipboard.writeText(relayToken);
      setCopiedToken(true);
      toast.success("Passkey copied to clipboard");
      setTimeout(() => setCopiedToken(false), 2000);
    }
  };

  const handleRotatePasskey = async () => {
    if (!armRotateKey) {
      setArmRotateKey(true);
      setTimeout(() => setArmRotateKey(false), 6000);
      return;
    }
    setArmRotateKey(false);
    setRotatingKey(true);
    soundEngine.playTick();
    try {
      await rotatePasskey();
      soundEngine.playSuccessChime();
      toast.success("New passkey generated and saved everywhere.");
    } catch (err: any) {
      toast.error(err?.message || "Could not rotate passkey");
    } finally {
      setRotatingKey(false);
    }
  };

  const handleSyncCloudCredentials = async () => {
    setRefreshingProfile(true);
    soundEngine.playTick();
    try {
      await refreshProfile();
      soundEngine.playSuccessChime();
      toast.success("Credentials synchronized with cloud.");
    } catch (err: any) {
      toast.error(err?.message || "Failed to sync credentials");
    } finally {
      setRefreshingProfile(false);
    }
  };

  const handleCopyWorkspacePath = () => {
    navigator.clipboard.writeText(workspacePath);
    setCopiedPath(true);
    toast.success("Workspace path copied");
    setTimeout(() => setCopiedPath(false), 2000);
  };

  const handleToggleAutostart = async () => {
    if (!autostartInfo) return;
    setLoadingAutostart(true);
    soundEngine.playTick();
    try {
      const nextEnabled = !autostartInfo.enabled;
      const res = await extraDataService.setAutostart(nextEnabled, true);
      if (res.enabled === nextEnabled || res.success) {
        setAutostartInfo({
          ...autostartInfo,
          enabled: res.enabled,
          current_command: res.current_command || autostartInfo.current_command,
        });
        soundEngine.playSuccessChime();
        toast.success(res.enabled ? "Autostart on Windows login enabled" : "Autostart disabled");
      } else {
        toast.error(res.error || "Failed to update autostart setting");
      }
    } catch {
      toast.error("Failed to communicate with Extra daemon");
    } finally {
      setLoadingAutostart(false);
    }
  };

  const handleStartRelay = async () => {
    setLoadingRelayAction(true);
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
        toast.success("Cloud Relay connected. Remote agents can now reach this workstation.");
      } else {
        toast.info("Cloud Relay is reconnecting in background...");
      }
    } catch {
      toast.error("Could not start Cloud Relay");
    } finally {
      setLoadingRelayAction(false);
    }
  };

  const handleStopRelay = async () => {
    setLoadingRelayAction(true);
    soundEngine.playTick();
    try {
      await setLocalOffline(true);
      const updated = await extraDataService.fetchRelayStatus();
      setRelayStatus(updated);
      setCloudPingResult(null);
      soundEngine.playSuccessChime();
      toast.info("Operating in Sovereign Offline Mode. Cloud Relay tunnel closed.");
    } catch {
      toast.error("Failed to disconnect Cloud Relay");
    } finally {
      setLoadingRelayAction(false);
    }
  };

  const handleTestCloudPing = async () => {
    setTestingCloudPing(true);
    soundEngine.playTick();
    try {
      const res = await extraDataService.pingRelay();
      if (res.ok) {
        setCloudPingResult(`${res.latency_ms}ms roundtrip`);
        soundEngine.playSuccessChime();
        toast.success(`Cloud Relay connected: ${res.latency_ms}ms to AWS Hub`);
      } else {
        setCloudPingResult("Relay offline");
        toast.error(res.error || "Cloud relay is not currently connected");
      }
    } catch {
      setCloudPingResult("Ping failed");
      toast.error("Failed to ping cloud relay");
    } finally {
      setTestingCloudPing(false);
      setTimeout(() => setCloudPingResult(null), 4000);
    }
  };

  const handleCopyCloudMcpUrl = () => {
    soundEngine.playTick();
    const url = relayStatus?.cloud_mcp_url || (relayToken ? `https://extra.yantraos.com/mcp?key=${relayToken}` : "https://extra.yantraos.com/sse");
    navigator.clipboard.writeText(url);
    setCopiedCloudMcpUrl(true);
    toast.success("Cloud MCP endpoint copied for ChatGPT / Claude");
    setTimeout(() => setCopiedCloudMcpUrl(false), 2000);
  };

  return (
    <div className="max-w-4xl space-y-6 pb-16 animate-in fade-in duration-150">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-[#dfe4eb] select-none">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-[#1a1a1c] tracking-tight">
              Settings & Preferences
            </h2>
            <span className="text-[10px] font-mono text-[#525866] bg-[#f0f2f6] border border-[#dfe4eb] px-1.5 py-0.5 rounded-md">
              {useUpdateStore((s) => s.installedVersionLabel) || APP_VERSION_LABEL} local
            </span>
          </div>
          <p className="text-xs text-[#525866] mt-0.5">
            Hardware pacer, sensory telemetry, workspace safety boundaries, and sovereign identity
          </p>
        </div>

        <div className="flex items-center gap-2">
          {pingResult && (
            <span className="text-xs font-mono font-medium text-emerald-700 bg-[#edfcf2] border border-[#bbf0cf] px-2 py-0.5 rounded-md tabular-nums">
              {pingResult}
            </span>
          )}
          <button
            onClick={testPing}
            disabled={testingPing}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-[#dfe4eb] bg-white text-xs font-medium text-[#1a1a1c] hover:bg-[#f0f2f6] transition-colors cursor-pointer"
          >
            <RefreshCw className={`size-3.5 ${testingPing ? "animate-spin text-[#1677ff]" : "text-[#525866]"}`} />
            <span>Test ping</span>
          </button>
        </div>
      </div>

      {/* Main Settings Sections */}
      <div className="space-y-6">
        {/* Section 0: Software Updates & Engine Release Channel (Un-slopped Agency Craft) */}
        <SoftwareUpdateCard onNavigateTab={onNavigateTab} />

        {/* Section 1: Execution Pacing */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb] flex items-center justify-between bg-white">
            <div>
              <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
                Execution Speed & Pacing
              </h3>
              <p className="text-[11px] text-[#525866] mt-0.5">
                How fast Extra works through each step on your computer
              </p>
            </div>
            <span className="text-[10px] font-mono text-[#868c98] px-2 py-0.5 rounded bg-[#f0f2f6] border border-[#dfe4eb]">
              SOUL-Gateman
            </span>
          </div>

          <div className="divide-y divide-[#dfe4eb]">
            {[
              {
                mode: "turbo",
                icon: Zap,
                title: SPEED_MODE_META.turbo.label,
                desc: SPEED_MODE_META.turbo.desc,
                latency: SPEED_MODE_META.turbo.pace,
                recommended: SPEED_MODE_META.turbo.recommended,
              },
              {
                mode: "balanced",
                icon: Gauge,
                title: SPEED_MODE_META.balanced.label,
                desc: SPEED_MODE_META.balanced.desc,
                latency: SPEED_MODE_META.balanced.pace,
                recommended: SPEED_MODE_META.balanced.recommended,
              },
              {
                mode: "smart",
                icon: Shield,
                title: SPEED_MODE_META.smart.label,
                desc: SPEED_MODE_META.smart.desc,
                latency: SPEED_MODE_META.smart.pace,
                recommended: SPEED_MODE_META.smart.recommended,
              },
            ].map((item) => {
              const isSelected = speedMode === item.mode;
              const Icon = item.icon;
              return (
                <div
                  key={item.mode}
                  onClick={() => handleSpeedModeChange(item.mode as SpeedMode)}
                  className={`px-5 py-3.5 flex items-center justify-between gap-4 cursor-pointer transition-colors ${
                    isSelected ? "bg-[#f8f9fb]" : "hover:bg-[#fafbfc]"
                  }`}
                >
                  <div className="flex items-start gap-3.5 min-w-0">
                    <div
                      className={`size-8 rounded-lg flex items-center justify-center shrink-0 border ${
                        isSelected
                          ? "bg-white border-[#1677ff]/30 text-[#1677ff]"
                          : "bg-[#f0f2f6] border-[#dfe4eb] text-[#525866]"
                      }`}
                    >
                      <Icon className="size-4" />
                    </div>

                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-semibold text-[#1a1a1c]">
                          {item.title}
                        </span>
                        {item.recommended && (
                          <span className="text-[10px] font-medium text-[#1677ff] bg-[#eff6ff] border border-[#bfdbfe] px-1.5 py-0.2 rounded">
                            Recommended
                          </span>
                        )}
                        <span className="text-[10px] font-mono text-[#525866] bg-white border border-[#dfe4eb] px-1.5 py-0.2 rounded">
                          {item.latency}
                        </span>
                      </div>
                      <p className="text-[11px] text-[#525866] mt-0.5 line-clamp-1">
                        {item.desc}
                      </p>
                    </div>
                  </div>

                  <div className="flex items-center shrink-0">
                    <div
                      className={`size-4 rounded-full border flex items-center justify-center transition-colors ${
                        isSelected
                          ? "border-[#1677ff] bg-[#1677ff]"
                          : "border-[#ccd2dc] bg-white"
                      }`}
                    >
                      {isSelected && <span className="size-1.5 rounded-full bg-white" />}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        {/* Section 1B: On-Device Privacy Shield */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb]">
            <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
              On-Device Privacy &amp; Secret Shield
            </h3>
            <p className="text-[11px] text-[#525866] mt-0.5">
              Masks password fields, API keys, cards, and protected apps locally before frames or UI text reach any AI model
            </p>
          </div>

          <div className="divide-y divide-[#dfe4eb]">
            {[
              {
                mode: "standard" as const,
                icon: Shield,
                title: "Standard Shield",
                desc: "Blacks out OS password controls, masks API keys/OTPs/cards, and shields password managers.",
                badge: "< 2ms",
                recommended: true,
              },
              {
                mode: "strict" as const,
                icon: Lock,
                title: "Strict Shield",
                desc: "Also shields private chat/authenticator windows, redacts emails, and runs local OCR pixel masking if installed.",
                badge: "Maximum",
                recommended: false,
              },
              {
                mode: "off" as const,
                icon: Eye,
                title: "Disabled (Unredacted)",
                desc: "Passes raw local frames and accessibility text without on-device secret masking.",
                badge: "Opt-Out",
                recommended: false,
              },
            ].map((item) => {
              const isSelected = privacyShield === item.mode;
              const Icon = item.icon;
              return (
                <div
                  key={item.mode}
                  onClick={() => handlePrivacyShieldChange(item.mode)}
                  className={`px-5 py-3.5 flex items-center justify-between gap-4 cursor-pointer transition-colors ${
                    isSelected ? "bg-[#f8f9fb]" : "hover:bg-[#fafbfc]"
                  }`}
                >
                  <div className="flex items-start gap-3.5 min-w-0">
                    <div
                      className={`size-8 rounded-lg flex items-center justify-center shrink-0 border ${
                        isSelected
                          ? "bg-white border-[#1677ff]/30 text-[#1677ff]"
                          : "bg-[#f0f2f6] border-[#dfe4eb] text-[#525866]"
                      }`}
                    >
                      <Icon className="size-4" />
                    </div>

                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-semibold text-[#1a1a1c]">
                          {item.title}
                        </span>
                        {item.recommended && (
                          <span className="text-[10px] font-medium text-[#1677ff] bg-[#eff6ff] border border-[#bfdbfe] px-1.5 py-0.2 rounded">
                            Recommended
                          </span>
                        )}
                        <span className="text-[10px] font-mono text-[#525866] bg-white border border-[#dfe4eb] px-1.5 py-0.2 rounded">
                          {item.badge}
                        </span>
                      </div>
                      <p className="text-[11px] text-[#525866] mt-0.5 line-clamp-1">
                        {item.desc}
                      </p>
                    </div>
                  </div>

                  <div className="flex items-center shrink-0">
                    <div
                      className={`size-4 rounded-full border flex items-center justify-center transition-colors ${
                        isSelected
                          ? "border-[#1677ff] bg-[#1677ff]"
                          : "border-[#ccd2dc] bg-white"
                      }`}
                    >
                      {isSelected && <span className="size-1.5 rounded-full bg-white" />}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        {/* Section 1C: Unattended Wake Guard (P1.2) */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb] flex items-center justify-between gap-4">
            <div>
              <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
                Unattended Wake Guard
              </h3>
              <p className="text-[11px] text-[#525866] mt-0.5">
                Prevents OS sleep while autonomous runs execute, restoring normal sleep immediately on completion or Ctrl+Alt+Esc
              </p>
            </div>
            <button
              type="button"
              onClick={() => handleWakeGuardSave(!keepAwake, keepAwakeMode, keepAwakeRelay)}
              className={`px-3 py-1 rounded-lg border text-xs font-medium transition-colors cursor-pointer ${
                keepAwake
                  ? "bg-[#1677ff] border-[#1677ff] text-white hover:bg-[#0958d9]"
                  : "bg-white border-[#dfe4eb] text-[#525866] hover:bg-[#f0f2f6]"
              }`}
            >
              {keepAwake ? "Enabled" : "Disabled"}
            </button>
          </div>

          <div className="divide-y divide-[#dfe4eb]">
            {[
              {
                mode: "running" as const,
                icon: Power,
                title: "Keep System Awake (Allow Screen Lock)",
                desc: "Keeps CPU and active tasks running while permitting screen dimming/lock.",
                recommended: true,
              },
              {
                mode: "presenting" as const,
                icon: Zap,
                title: "Keep System & Display Awake",
                desc: "Also prevents screen blanking/lock during live visual captures and demos.",
                recommended: false,
              },
            ].map((opt) => {
              const isSelected = keepAwake && keepAwakeMode === opt.mode;
              const Icon = opt.icon;
              return (
                <div
                  key={opt.mode}
                  onClick={() => handleWakeGuardSave(true, opt.mode, keepAwakeRelay)}
                  className={`px-5 py-3.5 flex items-center justify-between gap-4 cursor-pointer transition-colors ${
                    isSelected ? "bg-[#f8f9fb]" : "hover:bg-[#fafbfc]"
                  }`}
                >
                  <div className="flex items-start gap-3.5 min-w-0">
                    <div
                      className={`size-8 rounded-lg flex items-center justify-center shrink-0 border ${
                        isSelected
                          ? "bg-white border-[#1677ff]/30 text-[#1677ff]"
                          : "bg-[#f0f2f6] border-[#dfe4eb] text-[#525866]"
                      }`}
                    >
                      <Icon className="size-4" />
                    </div>
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-semibold text-[#1a1a1c]">{opt.title}</span>
                        {opt.recommended && (
                          <span className="text-[10px] font-medium text-[#1677ff] bg-[#eff6ff] border border-[#bfdbfe] px-1.5 py-0.2 rounded">
                            Recommended
                          </span>
                        )}
                      </div>
                      <p className="text-[11px] text-[#525866] mt-0.5 line-clamp-1">{opt.desc}</p>
                    </div>
                  </div>
                  <div className="flex items-center shrink-0">
                    <div
                      className={`size-4 rounded-full border flex items-center justify-center transition-colors ${
                        isSelected ? "border-[#1677ff] bg-[#1677ff]" : "border-[#ccd2dc] bg-white"
                      }`}
                    >
                      {isSelected && <span className="size-1.5 rounded-full bg-white" />}
                    </div>
                  </div>
                </div>
              );
            })}

            <div className="px-5 py-3 flex items-center justify-between gap-4 bg-[#fafbfc]">
              <div>
                <div className="text-xs font-medium text-[#1a1a1c]">Keep Awake While Cloud Relay Idles</div>
                <div className="text-[11px] text-[#525866]">
                  Stay awake whenever Cloud Relay is connected, even between active tasks
                </div>
              </div>
              <input
                type="checkbox"
                checked={keepAwakeRelay}
                disabled={!keepAwake}
                onChange={(e) => handleWakeGuardSave(keepAwake, keepAwakeMode, e.target.checked)}
                className="size-4 accent-[#1677ff] cursor-pointer"
              />
            </div>
          </div>
        </section>

        {/* Section 1D: Local Action Firewall & Guardrails (P1.4) */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className="size-8 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb] text-[#1a1a1c] flex items-center justify-center shrink-0">
                <Shield className="size-4" />
              </div>
              <div>
                <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
                  App Firewall &amp; Guardrails
                </h3>
                <p className="text-[11px] text-[#525866] mt-0.5">
                  Blocks automation inside password managers, system tools, or restricted domains and gates bulk deletes
                </p>
              </div>
            </div>

            <div className="inline-flex rounded-lg border border-[#dfe4eb] bg-[#f8f9fb] p-0.5 text-[11px]">
              {(["enforce", "audit", "off"] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => handleSaveFirewall(m)}
                  className={`px-2.5 py-1 rounded-md font-medium capitalize transition-colors cursor-pointer ${
                    fwMode === m
                      ? "bg-white text-[#1677ff] shadow-2xs border border-[#dfe4eb]"
                      : "text-[#525866] hover:text-[#1a1a1c]"
                  }`}
                >
                  {m}
                </button>
              ))}
            </div>
          </div>

          <div className="p-5 space-y-3.5 text-xs">
            <div>
              <label className="block text-[11px] font-medium text-[#1a1a1c] mb-1">
                Blocked Processes (comma-separated)
              </label>
              <input
                type="text"
                value={fwProcesses}
                onChange={(e) => setFwProcesses(e.target.value)}
                placeholder="1password.exe, bitwarden.exe, keepass.exe, regedit.exe"
                className="w-full rounded-lg border border-[#dfe4eb] bg-[#fafbfc] px-3 py-2 font-mono text-[11px] text-[#1a1a1c] focus:bg-white focus:border-[#1677ff] focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#1a1a1c] mb-1">
                Blocked Window Title Patterns (comma-separated)
              </label>
              <input
                type="text"
                value={fwTitles}
                onChange={(e) => setFwTitles(e.target.value)}
                placeholder="1password, bitwarden, keepass, credential manager, windows security"
                className="w-full rounded-lg border border-[#dfe4eb] bg-[#fafbfc] px-3 py-2 font-mono text-[11px] text-[#1a1a1c] focus:bg-white focus:border-[#1677ff] focus:outline-none"
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="sm:col-span-2">
                <label className="block text-[11px] font-medium text-[#1a1a1c] mb-1">
                  Blocked Domains (IDN-normalized, comma-separated)
                </label>
                <input
                  type="text"
                  value={fwDomains}
                  onChange={(e) => setFwDomains(e.target.value)}
                  placeholder="chase.com, internal.corp"
                  className="w-full rounded-lg border border-[#dfe4eb] bg-[#fafbfc] px-3 py-2 font-mono text-[11px] text-[#1a1a1c] focus:bg-white focus:border-[#1677ff] focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-[11px] font-medium text-[#1a1a1c] mb-1">
                  Bulk Delete Gate (&ge; items)
                </label>
                <input
                  type="number"
                  min={1}
                  value={fwDeleteThreshold}
                  onChange={(e) => setFwDeleteThreshold(Number(e.target.value) || 5)}
                  className="w-full rounded-lg border border-[#dfe4eb] bg-[#fafbfc] px-3 py-2 font-mono text-[11px] text-[#1a1a1c] tabular-nums focus:bg-white focus:border-[#1677ff] focus:outline-none"
                />
              </div>
            </div>

            <div className="flex justify-end pt-1">
              <button
                type="button"
                onClick={() => handleSaveFirewall()}
                disabled={savingFirewall}
                className="px-3.5 py-1.5 rounded-lg bg-[#1677ff] hover:bg-[#0958d9] text-white text-xs font-medium transition-colors cursor-pointer disabled:opacity-60"
              >
                {savingFirewall ? "Saving..." : "Save Guardrails"}
              </button>
            </div>
          </div>
        </section>

        {/* Section 2: Sensory Telemetry & Halos */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb]">
            <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
              Sensory Feedback & Desktop Cues
            </h3>
            <p className="text-[11px] text-[#525866] mt-0.5">
              Live feedback channels providing real-time awareness during autonomous execution
            </p>
          </div>

          <div className="divide-y divide-[#dfe4eb]">
            <div className="px-5 py-3.5 flex items-center justify-between gap-4">
              <div>
                <div className="text-xs font-semibold text-[#1a1a1c]">Acoustic Chime</div>
                <div className="text-[11px] text-[#525866] mt-0.5">
                  Synthesized dual-tone glass marimba chord upon subtask completion or milestone resolution
                </div>
              </div>
              <button
                onClick={handleTestChimes}
                disabled={testingSound}
                className="px-3 py-1.5 rounded-lg border border-[#dfe4eb] bg-[#f8f9fb] hover:bg-[#eceff4] text-xs font-medium text-[#1a1a1c] flex items-center gap-1.5 cursor-pointer shrink-0 transition-colors"
              >
                <Volume2 className="size-3.5 text-[#525866]" />
                <span>Test chime</span>
              </button>
            </div>

            <div className="px-5 py-3.5 flex items-center justify-between gap-4">
              <div>
                <div className="text-xs font-semibold text-[#1a1a1c]">Desktop Halos & Glow</div>
                <div className="text-[11px] text-[#525866] mt-0.5">
                  Subtle ambient screen edge pulse and cursor ring indicating active computer-use
                </div>
              </div>
              <button
                onClick={handleTestIndicators}
                disabled={testingIndicators}
                className="px-3 py-1.5 rounded-lg border border-[#dfe4eb] bg-[#f8f9fb] hover:bg-[#eceff4] text-xs font-medium text-[#1a1a1c] flex items-center gap-1.5 cursor-pointer shrink-0 transition-colors"
              >
                <Eye className="size-3.5 text-[#525866]" />
                <span>Test halo</span>
              </button>
            </div>
          </div>
        </section>

        {/* Section 2b: Engine Daemon */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb] flex items-center justify-between">
            <div>
              <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
                Engine Daemon
              </h3>
              <p className="text-[11px] text-[#525866] mt-0.5">
                Local MCP engine on 127.0.0.1:8000 — powers telemetry, halos, and tool dispatch
              </p>
            </div>
            <span
              className={`text-[10px] font-mono px-2 py-0.5 rounded-md border ${
                engineState === "online"
                  ? "bg-[#edfcf2] text-[#0e8345] border-[#bbf0cf]"
                  : engineState === "auth-mismatch"
                    ? "bg-[#fff8e6] text-[#b7791f] border-[#f5dfa8]"
                    : "bg-[#fff1f2] text-[#e11d48] border-[#fecdd3]"
              }`}
            >
              {engineState === "online"
                ? "Online"
                : engineState === "auth-mismatch"
                  ? "Token mismatch"
                  : engineState === "offline"
                    ? "Offline"
                    : "Checking..."}
            </span>
          </div>

          <div className="divide-y divide-[#dfe4eb]">
            <div className="px-5 py-3.5 flex items-center justify-between gap-4">
              <div>
                <div className="text-xs font-semibold text-[#1a1a1c]">
                  {engineState === "online"
                    ? `Running${enginePid ? ` (pid ${enginePid})` : ""}`
                    : engineState === "auth-mismatch"
                      ? "Stale daemon holding the port"
                      : "Daemon not responding"}
                </div>
                <div className="text-[11px] text-[#525866] mt-0.5">
                  {engineState === "auth-mismatch"
                    ? "The engine is reachable but rejected this app's token. Restart replaces it with a fresh, authorized daemon."
                    : "Restart stops any orphaned daemon and starts a fresh one with this app's token."}
                </div>
              </div>
              <button
                onClick={handleRestartEngine}
                disabled={restartingEngine}
                className="px-3 py-1.5 rounded-lg border border-[#dfe4eb] bg-[#f8f9fb] hover:bg-[#eceff4] text-xs font-medium text-[#1a1a1c] flex items-center gap-1.5 cursor-pointer shrink-0 transition-colors disabled:opacity-60"
              >
                <RefreshCw className={`size-3.5 text-[#525866] ${restartingEngine ? "animate-spin" : ""}`} />
                <span>{restartingEngine ? "Restarting..." : "Restart engine"}</span>
              </button>
            </div>

            {engineLogTail.length > 0 && (
              <details className="px-5 py-3">
                <summary className="text-[11px] font-medium text-[#1677ff] cursor-pointer">
                  Engine log (last {engineLogTail.length} lines)
                </summary>
                <pre className="mt-2 max-h-40 overflow-auto rounded-lg bg-[#0a0d14] p-3 text-[10px] leading-relaxed font-mono text-[#c2c7d0] whitespace-pre-wrap">
                  {engineLogTail.join("\n")}
                </pre>
              </details>
            )}
          </div>
        </section>

        {/* Section 2c: System Startup & Cloud Connectivity */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb] flex items-center justify-between">
            <div>
              <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
                System Startup & Cloud Connectivity
              </h3>
              <p className="text-[11px] text-[#525866] mt-0.5">
                Windows login auto-start and persistent WebSocket relay tunnel for remote AI computer use
              </p>
            </div>
            <span
              className={`text-[10px] font-mono px-2 py-0.5 rounded-md border ${
                !isAuthenticated || isLocalOfflineMode || relayStatus?.status === "disabled"
                  ? "bg-[#f0f2f6] text-[#525866] border-[#dfe4eb]"
                  : relayStatus?.connected
                  ? "bg-[#edfcf2] text-[#0e8345] border-[#bbf0cf]"
                  : "bg-[#fff8e6] text-[#b7791f] border-[#f5dfa8]"
              }`}
            >
              {!isAuthenticated || isLocalOfflineMode || relayStatus?.status === "disabled"
                ? "Local Only"
                : relayStatus?.connected
                ? "Relay Active"
                : relayStatus?.status === "stopping"
                ? "Stopping..."
                : relayStatus?.status === "reconnecting"
                ? "Reconnecting..."
                : relayStatus?.status === "connecting"
                ? "Connecting..."
                : "Standby"}
            </span>
          </div>

          <div className="divide-y divide-[#dfe4eb]">
            {/* Windows Autostart */}
            <div className="px-5 py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
              <div>
                <div className="flex items-center gap-2">
                  <Power className="size-4 text-[#525866]" />
                  <span className="text-xs font-semibold text-[#1a1a1c]">
                    Launch Extra on Windows Startup
                  </span>
                  {autostartInfo?.enabled && (
                    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#edfcf2] text-[#0e8345] border border-[#bbf0cf]">
                      Enabled
                    </span>
                  )}
                </div>
                <p className="text-[11px] text-[#525866] mt-0.5">
                  Automatically launches the Extra engine daemon and interface minimized when Windows starts, keeping Cloud MCP continuously available for ChatGPT and Claude.
                </p>
                {(autostartInfo?.current_command || autostartInfo?.command) && (
                  <div className="mt-1.5 text-[10px] font-mono text-[#868c98] truncate max-w-xl">
                    HKCU\Software\Microsoft\Windows\CurrentVersion\Run\Extra
                  </div>
                )}
              </div>

              <button
                onClick={handleToggleAutostart}
                disabled={loadingAutostart || !autostartInfo}
                className={`px-3 py-1.5 rounded-lg border text-xs font-medium flex items-center gap-1.5 cursor-pointer shrink-0 transition-colors ${
                  autostartInfo?.enabled
                    ? "bg-[#fff1f2] border-[#fecdd3] text-[#e11d48] hover:bg-[#ffe4e6]"
                    : "bg-[#1677ff] border-[#1677ff] text-white hover:bg-[#125ecc]"
                } disabled:opacity-60`}
              >
                {loadingAutostart ? (
                  <>
                    <RefreshCw className="size-3.5 animate-spin" />
                    <span>Updating...</span>
                  </>
                ) : autostartInfo?.enabled ? (
                  <span>Disable Autostart</span>
                ) : (
                  <span>Enable Autostart</span>
                )}
              </button>
            </div>

            {/* Cloud Relay Tunnel */}
            <div className="px-5 py-3.5 space-y-3">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2">
                    <Cloud className="size-4 text-[#525866]" />
                    <span className="text-xs font-semibold text-[#1a1a1c]">
                      Cloud MCP Relay Tunnel
                    </span>
                    {isAuthenticated && relayStatus?.connected && !isLocalOfflineMode ? (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-[#edfcf2] text-[#0e8345] border border-[#bbf0cf]">
                        <span className="size-1.5 rounded-full bg-[#0e8345] animate-ping" />
                        Online (AWS ap-south-1)
                      </span>
                    ) : isAuthenticated && relayStatus?.status === "stopping" ? (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-[#fff8e6] text-[#b7791f] border border-[#f5dfa8]">
                        <span className="size-1.5 rounded-full bg-amber-500 animate-pulse" />
                        Stopping...
                      </span>
                    ) : isAuthenticated && (relayStatus?.status === "connecting" || relayStatus?.status === "reconnecting") && !isLocalOfflineMode ? (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-[#fff8e6] text-[#b7791f] border border-[#f5dfa8]">
                        <span className="size-1.5 rounded-full bg-amber-500 animate-pulse" />
                        {relayStatus?.status === "reconnecting" ? "Reconnecting..." : "Connecting..."}
                      </span>
                    ) : isAuthenticated && (isLocalOfflineMode || relayStatus?.status === "disabled") ? (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-[#f0f2f6] text-[#525866] border border-[#dfe4eb]">
                        <span className="size-1.5 rounded-full bg-[#868c98]" />
                        Sovereign Offline (Air-Gapped)
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-[#fff8e6] text-[#b7791f] border border-[#f5dfa8]">
                        <span className="size-1.5 rounded-full bg-amber-500 animate-pulse" />
                        Standby
                      </span>
                    )}
                  </div>
                  <p className="text-[11px] text-[#525866] mt-0.5">
                    Persistent outbound WebSocket tunnel to AWS Cloud Hub. Enables remote models to pilot this machine without port-forwarding or public IP exposure.
                  </p>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  {cloudPingResult && (
                    <span className="text-xs font-mono font-medium text-emerald-700 bg-[#edfcf2] border border-[#bbf0cf] px-2 py-0.5 rounded-md tabular-nums">
                      {cloudPingResult}
                    </span>
                  )}
                  {isAuthenticated && (
                    <button
                      onClick={handleTestCloudPing}
                      disabled={testingCloudPing || isLocalOfflineMode || !relayStatus?.connected}
                      className="px-2.5 py-1.5 rounded-lg border border-[#dfe4eb] bg-white hover:bg-[#f8f9fb] text-xs font-medium text-[#1a1a1c] flex items-center gap-1.5 cursor-pointer transition-colors disabled:opacity-50 disabled:cursor-not-allowed shadow-2xs"
                      title="Test live roundtrip ping to AWS Hub"
                    >
                      <Radio className={`size-3.5 ${testingCloudPing ? "animate-spin text-[#1677ff]" : "text-[#525866]"}`} />
                      <span>Ping Hub</span>
                    </button>
                  )}
                  {isAuthenticated && (
                    relayStatus?.connected && !isLocalOfflineMode ? (
                      <button
                        onClick={handleStopRelay}
                        disabled={loadingRelayAction}
                        className="px-2.5 py-1.5 rounded-lg border border-[#fecdd3] bg-[#fff1f2] hover:bg-[#ffe4e6] text-[#e11d48] text-xs font-semibold flex items-center gap-1.5 cursor-pointer transition-colors shadow-2xs"
                      >
                        <span>{loadingRelayAction ? "Disconnecting..." : "Disconnect"}</span>
                      </button>
                    ) : (
                      <button
                        onClick={handleStartRelay}
                        disabled={loadingRelayAction}
                        className="px-2.5 py-1.5 rounded-lg bg-[#1677ff] hover:bg-[#125ecc] text-white text-xs font-semibold flex items-center gap-1.5 cursor-pointer transition-colors shadow-2xs"
                      >
                        <span>{loadingRelayAction ? "Connecting..." : "Connect Relay"}</span>
                      </button>
                    )
                  )}
                </div>
              </div>

              {/* URL & Endpoint Box */}
              {isAuthenticated ? (
                <div className="flex items-center justify-between gap-3 p-2.5 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb]">
                  <div className="min-w-0 flex items-center gap-2">
                    <span className="text-[10px] font-mono uppercase tracking-wider text-[#868c98] shrink-0 font-medium">
                      Cloud MCP URL:
                    </span>
                    <span className="font-mono text-xs text-[#1a1a1c] truncate select-all">
                      {relayStatus?.cloud_mcp_url || (relayToken ? `https://extra.yantraos.com/mcp?key=${relayToken}` : "https://extra.yantraos.com/sse")}
                    </span>
                  </div>
                  <button
                    onClick={handleCopyCloudMcpUrl}
                    className="px-2.5 py-1 rounded-md border border-[#dfe4eb] bg-white hover:bg-[#f0f2f6] text-[11px] font-medium text-[#1a1a1c] flex items-center gap-1.5 cursor-pointer shrink-0 transition-colors"
                  >
                    {copiedCloudMcpUrl ? (
                      <>
                        <Check className="size-3 text-emerald-600" />
                        <span className="text-emerald-700">Copied</span>
                      </>
                    ) : (
                      <>
                        <Copy className="size-3 text-[#525866]" />
                        <span>Copy URL</span>
                      </>
                    )}
                  </button>
                </div>
              ) : (
                <div className="p-3 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb] flex items-center justify-between gap-3">
                  <div className="text-[11px] text-[#525866]">
                    Cloud Relay is completely dormant in Sovereign Local Mode. Sign in to connect to AWS Hub and allow ChatGPT / Claude to pilot your PC.
                  </div>
                  <button
                    onClick={openAuthModal}
                    className="px-3 py-1.5 rounded-lg bg-[#1677ff] text-white text-xs font-medium hover:bg-[#125ecc] transition-colors shrink-0 cursor-pointer"
                  >
                    Sign In
                  </button>
                </div>
              )}
            </div>
          </div>
        </section>

        {/* Section 3: Safety & Boundaries */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb] flex items-center justify-between">
            <div>
              <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
                Safety & Sandbox Boundaries
              </h3>
              <p className="text-[11px] text-[#525866] mt-0.5">
                Hardware interlocks, emergency stops, and filesystem access controls
              </p>
            </div>
            <span className="text-[10px] font-mono px-2 py-0.5 rounded-md bg-[#edfcf2] text-[#0e8345] border border-[#bbf0cf]">
              CFA Enforced
            </span>
          </div>

          <div className="divide-y divide-[#dfe4eb]">
            {/* Kill Switch */}
            <div className="px-5 py-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-xs font-semibold text-[#1a1a1c]">Hardware Kill Switch</span>
                  <kbd className="px-1.5 py-0.5 rounded bg-[#f0f2f6] border border-[#dfe4eb] text-[10px] font-mono text-[#525866]">
                    Ctrl + Alt + Esc
                  </kbd>
                </div>
                <p className="text-[11px] text-[#525866] mt-0.5">
                  Instantly releases all Win32 hardware hooks, aborts dispatch loops, and halts execution immediately
                </p>
              </div>

              <div>
                {!isPanicActive ? (
                  <button
                    onClick={panicStop}
                    className="px-3.5 py-1.5 rounded-lg bg-[#fff1f2] hover:bg-[#ffe4e6] text-[#e11d48] border border-[#fecdd3] text-xs font-medium transition-colors cursor-pointer shrink-0"
                  >
                    Freeze engine
                  </button>
                ) : (
                  <button
                    onClick={resumePilot}
                    className="px-3.5 py-1.5 rounded-lg bg-[#1a1a1c] hover:bg-[#2c3038] text-white text-xs font-medium transition-colors cursor-pointer shrink-0 flex items-center gap-1.5"
                  >
                    <Play className="size-3 fill-current" />
                    <span>Resume pilot</span>
                  </button>
                )}
              </div>
            </div>

            {/* Workspace Directory */}
            <div className="px-5 py-4 space-y-2">
              <div className="flex items-center justify-between">
                <div>
                  <span className="text-xs font-semibold text-[#1a1a1c]">Workspace Directory</span>
                  <p className="text-[11px] text-[#525866] mt-0.5">
                    Safe local folder isolated from Windows Defender Controlled Folder Access restrictions
                  </p>
                </div>
                <button
                  onClick={handleCopyWorkspacePath}
                  className="px-2.5 py-1 rounded-md border border-[#dfe4eb] bg-white hover:bg-[#f8f9fb] text-[11px] font-medium text-[#1a1a1c] flex items-center gap-1.5 cursor-pointer transition-colors"
                >
                  {copiedPath ? (
                    <>
                      <Check className="size-3 text-emerald-600" />
                      <span className="text-emerald-700">Copied</span>
                    </>
                  ) : (
                    <>
                      <Copy className="size-3 text-[#525866]" />
                      <span>Copy path</span>
                    </>
                  )}
                </button>
              </div>

              <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb]">
                <FolderOpen className="size-4 text-[#868c98] shrink-0" />
                <span className="font-mono text-xs text-[#1a1a1c] truncate select-all">
                  {workspacePath}
                </span>
              </div>
            </div>
          </div>
        </section>

        {/* Section 4: Interface & Account */}
        <section className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden">
          <div className="px-5 py-4 border-b border-[#dfe4eb] flex items-center justify-between">
            <div>
              <h3 className="text-xs font-semibold text-[#1a1a1c] tracking-tight">
                Interface & Sovereign Identity
              </h3>
              <p className="text-[11px] text-[#525866] mt-0.5">
                Local telemetry and optional relay passkey for remote cloud coordination
              </p>
            </div>
            <div className="flex items-center gap-1.5 text-[11px] text-[#0e8345] font-medium">
              <span className="size-1.5 rounded-full bg-[#0e8345]" />
              <span>Sovereign Local Mode</span>
            </div>
          </div>

          <div className="px-5 py-4">
            {isAuthenticated && user ? (
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 p-3 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb]">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-semibold text-[#1a1a1c]">{user.username}</span>
                    <span className="text-[11px] text-[#525866]">{user.email}</span>
                  </div>
                  {relayToken && (
                    <div className="text-[11px] font-mono text-[#868c98] mt-1 flex flex-wrap items-center gap-2">
                      <span className="flex items-center gap-1.5">
                        <Key className="size-3.5 text-[#525866]" />
                        <span>{relayToken.slice(0, 16)}••••••••</span>
                      </span>
                      {user.token_rotated_at && (
                        <span className="text-[10px] text-[#868c98]">
                          (Rotated {new Date(user.token_rotated_at * 1000).toLocaleDateString()})
                        </span>
                      )}
                    </div>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <button
                    onClick={handleSyncCloudCredentials}
                    disabled={refreshingProfile}
                    className="px-2.5 py-1.5 rounded-lg bg-white border border-[#dfe4eb] text-xs font-medium text-[#1a1a1c] hover:bg-[#eceff4] flex items-center gap-1.5 cursor-pointer transition-colors"
                    title="Fetch latest profile and rotated keys from cloud"
                  >
                    <RefreshCw className={`size-3.5 text-[#525866] ${refreshingProfile ? "animate-spin" : ""}`} />
                    <span>{refreshingProfile ? "Syncing..." : "Sync"}</span>
                  </button>

                  {relayToken && (
                    <button
                      onClick={handleRotatePasskey}
                      disabled={rotatingKey}
                      className={`px-2.5 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 cursor-pointer transition-colors ${
                        armRotateKey
                          ? "bg-[#e11d48] text-white hover:bg-[#be123c]"
                          : "bg-white border border-[#dfe4eb] text-[#1a1a1c] hover:bg-[#eceff4]"
                      }`}
                      title="Rotate computer link passkey"
                    >
                      <RefreshCw className={`size-3.5 ${rotatingKey ? "animate-spin" : ""}`} />
                      <span>{rotatingKey ? "Rotating..." : armRotateKey ? "Confirm?" : "Rotate"}</span>
                    </button>
                  )}

                  {relayToken && (
                    <button
                      onClick={handleCopyPasskey}
                      className="px-2.5 py-1.5 rounded-lg bg-white border border-[#dfe4eb] text-xs font-medium text-[#1a1a1c] hover:bg-[#eceff4] flex items-center gap-1.5 cursor-pointer transition-colors"
                      title="Copy passkey"
                    >
                      {copiedToken ? (
                        <>
                          <Check className="size-3.5 text-emerald-600" />
                          <span>Copied</span>
                        </>
                      ) : (
                        <>
                          <Copy className="size-3.5 text-[#525866]" />
                          <span>Copy token</span>
                        </>
                      )}
                    </button>
                  )}
                  <button
                    onClick={logout}
                    className="px-2.5 py-1.5 rounded-lg border border-[#fecdd3] bg-[#fff1f2] hover:bg-[#ffe4e6] text-[#e11d48] text-xs font-medium flex items-center gap-1.5 cursor-pointer transition-colors"
                    title="Sign out"
                  >
                    <LogOut className="size-3.5" />
                    <span>Sign out</span>
                  </button>
                </div>
              </div>
            ) : (
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 p-3 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb]">
                <div className="flex items-center gap-3">
                  <div className="size-8 rounded-lg bg-white border border-[#dfe4eb] flex items-center justify-center shrink-0 text-[#0e8345]">
                    <Shield className="size-4" />
                  </div>
                  <div>
                    <div className="text-xs font-semibold text-[#1a1a1c]">
                      Air-Gapped Local Operation
                    </div>
                    <div className="text-[11px] text-[#525866] mt-0.5">
                      All telemetry and tool actuation run on local loopback. No cloud account required.
                    </div>
                  </div>
                </div>

                <button
                  onClick={() => {
                    soundEngine.playTick();
                    openAuthModal();
                  }}
                  className="flex items-center justify-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-[#1a1a1c] hover:bg-[#2c3038] text-white text-xs font-medium transition-colors cursor-pointer shrink-0"
                >
                  <Lock className="size-3.5" />
                  <span>Connect Cloud Hub</span>
                </button>
              </div>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
