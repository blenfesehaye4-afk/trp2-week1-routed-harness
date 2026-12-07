import * as fs from "node:fs";
import * as path from "node:path";
import {
  createDecisionEngine,
  DecisionEngine,
  EngineRecommendation,
  RoutingContextInput,
} from "./engines.js";

interface ModelPricing {
  input: number;
  output: number;
  cache_read: number;
  cache_write: number;
}

interface AllowedModelConfig {
  provider: string;
  model_id: string;
  tier: "cheap" | "standard" | "frontier";
  rank: number;
  default_effort: "low" | "medium" | "high";
  cache_ttl_seconds: number;
  prices_per_1m_tokens: ModelPricing;
}

interface PolicyConfig {
  policy_version: string;
  default_model: string;
  pinned_baseline_a_model: string;
  pinned_baseline_b_model: string;
  cost_ceiling_usd_per_task: number;
  latency_target_ms: number;
  allowed_models: Record<string, AllowedModelConfig>;
  sensitive_path_floors: {
    rules: Array<{ path_prefix: string; minimum_tier: "cheap" | "standard" | "frontier" }>;
  };
  step_up_rules: {
    consecutive_failures_threshold: number;
    repeated_file_edits_threshold: number;
    turns_without_progress_threshold: number;
    target_tier_on_escalation: "cheap" | "standard" | "frontier";
  };
  step_down_rules: {
    consecutive_clean_turns_required: number;
    target_tier_on_deescalation: "cheap" | "standard" | "frontier";
    require_cold_cache_or_net_savings: boolean;
  };
  no_switch_rules: {
    min_expected_savings_usd: number;
    lookahead_turns_for_payback: number;
    block_switch_if_cost_ceiling_exceeded: boolean;
    hold_model_when_disabled: boolean;
  };
}

interface DecisionTraceRecord {
  timestamp: string;
  plugin_loaded: boolean;
  policy_version: string;
  engine_name: string;
  level: "turn" | "subtask";
  turn_index: number;
  engine_inputs: Record<string, unknown>;
  engine_output: EngineRecommendation;
  policy_rule_fired: string;
  cache_state: {
    is_warm: boolean;
    seconds_since_last_call: number | null;
    prefix_tokens_estimate: number;
    compaction_reset: boolean;
  };
  stay_estimate_usd: number;
  switch_estimate_usd: number;
  previous_model: string;
  selected_model: string;
  selected_effort: "low" | "medium" | "high";
  switched: boolean;
  context_lost_on_switch: string[];
  reported_usage?: {
    input_tokens: number;
    output_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    actual_cost_usd: number;
    latency_ms: number;
  };
  task_outcome?: string;
}

const TIER_RANK: Record<string, number> = {
  cheap: 1,
  standard: 2,
  frontier: 3,
};

function loadPolicy(): PolicyConfig {
  const candidates = [
    process.env.PI_ROUTER_POLICY_PATH,
    path.resolve(process.cwd(), "policy.json"),
    "/tmp/harbor-pi-router/policy.json",
  ].filter((p): p is string => Boolean(p));

  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return JSON.parse(fs.readFileSync(candidate, "utf-8")) as PolicyConfig;
    }
  }
  throw new Error(`Router policy.json not found. Checked: ${candidates.join(", ")}`);
}

function getTracePath(): string {
  const tracePath =
    process.env.PI_ROUTER_TRACE_PATH ||
    path.resolve(process.cwd(), "traces", "decisions.jsonl");
  fs.mkdirSync(path.dirname(tracePath), { recursive: true });
  return tracePath;
}

function appendTrace(tracePath: string, record: DecisionTraceRecord): void {
  fs.appendFileSync(tracePath, JSON.stringify(record) + "\n", "utf-8");
}

export default function routedHarnessExtension(pi: any) {
  const policy = loadPolicy();
  const engine: DecisionEngine = createDecisionEngine(process.env.PI_ROUTER_ENGINE);
  const tracePath = getTracePath();

  let routingEnabled = process.env.PI_ROUTER_DISABLED !== "1";
  let currentModel = policy.default_model;
  let currentEffort: "low" | "medium" | "high" =
    policy.allowed_models[currentModel]?.default_effort ?? "low";

  let turnIndex = 0;
  let consecutiveFailures = 0;
  let consecutiveCleanTurns = 0;
  let turnsWithoutProgress = 0;
  let lastToolName: string | null = null;
  let lastToolFailed = false;
  let taskPromptSnippet = "";
  const touchedPaths = new Set<string>();
  const fileEditCounts = new Map<string, number>();

  let lastCallTimestampMs: number | null = null;
  let lastKnownPrefixTokens = 1500;
  let compactionResetPending = false;
  let cumulativeCostUsd = 0;

  // Accounting across the session for the final receipt
  const modelTurnCounts = new Map<string, number>();
  let totalInputTokens = 0;
  let totalCacheReadTokens = 0;
  let totalCacheWriteTokens = 0;
  let totalOutputTokens = 0;
  let pendingDecision: DecisionTraceRecord | null = null;
  const recentDecisions: DecisionTraceRecord[] = [];

  function findModelByTier(tier: "cheap" | "standard" | "frontier"): string {
    for (const [key, cfg] of Object.entries(policy.allowed_models)) {
      if (cfg.tier === tier) return key;
    }
    return policy.default_model;
  }

  function detectSensitiveFloor(): {
    requiredTier: "cheap" | "standard" | "frontier" | null;
    matchedRule: string | null;
  } {
    let highestRank = 0;
    let requiredTier: "cheap" | "standard" | "frontier" | null = null;
    let matchedRule: string | null = null;

    const textToScan = [taskPromptSnippet, ...Array.from(touchedPaths)].join("\n");
    for (const rule of policy.sensitive_path_floors.rules) {
      if (textToScan.includes(rule.path_prefix)) {
        const rank = TIER_RANK[rule.minimum_tier] ?? 1;
        if (rank > highestRank) {
          highestRank = rank;
          requiredTier = rule.minimum_tier;
          matchedRule = `sensitive_path_floor:${rule.path_prefix}->${rule.minimum_tier}`;
        }
      }
    }
    return { requiredTier, matchedRule };
  }

  function estimateCallCosts(
    stayModelKey: string,
    candidateModelKey: string,
    prefixTokens: number,
    isWarm: boolean
  ): { stayUsd: number; switchUsd: number; multiTurnNetSavingsUsd: number } {
    const stayCfg = policy.allowed_models[stayModelKey];
    const candCfg = policy.allowed_models[candidateModelKey];
    const expectedOutputTokens = 600;

    // Staying on current model uses cheap cache_read if warm, otherwise full input
    const stayInputRate = isWarm
      ? stayCfg.prices_per_1m_tokens.cache_read
      : stayCfg.prices_per_1m_tokens.input;
    const stayUsd =
      (prefixTokens / 1_000_000) * stayInputRate +
      (expectedOutputTokens / 1_000_000) * stayCfg.prices_per_1m_tokens.output;

    // Switching models loses the old provider's cache and pays cache_write on the new model
    const switchUsd =
      (prefixTokens / 1_000_000) * candCfg.prices_per_1m_tokens.cache_write +
      (expectedOutputTokens / 1_000_000) * candCfg.prices_per_1m_tokens.output;

    // Compare over lookahead window (1 initial switch turn + N-1 warm follow-up turns)
    const lookahead = Math.max(1, policy.no_switch_rules.lookahead_turns_for_payback);
    const followUpStayUsd =
      (prefixTokens / 1_000_000) * stayCfg.prices_per_1m_tokens.cache_read +
      (expectedOutputTokens / 1_000_000) * stayCfg.prices_per_1m_tokens.output;
    const followUpCandUsd =
      (prefixTokens / 1_000_000) * candCfg.prices_per_1m_tokens.cache_read +
      (expectedOutputTokens / 1_000_000) * candCfg.prices_per_1m_tokens.output;

    const totalStayWindow = stayUsd + (lookahead - 1) * followUpStayUsd;
    const totalSwitchWindow = switchUsd + (lookahead - 1) * followUpCandUsd;

    return {
      stayUsd: Number(stayUsd.toFixed(6)),
      switchUsd: Number(switchUsd.toFixed(6)),
      multiTurnNetSavingsUsd: Number((totalStayWindow - totalSwitchWindow).toFixed(6)),
    };
  }

  async function evaluateRouting(
    level: "turn" | "subtask",
    promptOverride?: string
  ): Promise<DecisionTraceRecord> {
    const now = Date.now();
    const currentCfg = policy.allowed_models[currentModel];
    const secondsSinceLast =
      lastCallTimestampMs !== null ? (now - lastCallTimestampMs) / 1000 : null;

    // Cache is cold on first turn, after compaction, on fresh sub-tasks, or after TTL expires
    const isCacheWarm =
      level === "turn" &&
      !compactionResetPending &&
      secondsSinceLast !== null &&
      secondsSinceLast <= (currentCfg?.cache_ttl_seconds ?? 300);

    const prefixTokens =
      level === "subtask"
        ? Math.max(400, Math.ceil((promptOverride?.length ?? 400) / 4))
        : lastKnownPrefixTokens;

    const maxEditsOnSingleFile = Math.max(0, ...Array.from(fileEditCounts.values()));
    const input: RoutingContextInput = {
      level,
      turnIndex,
      taskPromptSnippet: promptOverride ?? taskPromptSnippet,
      lastToolName,
      lastToolFailed,
      consecutiveFailures,
      maxEditsOnSingleFile,
      turnsWithoutProgress,
      prefixTokensEstimate: prefixTokens,
      currentModel,
      availableModels: Object.keys(policy.allowed_models),
    };

    const advice = await engine.recommend(input);

    // If routing was turned off via /route-off, stay pinned to Configuration A's model
    if (!routingEnabled) {
      const costs = estimateCallCosts(
        policy.pinned_baseline_a_model,
        policy.pinned_baseline_a_model,
        prefixTokens,
        isCacheWarm
      );
      return {
        timestamp: new Date().toISOString(),
        plugin_loaded: true,
        policy_version: policy.policy_version,
        engine_name: engine.name,
        level,
        turn_index: turnIndex,
        engine_inputs: advice.inputsSummary,
        engine_output: advice,
        policy_rule_fired: "routing_disabled_pinned_baseline_a",
        cache_state: {
          is_warm: isCacheWarm,
          seconds_since_last_call: secondsSinceLast,
          prefix_tokens_estimate: prefixTokens,
          compaction_reset: compactionResetPending,
        },
        stay_estimate_usd: costs.stayUsd,
        switch_estimate_usd: costs.switchUsd,
        previous_model: currentModel,
        selected_model: policy.pinned_baseline_a_model,
        selected_effort: "high",
        switched: currentModel !== policy.pinned_baseline_a_model,
        context_lost_on_switch: [],
      };
    }

    // 1. Validate engine suggestion is in allowed_models
    let candidateModel = policy.allowed_models[advice.suggestedModel]
      ? advice.suggestedModel
      : policy.default_model;
    let candidateEffort = advice.suggestedEffort;
    let ruleFired = "engine_recommendation_accepted";
    let mandatoryOverride = false;

    // 2. Enforce Step-Up rules on session struggle
    if (
      consecutiveFailures >= policy.step_up_rules.consecutive_failures_threshold ||
      maxEditsOnSingleFile >= policy.step_up_rules.repeated_file_edits_threshold ||
      turnsWithoutProgress >= policy.step_up_rules.turns_without_progress_threshold
    ) {
      const escalationModel = findModelByTier(policy.step_up_rules.target_tier_on_escalation);
      if (
        TIER_RANK[policy.allowed_models[escalationModel].tier] >
        TIER_RANK[policy.allowed_models[candidateModel].tier]
      ) {
        candidateModel = escalationModel;
        candidateEffort = "high";
        ruleFired = "step_up_session_struggle";
        mandatoryOverride = true;
      }
    }

    // 3. Enforce Sensitive Path Floor (engine can NEVER push below a floor)
    const { requiredTier, matchedRule } = detectSensitiveFloor();
    if (requiredTier && matchedRule) {
      const floorModel = findModelByTier(requiredTier);
      if (
        TIER_RANK[policy.allowed_models[floorModel].tier] >
        TIER_RANK[policy.allowed_models[candidateModel].tier]
      ) {
        candidateModel = floorModel;
        candidateEffort = "high";
        ruleFired = matchedRule;
        mandatoryOverride = true;
      }
    }

    // 4. Enforce Step-Down guard (require consecutive clean turns before downgrading)
    const currentRank = TIER_RANK[policy.allowed_models[currentModel].tier];
    const candidateRank = TIER_RANK[policy.allowed_models[candidateModel].tier];
    if (
      candidateRank < currentRank &&
      consecutiveCleanTurns < policy.step_down_rules.consecutive_clean_turns_required
    ) {
      candidateModel = currentModel;
      ruleFired = "no_switch_insufficient_clean_turns_for_step_down";
    }

    // 5. Enforce Cost Ceiling per task
    if (
      policy.no_switch_rules.block_switch_if_cost_ceiling_exceeded &&
      cumulativeCostUsd >= policy.cost_ceiling_usd_per_task
    ) {
      candidateModel = policy.pinned_baseline_b_model;
      candidateEffort = "low";
      ruleFired = "cost_ceiling_fallback_to_cheap";
      mandatoryOverride = true;
    }

    // 6. Price the switch against the warm cache
    const costs = estimateCallCosts(currentModel, candidateModel, prefixTokens, isCacheWarm);
    if (
      candidateModel !== currentModel &&
      !mandatoryOverride &&
      isCacheWarm &&
      costs.multiTurnNetSavingsUsd < policy.no_switch_rules.min_expected_savings_usd
    ) {
      candidateModel = currentModel;
      ruleFired = "no_switch_warm_cache_penalty_exceeds_savings";
    }

    const switched = candidateModel !== currentModel;
    const contextLost: string[] = [];
    if (switched) {
      contextLost.push("provider_prompt_cache_invalidated");
      if (
        policy.allowed_models[currentModel]?.provider !==
        policy.allowed_models[candidateModel]?.provider
      ) {
        contextLost.push("cross_provider_thinking_blocks_dropped");
      }
    }

    return {
      timestamp: new Date().toISOString(),
      plugin_loaded: true,
      policy_version: policy.policy_version,
      engine_name: engine.name,
      level,
      turn_index: turnIndex,
      engine_inputs: advice.inputsSummary,
      engine_output: advice,
      policy_rule_fired: ruleFired,
      cache_state: {
        is_warm: isCacheWarm,
        seconds_since_last_call: secondsSinceLast,
        prefix_tokens_estimate: prefixTokens,
        compaction_reset: compactionResetPending,
      },
      stay_estimate_usd: costs.stayUsd,
      switch_estimate_usd: costs.switchUsd,
      previous_model: currentModel,
      selected_model: candidateModel,
      selected_effort: candidateEffort,
      switched,
      context_lost_on_switch: contextLost,
    };
  }

  // Capture initial user prompt without modifying it
  pi.on("before_agent_start", (event: any) => {
    if (typeof event?.prompt === "string" && !taskPromptSnippet) {
      taskPromptSnippet = event.prompt.slice(0, 1500);
    }
    return undefined;
  });

  // Treat Pi compaction explicitly as a prompt cache reset
  pi.on("compaction", () => {
    compactionResetPending = true;
  });

  // Route right before the outgoing provider request so model changes take effect on the NEXT call
  pi.on("before_provider_request", async (event: any) => {
    turnIndex += 1;
    const messages = event?.messages ?? event?.payload?.messages;
    if (Array.isArray(messages)) {
      const approxChars = JSON.stringify(messages).length;
      const estimatedTokens = Math.max(500, Math.ceil(approxChars / 4));
      if (estimatedTokens < lastKnownPrefixTokens * 0.6) {
        compactionResetPending = true;
      }
      lastKnownPrefixTokens = estimatedTokens;
    }

    const decision = await evaluateRouting("turn");
    pendingDecision = decision;
    recentDecisions.push(decision);
    if (recentDecisions.length > 20) recentDecisions.shift();

    currentModel = decision.selected_model;
    currentEffort = decision.selected_effort;
    compactionResetPending = false;
    modelTurnCounts.set(currentModel, (modelTurnCounts.get(currentModel) ?? 0) + 1);

    
    // Apply model + reasoning effort to the live request and Pi session state
    const modelCfg = policy.allowed_models[currentModel];
    if (modelCfg && typeof pi.setModel === "function") {
      try {
        await pi.setModel(modelCfg.provider, modelCfg.model_id);
      } catch {
        // Fallback to payload override below if setModel is async/deferred
      }
    }

    if (event?.payload && modelCfg) {
      event.payload.model = modelCfg.model_id;
      if (event.payload.reasoning_effort !== undefined) {
        event.payload.reasoning_effort = currentEffort;
      }
    }
    return undefined;
  });

  // Record provider-reported token usage & latency after each LLM response
  pi.on("message_end", (event: any) => {
    const msg = event?.message;
    if (!msg || msg.role !== "assistant" || !msg.usage) return;

    const usage = msg.usage;
    const inTok = Number(usage.input ?? 0);
    const outTok = Number(usage.output ?? 0);
    const cRead = Number(usage.cacheRead ?? 0);
    const cWrite = Number(usage.cacheWrite ?? 0);
    const costTotal = Number(usage.cost?.total ?? 0);

    totalInputTokens += inTok;
    totalOutputTokens += outTok;
    totalCacheReadTokens += cRead;
    totalCacheWriteTokens += cWrite;
    cumulativeCostUsd += costTotal;
    lastCallTimestampMs = Date.now();

    if (inTok + cRead + cWrite > 0) {
      lastKnownPrefixTokens = inTok + cRead + cWrite + outTok;
    }

    if (pendingDecision) {
      pendingDecision.reported_usage = {
        input_tokens: inTok,
        output_tokens: outTok,
        cache_read_tokens: cRead,
        cache_write_tokens: cWrite,
        actual_cost_usd: costTotal,
        latency_ms: Number(msg.durationMs ?? 0),
      };
      appendTrace(tracePath, pendingDecision);
      pendingDecision = null;
    }
  });

  // Track tool execution signals (failures, touched file paths, repeated edits)
  pi.on("tool_execution_end", (event: any) => {
    const toolName = String(event?.toolName ?? event?.name ?? "unknown");
    const isError = Boolean(event?.isError);
    lastToolName = toolName;
    lastToolFailed = isError;

    if (isError) {
      consecutiveFailures += 1;
      consecutiveCleanTurns = 0;
      turnsWithoutProgress += 1;
    } else {
      consecutiveFailures = 0;
      consecutiveCleanTurns += 1;
    }

    const args = event?.arguments ?? event?.input ?? {};
    const targetPath = typeof args?.path === "string" ? args.path : null;
    if (targetPath) {
      touchedPaths.add(targetPath);
      if (toolName === "edit" || toolName === "write") {
        fileEditCounts.set(targetPath, (fileEditCounts.get(targetPath) ?? 0) + 1);
        turnsWithoutProgress = 0;
      } else {
        turnsWithoutProgress += 1;
      }
    }
  });

  // Level 2 Routing: Sub-task tool with fresh bounded spec (no full parent history)
  if (typeof pi.registerTool === "function") {
    pi.registerTool({
      name: "delegate_subtask",
      description:
        "Route a focused sub-task (such as log parsing, test failure diagnosis, or isolated file inspection) using a fresh context spec.",
      parameters: {
        type: "object",
        required: ["spec"],
        properties: {
          spec: {
            type: "string",
            description: "Self-contained sub-task specification without full parent history.",
          },
        },
      },
      async execute(params: { spec: string }) {
        const subDecision = await evaluateRouting("subtask", params.spec);
        appendTrace(tracePath, subDecision);
        return JSON.stringify({
          routed_model: subDecision.selected_model,
          effort: subDecision.selected_effort,
          rule: subDecision.policy_rule_fired,
          estimated_cost_usd: subDecision.switch_estimate_usd,
          context_scope: "fresh_spec_only",
        });
      },
    });
  }

  // Engineer visibility: /route explains recent decisions in plain English
  if (typeof pi.registerCommand === "function") {
    pi.registerCommand("route", {
      description: "Explain the latest routing decisions in plain English.",
      handler: () => {
        if (recentDecisions.length === 0) {
          return "Router active (policy v" + policy.policy_version + "), no LLM calls made yet.";
        }
        return recentDecisions
          .slice(-5)
          .map(
            (d) =>
              `Turn ${d.turn_index} [${d.level}]: chose ${d.selected_model} (${d.selected_effort}) via ${d.policy_rule_fired}. Stay est: $${d.stay_estimate_usd}, Switch est: $${d.switch_estimate_usd}.`
          )
          .join("\n");
      },
    });

    // Engineer kill switch: /route-off disables dynamic routing and pins Baseline A
    pi.registerCommand("route-off", {
      description: "Disable model routing and pin Pi to Baseline A's frontier model.",
      handler: () => {
        routingEnabled = false;
        currentModel = policy.pinned_baseline_a_model;
        return `Routing switched OFF. Pinned to ${policy.pinned_baseline_a_model}.`;
      },
    });
  }

  // End-of-task receipt comparing actual routed cost against estimated Baseline A cost
  pi.on("agent_end", () => {
    const totalPromptTokens = totalInputTokens + totalCacheReadTokens + totalCacheWriteTokens;
    const cacheHitRate =
      totalPromptTokens > 0
        ? Number(((totalCacheReadTokens / totalPromptTokens) * 100).toFixed(2))
        : 0;

    const baselineACfg = policy.allowed_models[policy.pinned_baseline_a_model];
    const estimatedBaselineACostUsd = baselineACfg
      ? Number(
          (
            (totalInputTokens / 1_000_000) * baselineACfg.prices_per_1m_tokens.input +
            (totalCacheReadTokens / 1_000_000) *
              baselineACfg.prices_per_1m_tokens.cache_read +
            (totalCacheWriteTokens / 1_000_000) *
              baselineACfg.prices_per_1m_tokens.cache_write +
            (totalOutputTokens / 1_000_000) * baselineACfg.prices_per_1m_tokens.output
          ).toFixed(6)
        )
      : 0;

    const receipt = {
      type: "routing_receipt",
      policy_version: policy.policy_version,
      engine_name: engine.name,
      model_mix_turns: Object.fromEntries(modelTurnCounts),
      actual_cost_usd: Number(cumulativeCostUsd.toFixed(6)),
      estimated_pinned_baseline_a_cost_usd: estimatedBaselineACostUsd,
      estimated_savings_usd: Number(
        (estimatedBaselineACostUsd - cumulativeCostUsd).toFixed(6)
      ),
      cache_hit_rate_pct: cacheHitRate,
      tokens: {
        uncached_input: totalInputTokens,
        cache_read: totalCacheReadTokens,
        cache_write: totalCacheWriteTokens,
        output: totalOutputTokens,
      },
    };

    const receiptPath = path.join(path.dirname(tracePath), "receipt.json");
    fs.writeFileSync(receiptPath, JSON.stringify(receipt, null, 2), "utf-8");
  });
}

