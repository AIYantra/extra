import type { LiveRelayStatus } from "../services/extraDataService";
import { getRelayRejectInfo } from "./relayReject";

export type IndicatorTone = "ok" | "warn" | "neutral";
export type IndicatorAction = "restart_engine" | "reconnect_relay" | null;

export interface StatusIndicator {
  tone: IndicatorTone;
  label: string;
  tooltip: string;
  /** One-click fix the pill triggers, or null when clicking can't help. */
  action: IndicatorAction;
}

export interface StatusIndicatorInput {
  engineOnline: boolean;
  restartingEngine?: boolean;
  reconnectingRelay?: boolean;
  relayStatus: Pick<LiveRelayStatus, "status" | "connected" | "token_configured" | "last_error_code"> | null;
  isAuthenticated: boolean;
  isLocalOfflineMode: boolean;
}

export interface StatusIndicators {
  engine: StatusIndicator;
  relay: StatusIndicator;
}

/**
 * Maps local engine health and cloud relay status to two separate top-bar pills.
 * "Local engine" is the process on this computer (127.0.0.1:8000) that captures the
 * screen and sends input. "Cloud relay" is the link to the Extra Cloud Hub that
 * ChatGPT and other cloud agents use; it is what ChatGPT reports as Online/Offline.
 */
export function getStatusIndicators(input: StatusIndicatorInput): StatusIndicators {
  const engine: StatusIndicator = input.restartingEngine
    ? {
        tone: "warn",
        label: "Restarting engine...",
        tooltip: "Restarting the local engine on this computer.",
        action: null,
      }
    : input.engineOnline
      ? {
          tone: "ok",
          label: "Local engine",
          tooltip:
            "The Extra engine on this computer is running. It captures the screen and sends mouse and keyboard input.",
          action: null,
        }
      : {
          tone: "warn",
          label: "Local engine offline",
          tooltip:
            "The Extra engine on this computer isn't reachable, so nothing can be automated here. Click to restart it.",
          action: "restart_engine",
        };

  return { engine, relay: getRelayIndicator(input) };
}

function getRelayIndicator(input: StatusIndicatorInput): StatusIndicator {
  const { relayStatus } = input;

  if (input.reconnectingRelay) {
    return {
      tone: "warn",
      label: "Connecting relay...",
      tooltip: "Reconnecting this computer to the Extra Cloud Hub.",
      action: null,
    };
  }
  if (!input.engineOnline) {
    return {
      tone: "neutral",
      label: "Cloud relay unknown",
      tooltip:
        "The cloud relay runs inside the local engine. Restart the local engine first; the relay reconnects on its own.",
      action: null,
    };
  }
  if (input.isLocalOfflineMode || relayStatus?.status === "disabled") {
    return {
      tone: "neutral",
      label: "Cloud relay off",
      tooltip:
        "Offline mode is on, so ChatGPT and other cloud agents can't reach this computer. Switch to Online in the account menu.",
      action: null,
    };
  }
  if (!input.isAuthenticated && !relayStatus?.token_configured) {
    return {
      tone: "neutral",
      label: "Cloud relay off",
      tooltip: "Not signed in. Click Connect Cloud to let ChatGPT and other cloud agents reach this computer.",
      action: null,
    };
  }

  if (!relayStatus) {
    // Before the first status poll returns, the relay state is unknown: don't claim it stopped.
    return {
      tone: "neutral",
      label: "Checking relay...",
      tooltip: "Checking the cloud relay status with the local engine.",
      action: null,
    };
  }

  const reject = getRelayRejectInfo(relayStatus);
  if (reject) {
    return { tone: "warn", label: reject.label, tooltip: reject.nextStep, action: null };
  }

  switch (relayStatus.status) {
    case "connected":
      return {
        tone: "ok",
        label: "Cloud relay",
        tooltip: "Connected to the Extra Cloud Hub. ChatGPT and other cloud agents see this computer as Online.",
        action: null,
      };
    case "connecting":
      return {
        tone: "warn",
        label: "Connecting relay...",
        tooltip: "Connecting this computer to the Extra Cloud Hub.",
        action: null,
      };
    case "stopping":
      return {
        tone: "warn",
        label: "Stopping relay...",
        tooltip: "The cloud relay is shutting down.",
        action: null,
      };
    case "reconnecting":
      return {
        tone: "warn",
        label: "Cloud relay reconnecting",
        tooltip:
          "Lost the connection to the Extra Cloud Hub; retrying automatically. ChatGPT shows this computer as Offline until it reconnects. Click to reconnect now.",
        action: "reconnect_relay",
      };
    case "stopped":
      return {
        tone: "warn",
        label: "Cloud relay stopped",
        tooltip:
          "The local engine is running but isn't connected to the Extra Cloud Hub, so ChatGPT shows this computer as Offline. Click to reconnect.",
        action: "reconnect_relay",
      };
    default:
      // A status this app doesn't know: stay neutral rather than offering a fix that may not apply.
      return {
        tone: "neutral",
        label: "Cloud relay unknown",
        tooltip: "The local engine reported a relay status this app doesn't recognize. It updates on the next check.",
        action: null,
      };
  }
}
