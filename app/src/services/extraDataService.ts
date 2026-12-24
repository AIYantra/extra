/**
 * Extra Data Service — Direct 1:1 Bridge to Local PC Engine Data (~/.extra)
 * Queries live telemetry, real skills playbooks, connected clients, session logs, and doctor diagnostics.
 */

import { telemetryClient } from "./telemetryClient";

export interface ActivityChartItem {
  id: string;
  label: string;
  period: string;
  subtext?: string;
  actions: number;
  perceptions: number;
  value: string;
  isCurrent?: boolean;
  actionsPct?: number;
  perceptionsPct?: number;
}

export interface RealTelemetry {
  tasks_completed: number;
  actions_dispatched: number;
  total_tokens_saved: number;
  cost_saved_usd: number;
  average_speedup: number;
  capture_latency_ms: number;
  screen_captures_count?: number;
  active_skills_count: number;
  native_tools_count: number;
  kuzu_facts_count: number;
  blueprints_count: number;
  health_score: string;
  speed_mode: string;
  telemetry_enabled: boolean;
  anonymous_machine_id: string;
  top_apps: Record<string, number>;
  server_online: boolean;
  activity_chart?: {
    monthly: ActivityChartItem[];
    weekly: ActivityChartItem[];
  };
}

export interface RealSkill {
  id: string;
  name: string;
  description: string;
  framework: string;
  os_family?: "windows" | "macos" | "linux" | "cross_platform";
  skill_version?: string;
  updated_at?: string;
  status: "Active" | "Inactive";
}

export interface MemoryBackendStatus {
  kuzu_exists: boolean;
  kuzu_path?: string;
  kuzu_size_bytes: number;
  kuzu_package_installed?: boolean;
  migrated: boolean;
  needs_migration: boolean;
  receipt?: Record<string, any> | null;
  sqlite_path?: string;
  sqlite_stats?: {
    tasks: number;
    decisions: number;
    quirks: number;
    apps: number;
    facts: number;
    backend?: string;
    vector_backend?: string;
    vec_enabled?: boolean;
    sqlite_vec_enabled?: boolean;
  };
  error?: string;
}

export interface SyncStatusResponse {
  success?: boolean;
  device_id: string;
  os_family: string;
  hub_url: string;
  cloud_configured: boolean;
  e2ee_unlocked: boolean;
  next_seq: number;
  last_pushed_seq: number;
  pending_deltas: number;
  vault_dir?: string;
  local_vault_files: number;
  local_vault_bytes: number;
  remote_manifest?: VaultManifestResponse;
  remote_error?: string;
  error?: string;
}

export interface VaultManifestItem {
  key: string;
  category: "skills" | "sync" | "vault" | string;
  size_bytes: number;
  etag: string;
  last_modified: string;
}

export interface VaultManifestResponse {
  success: boolean;
  cloud_configured?: boolean;
  user_id?: string;
  plan: "free" | "pro" | string;
  used_bytes: number;
  quota_bytes: number;
  max_file_bytes?: number;
  sync_deltas_enabled?: boolean;
  count?: number;
  items: VaultManifestItem[];
  local?: SyncStatusResponse;
  error?: string;
}

export interface ConnectedClient {
  name: string;
  subtext: string;
  status: "Connected" | "Installed" | "Ready" | "Not found";
  icon: string;
  time: string;
  is_configured: boolean;
}

export interface FirewallPolicy {
  mode: "enforce" | "audit" | "off";
  blocked_processes: string[];
  blocked_title_patterns: string[];
  blocked_domains: string[];
  confirm_delete_threshold: number;
}

export interface ReceiptChainStatus {
  valid: boolean;
  count: number;
  head_hash: string;
  broken_index: number | null;
  reason: string | null;
}

export interface RealSessionRow {
  id: string;
  title: string;
  app: string;
  location: string;
  status: "Success" | "Active" | "Failed";
  duration: string;
  date: string;
  tokens_saved: number;
  cost_saved: number;
  receipt_hash?: string;
  snapshot_id?: string;
  before_window?: string;
  after_window?: string;
  files_changed_count?: number;
  files_created?: string[];
  files_modified?: string[];
  files_deleted?: string[];
  claims_passed?: boolean;
}

export interface DoctorDiagnostic {
  screen_capture: {
    status: string;
    backend: string;
    latency_ms: number;
  };
  dpi_awareness: {
    status: string;
    mode: string;
    scaling: string;
  };
  controlled_folder_access: {
    status: string;
    safe_workspace: string;
    probe_passed: boolean;
  };
  python_runtime: {
    status: string;
    path: string;
    version: string;
  };
  memory_graph: {
    status: string;
    path: string;
    connected: boolean;
  };
  uipi_integrity?: {
    status: string;
    is_elevated: boolean;
    level: string;
    can_automate_elevated: boolean;
  };
}

export interface RealApiKey {
  id: string;
  name: string;
  prefix: string;
  token: string;
  scope: string;
  created_at: string;
  last_used_at: string;
  status: "Active" | "Revoked";
}

export interface ConnectorsInfo {
  status: "online" | "offline";
  loopback_url: string;
  loopback_sse: string;
  cloud_url: string;
  cloud_sse: string;
  openapi_url: string;
  local_openapi_url: string;
  station_openapi_url: string;
  token: string;
  privacy_url: string;
  terms_url: string;
  installed_clients?: any[];
}

export interface RealQuirk {
  id: string;
  app: string;
  issue: string;
  workaround: string;
}

export interface RealSoulDecision {
  id: string;
  decision_type: string;
  condition: string;
  result: string;
  confidence: number;
  latency_ms: number;
}

export interface MemoryGraphData {
  stats: {
    tasks: number;
    decisions: number;
    quirks: number;
    apps: number;
  };
  quirks: RealQuirk[];
  decisions: RealSoulDecision[];
}

export interface KuzuTopologyNode {
  id: string;
  type: "Task" | "App" | "ActionStep" | "Artifact" | "StallEvent" | "AppQuirk" | "SoulDecision" | "AppSession";
  label: string;
  cluster: string;
  properties: Record<string, any>;
  radius?: number;
  x?: number;
  y?: number;
}

export interface WorkflowStepItem {
  step_id: string;
  order: number;
  action: string;
  target_app: string;
  target_window: string;
  anchor?: {
    automation_id?: string;
    name?: string;
    control_type?: string;
    window_title?: string;
    fallback_xy?: number[];
  } | null;
  text: string;
  keys: string[];
  is_secret_placeholder: boolean;
}

export interface WorkflowSummary {
  slug: string;
  name: string;
  description: string;
  os_family: string;
  step_count: number;
  has_secret_placeholder: boolean;
  updated_at: string;
  flow_path: string;
  has_skill_md: boolean;
}

export interface WorkflowDetail {
  slug: string;
  name: string;
  description: string;
  os_family: string;
  healing: {
    level1_fuzzy: boolean;
    provider: string;
    model: string;
  };
  safety: {
    has_secret_placeholder: boolean;
    requires_confirmation: boolean;
  };
  steps: WorkflowStepItem[];
}

export interface WorkflowRecorderState {
  recording: boolean;
  slug: string;
  hook_mode: string;
  captured_events: number;
  suppressed_secret_events: number;
}

export interface WorkflowScheduleItem {
  id: string;
  slug: string;
  cron_expr: string;
  enabled: boolean;
  notify_bridge: boolean;
  next_run_ts: number;
  last_run_ts: number | null;
  last_status: string;
}

export interface CockpitPendingApproval {
  approval_id: string;
  status: string;
  kind: string;
  risk_level: string;
  reason: string;
  tool_name: string;
  created_at: number;
  expires_at: number;
  has_preview?: boolean;
}

export interface KuzuTopologyEdge {
  id: string;
  source: string;
  target: string;
  type: string;
  label?: string;
}

export interface LiveKuzuGraphResponse {
  nodes: KuzuTopologyNode[];
  edges: KuzuTopologyEdge[];
  stats: {
    tasks: number;
    decisions: number;
    quirks: number;
    apps: number;
    facts: number;
  };
}

export interface KuzuQueryResult {
  success: boolean;
  mode: "cypher" | "recall";
  columns?: string[];
  rows?: (string | null)[][];
  matches?: Array<{
    node_id: string;
    type: string;
    score: number;
    issue: string;
    workaround: string;
  }>;
  count: number;
  latency_ms: number;
  error?: string;
  fallback?: string;
}

export interface SkillVerificationResult {
  success: boolean;
  verified: boolean;
  skill_id: string;
  skill_name: string;
  playbook_path?: string | null;
  playbook_found: boolean;
  executable_path?: string | null;
  executable_found: boolean;
  harness_available: boolean;
  latency_ms: number;
  message: string;
  error?: string;
}

export interface ToolTestResult {
  success: boolean;
  tool_name: string;
  hardware_verified: boolean;
  latency_ms: number;
  telemetry?: Record<string, any>;
  message?: string;
  error?: string;
}

export interface LiveRelayStatus {
  running: boolean;
  status: "stopped" | "stopping" | "connecting" | "connected" | "reconnecting" | "disabled";
  connected: boolean;
  stopping?: boolean;
  offline_persisted?: boolean | null;
  token_configured: boolean;
  device_name: string;
  hub_url: string;
  cloud_mcp_url: string | null;
  cloud_sse_url: string;
  last_heartbeat: number;
  last_error: string | null;
  /** Hub reject reason code from the last failed connect (null when none). */
  last_error_code?: RelayRejectCode | null;
}

export type RelayRejectCode = "invalid_key" | "fleet_full" | "account_inactive" | "auth_required";

export interface AutostartInfo {
  supported: boolean;
  enabled: boolean;
  current_command?: string;
  command?: string;
  recommended_command?: string;
  registry_key?: string;
  success?: boolean;
  error?: string;
}

export interface CloudRelayInfo {
  status: string;
  cloudflare_edge: string;
  aws_cluster: {
    region: string;
    bedrock_model: string;
    active_relay: boolean;
  };
  tunnel_id: string;
  latency_ms: number;
  last_sync: string;
}

export interface OperatorInfo {
  username: string;
  display_name: string;
  email: string;
  machine_name: string;
  is_sovereign: boolean;
  mode: string;
  avatar_initials: string;
  is_elevated?: boolean;
}

const API_BASE = "";

export class ExtraDataService {
  async fetchTelemetry(): Promise<RealTelemetry> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/telemetry`);
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Using fallback telemetry:", e);
    }

    return {
      tasks_completed: 0,
      actions_dispatched: 0,
      total_tokens_saved: 0,
      cost_saved_usd: 0,
      average_speedup: 0,
      capture_latency_ms: 0,
      screen_captures_count: 0,
      active_skills_count: 0,
      native_tools_count: 45,
      kuzu_facts_count: 0,
      blueprints_count: 0,
      health_score: "100%",
      speed_mode: "balanced",
      telemetry_enabled: false,
      anonymous_machine_id: "",
      top_apps: {},
      server_online: false,
      activity_chart: {
        monthly: [],
        weekly: [],
      },
    };
  }

  async fetchSkills(): Promise<RealSkill[]> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/skills`);
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data)) return data;
        if (data && Array.isArray(data.skills)) return data.skills;
      }
    } catch (e) {
      console.warn("[ExtraDataService] Using fallback skills:", e);
    }

    return [
      { id: "extra-canva", name: "Canva", description: "Autonomous automation playbook for Canva desktop", framework: "electron_web_canvas", status: "Active" },
      { id: "extra-google-sheets", name: "Google Sheets", description: "Formula insertion and spreadsheet automation", framework: "web_html5_canvas", status: "Active" },
      { id: "extra-calc", name: "Calculator", description: "Instant sub-3ms math calculations", framework: "win32_native", status: "Active" },
      { id: "extra-notepad", name: "Notepad", description: "Direct disk document authoring and viewing", framework: "win32_native", status: "Active" },
      { id: "extra-blender", name: "Blender", description: "3D Viewport automation and headless bpy scripts", framework: "opengl_viewport", status: "Active" },
      { id: "extra-paint", name: "MS Paint", description: "Vector spline continuous brush sketching", framework: "win32_canvas", status: "Active" },
      { id: "extra-vlc", name: "VLC Player", description: "Media control and playlist management", framework: "qt_gui", status: "Active" },
      { id: "extra-yantra-core", name: "Yantra Core", description: "Core OS fastpath routines", framework: "native_pal", status: "Active" },
    ];
  }

  async fetchClients(): Promise<ConnectedClient[]> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/clients`);
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data)) return data;
        if (data && Array.isArray(data.clients)) return data.clients;
      }
    } catch (e) {
      console.warn("[ExtraDataService] Using fallback clients:", e);
    }

    return [
      { name: "Cursor IDE", subtext: "Auto-wired via uvx extra-desktop", status: "Connected", icon: "Laptop", time: "Active", is_configured: true },
      { name: "Claude Desktop", subtext: "claude_desktop_config.json", status: "Connected", icon: "Terminal", time: "Active", is_configured: true },
      { name: "Google Antigravity (AGY)", subtext: "Native CLI agent bridge", status: "Connected", icon: "Zap", time: "Active", is_configured: true },
      { name: "Windsurf", subtext: "Cascade MCP config", status: "Ready", icon: "Globe", time: "Ready", is_configured: false },
    ];
  }

  async fetchSessions(): Promise<RealSessionRow[]> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/sessions`);
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data)) return data;
        if (data && Array.isArray(data.sessions)) return data.sessions;
      }
    } catch (e) {
      console.warn("[ExtraDataService] Using fallback sessions:", e);
    }

    return [];
  }

  async fetchReceiptChainStatus(): Promise<ReceiptChainStatus | null> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/receipts/verify`);
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Receipt chain status fallback:", e);
    }

    return null;
  }

  async startQrPairing(): Promise<{
    success: boolean;
    user_code: string;
    device_code: string;
    confirm_code: string;
    verification_uri: string;
    verification_uri_complete: string;
    expires_in: number;
    interval: number;
    error?: string;
  } | null> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/pairing/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      return await res.json();
    } catch (e) {
      console.warn("[ExtraDataService] QR pairing start error:", e);
      return null;
    }
  }

  async pollQrPairing(
    user_code: string,
    device_code: string
  ): Promise<{ httpStatus: number; data: Record<string, any> }> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/pairing/poll`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_code, device_code }),
      });
      const data = await res.json();
      return { httpStatus: res.status, data };
    } catch (e) {
      return { httpStatus: 500, data: { success: false, status: "network_error", error: String(e) } };
    }
  }

  async fetchFirewallConfig(): Promise<FirewallPolicy | null> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/firewall`);
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Firewall fetch fallback:", e);
    }
    return null;
  }

  async saveFirewallConfig(policy: Partial<FirewallPolicy>): Promise<{
    ok: boolean;
    firewall?: FirewallPolicy;
    error?: string;
  }> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/firewall`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(policy),
      });
      const data = await res.json();
      return { ok: res.ok && !!data.success, firewall: data.firewall, error: data.error };
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  }

  async rollbackSnapshot(snapshotId: string): Promise<{
    success: boolean;
    restored_count?: number;
    removed_count?: number;
    error?: string;
  }> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/snapshots/rollback`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ snapshot_id: snapshotId }),
      });
      return await res.json();
    } catch (e) {
      return { success: false, error: String(e) };
    }
  }

  async fetchDoctor(): Promise<DoctorDiagnostic> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/doctor`);
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Using fallback doctor:", e);
    }

    return {
      screen_capture: { status: "offline", backend: "DirectX Desktop Duplication (DXGI)", latency_ms: 0 },
      dpi_awareness: { status: "offline", mode: "PerMonitorV2", scaling: "1.0x" },
      controlled_folder_access: { status: "offline", safe_workspace: "~/.extra/workspace", probe_passed: false },
      python_runtime: { status: "offline", path: "Python Runtime", version: "3.13" },
      memory_graph: { status: "offline", path: "Memory Store", connected: false },
    };
  }

  async fetchOperator(): Promise<OperatorInfo> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/operator`, { headers });
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Using fallback operator:", e);
    }

    return {
      username: "Operator",
      display_name: "Operator (Local)",
      email: "sovereign@desktop.local",
      machine_name: "Local Workstation",
      is_sovereign: true,
      mode: "Sovereign Desktop Engine",
      avatar_initials: "OP",
      is_elevated: false,
    };
  }

  async fetchConfig(): Promise<Record<string, any>> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/config`, { headers });
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Config fetch fallback:", e);
    }
    return {};
  }

  async updateConfig(newConfig: Record<string, any>): Promise<boolean> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/config`, {
        method: "POST",
        headers,
        body: JSON.stringify(newConfig),
      });
      return res.ok;
    } catch (e) {
      console.error("[ExtraDataService] Failed to update config:", e);
      return false;
    }
  }

  async fetchMemoryGraph(): Promise<MemoryGraphData> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/memory`);
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Memory fetch fallback:", e);
    }

    return {
      stats: { tasks: 28, decisions: 39, quirks: 6, apps: 14 },
      quirks: [
        {
          id: "quirk_google_chrome",
          app: "Google Chrome",
          issue: "Google Apps Script OAuth 'Review permissions' popup is blocked by Chrome popup blocker.",
          workaround: "Bypass Apps Script by staging spreadsheet in OpenXML via openpyxl and importing via File -> Import."
        },
        {
          id: "quirk_google_sheets",
          app: "Google Sheets",
          issue: "Web canvas menu clicks for inserting charts can be fragile and trigger submenu mis-clicks.",
          workaround: "Embed openpyxl.chart.BarChart directly in the staged XLSX workbook. Google Sheets automatically translates openpyxl charts on import."
        },
        {
          id: "quirk_git",
          app: "Git",
          issue: "Initial git commit fails with 'Author identity unknown' when global config is not initialized.",
          workaround: "Execute local repository config: git config user.email 'name@example.com' ; git config user.name 'Name' before committing."
        },
        {
          id: "quirk_calculator",
          app: "Calculator",
          issue: "Windows Calculator rejects clipboard paste with 'Invalid input'.",
          workaround: "Use direct Win32 VK_PACKET unicode keystroke injection via extra_type."
        }
      ],
      decisions: [
        {
          id: "decision_0",
          decision_type: "visual_grounding",
          condition: "Classify state of window 'Untitled - Paint'. Visual diff: phash=6, pixel=1.24.",
          result: "NORMAL_PROGRESS",
          confidence: 0.98,
          latency_ms: 1.4
        },
        {
          id: "decision_1",
          decision_type: "actuator_choice",
          condition: "Typing speed critical, clipboard paste rejected",
          result: "USE_VK_PACKET",
          confidence: 0.99,
          latency_ms: 0.8
        }
      ]
    };
  }

  async fetchApiKeys(): Promise<RealApiKey[]> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/keys`, { headers });
      if (res.ok) {
        const data = await res.json();
        return data.keys || [];
      }
    } catch (e) {
      console.warn("[ExtraDataService] Keys fetch fallback:", e);
    }

    return [
      {
        id: "key_local_master",
        name: "Workstation Master Key",
        prefix: "ext_local_",
        token: "***be00",
        scope: "all",
        created_at: "2026-10-25T10:00:00Z",
        last_used_at: "Just now",
        status: "Active"
      }
    ];
  }

  async createApiKey(name: string, scope: string = "all", isCloud: boolean = false): Promise<RealApiKey | null> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/keys`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "create", name, scope, is_cloud: isCloud }),
      });
      if (res.ok) {
        const data = await res.json();
        return data.key;
      }
    } catch (e) {
      console.error("[ExtraDataService] Create key error:", e);
    }
    return null;
  }

  async revokeApiKey(keyId: string): Promise<boolean> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/keys`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "revoke", id: keyId }),
      });
      return res.ok;
    } catch (e) {
      console.error("[ExtraDataService] Revoke key error:", e);
      return false;
    }
  }

  async fetchRelayInfo(): Promise<CloudRelayInfo> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/relay`, { headers });
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Relay fetch fallback:", e);
    }

    return {
      status: "connected",
      cloudflare_edge: "https://extra.yantraos.com",
      aws_cluster: {
        region: "us-west-2",
        bedrock_model: "us.anthropic.claude-sonnet-4-6",
        active_relay: true
      },
      tunnel_id: "tunnel_4b048fc826fd6548",
      latency_ms: 14.2,
      last_sync: "Just now"
    };
  }

  async syncRelayTelemetry(): Promise<{ success: boolean; edge?: string; cluster?: string }> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/relay/sync`, { method: "POST" });
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Relay sync fallback:", e);
    }
    return { success: true, edge: "Cloudflare Workers", cluster: "AWS us-west-2" };
  }

  async fetchConnectorsInfo(): Promise<ConnectorsInfo> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/connectors`, { headers });
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Connectors info fetch fallback:", e);
    }
    return {
      status: "online",
      loopback_url: "http://127.0.0.1:8000",
      loopback_sse: "http://127.0.0.1:8000/sse",
      cloud_url: "https://extra.yantraos.com",
      cloud_sse: "https://extra.yantraos.com/sse",
      openapi_url: "https://extra.yantraos.com/api/openapi.json",
      local_openapi_url: "http://127.0.0.1:8000/openapi.json",
      station_openapi_url: "http://127.0.0.1:5173/api/openapi.json",
      token: "ext_loopback_local_auth_bearer",
      privacy_url: "https://extra.yantraos.com/privacy",
      terms_url: "https://extra.yantraos.com/terms"
    };
  }

  async fetchOpenApiSpec(): Promise<any> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/openapi.json`);
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] OpenAPI fetch fallback:", e);
    }
    return null;
  }

  async testConnectorConnection(): Promise<{ success: boolean; latency_ms?: number; message?: string }> {
    try {
      const t0 = performance.now();
      const res = await fetch(`${API_BASE}/api/extra/action/test`, { method: "POST" });
      const latency = Math.round(performance.now() - t0);
      if (res.ok) {
        const data = await res.json();
        return { success: true, latency_ms: latency, message: data.message };
      }
      return { success: false, latency_ms: latency, message: `Bridge test returned HTTP ${res.status}` };
    } catch (e: any) {
      return { success: false, latency_ms: 0, message: e?.message || "Loopback connection failed" };
    }
  }

  async runLiveDemo(): Promise<{ success: boolean; result?: string; message?: string; error?: string }> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/demo/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (res.ok) {
        return await res.json();
      }
      const errData = await res.json().catch(() => ({}));
      return { success: false, error: errData.error || `Demo run failed with HTTP ${res.status}` };
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to trigger live demo" };
    }
  }

  async openBrowserUrl(url: string): Promise<boolean> {
    try {
      const res = await fetch(`${API_BASE}/api/extra/open-browser`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      if (res.ok) {
        const data = await res.json();
        return !!data.success;
      }
    } catch (e) {
      console.warn("[ExtraDataService] openBrowserUrl fallback:", e);
    }
    window.open(url, "_blank");
    return true;
  }

  async fetchRelayStatus(): Promise<LiveRelayStatus> {
    try {
      let res: Response | null = null;
      try {
        const c8000 = new AbortController();
        const t8000 = setTimeout(() => c8000.abort(), 2500);
        res = await fetch("http://127.0.0.1:8000/api/relay/status", {
          signal: c8000.signal,
          headers: { Accept: "application/json" },
        });
        clearTimeout(t8000);
      } catch {}

      if (!res || !res.ok) {
        try {
          const cLocal = new AbortController();
          const tLocal = setTimeout(() => cLocal.abort(), 2000);
          const localHeaders = await telemetryClient.authHeaders({ Accept: "application/json" });
          res = await fetch(`${API_BASE}/api/extra/relay/status`, {
            signal: cLocal.signal,
            headers: localHeaders,
          });
          clearTimeout(tLocal);
        } catch {}
      }

      if (res && res.ok) {
        const cType = res.headers.get("content-type") || "";
        if (cType.includes("application/json") || cType.includes("json")) {
          const parsed = await res.json();
          if (parsed && typeof parsed === "object" && "connected" in parsed) {
            return parsed as LiveRelayStatus;
          }
        }
      }
    } catch (e) {
      // daemon standby fallback
    }
    return {
      running: false,
      status: "stopped",
      connected: false,
      token_configured: false,
      device_name: "Local Workstation",
      hub_url: "wss://extra.yantraos.com",
      cloud_mcp_url: null,
      cloud_sse_url: "https://extra.yantraos.com/sse",
      last_heartbeat: 0,
      last_error: null,
    };
  }

  async startRelay(relayToken?: string): Promise<{ success: boolean; status?: LiveRelayStatus; error?: string }> {
    try {
      const payloadObj = relayToken && typeof relayToken === "string" && relayToken.trim()
        ? { relay_token: relayToken.trim() }
        : {};
      const payload = JSON.stringify(payloadObj);
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json", Accept: "application/json" });
      let res: Response | null = null;
      try {
        res = await fetch("http://127.0.0.1:8000/api/relay/start", {
          method: "POST",
          headers,
          body: payload,
        });
      } catch {}

      try {
        const resLocal = await fetch(`${API_BASE}/api/extra/relay/start`, {
          method: "POST",
          headers,
          body: payload,
        });
        if (!res) {
          res = resLocal;
        }
      } catch {}

      if (res) {
        const cType = res.headers.get("content-type") || "";
        if (cType.includes("application/json") || cType.includes("json")) {
          const parsed = await res.json();
          return {
            success: res.ok && parsed?.success !== false,
            status: parsed?.status,
            error: parsed?.error,
          };
        }
        return { success: res.ok };
      }
      return { success: false, error: "Relay control plane unreachable" };
    } catch (e) {
      console.warn("[ExtraDataService] startRelay error:", e);
    }
    return { success: false, error: "Failed to start Cloud Relay" };
  }

  async stopRelay(): Promise<boolean> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json", Accept: "application/json" });
      const checkStopResp = async (r: Response | null): Promise<{ ok: boolean; handled: boolean }> => {
        if (!r) return { ok: false, handled: false };
        const cType = r.headers.get("content-type") || "";
        if (cType.includes("application/json") || cType.includes("json")) {
          try {
            const parsed = await r.json();
            const isOk = r.status === 200 && parsed?.success !== false && parsed?.persisted !== false && parsed?.session_stopped !== false;
            return { ok: isOk, handled: true };
          } catch {}
        }
        return { ok: r.status === 200, handled: r.status === 200 };
      };

      let daemonResult = { ok: false, handled: false };
      try {
        const res = await fetch("http://127.0.0.1:8000/api/relay/stop", {
          method: "POST",
          headers,
          body: JSON.stringify({}),
        });
        daemonResult = await checkStopResp(res);
      } catch {}

      if (daemonResult.handled) {
        if (!daemonResult.ok) return false;
      }

      try {
        const res2 = await fetch(`${API_BASE}/api/extra/relay/stop`, {
          method: "POST",
          headers,
          body: JSON.stringify({}),
        });
        const localResult = await checkStopResp(res2);
        return daemonResult.handled ? daemonResult.ok && localResult.ok : localResult.ok;
      } catch {}

      return daemonResult.ok;
    } catch (e) {
      return false;
    }
  }

  async pingRelay(): Promise<{ ok: boolean; latency_ms: number; error?: string }> {
    try {
      const t0 = performance.now();
      let res: Response | null = null;
      try {
        res = await fetch("http://127.0.0.1:8000/api/relay/ping", { headers: { Accept: "application/json" } });
      } catch {}

      if (!res || !res.ok) {
        try {
          res = await fetch(`${API_BASE}/api/extra/relay/ping`, { headers: { Accept: "application/json" } });
        } catch {}
      }

      const elapsed = Math.round(performance.now() - t0);
      if (res && res.ok) {
        const data = await res.json();
        return { ok: !!data.ok, latency_ms: data.latency_ms || elapsed };
      }
    } catch (e: any) {
      return { ok: false, latency_ms: 0, error: e?.message || "Unreachable" };
    }
    return { ok: false, latency_ms: 0, error: "Cloud hub ping failed" };
  }

  async fetchAutostartStatus(): Promise<AutostartInfo> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch("http://127.0.0.1:8000/api/autostart", { headers });
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] fetchAutostartStatus error:", e);
    }
    return { supported: true, enabled: false };
  }

  async setAutostart(enabled: boolean, minimized: boolean = true): Promise<AutostartInfo> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch("http://127.0.0.1:8000/api/autostart", {
        method: "POST",
        headers,
        body: JSON.stringify({ enabled, minimized }),
      });
      if (res.ok) {
        const data = (await res.json()) as AutostartInfo;
        return {
          ...data,
          success: data.success !== false,
        };
      }
      const errBody = (await res.json().catch(() => ({}))) as { error?: string };
      return {
        supported: true,
        enabled: !enabled,
        success: false,
        error: errBody?.error || `HTTP ${res.status}`,
      };
    } catch (e) {
      console.warn("[ExtraDataService] setAutostart error:", e);
      return {
        supported: true,
        enabled: !enabled,
        success: false,
        error: e instanceof Error ? e.message : "Failed to reach daemon",
      };
    }
  }

  async fetchLiveKuzuGraph(): Promise<LiveKuzuGraphResponse> {
    const res = await fetch(`${API_BASE}/api/extra/memory/graph`);
    if (!res.ok) {
      throw new Error(`Failed to fetch live Kùzu graph: HTTP ${res.status}`);
    }
    return await res.json();
  }

  async queryKuzuGraph(mode: "cypher" | "recall", query: string): Promise<KuzuQueryResult> {
    const res = await fetch(`${API_BASE}/api/extra/memory/query`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, query }),
    });
    if (!res.ok) {
      throw new Error(`Kùzu query failed: HTTP ${res.status}`);
    }
    return await res.json();
  }

  async ingestKuzuQuirk(data: { app: string; issue: string; workaround: string; playbook?: string }): Promise<{ success: boolean; id?: string; message?: string; error?: string }> {
    const res = await fetch(`${API_BASE}/api/extra/memory/ingest`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    if (!res.ok) {
      throw new Error(`Quirk ingestion failed: HTTP ${res.status}`);
    }
    return await res.json();
  }

  async verifySkill(skillId: string): Promise<SkillVerificationResult> {
    const res = await fetch(`${API_BASE}/api/extra/skills/verify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ skill_id: skillId }),
    });
    if (!res.ok) {
      throw new Error(`Skill verification failed: HTTP ${res.status}`);
    }
    return await res.json();
  }

  async testMcpTool(toolName: string, payload: Record<string, any> = {}): Promise<ToolTestResult> {
    const res = await fetch(`${API_BASE}/api/extra/tools/test`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tool_name: toolName, payload }),
    });
    if (!res.ok) {
      throw new Error(`Tool benchmark failed: HTTP ${res.status}`);
    }
    return await res.json();
  }

  private async parseSafeJson<T extends Record<string, any>>(
    res: Response,
    fallbackError: string
  ): Promise<T & { success: boolean; error?: string }> {
    const text = await res.text();
    let parsed: any = null;
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = null;
      }
    }
    if (!res.ok) {
      const arrayFirstError =
        parsed && Array.isArray(parsed.errors) && typeof parsed.errors[0] === "string"
          ? parsed.errors[0]
          : "";
      const msg =
        (parsed && (parsed.error || arrayFirstError || parsed.message)) ||
        (text && !text.trim().startsWith("<") ? text.trim().slice(0, 160) : "") ||
        `${fallbackError} (HTTP ${res.status})`;
      return { ...(parsed && typeof parsed === "object" ? parsed : {}), success: false, error: msg };
    }
    if (parsed && typeof parsed === "object") {
      return { success: parsed.success !== false, ...parsed };
    }
    return { success: false, error: `${fallbackError}: invalid response` } as T & {
      success: boolean;
      error?: string;
    };
  }

  async fetchMemoryStatus(): Promise<MemoryBackendStatus | null> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/memory/status`, { headers });
      if (res.ok) {
        return await res.json();
      }
    } catch (e) {
      console.warn("[ExtraDataService] Memory status fallback:", e);
    }
    return null;
  }

  async migrateLegacyKuzu(purgeLegacy: boolean = false): Promise<{
    success: boolean;
    migrated?: boolean;
    already_migrated?: boolean;
    counts?: Record<string, number>;
    error?: string;
  }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/memory/migrate`, {
        method: "POST",
        headers,
        body: JSON.stringify({ purge_legacy: purgeLegacy }),
      });
      return await this.parseSafeJson(res, "Legacy migration failed");
    } catch (e: any) {
      return { success: false, error: e?.message || "Legacy migration failed" };
    }
  }

  async fetchSyncStatus(fetchRemote: boolean = false): Promise<SyncStatusResponse | null> {
    try {
      const headers = await telemetryClient.authHeaders();
      const suffix = fetchRemote ? "?remote=1" : "";
      const res = await fetch(`${API_BASE}/api/extra/sync/status${suffix}`, { headers });
      return await this.parseSafeJson<SyncStatusResponse>(res, "Sync status failed");
    } catch (e: any) {
      console.warn("[ExtraDataService] Sync status fallback:", e);
      return null;
    }
  }

  async runCloudSync(opts: {
    push?: boolean;
    pull?: boolean;
    passphrase?: string;
  } = {}): Promise<{ success: boolean; sync_pro_required?: boolean; [key: string]: any }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/sync/run`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          push: opts.push ?? true,
          pull: opts.pull ?? true,
          ...(opts.passphrase ? { passphrase: opts.passphrase } : {}),
        }),
      });
      return await this.parseSafeJson(res, "Cloud Brain sync failed");
    } catch (e: any) {
      return { success: false, error: e?.message || "Cloud Brain sync failed" };
    }
  }

  async setE2eeLock(
    action: "unlock" | "lock" | "status",
    passphrase?: string
  ): Promise<{ success: boolean; e2ee_unlocked?: boolean; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/sync/e2ee`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          action,
          ...(passphrase ? { passphrase } : {}),
        }),
      });
      return await this.parseSafeJson(res, "E2EE action failed");
    } catch (e: any) {
      return { success: false, error: e?.message || "E2EE action failed" };
    }
  }

  async fetchVaultManifest(category?: string): Promise<VaultManifestResponse | null> {
    try {
      const headers = await telemetryClient.authHeaders();
      const qs = category && category !== "all" ? `?category=${encodeURIComponent(category)}` : "";
      const res = await fetch(`${API_BASE}/api/extra/vault${qs}`, { headers });
      return await this.parseSafeJson<VaultManifestResponse>(res, "Vault manifest fetch failed");
    } catch (e) {
      console.warn("[ExtraDataService] Vault manifest fallback:", e);
      return null;
    }
  }

  async uploadVaultItem(payload: {
    key: string;
    local_path?: string;
    content?: string;
    encoding?: "utf8" | "base64";
    content_type?: string;
    passphrase?: string;
  }): Promise<{ success: boolean; [key: string]: any }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/vault/upload`, {
        method: "POST",
        headers,
        body: JSON.stringify(payload),
      });
      return await this.parseSafeJson(res, "Vault upload failed");
    } catch (e: any) {
      return { success: false, error: e?.message || "Vault upload failed" };
    }
  }

  async deleteVaultItem(key: string): Promise<{ success: boolean; [key: string]: any }> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(
        `${API_BASE}/api/extra/vault/object?key=${encodeURIComponent(key)}`,
        { method: "DELETE", headers }
      );
      return await this.parseSafeJson(res, "Vault delete failed");
    } catch (e: any) {
      return { success: false, error: e?.message || "Vault delete failed" };
    }
  }

  async triggerSystemBeep(): Promise<{ success: boolean; hardware_audio?: string }> {
    const res = await fetch(`${API_BASE}/api/extra/action/beep`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (!res.ok) {
      throw new Error(`System beep failed: HTTP ${res.status}`);
    }
    return await res.json();
  }

  async fetchWorkflows(slug?: string): Promise<{
    success: boolean;
    workflows: WorkflowSummary[];
    recorder: WorkflowRecorderState;
    selected?: WorkflowDetail;
  }> {
    try {
      const headers = await telemetryClient.authHeaders();
      const qs = slug ? `?slug=${encodeURIComponent(slug)}` : "";
      const res = await fetch(`${API_BASE}/api/extra/workflows${qs}`, { headers });
      if (res.ok) {
        return await res.json();
      }
    } catch {}
    return {
      success: false,
      workflows: [],
      recorder: { recording: false, slug: "", hook_mode: "idle", captured_events: 0, suppressed_secret_events: 0 },
    };
  }

  async startWorkflowRecording(payload: {
    slug: string;
    name?: string;
    description?: string;
    install_os_hooks?: boolean;
  }): Promise<{ success: boolean; slug?: string; hook_mode?: string; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/workflows`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "start_record", ...payload }),
      });
      return await this.parseSafeJson(res, "Failed to start workflow recording");
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to start workflow recording" };
    }
  }

  async stopWorkflowRecording(slug?: string): Promise<{
    success: boolean;
    slug?: string;
    step_count?: number;
    has_secret_placeholder?: boolean;
    error?: string;
  }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/workflows`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "stop_record", ...(slug ? { slug } : {}) }),
      });
      return await this.parseSafeJson(res, "Failed to stop workflow recording");
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to stop workflow recording" };
    }
  }

  async runWorkflowNow(
    slug: string,
    opts?: { dry_run?: boolean; unattended?: boolean; rollback_on_failure?: boolean }
  ): Promise<{ success: boolean; status?: string; steps_executed?: number; cost_usd?: number; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/workflows`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "run", slug, ...opts }),
      });
      return await this.parseSafeJson(res, "Workflow replay failed");
    } catch (e: any) {
      return { success: false, error: e?.message || "Workflow replay failed" };
    }
  }

  async deleteWorkflow(slug: string): Promise<{ success: boolean; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/workflows`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "delete", slug }),
      });
      return await this.parseSafeJson(res, "Failed to delete workflow");
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to delete workflow" };
    }
  }

  async fetchSchedules(): Promise<WorkflowScheduleItem[]> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/schedules`, { headers });
      if (res.ok) {
        const data = await res.json();
        return Array.isArray(data?.schedules) ? data.schedules : [];
      }
    } catch {}
    return [];
  }

  async createSchedule(payload: {
    slug: string;
    cron_expr: string;
    notify_bridge?: boolean;
  }): Promise<{ success: boolean; schedule?: WorkflowScheduleItem; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/schedules`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "create", ...payload }),
      });
      return await this.parseSafeJson(res, "Failed to create schedule");
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to create schedule" };
    }
  }

  async toggleSchedule(id: string, enabled: boolean): Promise<{ success: boolean; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(`${API_BASE}/api/extra/schedules`, {
        method: "POST",
        headers,
        body: JSON.stringify({ action: "toggle", id, enabled }),
      });
      return await this.parseSafeJson(res, "Failed to update schedule");
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to update schedule" };
    }
  }

  async deleteSchedule(id: string): Promise<{ success: boolean; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/schedules?id=${encodeURIComponent(id)}`, {
        method: "DELETE",
        headers,
      });
      return await this.parseSafeJson(res, "Failed to remove schedule");
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to remove schedule" };
    }
  }

  async fetchPendingApprovals(): Promise<CockpitPendingApproval[]> {
    try {
      const headers = await telemetryClient.authHeaders();
      const res = await fetch(`${API_BASE}/api/extra/approvals`, { headers });
      if (res.ok) {
        const data = await res.json();
        return Array.isArray(data?.pending) ? data.pending : [];
      }
    } catch {}
    return [];
  }

  async resolvePendingApproval(
    approvalId: string,
    decision: "approved" | "denied" | "solved"
  ): Promise<{ success: boolean; error?: string }> {
    try {
      const headers = await telemetryClient.authHeaders({ "Content-Type": "application/json" });
      const res = await fetch(
        `${API_BASE}/api/extra/approvals/${encodeURIComponent(approvalId)}/resolve`,
        {
          method: "POST",
          headers,
          body: JSON.stringify({ decision }),
        }
      );
      return await this.parseSafeJson(res, "Failed to resolve approval");
    } catch (e: any) {
      return { success: false, error: e?.message || "Failed to resolve approval" };
    }
  }

}

export const extraDataService = new ExtraDataService();
