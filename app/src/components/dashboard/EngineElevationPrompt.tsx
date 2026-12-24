import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { RefreshCw, ShieldAlert } from "lucide-react";

interface EngineElevationPromptProps {
  isOpen: boolean;
  isRestarting: boolean;
  message: string;
  onConfirm: () => void;
  onClose: () => void;
}

/** Asks before restarting the engine so it inherits the app's Administrator rights. */
export function EngineElevationPrompt({
  isOpen,
  isRestarting,
  message,
  onConfirm,
  onClose,
}: EngineElevationPromptProps) {
  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && !isRestarting && onClose()}>
      <DialogContent className="sm:max-w-md bg-white text-[#1a1a1c] shadow-2xl">
        <DialogHeader>
          <div className="flex items-center gap-2 text-[#b7791f]">
            <span className="p-1 rounded-md bg-[#fff8e6] border border-[#f5dfa8]">
              <ShieldAlert className="size-5 text-[#b7791f]" />
            </span>
            <DialogTitle className="text-sm font-semibold tracking-tight text-[#1a1a1c]">
              Engine isn't running as Administrator
            </DialogTitle>
          </div>
          <DialogDescription className="text-xs text-[#525866] pt-1 leading-relaxed">
            {message ||
              "Extra is running as Administrator but its engine isn't. Restart the engine as Administrator?"}
          </DialogDescription>
        </DialogHeader>

        <p className="text-xs text-[#525866] leading-relaxed">
          Windows blocks input from a standard-user engine into windows that run as Administrator.
          Restarting stops any running task and reconnects the cloud relay.
        </p>

        <DialogFooter className="gap-2 sm:gap-0 pt-2 border-t border-[#dfe4eb]">
          <Button
            variant="outline"
            size="sm"
            onClick={onClose}
            disabled={isRestarting}
            className="text-xs border-[#dfe4eb] bg-white text-[#525866] hover:text-[#1a1a1c] cursor-pointer"
          >
            Not now
          </Button>
          <Button
            variant="default"
            size="sm"
            onClick={onConfirm}
            disabled={isRestarting}
            className="text-xs bg-[#1677ff] hover:bg-[#4096ff] active:bg-[#0958d9] text-white font-medium gap-1.5 cursor-pointer shadow-2xs"
          >
            <RefreshCw className={`size-3.5 ${isRestarting ? "animate-spin" : ""}`} />
            <span>{isRestarting ? "Restarting..." : "Restart engine as Administrator"}</span>
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
