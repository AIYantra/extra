import { useState, useEffect, useRef } from "react";
import {
  Brain,
  Search,
  Play,
  RefreshCw,
  Database,
  List,
  LayoutGrid,
  CircleDot,
  Square,
  Clock,
  Lock,
  Trash2,
  Eye,
  Plus,
} from "lucide-react";
import {
  extraDataService,
  type RealSkill,
  type MemoryGraphData,
  type WorkflowSummary,
  type WorkflowDetail,
  type WorkflowRecorderState,
  type WorkflowScheduleItem,
} from "../../services/extraDataService";
import { soundEngine } from "../../utils/sound";
import { toast } from "sonner";
import { KuzuGraphSimulatorView } from "./KuzuGraphSimulatorView";

export function SkillsCatalogView() {
  const [activeTab, setActiveTab] = useState<"skills" | "workflows" | "memory">("skills");
  const [skills, setSkills] = useState<RealSkill[]>([]);
  const [memoryData, setMemoryData] = useState<MemoryGraphData | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowSummary[]>([]);
  const [recorderState, setRecorderState] = useState<WorkflowRecorderState>({
    recording: false,
    slug: "",
    hook_mode: "idle",
    captured_events: 0,
    suppressed_secret_events: 0,
  });
  const [schedules, setSchedules] = useState<WorkflowScheduleItem[]>([]);
  const [recordSlugInput, setRecordSlugInput] = useState("daily-export");
  const [workflowBusySlug, setWorkflowBusySlug] = useState<string | null>(null);
  const [scheduleBusyId, setScheduleBusyId] = useState<string | null>(null);
  const lastModalTriggerRef = useRef<HTMLElement | null>(null);
  const [inspectedWorkflow, setInspectedWorkflow] = useState<WorkflowDetail | null>(null);
  const [newSchedSlug, setNewSchedSlug] = useState("");
  const [newSchedCron, setNewSchedCron] = useState("*/15 * * * *");
  const [newSchedNotify, setNewSchedNotify] = useState(false);
  const [creatingSchedule, setCreatingSchedule] = useState(false);
  const [search, setSearch] = useState("");
  const [selectedCategory, setSelectedCategory] = useState<string>("All");
  const [selectedOsFilter, setSelectedOsFilter] = useState<string>("all");
  const [viewMode, setViewMode] = useState<"table" | "cards">("table");
  const [activeSkillId, setActiveSkillId] = useState<string | null>(null);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [selectedSkill, setSelectedSkill] = useState<RealSkill | null>(null);

  const loadData = async () => {
    setIsRefreshing(true);
    try {
      const [sData, mData, wfData, schedData] = await Promise.all([
        extraDataService.fetchSkills(),
        extraDataService.fetchMemoryGraph(),
        extraDataService.fetchWorkflows(),
        extraDataService.fetchSchedules(),
      ]);
      setSkills(sData);
      setMemoryData(mData);
      setWorkflows(wfData.workflows || []);
      setRecorderState(wfData.recorder);
      setSchedules(schedData);
      if (!newSchedSlug && wfData.workflows && wfData.workflows.length > 0) {
        setNewSchedSlug(wfData.workflows[0].slug);
      }
    } catch (e) {
      console.error(e);
    } finally {
      setIsRefreshing(false);
    }
  };

  useEffect(() => {
    let active = true;
    const init = async () => {
      setIsRefreshing(true);
      try {
        const [sData, mData, wfData, schedData] = await Promise.all([
          extraDataService.fetchSkills(),
          extraDataService.fetchMemoryGraph(),
          extraDataService.fetchWorkflows(),
          extraDataService.fetchSchedules(),
        ]);
        if (active) {
          setSkills(sData);
          setMemoryData(mData);
          setWorkflows(wfData.workflows || []);
          setRecorderState(wfData.recorder);
          setSchedules(schedData);
          if (wfData.workflows && wfData.workflows.length > 0) {
            setNewSchedSlug((prev) => prev || wfData.workflows[0].slug);
          }
        }
      } catch (e) {
        console.error(e);
      } finally {
        if (active) setIsRefreshing(false);
      }
    };
    void init();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!recorderState.recording) return;
    let active = true;
    let inFlight = false;
    const id = setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      void extraDataService
        .fetchWorkflows()
        .then((wfData) => {
          if (!active || !wfData.success) return;
          setRecorderState(wfData.recorder);
          if (!wfData.recorder.recording) {
            setWorkflows(wfData.workflows || []);
          }
        })
        .catch(() => undefined)
        .finally(() => {
          inFlight = false;
        });
    }, 1500);
    return () => {
      active = false;
      clearInterval(id);
    };
  }, [recorderState.recording]);

  useEffect(() => {
    const isModalOpen = Boolean(inspectedWorkflow || selectedSkill);
    if (!isModalOpen) {
      if (lastModalTriggerRef.current) {
        lastModalTriggerRef.current.focus();
        lastModalTriggerRef.current = null;
      }
      return;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setInspectedWorkflow(null);
        setSelectedSkill(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [inspectedWorkflow, selectedSkill]);

  const handleStartRecording = async () => {
    soundEngine.playTick();
    const res = await extraDataService.startWorkflowRecording({
      slug: recordSlugInput.trim() || "recorded-flow",
    });
    if (res.success) {
      setRecorderState((prev) => ({
        ...prev,
        recording: true,
        slug: res.slug || recordSlugInput,
        hook_mode: res.hook_mode || "active",
      }));
      toast.success(`Recording "${res.slug}" — password fields auto-redacted`);
    } else {
      toast.error(res.error || "Could not start recording");
    }
  };

  const handleStopRecording = async () => {
    soundEngine.playTick();
    const res = await extraDataService.stopWorkflowRecording(recorderState.slug || undefined);
    if (res.success) {
      soundEngine.playSuccessChime();
      toast.success(`Compiled "${res.slug}" (${res.step_count || 0} steps) at $0 LLM replay`);
      await loadData();
    } else {
      toast.error(res.error || "Failed to compile recording");
    }
  };

  const handleRunWorkflow = async (slug: string) => {
    soundEngine.playTick();
    setWorkflowBusySlug(slug);
    try {
      const res = await extraDataService.runWorkflowNow(slug);
      if (res.success) {
        soundEngine.playSuccessChime();
        toast.success(`Workflow "${slug}" replayed (${res.steps_executed || 0} steps · $0.00)`);
      } else {
        toast.error(res.error || `Workflow status: ${res.status || "failed"}`);
      }
    } finally {
      setWorkflowBusySlug(null);
    }
  };

  const handleInspectWorkflow = async (slug: string) => {
    const res = await extraDataService.fetchWorkflows(slug);
    if (res.selected) {
      setInspectedWorkflow(res.selected);
    } else {
      toast.error("Unable to load workflow steps");
    }
  };

  const handleCreateSchedule = async (e: React.FormEvent) => {
    e.preventDefault();
    const targetSlug = newSchedSlug.trim() || workflows[0]?.slug || "";
    if (!targetSlug || !newSchedCron.trim()) return;
    setCreatingSchedule(true);
    try {
      const res = await extraDataService.createSchedule({
        slug: targetSlug,
        cron_expr: newSchedCron.trim(),
        notify_bridge: newSchedNotify,
      });
      if (res.success && res.schedule) {
        soundEngine.playSuccessChime();
        toast.success(`Scheduled "${res.schedule.slug}" [${res.schedule.cron_expr}]`);
        await loadData();
      } else {
        toast.error(res.error || "Invalid cron schedule");
      }
    } finally {
      setCreatingSchedule(false);
    }
  };

  const categories = ["All", "Productivity", "Creative", "Media", "Core OS"];

  const getCategoryForSkill = (name: string): string => {
    const lower = name.toLowerCase();
    if (
      lower.includes("paint") ||
      lower.includes("canva") ||
      lower.includes("blender") ||
      lower.includes("inkscape") ||
      lower.includes("gimp") ||
      lower.includes("krita")
    ) {
      return "Creative";
    }
    if (
      lower.includes("vlc") ||
      lower.includes("audacity") ||
      lower.includes("kdenlive") ||
      lower.includes("shotcut")
    ) {
      return "Media";
    }
    if (lower.includes("yantra") || lower.includes("core")) {
      return "Core OS";
    }
    return "Productivity";
  };

  const formatFramework = (fw: string) => {
    const lower = fw.toLowerCase();
    if (lower.includes("directx_opengl")) return "DirectX Viewport";
    if (lower.includes("electron_web")) return "Electron Canvas";
    if (lower.includes("uwp")) return "Windows App SDK";
    if (lower.includes("winui")) return "WinUI 3 / XAML";
    if (lower === "unknown") return "Desktop Native";
    return fw.replace(/_/g, " ");
  };

  const getCategoryCount = (cat: string) => {
    if (cat === "All") return skills.length;
    return skills.filter((s) => getCategoryForSkill(s.name) === cat).length;
  };

  const osFilterOptions = [
    { id: "all", label: "All OS" },
    { id: "windows", label: "Windows" },
    { id: "macos", label: "macOS" },
    { id: "linux", label: "Linux" },
    { id: "cross_platform", label: "Universal" },
  ];

  const formatOsBadge = (osFamily?: string) => {
    const val = (osFamily || "cross_platform").toLowerCase();
    if (val === "windows") return "Windows";
    if (val === "macos") return "macOS";
    if (val === "linux") return "Linux";
    return "Universal";
  };

  const filteredSkills = skills.filter((s) => {
    const matchesSearch =
      s.name.toLowerCase().includes(search.toLowerCase()) ||
      s.description.toLowerCase().includes(search.toLowerCase()) ||
      s.framework.toLowerCase().includes(search.toLowerCase());
    const cat = getCategoryForSkill(s.name);
    const matchesCat = selectedCategory === "All" || cat === selectedCategory;
    const skillOs = (s.os_family || "cross_platform").toLowerCase();
    const matchesOs =
      selectedOsFilter === "all" ||
      skillOs === selectedOsFilter ||
      (selectedOsFilter !== "cross_platform" && skillOs === "cross_platform");
    return matchesSearch && matchesCat && matchesOs;
  });

  const handleTestSkill = async (skill: RealSkill) => {
    setActiveSkillId(skill.id);
    soundEngine.playTick();
    try {
      const res = await extraDataService.verifySkill(skill.id);
      if (res && res.verified) {
        soundEngine.playSuccessChime();
        toast.success(
          `${skill.name} verified in ${res.latency_ms}ms · ${res.executable_found ? (res.executable_path || "OS Binary") : "Playbook Valid"}`,
          { duration: 4000 }
        );
      } else {
        toast.info(`${skill.name} playbook valid (${res.latency_ms}ms) · Host executable standby`);
      }
    } catch (err: any) {
      toast.error(`Could not verify ${skill.name}: ${err?.message || "Execution error"}`);
    } finally {
      setActiveSkillId(null);
    }
  };

  return (
    <div className="space-y-4 pb-12 animate-in fade-in duration-150">
      {/* Calm Unboxed Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-[#dfe4eb] select-none">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-[#0a0d14] tracking-tight">
              {activeTab === "skills"
                ? "Skills & Playbooks"
                : activeTab === "workflows"
                ? "Deterministic Workflows ($0)"
                : "Episodic Knowledge Graph"}
            </h2>
            <span className="text-[11px] font-mono text-[#525866] bg-[#f8f9fb] border border-[#dfe4eb] px-1.5 py-0.5 rounded-md tabular-nums">
              {activeTab === "skills"
                ? `${skills.length} playbooks`
                : activeTab === "workflows"
                ? `${workflows.length} flows · ${schedules.length} crons`
                : `${memoryData?.stats.quirks ?? 0} quirks`}
            </span>
          </div>
          <p className="text-xs text-[#525866] mt-0.5">
            {activeTab === "skills"
              ? "Verified application fast paths and OS-tagged hotkey playbooks"
              : activeTab === "workflows"
              ? "Record once with password suppression, replay at $0 LLM cost, and schedule locally via SQLite WAL"
              : "Hybrid SQLite (sqlite-vec + FTS5) with sub-3ms FastEmbed recall"}
          </p>
        </div>

        {/* Segmented Switcher & Controls */}
        <div className="flex items-center gap-2">
          <div className="flex items-center p-0.5 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb]">
            <button
              onClick={() => {
                soundEngine.playTick();
                setActiveTab("skills");
              }}
              className={`flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer ${
                activeTab === "skills"
                  ? "bg-white text-[#0a0d14] shadow-2xs border border-[#dfe4eb]"
                  : "text-[#525866] hover:text-[#0a0d14]"
              }`}
            >
              <Brain className="size-3.5" />
              <span>Skills ({skills.length})</span>
            </button>

            <button
              onClick={() => {
                soundEngine.playTick();
                setActiveTab("workflows");
              }}
              className={`flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer ${
                activeTab === "workflows"
                  ? "bg-white text-[#0a0d14] shadow-2xs border border-[#dfe4eb]"
                  : "text-[#525866] hover:text-[#0a0d14]"
              }`}
            >
              <Clock className="size-3.5" />
              <span>Workflows ({workflows.length})</span>
            </button>

            <button
              onClick={() => {
                soundEngine.playTick();
                setActiveTab("memory");
              }}
              className={`flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer ${
                activeTab === "memory"
                  ? "bg-white text-[#0a0d14] shadow-2xs border border-[#dfe4eb]"
                  : "text-[#525866] hover:text-[#0a0d14]"
              }`}
            >
              <Database className="size-3.5" />
              <span>Memory Graph</span>
            </button>
          </div>

          <button
            onClick={loadData}
            disabled={isRefreshing}
            className="p-1.5 rounded-lg border border-[#dfe4eb] bg-white text-[#868c98] hover:text-[#0a0d14] hover:bg-[#f8f9fb] transition-colors duration-150 cursor-pointer"
            title="Rescan"
          >
            <RefreshCw className={`size-3.5 ${isRefreshing ? "animate-spin text-[#1677ff]" : ""}`} />
          </button>
        </div>
      </div>

      {/* =====================================================================
          TAB 1: DECLARATIVE SKILLS
          ===================================================================== */}
      {activeTab === "skills" && (
        <div className="space-y-3.5">
          {/* Search, Category Filter & View Mode */}
          <div className="flex flex-col sm:flex-row items-center justify-between gap-3">
            <div className="relative w-full sm:w-60">
              <Search className="size-3.5 text-[#868c98] absolute left-2.5 top-2 pointer-events-none" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Filter playbooks..."
                className="w-full pl-7 pr-2.5 py-1 rounded-lg bg-white border border-[#dfe4eb] text-xs text-[#0a0d14] placeholder:text-[#868c98] focus:outline-none focus:border-[#1677ff] shadow-2xs transition-colors"
              />
            </div>

            <div className="flex items-center gap-2 self-start sm:self-auto">
              <div className="flex items-center gap-1 p-0.5 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb] select-none overflow-x-auto max-w-full">
                {categories.map((cat) => {
                  const count = getCategoryCount(cat);
                  const isSelected = selectedCategory === cat;
                  return (
                    <button
                      key={cat}
                      onClick={() => {
                        soundEngine.playTick();
                        setSelectedCategory(cat);
                      }}
                      className={`px-2 py-0.5 rounded-md text-xs font-medium transition-colors cursor-pointer whitespace-nowrap flex items-center gap-1 ${
                        isSelected
                          ? "bg-white text-[#0a0d14] shadow-2xs border border-[#dfe4eb]"
                          : "text-[#525866] hover:text-[#0a0d14]"
                      }`}
                    >
                      <span>{cat}</span>
                      <span className="text-[10px] font-mono text-[#868c98] tabular-nums">
                        {count}
                      </span>
                    </button>
                  );
                })}
              </div>

              {/* Table vs Grid Toggle */}
              <div className="flex items-center p-0.5 rounded-lg bg-[#f8f9fb] border border-[#dfe4eb]">
                <button
                  onClick={() => {
                    soundEngine.playTick();
                    setViewMode("table");
                  }}
                  className={`p-1 rounded-md transition-colors ${
                    viewMode === "table" ? "bg-white text-[#0a0d14] shadow-2xs" : "text-[#868c98] hover:text-[#0a0d14]"
                  }`}
                  title="Table View"
                >
                  <List className="size-3.5" />
                </button>
                <button
                  onClick={() => {
                    soundEngine.playTick();
                    setViewMode("cards");
                  }}
                  className={`p-1 rounded-md transition-colors ${
                    viewMode === "cards" ? "bg-white text-[#0a0d14] shadow-2xs" : "text-[#868c98] hover:text-[#0a0d14]"
                  }`}
                  title="Grid View"
                >
                  <LayoutGrid className="size-3.5" />
                </button>
              </div>
            </div>
          </div>

          {/* OS-Family Compatibility Filter */}
          <div className="flex flex-wrap items-center gap-1.5 select-none">
            <span className="text-[11px] font-medium text-[#868c98] mr-1">Target OS:</span>
            {osFilterOptions.map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  soundEngine.playTick();
                  setSelectedOsFilter(opt.id);
                }}
                className={`px-2 py-0.5 rounded-md text-[11px] font-medium border transition-colors cursor-pointer ${
                  selectedOsFilter === opt.id
                    ? "bg-[#1677ff] text-white border-[#1677ff] shadow-2xs"
                    : "bg-white text-[#525866] border-[#dfe4eb] hover:text-[#0a0d14]"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          {/* Table View (Default, High Density) */}
          {filteredSkills.length === 0 ? (
            <div className="rounded-xl bg-white border border-[#dfe4eb] p-6 text-center space-y-2.5 shadow-2xs">
              <p className="text-xs font-medium text-[#1a1a1c]">
                No playbooks match the current search or filter criteria.
              </p>
              <button
                type="button"
                onClick={() => {
                  setSearch("");
                  setSelectedCategory("All");
                  setSelectedOsFilter("all");
                }}
                className="px-3 py-1 rounded-md border border-[#dfe4eb] bg-[#f8f9fb] hover:bg-[#eceff4] text-xs font-medium text-[#1677ff] cursor-pointer"
              >
                Reset Filters
              </button>
            </div>
          ) : viewMode === "table" ? (
            <div className="rounded-xl bg-white border border-[#dfe4eb] shadow-2xs overflow-hidden">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b border-[#dfe4eb] bg-[#f8f9fb] text-[11px] font-semibold text-[#868c98] uppercase tracking-wider">
                      <th className="py-2.5 px-3.5">Application</th>
                      <th className="py-2.5 px-3">Category</th>
                      <th className="py-2.5 px-3">OS Target</th>
                      <th className="py-2.5 px-3">Target Framework</th>
                      <th className="py-2.5 px-3">Verified Playbook Scope</th>
                      <th className="py-2.5 px-3 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#eceff4]">
                    {filteredSkills.map((skill) => {
                      const category = getCategoryForSkill(skill.name);
                      const isTesting = activeSkillId === skill.id;

                      return (
                        <tr
                          key={skill.id}
                          onClick={(e) => {
                            lastModalTriggerRef.current = e.currentTarget;
                            setSelectedSkill(skill);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              lastModalTriggerRef.current = e.currentTarget;
                              setSelectedSkill(skill);
                            }
                          }}
                          tabIndex={0}
                          aria-label={`Inspect playbook ${skill.name}`}
                          className="hover:bg-[#f8f9fb] focus-visible:outline-none focus-visible:bg-[#eff6ff] transition-colors duration-150 group cursor-pointer"
                        >
                          <td className="py-2.5 px-3.5 font-medium text-[#1a1a1c] group-hover:text-[#1677ff] transition-colors">
                            {skill.name}
                          </td>
                          <td className="py-2.5 px-3">
                            <span className="text-[11px] text-[#525866] px-1.5 py-0.5 rounded border border-[#dfe4eb] bg-[#f8f9fb]">
                              {category}
                            </span>
                          </td>
                          <td className="py-2.5 px-3">
                            <span className="text-[11px] font-mono text-[#525866] px-1.5 py-0.5 rounded border border-[#dfe4eb] bg-white">
                              {formatOsBadge(skill.os_family)}
                            </span>
                          </td>
                          <td className="py-2.5 px-3 text-[#525866] font-mono text-[11px]">
                            {formatFramework(skill.framework)}
                          </td>
                          <td className="py-2.5 px-3 text-[#525866] max-w-md truncate">
                            {skill.description}
                          </td>
                          <td className="py-2.5 px-3 text-right" onClick={(e) => e.stopPropagation()}>
                            <button
                              type="button"
                              onClick={() => handleTestSkill(skill)}
                              disabled={isTesting}
                              className="px-2.5 py-1 rounded-md bg-[#f8f9fb] hover:bg-[#eceff4] text-[#1a1a1c] hover:text-[#1677ff] border border-[#dfe4eb] text-xs font-medium transition-colors cursor-pointer disabled:opacity-50 inline-flex items-center gap-1"
                            >
                              <Play className={`size-2.5 ${isTesting ? "animate-spin" : ""}`} />
                              <span>{isTesting ? "Verifying..." : "Verify"}</span>
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ) : (
            /* Scannable Cards View */
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
              {filteredSkills.map((skill) => {
                const isTesting = activeSkillId === skill.id;
                const category = getCategoryForSkill(skill.name);

                return (
                  <div
                    key={skill.id}
                    role="button"
                    tabIndex={0}
                    aria-label={`Inspect playbook ${skill.name}`}
                    onClick={(e) => {
                      lastModalTriggerRef.current = e.currentTarget;
                      setSelectedSkill(skill);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        lastModalTriggerRef.current = e.currentTarget;
                        setSelectedSkill(skill);
                      }
                    }}
                    className="p-3.5 rounded-xl bg-white border border-[#dfe4eb] shadow-2xs hover:border-[#ccd2dc] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#1677ff] transition-colors duration-150 flex flex-col justify-between group cursor-pointer"
                  >
                    <div>
                      <div className="flex items-center justify-between gap-2 mb-1.5">
                        <h3 className="font-semibold text-xs text-[#0a0d14] group-hover:text-[#1677ff] transition-colors truncate">
                          {skill.name}
                        </h3>
                        <div className="flex items-center gap-1 shrink-0">
                          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-white text-[#525866] border border-[#dfe4eb]">
                            {formatOsBadge(skill.os_family)}
                          </span>
                          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#f8f9fb] text-[#525866] border border-[#dfe4eb]">
                            {category}
                          </span>
                        </div>
                      </div>

                      <p className="text-xs text-[#525866] leading-normal line-clamp-2 mb-2.5">
                        {skill.description}
                      </p>
                    </div>

                    <div className="pt-2 border-t border-[#eceff4] flex items-center justify-between text-xs">
                      <span className="text-[11px] font-mono text-[#868c98]">
                        {formatFramework(skill.framework)}
                      </span>

                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleTestSkill(skill);
                        }}
                        disabled={isTesting}
                        className="flex items-center gap-1 px-2.5 py-1 rounded-md bg-[#f8f9fb] hover:bg-[#eceff4] text-[#0a0d14] hover:text-[#1677ff] border border-[#dfe4eb] text-xs font-medium transition-colors cursor-pointer"
                      >
                        <Play className={`size-2.5 ${isTesting ? "animate-spin" : ""}`} />
                        <span>{isTesting ? "Verifying..." : "Verify"}</span>
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* =====================================================================
          TAB 2: DETERMINISTIC WORKFLOWS ($0 REPLAY) & CRON SCHEDULES
          ===================================================================== */}
      {activeTab === "workflows" && (
        <div className="space-y-5">
          {/* Record Workflow Banner */}
          <div className="rounded-xl bg-white border border-[#dfe4eb] p-4 shadow-2xs flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div>
              <h3 className="text-xs font-semibold text-[#0a0d14]">Record Workflow ($0 Replay)</h3>
              <p className="text-[11px] text-[#525866] mt-0.5">
                Native bounded hook captures click and keystroke anchors off-thread; passwords are replaced with locked runtime placeholders.
              </p>
            </div>
            {recorderState.recording ? (
              <div className="flex flex-wrap items-center gap-2.5 shrink-0">
                <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#fff1f2] border border-[#fecdd3] text-[#e11d48] text-xs font-mono tabular-nums">
                  <span className="size-2 rounded-full bg-[#e11d48] animate-pulse" />
                  Recording {recorderState.slug} · {recorderState.captured_events} events
                  {recorderState.suppressed_secret_events > 0 ? ` (${recorderState.suppressed_secret_events} redacted)` : ""}
                </span>
                <button
                  type="button"
                  onClick={() => void handleStopRecording()}
                  className="px-3 py-1.5 rounded-lg bg-[#1a1a1c] hover:bg-[#2c3038] text-white text-xs font-medium flex items-center gap-1.5 cursor-pointer"
                >
                  <Square className="size-3" />
                  <span>Stop &amp; Compile</span>
                </button>
              </div>
            ) : (
              <div className="flex items-center gap-2 shrink-0">
                <input
                  type="text"
                  value={recordSlugInput}
                  onChange={(e) => setRecordSlugInput(e.target.value)}
                  placeholder="workflow-slug"
                  aria-label="Workflow slug to record"
                  className="w-40 px-2.5 py-1.5 rounded-lg border border-[#dfe4eb] bg-[#f8f9fb] text-xs font-mono text-[#0a0d14] outline-none focus:border-[#1677ff]"
                />
                <button
                  type="button"
                  onClick={() => void handleStartRecording()}
                  className="px-3 py-1.5 rounded-lg bg-[#1677ff] hover:bg-[#0958d9] text-white text-xs font-medium flex items-center gap-1.5 cursor-pointer"
                >
                  <CircleDot className="size-3.5" />
                  <span>Record</span>
                </button>
              </div>
            )}
          </div>

          {/* Compiled Workflows List */}
          <div className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden shadow-2xs">
            <div className="px-4 py-3 border-b border-[#dfe4eb] flex items-center justify-between">
              <span className="text-xs font-semibold text-[#0a0d14]">Compiled Workflows</span>
              <span className="text-[11px] font-mono text-[#868c98] tabular-nums">{workflows.length} saved</span>
            </div>
            {workflows.length === 0 ? (
              <div className="p-6 text-xs text-[#525866]">
                No compiled <code className="font-mono">flow.json</code> workflows yet. Record one above or run{" "}
                <code className="font-mono text-[#1677ff]">extra workflow record my-task</code>.
              </div>
            ) : (
              <div className="divide-y divide-[#eceff4]">
                {workflows.map((wf) => {
                  const isBusy = workflowBusySlug === wf.slug;
                  return (
                    <div key={wf.slug} className="px-4 py-3 flex flex-wrap items-center justify-between gap-3 hover:bg-[#f8f9fb]">
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-semibold text-[#0a0d14] font-mono">{wf.slug}</span>
                          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-white border border-[#dfe4eb] text-[#525866]">
                            {formatOsBadge(wf.os_family)}
                          </span>
                          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#f8f9fb] border border-[#dfe4eb] text-[#525866] tabular-nums">
                            {wf.step_count} steps
                          </span>
                          {wf.has_secret_placeholder && (
                            <span className="inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#fffbf0] border border-[#f5d99b] text-[#b45309]">
                              <Lock className="size-2.5" />
                              Runtime Prompt
                            </span>
                          )}
                        </div>
                        {wf.description && (
                          <p className="text-[11px] text-[#525866] truncate max-w-xl">{wf.description}</p>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          type="button"
                          onClick={(e) => {
                            lastModalTriggerRef.current = e.currentTarget;
                            void handleInspectWorkflow(wf.slug);
                          }}
                          className="px-2.5 py-1 rounded-md border border-[#dfe4eb] bg-white hover:bg-[#eceff4] text-xs text-[#525866] flex items-center gap-1 cursor-pointer"
                        >
                          <Eye className="size-3" />
                          <span>Steps</span>
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleRunWorkflow(wf.slug)}
                          className="px-2.5 py-1 rounded-md bg-[#1677ff] hover:bg-[#0958d9] text-white text-xs font-medium flex items-center gap-1 cursor-pointer disabled:opacity-50"
                        >
                          <Play className="size-3" />
                          <span>{isBusy ? "Running..." : "Run ($0)"}</span>
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => {
                            setWorkflowBusySlug(wf.slug);
                            void extraDataService
                              .deleteWorkflow(wf.slug)
                              .then((r) => {
                                if (r.success) {
                                  toast.success(`Deleted "${wf.slug}"`);
                                  void loadData();
                                } else {
                                  toast.error(r.error || "Delete failed");
                                }
                              })
                              .catch(() => toast.error("Failed to delete workflow"))
                              .finally(() => setWorkflowBusySlug(null));
                          }}
                          aria-label={`Delete workflow ${wf.slug}`}
                          className="p-1.5 rounded-md border border-[#dfe4eb] bg-white hover:bg-[#fff1f2] text-[#868c98] hover:text-[#e11d48] cursor-pointer disabled:opacity-50"
                        >
                          <Trash2 className="size-3.5" />
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Recurring Cron Schedules */}
          <div className="bg-white rounded-xl border border-[#dfe4eb] overflow-hidden shadow-2xs">
            <div className="px-4 py-3 border-b border-[#dfe4eb] flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <span className="text-xs font-semibold text-[#0a0d14]">SQLite WAL Cron Schedules</span>
              <form onSubmit={handleCreateSchedule} className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={newSchedSlug}
                  onChange={(e) => setNewSchedSlug(e.target.value)}
                  placeholder="slug"
                  aria-label="Schedule workflow slug"
                  className="w-32 px-2 py-1 rounded border border-[#dfe4eb] bg-[#f8f9fb] text-xs font-mono outline-none focus:border-[#1677ff]"
                />
                <input
                  type="text"
                  value={newSchedCron}
                  onChange={(e) => setNewSchedCron(e.target.value)}
                  placeholder="*/15 * * * *"
                  aria-label="5-field cron expression"
                  className="w-28 px-2 py-1 rounded border border-[#dfe4eb] bg-[#f8f9fb] text-xs font-mono tabular-nums outline-none focus:border-[#1677ff]"
                />
                <label className="inline-flex items-center gap-1 text-[11px] text-[#525866] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={newSchedNotify}
                    onChange={(e) => setNewSchedNotify(e.target.checked)}
                    className="rounded border-[#dfe4eb]"
                  />
                  <span>Bridge alert</span>
                </label>
                <button
                  type="submit"
                  disabled={creatingSchedule}
                  className="px-2.5 py-1 rounded bg-[#1a1a1c] hover:bg-[#2c3038] text-white text-xs font-medium flex items-center gap-1 cursor-pointer disabled:opacity-50"
                >
                  <Plus className="size-3" />
                  <span>Add Cron</span>
                </button>
              </form>
            </div>

            {schedules.length === 0 ? (
              <div className="p-6 text-xs text-[#525866]">No active cron schedules configured.</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="border-b border-[#dfe4eb] bg-[#f8f9fb] text-[10px] font-mono uppercase tracking-wider text-[#868c98]">
                      <th className="py-2 px-4">Workflow</th>
                      <th className="py-2 px-4">Cron</th>
                      <th className="py-2 px-4">Next Run</th>
                      <th className="py-2 px-4">Status</th>
                      <th className="py-2 px-4 text-right">Controls</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#eceff4] text-xs">
                    {schedules.map((sc) => (
                      <tr key={sc.id} className="hover:bg-[#f8f9fb]">
                        <td className="py-2.5 px-4 font-mono font-semibold text-[#0a0d14]">{sc.slug}</td>
                        <td className="py-2.5 px-4 font-mono tabular-nums text-[#525866]">{sc.cron_expr}</td>
                        <td className="py-2.5 px-4 font-mono tabular-nums text-[#525866]">
                          {new Date(sc.next_run_ts * 1000).toLocaleString()}
                        </td>
                        <td className="py-2.5 px-4">
                          <span
                            className={`text-[10px] font-mono px-2 py-0.5 rounded border ${
                              sc.last_status === "secret_input_required" || sc.last_status === "interrupted"
                                ? "bg-[#fffbf0] border-[#f5d99b] text-[#b45309]"
                                : sc.last_status === "completed"
                                ? "bg-[#edfcf2] border-[#bbf0cf] text-[#0e8345]"
                                : "bg-[#f8f9fb] border-[#dfe4eb] text-[#525866]"
                            }`}
                          >
                            {sc.last_status}
                          </span>
                        </td>
                        <td className="py-2.5 px-4 text-right">
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              type="button"
                              disabled={scheduleBusyId === sc.id}
                              onClick={() => {
                                setScheduleBusyId(sc.id);
                                void extraDataService
                                  .toggleSchedule(sc.id, !sc.enabled)
                                  .then((r) => {
                                    if (r.success) {
                                      toast.success(
                                        !sc.enabled
                                          ? `Resumed schedule "${sc.slug}"`
                                          : `Paused schedule "${sc.slug}"`
                                      );
                                      void loadData();
                                    } else {
                                      toast.error(r.error || "Could not update schedule");
                                    }
                                  })
                                  .catch(() => toast.error("Failed to toggle schedule"))
                                  .finally(() => setScheduleBusyId(null));
                              }}
                              className={`px-2 py-0.5 rounded border text-[11px] font-medium cursor-pointer disabled:opacity-50 ${
                                sc.enabled
                                  ? "bg-[#edfcf2] border-[#bbf0cf] text-[#0e8345]"
                                  : "bg-white border-[#dfe4eb] text-[#868c98]"
                              }`}
                            >
                              {sc.enabled ? "Enabled" : "Paused"}
                            </button>
                            <button
                              type="button"
                              disabled={scheduleBusyId === sc.id}
                              onClick={() => {
                                setScheduleBusyId(sc.id);
                                void extraDataService
                                  .deleteSchedule(sc.id)
                                  .then((r) => {
                                    if (r.success) {
                                      toast.success(`Removed schedule "${sc.slug}"`);
                                      void loadData();
                                    } else {
                                      toast.error(r.error || "Could not delete schedule");
                                    }
                                  })
                                  .catch(() => toast.error("Failed to delete schedule"))
                                  .finally(() => setScheduleBusyId(null));
                              }}
                              aria-label={`Remove schedule ${sc.id}`}
                              className="p-1 rounded border border-[#dfe4eb] bg-white hover:bg-[#fff1f2] text-[#868c98] hover:text-[#e11d48] cursor-pointer disabled:opacity-50"
                            >
                              <Trash2 className="size-3.5" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}

      {/* =====================================================================
          TAB 3: EPISODIC KNOWLEDGE GRAPH (KUZUDB)
          ===================================================================== */}
      {activeTab === "memory" && (
        <div className="pt-2">
          <KuzuGraphSimulatorView />
        </div>
      )}

      {/* Inspected Workflow Steps Drawer Modal */}
      {inspectedWorkflow && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="inspected-workflow-title"
          onClick={() => setInspectedWorkflow(null)}
          className="fixed inset-0 bg-black/40 backdrop-blur-xs flex items-center justify-center p-4 z-50"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-lg p-4 rounded-xl bg-white border border-[#dfe4eb] shadow-xl space-y-3 max-h-[80vh] flex flex-col"
          >
            <div className="flex items-center justify-between pb-2 border-b border-[#dfe4eb]">
              <div>
                <h3 id="inspected-workflow-title" className="font-semibold text-xs text-[#0a0d14]">
                  Workflow Steps: {inspectedWorkflow.slug}
                </h3>
                <span className="text-[11px] font-mono text-[#868c98]">
                  Healing: {inspectedWorkflow.healing.provider} · {inspectedWorkflow.steps.length} steps
                </span>
              </div>
              <button
                type="button"
                onClick={() => setInspectedWorkflow(null)}
                className="text-xs text-[#868c98] hover:text-[#0a0d14] px-2 py-0.5 rounded hover:bg-[#f8f9fb] cursor-pointer"
              >
                Close
              </button>
            </div>
            <div className="overflow-y-auto divide-y divide-[#eceff4] text-xs">
              {inspectedWorkflow.steps.map((st) => (
                <div key={st.step_id} className="py-2 flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[10px] text-[#868c98] tabular-nums">#{st.order}</span>
                      <span className="font-mono font-semibold text-[#0a0d14]">{st.action}</span>
                      {st.is_secret_placeholder && (
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-[#fffbf0] border border-[#f5d99b] text-[#b45309] font-mono text-[10px]">
                          <Lock className="size-2.5" />
                          Redacted Secret Placeholder
                        </span>
                      )}
                    </div>
                    <p className="text-[11px] text-[#525866] mt-0.5 truncate">
                      {st.is_secret_placeholder
                        ? "Protected input — suppressed on capture; fails closed during unattended cron."
                        : st.anchor?.name || st.anchor?.automation_id || st.target_window || st.text || st.keys.join("+")}
                    </p>
                  </div>
                  <span className="text-[10px] font-mono text-[#868c98] shrink-0">
                    {st.target_app || "desktop"}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Detail Drawer Modal */}
      {selectedSkill && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="selected-playbook-title"
          onClick={() => setSelectedSkill(null)}
          className="fixed inset-0 bg-black/40 backdrop-blur-xs flex items-center justify-center p-4 z-50 animate-in fade-in duration-150"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md p-4 rounded-xl bg-white border border-[#dfe4eb] shadow-xl space-y-3"
          >
            <div className="flex items-center justify-between pb-2 border-b border-[#dfe4eb]">
              <div>
                <h3 id="selected-playbook-title" className="font-semibold text-xs text-[#0a0d14]">
                  Playbook: {selectedSkill.name}
                </h3>
                <span className="text-[11px] font-mono text-[#868c98]">
                  {formatFramework(selectedSkill.framework)}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setSelectedSkill(null)}
                className="text-xs text-[#868c98] hover:text-[#0a0d14] px-2 py-0.5 rounded hover:bg-[#f8f9fb] cursor-pointer"
              >
                Close
              </button>
            </div>
            <p className="text-xs text-[#525866] leading-relaxed">
              {selectedSkill.description}
            </p>
            <div className="pt-2 border-t border-[#dfe4eb] flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => {
                  handleTestSkill(selectedSkill);
                  setSelectedSkill(null);
                }}
                className="px-3 py-1 rounded-lg bg-[#1a1a1c] hover:bg-[#2c3038] text-white text-xs font-medium cursor-pointer"
              >
                Run Verification
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}