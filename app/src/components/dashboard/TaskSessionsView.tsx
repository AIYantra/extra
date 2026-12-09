import { useState, useEffect } from "react";
import {
  Search,
  Download,
  RefreshCw,
  CheckCircle2,
  Zap,
  Cpu,
  Monitor,
  Check,
  ChevronDown,
  FileCheck2,
  FolderArchive,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { LineageVaultCard } from "./LineageVaultCard";
import {
  extraDataService,
  type RealSessionRow,
  type RealTelemetry,
  type ReceiptChainStatus,
} from "../../services/extraDataService";
import { soundEngine } from "../../utils/sound";
import { toast } from "sonner";

export function TaskSessionsView({
  initialSessions = [],
}: {
  initialSessions?: RealSessionRow[];
} = {}) {
  const [activeHistoryTab, setActiveHistoryTab] = useState<"ledger" | "deliverables">("ledger");
  const [sessions, setSessions] = useState<RealSessionRow[]>(initialSessions);
  const [telemetry, setTelemetry] = useState<RealTelemetry | null>(null);
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("All");
  const [selectedSession, setSelectedSession] = useState<RealSessionRow | null>(null);
  const [confirmRollback, setConfirmRollback] = useState(false);
  const [rollingBack, setRollingBack] = useState(false);
  const [chainStatus, setChainStatus] = useState<ReceiptChainStatus | null>(null);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [exported, setExported] = useState(false);

  const loadData = async () => {
    setIsRefreshing(true);
    try {
      const [sList, tel, chain] = await Promise.all([
        extraDataService.fetchSessions(),
        extraDataService.fetchTelemetry(),
        extraDataService.fetchReceiptChainStatus(),
      ]);
      setSessions(sList);
      setTelemetry(tel);
      setChainStatus(chain);
    } catch (e) {
      console.error(e);
    } finally {
      setIsRefreshing(false);
    }
  };

  useEffect(() => {
    loadData();
  }, []);

  const handleExport = () => {
    soundEngine.playTick();
    const dataStr = "data:text/json;charset=utf-8," + encodeURIComponent(JSON.stringify(sessions, null, 2));
    const dlAnchorElem = document.createElement("a");
    dlAnchorElem.setAttribute("href", dataStr);
    dlAnchorElem.setAttribute("download", `extra_task_sessions_${Date.now()}.json`);
    dlAnchorElem.click();
    setExported(true);
    toast.success("Ledger exported");
    setTimeout(() => setExported(false), 2000);
  };

  const getAppIcon = (app?: string) => {
    const lower = String(app || "").toLowerCase();
    if (lower.includes("paint") || lower.includes("art")) return Monitor;
    if (lower.includes("calc")) return Zap;
    if (lower.includes("chrome") || lower.includes("web")) return Monitor;
    return Cpu;
  };

  const filteredSessions = sessions.filter((s) => {
    const title = String(s.title ?? "").toLowerCase();
    const app = String(s.app ?? "").toLowerCase();
    const location = String(s.location ?? "").toLowerCase();
    const status = String(s.status ?? "").toLowerCase();
    const q = search.toLowerCase();
    const matchesSearch = title.includes(q) || app.includes(q) || location.includes(q);
    const matchesStatus = statusFilter === "All" || status === statusFilter.toLowerCase();
    return matchesSearch && matchesStatus;
  });

  const successCount = sessions.filter(
    (s) => String(s.status ?? "").toLowerCase() === "success"
  ).length;
  const successRate = sessions.length > 0 ? `${((successCount / sessions.length) * 100).toFixed(1)}%` : "100%";

  const metrics = [
    {
      title: "Missions Completed",
      value: telemetry
        ? Number(telemetry.tasks_completed ?? 0).toLocaleString()
        : sessions.length
        ? sessions.length.toLocaleString()
        : "—",
      icon: CheckCircle2,
    },
    {
      title: "Hardware Dispatches",
      value: telemetry ? Number(telemetry.actions_dispatched ?? 0).toLocaleString() : "—",
      icon: Zap,
    },
    {
      title: "Context Tokens Saved",
      value: telemetry ? `${(Number(telemetry.total_tokens_saved ?? 0) / 1000000).toFixed(1)}M` : "—",
      icon: Cpu,
    },
    {
      title: "Success Reliability",
      value: successRate,
      icon: ShieldCheck,
    },
  ];

  return (
    <div className="space-y-4 pb-12 animate-in fade-in duration-150">
      {/* Calm Unboxed Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-[#dfe4eb] select-none">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-[#0a0d14] tracking-tight">
              Task Sessions History
            </h2>
            <span className="text-[10px] font-mono text-[#525866] bg-[#f8f9fb] border border-[#dfe4eb] px-1.5 py-0.5 rounded-md tabular-nums">
              {filteredSessions.length !== sessions.length
                ? `${filteredSessions.length} of ${sessions.length}`
                : `${sessions.length || telemetry?.tasks_completed || 0} tasks`}
            </span>
            {chainStatus && chainStatus.count > 0 && (
              <span
                title={
                  chainStatus.valid
                    ? `SHA-256 hash chain verified (${chainStatus.count} receipts, head ${chainStatus.head_hash.slice(0, 12)}...)`
                    : `Receipt chain integrity broken at entry #${chainStatus.broken_index}: ${chainStatus.reason}`
                }
                className={`inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded-md border tabular-nums ${
                  chainStatus.valid
                    ? "text-[#1677ff] bg-[#eff6ff] border-[#bfdbfe]"
                    : "text-[#d93025] bg-[#fef2f2] border-[#fecaca]"
                }`}
              >
                {chainStatus.valid ? (
                  <>
                    <ShieldCheck className="size-3" />
                    <span>Chain Verified ({chainStatus.count})</span>
                  </>
                ) : (
                  <>
                    <ShieldAlert className="size-3" />
                    <span>Chain Broken (#{chainStatus.broken_index})</span>
                  </>
                )}
              </span>
            )}
          </div>
          <p className="text-xs text-[#525866] mt-0.5">
            Verified local execution ledger across desktop applications
          </p>
        </div>

        <div className="flex items-center gap-2">
          {/* Search */}
          <div className="relative w-36 sm:w-44">
            <Search className="size-3.5 text-[#868c98] absolute left-2.5 top-2 pointer-events-none" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter..."
              className="w-full pl-7 pr-2.5 py-1 rounded-lg border border-[#dfe4eb] text-xs text-[#0a0d14] bg-white placeholder-[#868c98] hover:border-[#ccd2dc] focus:border-[#1677ff] focus:outline-none transition-colors"
            />
          </div>

          {/* Status Dropdown */}
          <div className="relative">
            <select
              value={statusFilter}
              onChange={(e) => {
                soundEngine.playTick();
                setStatusFilter(e.target.value);
              }}
              className="appearance-none pl-2.5 pr-6 py-1 rounded-lg border border-[#dfe4eb] text-xs font-medium text-[#0a0d14] bg-white hover:border-[#ccd2dc] focus:border-[#1677ff] focus:outline-none transition-colors cursor-pointer"
            >
              <option value="All">All</option>
              <option value="Success">Success</option>
              <option value="Failed">Failed</option>
            </select>
            <ChevronDown className="size-3 text-[#868c98] absolute right-2 top-2 pointer-events-none" />
          </div>

          {/* Export Button */}
          <button
            onClick={handleExport}
            className="flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[#dfe4eb] bg-white hover:bg-[#f8f9fb] text-[#0a0d14] text-xs font-medium shadow-2xs transition-colors cursor-pointer shrink-0"
          >
            {exported ? <Check className="size-3 text-[#0e8345]" /> : <Download className="size-3 text-[#525866]" />}
            <span>{exported ? "Exported" : "Export"}</span>
          </button>

          {/* Refresh */}
          <button
            onClick={loadData}
            className="p-1 rounded-lg border border-[#dfe4eb] bg-white text-[#868c98] hover:text-[#0a0d14] hover:bg-[#f8f9fb] cursor-pointer transition-colors"
            title="Refresh"
          >
            <RefreshCw className={`size-3.5 ${isRefreshing ? "animate-spin text-[#1677ff]" : ""}`} />
          </button>
        </div>
      </div>

      {/* Metrics Strip */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {metrics.map((m) => {
          return (
            <div
              key={m.title}
              className="p-3.5 rounded-xl bg-white border border-[#dfe4eb] shadow-2xs"
            >
              <span className="text-xs text-[#525866] block">{m.title}</span>
              <div className="text-2xl font-semibold tracking-tight text-[#0a0d14] tabular-nums mt-1">
                {m.value}
              </div>
            </div>
          );
        })}
      </div>

      {/* Sub-tab Switcher: Sessions Ledger vs Deliverables Vault */}
      <div className="flex items-center gap-2 border-b border-[#dfe4eb] pb-2">
        <button
          type="button"
          onClick={() => {
            soundEngine.playTick();
            setActiveHistoryTab("ledger");
          }}
          className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors cursor-pointer ${
            activeHistoryTab === "ledger"
              ? "bg-[#1a1a1c] text-white shadow-xs"
              : "text-[#525866] hover:text-[#1a1a1c] hover:bg-[#f4f5f8]"
          }`}
        >
          <FileCheck2 className="size-3.5" />
          <span>Execution Ledger</span>
          <span className={`text-[10px] font-mono px-1.5 py-0.2 rounded ${activeHistoryTab === "ledger" ? "bg-white/20 text-white" : "bg-[#f4f5f8] text-[#868c98]"}`}>
            {filteredSessions.length}
          </span>
        </button>

        <button
          type="button"
          onClick={() => {
            soundEngine.playTick();
            setActiveHistoryTab("deliverables");
          }}
          className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors cursor-pointer ${
            activeHistoryTab === "deliverables"
              ? "bg-[#1a1a1c] text-white shadow-xs"
              : "text-[#525866] hover:text-[#1a1a1c] hover:bg-[#f4f5f8]"
          }`}
        >
          <FolderArchive className="size-3.5" />
          <span>Deliverables Vault</span>
        </button>
      </div>

      {activeHistoryTab === "deliverables" ? (
        <LineageVaultCard />
      ) : (
        /* Main Table Card */
        <div className="p-3.5 rounded-xl bg-white border border-[#dfe4eb] shadow-2xs space-y-3">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-[#dfe4eb] text-[11px] font-medium text-[#868c98]">
                <th className="py-2 px-2.5">Session Intent</th>
                <th className="py-2 px-2.5">App</th>
                <th className="py-2 px-2.5">Mechanism</th>
                <th className="py-2 px-2.5">Status</th>
                <th className="py-2 px-2.5">Duration</th>
                <th className="py-2 px-2.5">Timestamp</th>
                <th className="py-2 px-2.5 text-right">Tokens Saved</th>
              </tr>
            </thead>

            <tbody className="divide-y divide-[#dfe4eb]/60">
              {filteredSessions.map((session) => {
                const safeApp = session.app || "System";
                const safeTitle = String(session.title ?? "Untitled mission").replace(/^Mission:\s*/i, "");
                const safeStatus = session.status || "Success";
                const Icon = getAppIcon(safeApp);
                const isSuccess = String(safeStatus).toLowerCase() === "success";

                return (
                  <tr
                    key={session.id}
                    onClick={() => {
                      soundEngine.playTick();
                      setConfirmRollback(false);
                      setSelectedSession(session);
                    }}
                    className="hover:bg-[#f8f9fb] transition-colors cursor-pointer group"
                  >
                    <td className="py-2.5 px-2.5 font-medium text-[#0a0d14] group-hover:text-[#1677ff] transition-colors">
                      {safeTitle}
                    </td>

                    <td className="py-2.5 px-2.5 text-[#525866]">
                      <span className="flex items-center gap-1.5">
                        <Icon className="size-3.5 text-[#525866]" />
                        <span>{safeApp}</span>
                      </span>
                    </td>

                    <td className="py-2.5 px-2.5 font-mono text-[11px] text-[#868c98]">
                      {session.location || "local"}
                    </td>

                    <td className="py-2.5 px-2.5">
                      <span className="inline-flex items-center gap-1.5 text-xs text-[#525866] font-normal">
                        <span
                          className={`size-1.5 rounded-full ${
                            isSuccess ? "bg-[#0e8345]" : "bg-[#d93025]"
                          }`}
                        />
                        <span>{safeStatus}</span>
                        {session.receipt_hash && (
                          <span
                            title={
                              chainStatus && !chainStatus.valid
                                ? `Receipt Chain Warning (${chainStatus.reason || "integrity check failed"})`
                                : `Execution Receipt (${session.receipt_hash.slice(0, 10)}...)`
                            }
                            className={`inline-flex items-center ${
                              chainStatus && !chainStatus.valid
                                ? "text-[#d93025]"
                                : session.claims_passed === false
                                ? "text-[#b45309]"
                                : "text-[#1677ff]"
                            }`}
                          >
                            {chainStatus && !chainStatus.valid ? (
                              <ShieldAlert className="size-3.5" />
                            ) : (
                              <ShieldCheck className="size-3.5" />
                            )}
                          </span>
                        )}
                      </span>
                    </td>

                    <td className="py-2.5 px-2.5 text-[#0a0d14] font-mono text-xs tabular-nums">
                      {session.duration || "—"}
                    </td>

                    <td className="py-2.5 px-2.5 text-[#868c98] font-mono text-[11px] tabular-nums">
                      {session.date || "—"}
                    </td>

                    <td className="py-2.5 px-2.5 text-right font-mono text-xs font-medium text-[#525866] tabular-nums">
                      {Number(session.tokens_saved ?? 0).toLocaleString()}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    )}

      {/* Selected Session Modal */}
      {selectedSession && (
        <div className="fixed inset-0 bg-black/40 backdrop-blur-2xs flex items-center justify-center p-4 z-50 animate-in fade-in duration-150">
          <div className="w-full max-w-sm p-4 rounded-xl bg-white border border-[#dfe4eb] shadow-xl space-y-3">
            <div className="flex items-center justify-between pb-2 border-b border-[#dfe4eb]">
              <div>
                <h3 className="font-semibold text-xs text-[#0a0d14]">Session Details</h3>
                <p className="text-[11px] text-[#868c98] font-mono mt-0.5">{selectedSession.id}</p>
              </div>
              <button
                onClick={() => setSelectedSession(null)}
                className="size-6 rounded-md bg-[#f8f9fb] hover:bg-[#eceff4] text-[#525866] hover:text-[#0a0d14] flex items-center justify-center text-xs cursor-pointer transition-colors"
              >
                ✕
              </button>
            </div>

            <div className="space-y-1.5 text-xs">
              <div className="flex justify-between py-0.5 border-b border-[#dfe4eb]/60">
                <span className="text-[#868c98]">Title:</span>
                <span className="font-medium text-[#0a0d14]">{selectedSession.title}</span>
              </div>
              <div className="flex justify-between py-0.5 border-b border-[#dfe4eb]/60">
                <span className="text-[#868c98]">Target:</span>
                <span className="font-medium text-[#0a0d14]">{selectedSession.app}</span>
              </div>
              <div className="flex justify-between py-0.5 border-b border-[#dfe4eb]/60">
                <span className="text-[#868c98]">Mechanism:</span>
                <span className="font-mono text-[#525866]">{selectedSession.location}</span>
              </div>
              <div className="flex justify-between py-0.5 border-b border-[#dfe4eb]/60">
                <span className="text-[#868c98]">Status:</span>
                <span className="font-mono text-[#0e8345]">{selectedSession.status}</span>
              </div>
              <div className="flex justify-between py-0.5 border-b border-[#dfe4eb]/60">
                <span className="text-[#868c98]">Duration:</span>
                <span className="font-mono text-[#0a0d14] tabular-nums">{selectedSession.duration}</span>
              </div>
              <div className="flex justify-between py-0.5 border-b border-[#dfe4eb]/60">
                <span className="text-[#868c98]">Tokens Saved:</span>
                <span className="font-mono font-medium text-[#0a0d14] tabular-nums">
                  +{Number(selectedSession.tokens_saved ?? 0).toLocaleString()}
                </span>
              </div>
              <div className="flex justify-between py-0.5">
                <span className="text-[#868c98]">Timestamp:</span>
                <span className="font-mono text-[#525866] tabular-nums">{selectedSession.date}</span>
              </div>

              {selectedSession.receipt_hash && (
                <div className="pt-2 mt-2 border-t border-[#dfe4eb] space-y-1.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-medium text-[#1677ff]">
                    <ShieldCheck className="size-3.5" />
                    <span>Verified Execution Receipt</span>
                  </div>
                  <div className="flex justify-between py-0.5 border-b border-[#dfe4eb]/60">
                    <span className="text-[#868c98]">Receipt Hash:</span>
                    <span
                      title={selectedSession.receipt_hash}
                      className="font-mono text-[#0a0d14] tabular-nums"
                    >
                      {selectedSession.receipt_hash.slice(0, 12)}...
                      {selectedSession.receipt_hash.slice(-6)}
                    </span>
                  </div>
                  {(selectedSession.before_window || selectedSession.after_window) && (
                    <div className="flex justify-between gap-3 py-0.5 border-b border-[#dfe4eb]/60">
                      <span className="text-[#868c98] shrink-0">Window Delta:</span>
                      <span className="font-mono text-[#525866] truncate text-right">
                        {selectedSession.before_window || "—"} {"->"}{" "}
                        {selectedSession.after_window || "—"}
                      </span>
                    </div>
                  )}
                  <div className="flex justify-between py-0.5">
                    <span className="text-[#868c98]">Workspace Diff:</span>
                    <span className="font-mono text-[#0a0d14] tabular-nums">
                      {selectedSession.files_changed_count ?? 0} changed
                      {(selectedSession.files_created?.length ||
                        selectedSession.files_modified?.length ||
                        selectedSession.files_deleted?.length)
                        ? ` (+${selectedSession.files_created?.length ?? 0} / ~${selectedSession.files_modified?.length ?? 0} / -${selectedSession.files_deleted?.length ?? 0})`
                        : ""}
                    </span>
                  </div>
                  {selectedSession.claims_passed !== undefined && (
                    <div className="flex justify-between py-0.5 border-t border-[#dfe4eb]/60">
                      <span className="text-[#868c98]">Claims Audit:</span>
                      <span
                        className={`font-mono ${
                          selectedSession.claims_passed ? "text-[#0e8345]" : "text-[#d93025]"
                        }`}
                      >
                        {selectedSession.claims_passed ? "Passed" : "Deficit"}
                      </span>
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="pt-1.5 space-y-2">
              {selectedSession.snapshot_id && (
                confirmRollback ? (
                  <div className="p-2.5 rounded-lg bg-[#fef2f2] border border-[#fecaca] space-y-2">
                    <div className="text-[11px] text-[#991b1b] font-medium">
                      Restore workspace to pre-run snapshot ({selectedSession.snapshot_id})? New files added during the run will be removed.
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={rollingBack}
                        onClick={async () => {
                          if (!selectedSession.snapshot_id) return;
                          soundEngine.playTick();
                          setRollingBack(true);
                          const rb = await extraDataService.rollbackSnapshot(selectedSession.snapshot_id);
                          setRollingBack(false);
                          if (rb.success) {
                            soundEngine.playSuccessChime();
                            toast.success(
                              `Workspace restored (${rb.restored_count ?? 0} restored, ${rb.removed_count ?? 0} removed)`
                            );
                            setConfirmRollback(false);
                            setSelectedSession(null);
                            loadData();
                          } else {
                            toast.error(rb.error || "Rollback failed");
                          }
                        }}
                        className="flex-1 py-1.5 rounded-md bg-[#d93025] hover:bg-[#b91c1c] text-white text-xs font-medium cursor-pointer disabled:opacity-60"
                      >
                        {rollingBack ? "Restoring..." : "Confirm Restore"}
                      </button>
                      <button
                        type="button"
                        disabled={rollingBack}
                        onClick={() => setConfirmRollback(false)}
                        className="px-3 py-1.5 rounded-md border border-[#dfe4eb] bg-white hover:bg-[#f8f9fb] text-[#525866] text-xs font-medium cursor-pointer"
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => {
                      soundEngine.playTick();
                      setConfirmRollback(true);
                    }}
                    className="w-full py-1.5 rounded-lg border border-[#dfe4eb] bg-[#f8f9fb] hover:bg-[#eceff4] text-[#0a0d14] font-medium text-xs transition-colors cursor-pointer inline-flex items-center justify-center gap-1.5"
                  >
                    <RotateCcw className="size-3.5 text-[#525866]" />
                    <span>Rollback Run ({selectedSession.snapshot_id.slice(0, 14)})</span>
                  </button>
                )
              )}
              <button
                onClick={() => {
                  setConfirmRollback(false);
                  setSelectedSession(null);
                }}
                className="w-full py-1.5 rounded-lg bg-[#1677ff] hover:bg-[#0958d9] text-white font-medium text-xs transition-colors cursor-pointer"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
