import type { LiveRelayStatus, RelayRejectCode } from "../services/extraDataService";

export interface RelayRejectInfo {
  code: RelayRejectCode;
  /** Short label shown in place of "Reconnecting...". */
  label: string;
  /** Next step shown in the tooltip. Mirrors RELAY_REJECT_MESSAGES in relay/client.py. */
  nextStep: string;
}

const REJECT_INFO: Record<RelayRejectCode, Omit<RelayRejectInfo, "code">> = {
  invalid_key: {
    label: "Relay key not recognized",
    nextStep:
      "This relay key isn't recognized. Run `extra key` on this computer, or sign in again in the Extra app.",
  },
  fleet_full: {
    label: "Device limit full",
    nextStep:
      "Your plan's device limit is full. Remove an unused computer at https://extra.yantraos.com/dashboard, then this computer connects automatically.",
  },
  account_inactive: {
    label: "Account inactive",
    nextStep: "This Extra account isn't active. Sign in at https://extra.yantraos.com/dashboard.",
  },
  auth_required: {
    label: "Not signed in",
    nextStep:
      "No relay key is configured. Sign in in the Extra app or run `extra connect --key <key>`.",
  },
};

/**
 * Returns the reject reason to show while the relay is retrying ("reconnecting",
 * or "connecting" on the next attempt) because the hub rejected it with a known
 * reason code; null otherwise. Showing it during "connecting" too keeps the label
 * from flickering to "Connecting..." on every retry.
 */
export function getRelayRejectInfo(
  status: Pick<LiveRelayStatus, "status" | "last_error_code"> | null | undefined,
): RelayRejectInfo | null {
  if (!status || (status.status !== "reconnecting" && status.status !== "connecting")) return null;
  const code = status.last_error_code;
  if (!code || !(code in REJECT_INFO)) return null;
  return { code, ...REJECT_INFO[code] };
}
