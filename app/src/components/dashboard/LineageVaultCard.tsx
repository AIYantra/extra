import { useState, useMemo, useEffect, useRef } from "react";
import {
  FileText,
  Archive,
  Image as ImageIcon,
  Code,
  Clock,
  ShieldCheck,
  FolderOpen,
  Copy,
  Check,
  FileSpreadsheet,
  ExternalLink,
  Search,
  Cloud,
  RefreshCw,
  Upload,
  Trash2,
  Lock,
} from "lucide-react";
import { Tooltip, TooltipTrigger, TooltipContent } from "@/components/ui/tooltip";
import { toast } from "sonner";
import { useEngineStore } from "../../store/useEngineStore";
import { telemetryClient } from "../../services/telemetryClient";
import {
  extraDataService,
  type VaultManifestResponse,
} from "../../services/extraDataService";
import { buildDeliverableVaultKey } from "../../utils/vaultKeys";

export { buildDeliverableVaultKey };

export function LineageVaultCard() {
  const deliverables = useEngineStore((state) => state.deliverables);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [revealingId, setRevealingId] = useState<string | null>(null);
  const [filterType, setFilterType] = useState<string>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [vaultManifest, setVaultManifest] = useState<VaultManifestResponse | null>(null);
  const [loadingVault, setLoadingVault] = useState<boolean>(false);
  const [syncingVault, setSyncingVault] = useState<boolean>(false);
  const [uploadingId, setUploadingId] = useState<string | null>(null);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const manifestReqSeqRef = useRef(0);
  const [vaultError, setVaultError] = useState<string | null>(null);

  const loadVaultState = async () => {
    const reqId = ++manifestReqSeqRef.current;
    setLoadingVault(true);
    try {
      const [res] = await Promise.all([
        extraDataService.fetchVaultManifest(),
        useEngineStore.getState().fetchLineage(),
      ]);
      if (!mountedRef.current || reqId !== manifestReqSeqRef.current || !res) return;
      if (res.success === false) {
        setVaultError(res.error || "Unable to load Vault manifest");
      } else {
        setVaultError(null);
        setVaultManifest(res);
      }
    } finally {
      if (mountedRef.current && reqId === manifestReqSeqRef.current) setLoadingVault(false);
    }
  };

  useEffect(() => {
    mountedRef.current = true;
    void loadVaultState();
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const formatBytes = (bytes: number) => {
    if (!bytes || bytes <= 0) return "0 MB";
    if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  };

  const handleSyncNow = async () => {
    setSyncingVault(true);
    try {
      const res = await extraDataService.runCloudSync({ push: true, pull: true });
      await loadVaultState();
      if (!mountedRef.current) return;
      if (res.success) {
        toast.success("Vault & Cloud Brain synchronized");
      } else {
        const msg = String(
          res.error ||
            (Array.isArray(res.errors) && res.errors[0]) ||
            "Configure Cloud Hub account to sync Vault"
        );
        if (msg.includes("vault_quota_exceeded")) {
          const isProUser = vaultManifest?.plan === "pro";
          toast.error(
            isProUser
              ? "5 GB Pro Vault quota reached — delete older deliverables to free space"
              : "100 MB Cloud Free backup quota reached — upgrade to Pro Operator (5 GB) at extra.yantraos.com/pricing"
          );
        } else {
          toast.error(msg);
        }
      }
    } finally {
      if (mountedRef.current) setSyncingVault(false);
    }
  };

  const handleUploadDeliverable = async (
    id: string,
    name: string,
    path: string,
    e: React.MouseEvent
  ) => {
    e.stopPropagation();
    setUploadingId(id);
    try {
      const vaultKey = buildDeliverableVaultKey(name, path);
      const res = await extraDataService.uploadVaultItem({
        key: vaultKey,
        local_path: path,
      });
      if (!mountedRef.current) return;
      if (res.success) {
        toast.success(`Uploaded '${vaultKey}' to Encrypted S3 Vault`);
        await loadVaultState();
      } else {
        const errTxt = String(res.error || "");
        if (errTxt.includes("vault_quota_exceeded")) {
          const isProUser = vaultManifest?.plan === "pro";
          toast.error(
            isProUser
              ? "5 GB Pro Vault quota reached — remove older objects to free space"
              : "100 MB Cloud Free backup quota reached — upgrade to Pro Operator (5 GB) at extra.yantraos.com/pricing"
          );
        } else if (errTxt.includes("pro_required")) {
          toast.error("Cross-device Brain Delta Sync (sync/) requires Pro Operator at extra.yantraos.com/pricing");
        } else {
          toast.error(errTxt || "Upload failed (verify file is inside ~/.extra/workspace & Cloud Hub signed in)");
        }
      }
    } finally {
      if (mountedRef.current) setUploadingId(null);
    }
  };

  const handleDeleteVaultObject = async (key: string) => {
    setDeletingKey(key);
    try {
      const res = await extraDataService.deleteVaultItem(key);
      if (!mountedRef.current) return;
      if (res.success) {
        toast.success(`Removed '${key}' from Cloud Vault`);
        await loadVaultState();
      } else {
        toast.error(res.error || "Failed to delete Vault object");
      }
    } finally {
      if (mountedRef.current) setDeletingKey(null);
    }
  };

  const getFileCategory = (name: string) => {
    const ext = name.split(".").pop()?.toLowerCase() || "";
    if (["xlsx", "xls", "csv"].includes(ext)) return "sheets";
    if (["pdf", "docx", "doc", "txt", "md"].includes(ext)) return "docs";
    if (["png", "jpg", "jpeg", "webp", "svg"].includes(ext)) return "images";
    if (["zip", "tar", "gz", "rar", "7z"].includes(ext)) return "archives";
    if (["py", "json", "js", "ts", "html", "css"].includes(ext)) return "code";
    return "other";
  };

  const getFileIcon = (name: string) => {
    const cat = getFileCategory(name);
    switch (cat) {
      case "sheets":
        return { icon: FileSpreadsheet, color: "text-emerald-500 bg-emerald-500/10" };
      case "docs":
        return { icon: FileText, color: "text-rose-500 bg-rose-500/10" };
      case "images":
        return { icon: ImageIcon, color: "text-cyan-500 bg-cyan-500/10" };
      case "archives":
        return { icon: Archive, color: "text-amber-500 bg-amber-500/10" };
      case "code":
        return { icon: Code, color: "text-[#1677ff] bg-[#1677ff]/10" };
      default:
        return { icon: FileText, color: "text-slate-500 bg-black/[0.04] dark:bg-white/[0.04]" };
    }
  };

  const nameCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const d of deliverables) {
      const key = (d.name || "").toLowerCase();
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    return counts;
  }, [deliverables]);

  const filteredDeliverables = useMemo(() => {
    const q = searchQuery.toLowerCase();
    return deliverables.filter((d) => {
      const relVault = buildDeliverableVaultKey(d.name, d.path).toLowerCase();
      const matchesSearch =
        d.name.toLowerCase().includes(q) ||
        d.origin.toLowerCase().includes(q) ||
        relVault.includes(q);
      if (!matchesSearch) return false;
      if (filterType === "all") return true;
      return getFileCategory(d.name) === filterType;
    });
  }, [deliverables, searchQuery, filterType]);

  const handleCopyHash = (id: string, hash: string, e: React.MouseEvent) => {
    e.stopPropagation();
    void navigator.clipboard
      .writeText(hash.replace("sha256:", "").replace("...", ""))
      .then(() => {
        setCopiedId(id);
        toast.success("SHA-256 checksum copied to clipboard");
        setTimeout(() => setCopiedId(null), 2000);
      })
      .catch(() => {
        toast.error("Clipboard write blocked");
      });
  };

  const handleReveal = async (id: string, path: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setRevealingId(id);
    toast.info("Revealing artifact in Windows Explorer...");
    try {
      await telemetryClient.revealFile(path);
    } finally {
      setTimeout(() => setRevealingId(null), 600);
    }
  };

  const handleOpenRootWorkspace = async () => {
    toast.info("Opening workspace in Explorer...");
    await telemetryClient.revealFile(deliverables.length > 0 ? deliverables[0].path : "~/.extra/workspace");
  };

  return (
    <div className="w-full space-y-4 animate-in fade-in duration-150">
      {/* Top Header & Workspace Actions */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-2 border-b border-black/[0.06] dark:border-white/[0.08]">
        <div>
          <div className="flex items-center gap-2">
            <span className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
              <ShieldCheck className="size-4" />
            </span>
            <h2 className="text-base font-bold text-slate-900 dark:text-white tracking-tight">
              Created Files & Artifacts
            </h2>
            <span className="text-xs font-mono font-medium text-emerald-600 dark:text-emerald-400 bg-emerald-500/10 px-2 py-0.5 rounded-md tabular-nums">
              {deliverables.length} Verified
            </span>
          </div>
          <p className="text-xs text-slate-500 dark:text-zinc-400 mt-1">
            Every document, diagram, and spreadsheet created by Extra is saved on your local device.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={handleSyncNow}
            disabled={syncingVault}
            className="px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1677ff] hover:bg-[#0958d9] text-white flex items-center gap-1.5 cursor-pointer transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`size-3.5 ${syncingVault ? "animate-spin" : ""}`} />
            <span>{syncingVault ? "Syncing..." : "Sync Now"}</span>
          </button>
          <button
            type="button"
            onClick={handleOpenRootWorkspace}
            className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-100 hover:bg-slate-200/80 dark:bg-zinc-800 dark:hover:bg-zinc-700 text-slate-700 dark:text-zinc-200 border border-black/[0.04] dark:border-white/[0.06] flex items-center gap-1.5 cursor-pointer transition-all active:scale-95"
          >
            <FolderOpen className="size-3.5 text-amber-500" />
            <span>Open Workspace</span>
          </button>
        </div>
      </div>

      {/* Cloud Vault Quota Meter */}
      <div className="rounded-xl border border-[#dfe4eb] bg-white px-4 py-3 flex flex-col gap-2 shadow-2xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold text-[#1a1a1c]">
            <Cloud className="size-4 text-[#1677ff]" />
            <span>AWS S3 Encrypted Vault</span>
            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#f0f2f6] text-[#525866] border border-[#dfe4eb] tabular-nums">
              {vaultManifest?.plan === "pro" ? "Pro Operator · 5 GB" : "Cloud Free · 100 MB"}
            </span>
            {vaultManifest?.local?.e2ee_unlocked && (
              <span className="inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#edfcf2] text-[#0e8345] border border-[#bbf0cf]">
                <Lock className="size-2.5" />
                E2EE Active
              </span>
            )}
          </div>
          <div className="text-[11px] font-mono text-[#525866] tabular-nums">
            {loadingVault
              ? "Checking quota..."
              : vaultError
              ? `Error: ${vaultError}`
              : vaultManifest?.cloud_configured
              ? `${formatBytes(vaultManifest.used_bytes)} / ${formatBytes(vaultManifest.quota_bytes)} used · ${(vaultManifest.items || []).length} remote objects`
              : `Local workspace: ${vaultManifest?.local?.local_vault_files ?? 0} files (${formatBytes(vaultManifest?.local?.local_vault_bytes ?? 0)}) · Cloud standby`}
          </div>
        </div>
        <div
          role="progressbar"
          aria-label="Encrypted Vault storage quota"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={
            vaultManifest && vaultManifest.quota_bytes > 0
              ? Math.min(100, Math.round((vaultManifest.used_bytes / vaultManifest.quota_bytes) * 100))
              : 0
          }
          className="h-1.5 w-full rounded-full bg-[#f0f2f6] overflow-hidden"
        >
          <div
            className="h-full rounded-full bg-[#0958d9] transition-[width] duration-200"
            style={{
              width: `${
                vaultManifest && vaultManifest.quota_bytes > 0
                  ? Math.min(100, Math.round((vaultManifest.used_bytes / vaultManifest.quota_bytes) * 100))
                  : 0
              }%`,
            }}
          />
        </div>
      </div>

      {/* Filter Chips & Search Bar */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2.5">
        <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar select-none">
          {[
            { id: "all", label: "All Files" },
            { id: "sheets", label: "Spreadsheets" },
            { id: "docs", label: "Documents" },
            { id: "images", label: "Graphics" },
            { id: "code", label: "Code" },
          ].map((tab) => (
            <button
              type="button"
              key={tab.id}
              onClick={() => setFilterType(tab.id)}
              className={`px-2.5 py-1 rounded-lg text-xs font-medium transition-colors cursor-pointer whitespace-nowrap ${
                filterType === tab.id
                  ? "bg-[#1a1a1c] dark:bg-white text-white dark:text-[#1a1a1c]"
                  : "bg-black/[0.03] dark:bg-white/[0.04] text-[#525866] dark:text-zinc-400 hover:text-[#1a1a1c] dark:hover:text-white"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        {/* Compact Search Input */}
        <div className="relative w-full sm:w-56">
          <Search className="size-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-[#868c98]" />
          <input
            type="text"
            aria-label="Search deliverables"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search deliverables..."
            className="w-full h-8 pl-8 pr-3 rounded-lg text-xs bg-black/[0.03] dark:bg-white/[0.04] border border-[#dfe4eb] dark:border-white/[0.06] text-[#1a1a1c] dark:text-white placeholder:text-[#868c98] outline-none focus:border-[#1677ff] transition-colors"
          />
        </div>
      </div>

      {/* Finder-Style Deliverables Table */}
      <div className="rounded-xl border border-black/[0.06] dark:border-white/[0.08] bg-white dark:bg-[#121417] divide-y divide-black/[0.04] dark:divide-white/[0.05] overflow-hidden shadow-xs">
        {filteredDeliverables.length === 0 ? (
          <div className="py-12 text-center select-none space-y-2">
            <div className="size-9 rounded-full bg-slate-100 dark:bg-zinc-800 flex items-center justify-center mx-auto text-slate-400 dark:text-zinc-500">
              <Clock className="size-4" />
            </div>
            <p className="text-xs font-semibold text-slate-900 dark:text-white">No files found</p>
            <p className="text-[11px] text-slate-500 dark:text-zinc-400 max-w-xs mx-auto">
              Any file Extra creates will automatically appear with its cryptographic hash.
            </p>
          </div>
        ) : (
          filteredDeliverables.map((d) => {
            const { icon: Icon, color } = getFileIcon(d.name);
            const isCopied = copiedId === d.id;
            const isRevealing = revealingId === d.id;

            return (
              <div
                key={d.id}
                className="p-3 sm:px-4 sm:py-3 hover:bg-[#f8f9fb] dark:hover:bg-white/[0.02] transition-colors flex items-center justify-between gap-3 group select-none"
              >
                {/* File Info */}
                <button
                  type="button"
                  onClick={(e) => handleReveal(d.id, d.path, e)}
                  aria-label={`Reveal ${d.name} in Explorer`}
                  className="flex items-center gap-3 min-w-0 flex-1 text-left cursor-pointer rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#1677ff]"
                >
                  <div
                    className={`size-8 rounded-lg flex items-center justify-center shrink-0 ${color}`}
                  >
                    <Icon className="size-4" />
                  </div>

                  <div className="min-w-0">
                    {(() => {
                      const vaultRelPath = buildDeliverableVaultKey(d.name, d.path);
                      const isDuplicateName = (nameCounts.get((d.name || "").toLowerCase()) || 0) > 1;
                      const hasSubdir = vaultRelPath.split("/").length > 2;
                      return (
                        <>
                          <div className="flex items-center gap-2 flex-wrap">
                            <p
                              className="text-xs sm:text-sm font-semibold text-[#1a1a1c] dark:text-white group-hover:text-[#1677ff] transition-colors truncate max-w-[180px] sm:max-w-md"
                              title={vaultRelPath}
                            >
                              {d.name}
                            </p>
                            {(isDuplicateName || hasSubdir) && (
                              <span
                                className="text-[10px] font-mono text-[#1677ff] bg-[#eff6ff] border border-[#bfdbfe] px-1.5 py-0.5 rounded truncate max-w-[200px] sm:max-w-xs"
                                title={vaultRelPath}
                              >
                                {vaultRelPath}
                              </span>
                            )}
                            <span className="text-[10px] font-mono text-[#525866] dark:text-zinc-400 bg-[#f0f2f6] dark:bg-zinc-800 px-1.5 py-0.5 rounded tabular-nums shrink-0">
                              {d.size}
                            </span>
                          </div>

                          <div className="flex items-center gap-2 text-[11px] font-mono text-[#868c98] dark:text-zinc-500 mt-0.5 tabular-nums">
                            <span className="truncate max-w-[130px] sm:max-w-[200px]">{d.origin}</span>
                            <span>•</span>
                            <span className="truncate max-w-[120px]">{d.hash}</span>
                          </div>
                        </>
                      );
                    })()}
                  </div>
                </button>

                {/* Actions Rail */}
                <div className="flex items-center gap-1.5 shrink-0">
                  <span className="text-[11px] font-mono text-[#868c98] dark:text-zinc-500 tabular-nums hidden md:inline mr-2">
                    {d.verifiedAt}
                  </span>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        disabled={uploadingId === d.id}
                        aria-label={`Upload ${d.name} to Encrypted Cloud Vault`}
                        onClick={(e) => handleUploadDeliverable(d.id, d.name, d.path, e)}
                        className="p-1.5 rounded-lg border border-[#dfe4eb] dark:border-white/[0.08] bg-[#f8f9fb] hover:bg-[#f0f2f6] dark:bg-zinc-800/80 dark:hover:bg-zinc-700 text-[#1677ff] transition-colors cursor-pointer active:scale-95 disabled:opacity-50"
                      >
                        <Upload className={`size-3.5 ${uploadingId === d.id ? "animate-pulse" : ""}`} />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>Upload to Encrypted Cloud Vault</TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        aria-label={`Copy SHA-256 checksum for ${d.name}`}
                        onClick={(e) => handleCopyHash(d.id, d.hash, e)}
                        className="p-1.5 rounded-lg border border-[#dfe4eb] dark:border-white/[0.08] bg-[#f8f9fb] hover:bg-[#f0f2f6] dark:bg-zinc-800/80 dark:hover:bg-zinc-700 text-[#525866] hover:text-[#1a1a1c] dark:text-zinc-400 dark:hover:text-white transition-colors cursor-pointer active:scale-95"
                      >
                        {isCopied ? (
                          <Check className="size-3.5 text-emerald-500" />
                        ) : (
                          <Copy className="size-3.5" />
                        )}
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>Copy SHA-256 Checksum</TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        aria-label={`Reveal ${d.name} in Explorer`}
                        onClick={(e) => handleReveal(d.id, d.path, e)}
                        className="p-1.5 rounded-lg border border-[#dfe4eb] dark:border-white/[0.08] bg-[#f8f9fb] hover:bg-[#f0f2f6] dark:bg-zinc-800/80 dark:hover:bg-zinc-700 text-[#525866] hover:text-[#1a1a1c] dark:text-zinc-400 dark:hover:text-white transition-colors cursor-pointer active:scale-95"
                      >
                        <ExternalLink
                          className={`size-3.5 ${isRevealing ? "text-emerald-500 animate-spin" : ""}`}
                        />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>Reveal in Windows Explorer</TooltipContent>
                  </Tooltip>
                </div>
              </div>
            );
          })
        )}
      </div>

      {/* Remote AWS S3 Vault Objects */}
      {vaultManifest?.cloud_configured && (vaultManifest.items || []).length > 0 && (
        <div className="rounded-xl border border-[#dfe4eb] bg-white overflow-hidden shadow-2xs">
          <div className="px-4 py-2.5 border-b border-[#dfe4eb] bg-[#f8f9fb] flex items-center justify-between">
            <span className="text-[11px] font-semibold text-[#1a1a1c] uppercase tracking-wider">
              Synced Cloud Vault Objects ({vaultManifest.items.length})
            </span>
            <span className="text-[10px] font-mono text-[#868c98] tabular-nums">
              AWS S3 ap-south-1
            </span>
          </div>
          <div className="divide-y divide-[#eceff4]">
            {vaultManifest.items.map((obj) => (
              <div
                key={obj.key}
                className="px-4 py-2.5 flex items-center justify-between gap-3 text-xs hover:bg-[#fafbfc] transition-colors"
              >
                <div className="min-w-0 flex items-center gap-2.5">
                  <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-[#f0f2f6] text-[#525866] border border-[#dfe4eb] shrink-0">
                    {obj.category}
                  </span>
                  <span className="font-mono text-[11px] text-[#1a1a1c] truncate" title={obj.key}>
                    {obj.key}
                  </span>
                </div>
                <div className="flex items-center gap-2.5 shrink-0">
                  <span className="text-[11px] font-mono text-[#525866] tabular-nums">
                    {formatBytes(obj.size_bytes)}
                  </span>
                  <button
                    type="button"
                    disabled={deletingKey === obj.key}
                    onClick={() => handleDeleteVaultObject(obj.key)}
                    className="p-1.5 rounded-lg border border-[#fecdd3] bg-[#fff1f2] hover:bg-[#ffe4e6] text-[#e11d48] cursor-pointer disabled:opacity-50"
                    title="Remove from Cloud Vault"
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
