import fs from "node:fs";
import path from "node:path";

const CONFIG_PATH = "/tmp/harbor-pi-router/runtime-config.json";
const TARGET_CANDIDATES = [
  ["openrouter", "google/gemini-2.5-flash-lite"],
  ["openrouter", "anthropic/claude-haiku-4.5"],
  ["openrouter", "openai/gpt-4o-mini"],
] as const;

function getTracePath(): string {
  try {
    const cfg = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf-8"));
    if (cfg.trace_path) return cfg.trace_path;
  } catch {
    // Fallback if run outside RoutedPi
  }
  return "/tmp/harbor-pi-router/probe-traces.jsonl";
}

export default function (pi: any) {
  const tracePath = getTracePath();
  let attemptedSwitch = false;

  const log = (eventType: string, data: Record<string, unknown>) => {
    fs.mkdirSync(path.dirname(tracePath), { recursive: true });
    fs.appendFileSync(
      tracePath,
      JSON.stringify({ ts: new Date().toISOString(), eventType, ...data }) + "\n",
      "utf-8"
    );
  };

  log("plugin_loaded", { tracePath });

  pi.on("session_start", (_event: any, ctx: any) => {
    log("session_start", {
      provider: ctx.model?.provider ?? null,
      model: ctx.model?.id ?? null,
    });
  });

  pi.on("turn_start", (event: any, ctx: any) => {
    log("turn_start", {
      turnIndex: event.turnIndex,
      activeProvider: ctx.model?.provider ?? null,
      activeModel: ctx.model?.id ?? null,
    });
  });

  pi.on("model_select", (event: any) => {
    log("model_select", {
      source: event.source,
      previousModel: event.previousModel?.id ?? null,
      newProvider: event.model?.provider ?? null,
      newModel: event.model?.id ?? null,
    });
  });

  pi.on("before_provider_request", (event: any, ctx: any) => {
    log("before_provider_request", {
      ctxModel: ctx.model?.id ?? null,
      payloadModel: event.payload?.model ?? null,
    });
  });

  pi.on("message_end", (event: any) => {
    const msg = event.message;
    if (msg?.role === "assistant") {
      log("assistant_message_end", {
        provider: msg.provider ?? null,
        model: msg.model ?? null,
        stopReason: msg.stopReason ?? null,
        usage: msg.usage ?? null,
      });
    }
  });

  pi.on("turn_end", async (event: any, ctx: any) => {
    log("turn_end", {
      turnIndex: event.turnIndex,
      outcome: event.outcome,
      toolResultsCount: event.toolResults?.length ?? 0,
    });

    if (attemptedSwitch || event.turnIndex !== 0) return;
    attemptedSwitch = true;

    let target: any = null;
    for (const [provider, modelId] of TARGET_CANDIDATES) {
      if (ctx.model?.id === modelId) continue;
      const found = ctx.modelRegistry.find(provider, modelId);
      if (found) {
        target = found;
        break;
      }
    }

    if (!target) {
      log("switch_skipped", { reason: "no_candidate_found_in_registry" });
      return;
    }

    const ok = await pi.setModel(target);
    log("switch_attempt", {
      targetProvider: target.provider,
      targetModel: target.id,
      setModelReturned: ok,
      ctxModelAfterSet: ctx.model?.id ?? null,
    });
  });
}
