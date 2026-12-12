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
  optional_backup?: boolean;
  default_effort: "low" | "medium" | "high";
  cache_ttl_seconds: number;
  actual_billing_mode?: string;
  price_checked_date?: string;
  reference_input_per_1m_usd?: number;
  reference_output_per_1m_usd?: number;
  prices_per_1m_tokens: ModelPricing;
}

interface PolicyConfig {
  policy_version: string;
  actual_billing_mode?: string;
  price_checked_date?: string;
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
  provider_budget_rules?: {
    soft_max_requests_per_task_kilo?: number;
    soft_max_requests_per_task_requesty?: number;
    soft_max_requests_per_task_openrouter: number;
    soft_max_requests_per_task_google: number;
    google_min_request_interval_ms: number;
    escalate_on_edit_or_write_error: boolean;
    escalate_prefix_tokens_threshold: number;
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
  model: string;
  provider: string;
  key_label: string;
  reason: string;
  selected_effort: "low" | "medium" | "high";
  switched: boolean;
  context_lost_on_switch: string[];
  reported_usage?: {
    input_tokens: number;
    output_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    actual_cost_usd: number;
    reference_cost_usd: number;
    latency_ms: number;
  };
  task_outcome?: string;
  error_detail?: {
    stop_reason: string;
    http_status: number | null;
    retry_after_seconds: number | null;
    action_taken: string | null;
    reason: string | null;
  };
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

  // Register Kilo AI Gateway provider dynamically (public :free pool needs no real key)
  if (typeof pi.registerProvider === "function") {
    const kiloModels = Object.values(policy.allowed_models)
      .filter((cfg) => cfg.provider === "kilo")
      .map((cfg) => ({
        id: cfg.model_id,
        name: `${cfg.model_id} (Kilo Free)`,
        reasoning: true,
        input: ["text"],
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        contextWindow: 1000000,
        maxTokens: 65536,
      }));
    if (kiloModels.length > 0) {
      pi.registerProvider("kilo", {
        name: "Kilo AI Gateway",
        baseUrl: "https://api.kilo.ai/api/gateway",
        apiKey: "$KILO_API_KEY",
        api: "openai-completions",
        authHeader: false,
        models: kiloModels,
      });
    }
  }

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
  let lastCallLatencyMs: number | null = null;
  let requestStartMs: number | null = null;
  let lastKnownPrefixTokens = 1500;
  let compactionResetPending = false;
  let cumulativeCostUsd = 0;
  let cumulativeReferenceCostUsd = 0;
  let callsTotal = 0;
  let switchCount = 0;
  let turn0RecoveryAttempted = false;
  let turn0BailoutEscalated = false;
  let openrouterMaxTokensCap: number | null = null;
  const providerCooldownUntilMs = new Map<string, number>();

  // Multi-key rotation pools (raw keys are NEVER traced or logged; only key_label is emitted)
  function buildKeyPool(
    labelPrefix: string,
    poolRaw: string | undefined,
    singleRaw: string | undefined
  ): Array<{ label: string; key: string }> {
    const seen = new Set<string>();
    const entries: Array<{ label: string; key: string }> = [];
    const rawList = [
      ...(poolRaw ?? "").split(","),
      singleRaw ?? "",
    ];
    for (const candidate of rawList) {
      let trimmed = candidate.trim().replace(/^["']+|["']+$/g, "").trim();
      if (trimmed.toLowerCase().startsWith("bearer ")) {
        trimmed = trimmed.slice(7).trim();
      }
      if (!trimmed || trimmed.toLowerCase() === "public" || seen.has(trimmed)) continue;
      seen.add(trimmed);
      entries.push({ label: `${labelPrefix}_key_${entries.length + 1}`, key: trimmed });
    }
    return entries;
  }

  const providerKeyPools: Record<string, Array<{ label: string; key: string }>> = {
    kilo: buildKeyPool("kilo", process.env.KILO_API_KEYS, process.env.KILO_API_KEY),
    openrouter: buildKeyPool("openrouter", process.env.OPENROUTER_API_KEYS, process.env.OPENROUTER_API_KEY),
    google: buildKeyPool("gemini", process.env.GEMINI_API_KEYS, process.env.GEMINI_API_KEY),
  };
  const activeKeyIndices: Record<string, number> = { kilo: 0, openrouter: 0, google: 0 };
  const keyRotationsInTurn: Record<string, number> = { kilo: 0, openrouter: 0, google: 0 };
  const provider429Counts = new Map<string, number>();
  const provider503Counts = new Map<string, number>();
  let lastHttpStatus: number | null = null;
  let lastHttpRetryAfterSec: number | null = null;
  let pendingErrorRecovery = false;
  let pendingBackoffMs = 0;
  let errorRecoveryAttempts = 0;
  let pendingCrossProviderTarget: { model: string; effort: "low" | "medium" | "high" } | null = null;
  const providerRequestCounts = new Map<string, number>();
  let lastGoogleRequestTimestampMs: number | null = null;
  let sawEditOrWriteError = false;

  const anyKeysConfigured = Object.values(providerKeyPools).some((p) => p.length > 0);
  function hasProviderKey(provider: string | undefined): boolean {
    if (!provider) return false;
    if (provider === "kilo") return true;
    if (!anyKeysConfigured) return true;
    return (providerKeyPools[provider]?.length ?? 0) > 0;
  }

  function getActiveKeyLabel(provider: string): string {
    const pool = providerKeyPools[provider];
    if (!pool || pool.length === 0) {
      return provider === "kilo" ? "kilo_public_free" : `${provider}_default`;
    }
    const idx = (activeKeyIndices[provider] ?? 0) % pool.length;
    return pool[idx].label;
  }

  function rotateProviderKey(provider: string): { rotated: boolean; label: string } {
    const pool = providerKeyPools[provider];
    if (!pool || pool.length <= 1) {
      return { rotated: false, label: getActiveKeyLabel(provider) };
    }
    const used = keyRotationsInTurn[provider] ?? 0;
    if (used + 1 >= pool.length) {
      return { rotated: false, label: getActiveKeyLabel(provider) };
    }
    activeKeyIndices[provider] = ((activeKeyIndices[provider] ?? 0) + 1) % pool.length;
    keyRotationsInTurn[provider] = used + 1;
    return { rotated: true, label: getActiveKeyLabel(provider) };
  }

  function computeReferenceCostUsd(
    modelKey: string,
    inTok: number,
    outTok: number,
    cRead: number,
    cWrite: number
  ): number {
    const cfg = policy.allowed_models[modelKey];
    if (!cfg) return 0;
    const inRate = cfg.reference_input_per_1m_usd ?? cfg.prices_per_1m_tokens.input;
    const outRate = cfg.reference_output_per_1m_usd ?? cfg.prices_per_1m_tokens.output;
    const readRate = cfg.prices_per_1m_tokens.cache_read;
    const writeRate = cfg.prices_per_1m_tokens.cache_write;
    const total =
      (inTok / 1_000_000) * inRate +
      (cRead / 1_000_000) * readRate +
      (cWrite / 1_000_000) * writeRate +
      (outTok / 1_000_000) * outRate;
    return Number(total.toFixed(6));
  }

  function isFreeTierZeroUsd(modelKey: string): boolean {
    const cfg = policy.allowed_models[modelKey];
    return (
      cfg?.actual_billing_mode === "free_tier_zero_usd" ||
      policy.actual_billing_mode === "free_tier_zero_usd"
    );
  }

  function getEffectiveSoftBudget(provider: string): number {
    const rules = policy.provider_budget_rules;
    const keyCount = Math.max(1, providerKeyPools[provider]?.length ?? 1);
    if (provider === "kilo") {
      return (rules?.soft_max_requests_per_task_kilo ?? 35) * keyCount;
    }
    if (provider === "openrouter") {
      return (rules?.soft_max_requests_per_task_openrouter ?? 10) * keyCount;
    }
    if (provider === "google") {
      return (rules?.soft_max_requests_per_task_google ?? 4) * keyCount;
    }
    return 20 * keyCount;
  }

  function hasRemainingSoftBudget(provider: string): boolean {
    return (providerRequestCounts.get(provider) ?? 0) < getEffectiveSoftBudget(provider);
  }

  async function paceGoogleRequestIfNeeded(): Promise<void> {
    const minInterval = policy.provider_budget_rules?.google_min_request_interval_ms ?? 12500;
    if (minInterval <= 0 || lastGoogleRequestTimestampMs === null) {
      lastGoogleRequestTimestampMs = Date.now();
      return;
    }
    const elapsed = Date.now() - lastGoogleRequestTimestampMs;
    if (elapsed < minInterval) {
      const waitMs = Math.min(15000, minInterval - elapsed);
      await new Promise((resolve) => setTimeout(resolve, waitMs));
    }
    lastGoogleRequestTimestampMs = Date.now();
  }

  // Accounting across the session for the final receipt
  const modelTurnCounts = new Map<string, number>();
  let totalInputTokens = 0;
  let totalCacheReadTokens = 0;
  let totalCacheWriteTokens = 0;
  let totalOutputTokens = 0;
  let pendingDecision: DecisionTraceRecord | null = null;
  const recentDecisions: DecisionTraceRecord[] = [];

  function findModelByTier(
    tier: "cheap" | "standard" | "frontier",
    excludeProvider?: string
  ): string {
    const resolvedTier = tier === "standard" ? "frontier" : tier;
    for (const [key, cfg] of Object.entries(policy.allowed_models)) {
      if (cfg.tier === resolvedTier && cfg.provider !== excludeProvider && hasProviderKey(cfg.provider)) {
        return key;
      }
    }
    for (const [key, cfg] of Object.entries(policy.allowed_models)) {
      if (cfg.tier === resolvedTier && cfg.provider !== excludeProvider) return key;
    }
    for (const [key, cfg] of Object.entries(policy.allowed_models)) {
      if (cfg.tier === resolvedTier) return key;
    }
    return policy.default_model;
  }

  function isProviderInCooldown(provider: string | undefined, nowMs = Date.now()): boolean {
    if (!provider) return false;
    const until = providerCooldownUntilMs.get(provider);
    if (until === undefined) return false;
    if (nowMs >= until) {
      providerCooldownUntilMs.delete(provider);
      return false;
    }
    return true;
  }

  function findFallbackModelForCooldown(
    blockedProvider: string,
    minTierRank = 1,
    nowMs = Date.now()
  ): string | null {
    const candidates = Object.entries(policy.allowed_models)
      .filter(
        ([, cfg]) =>
          cfg.provider !== blockedProvider &&
          hasProviderKey(cfg.provider) &&
          !isProviderInCooldown(cfg.provider, nowMs)
      )
      .sort((a, b) => TIER_RANK[a[1].tier] - TIER_RANK[b[1].tier]);

    const meetingFloor = candidates.find(([, cfg]) => TIER_RANK[cfg.tier] >= minTierRank);
    if (meetingFloor) return meetingFloor[0];
    return candidates.length > 0 ? candidates[candidates.length - 1][0] : null;
  }

  function parseRetryAfterSeconds(rawValue: unknown): number | null {
    if (typeof rawValue === "number" && Number.isFinite(rawValue) && rawValue > 0) {
      return rawValue;
    }
    if (typeof rawValue !== "string") return null;
    const trimmed = rawValue.trim();
    if (!trimmed) return null;
    const numeric = Number(trimmed);
    if (Number.isFinite(numeric) && numeric > 0) return numeric;
    const parsedDate = Date.parse(trimmed);
    if (!Number.isNaN(parsedDate)) {
      const deltaSec = Math.ceil((parsedDate - Date.now()) / 1000);
      return deltaSec > 0 ? deltaSec : null;
    }
    return null;
  }

  function parseProviderErrorInfo(errorMessage: unknown): {
    httpStatus: number | null;
    retryAfterSeconds: number | null;
    affordableTokens: number | null;
    reason: string | null;
  } {
    const text = typeof errorMessage === "string" ? errorMessage : "";
    let httpStatus: number | null = lastHttpStatus;
    if (/\b413\b/.test(text) || /payload\s*too\s*large|request\s*too\s*(?:large|big)|entity\s*too\s*large|context_length_exceeded/i.test(text)) {
      httpStatus = 413;
    } else if (/\b40[13]\b/.test(text) || /user\s*not\s*found|invalid.*api.?key|unauthorized|authentication_error/i.test(text)) {
      httpStatus = /\b403\b/.test(text) ? 403 : 401;
    } else if (/\b404\b/.test(text) || /no\s*provider\s*serves|model\s*not\s*found/i.test(text)) {
      httpStatus = 404;
    } else if (/\b402\b/.test(text) || /payment_required|openrouter_credits|in_flight_budget_exhausted/i.test(text)) {
      httpStatus = 402;
    } else if (/\b429\b/.test(text) || /rate_limit|daily\s*limit|quota|too\s*many\s*requests|resource_exhausted/i.test(text)) {
      httpStatus = 429;
    } else if (/\b503\b/.test(text) || /service\s*unavailable|overloaded|model_overloaded/i.test(text)) {
      httpStatus = 503;
    }

    let retryAfterSeconds: number | null = lastHttpRetryAfterSec;
    const retryMatch = text.match(/"Retry-After"\s*:\s*"?([0-9]+)"?/i) ?? text.match(/retry[- ]after\s*[:=]\s*([0-9]+)/i);
    if (retryMatch) {
      retryAfterSeconds = parseRetryAfterSeconds(retryMatch[1]);
    }

    let affordableTokens: number | null = null;
    const affordMatch = text.match(/can only afford\s+([0-9]+)/i);
    if (affordMatch) {
      const n = Number(affordMatch[1]);
      if (Number.isFinite(n) && n > 0) affordableTokens = n;
    }

    let reason: string | null = null;
    const reasonMatch = text.match(/"(?:reason|error_type|limit_source)"\s*:\s*"([^"]+)"/);
    if (reasonMatch) {
      reason = reasonMatch[1];
    } else if (text) {
      reason = text.slice(0, 240);
    }

    return { httpStatus, retryAfterSeconds, affordableTokens, reason };
  }

  async function applyModelSelection(
    ctx: any,
    modelKey: string,
    effort: "low" | "medium" | "high"
  ): Promise<boolean> {
    const modelCfg = policy.allowed_models[modelKey];
    if (!modelCfg) return false;
    const found = ctx?.modelRegistry?.find?.(modelCfg.provider, modelCfg.model_id);
    if (!found) return false;
    try {
      const ok = await pi.setModel(found);
      if (ok && typeof pi.setThinkingLevel === "function") {
        pi.setThinkingLevel(effort);
      }
      return Boolean(ok);
    } catch {
      return false;
    }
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
    const modelTiers = Object.fromEntries(
      Object.entries(policy.allowed_models).map(([k, cfg]) => [k, cfg.tier])
    ) as Record<string, "cheap" | "standard" | "frontier">;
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
      modelTiers,
    };

    const advice = await engine.recommend(input);

    // If routing was turned off via /route-off, stay pinned to Configuration A's model
    if (!routingEnabled) {
      const pinnedModel = policy.pinned_baseline_a_model;
      const pinnedProvider = policy.allowed_models[pinnedModel]?.provider ?? "google";
      const costs = estimateCallCosts(
        pinnedModel,
        pinnedModel,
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
        selected_model: pinnedModel,
        model: pinnedModel,
        provider: pinnedProvider,
        key_label: getActiveKeyLabel(pinnedProvider),
        reason: "Routing disabled (/route-off); pinned to Baseline A.",
        selected_effort: "high",
        switched: currentModel !== pinnedModel,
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

    // 2. Enforce Step-Up rules on session struggle (or post-Turn-0 bailout escalation)
    if (
      turn0BailoutEscalated ||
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
        ruleFired = turn0BailoutEscalated
          ? "step_up_turn0_bailout_guard"
          : "step_up_session_struggle";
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

    // 5b. Avoid providers currently in HTTP 402 / 429 Retry-After cooldown
    const candProvider = policy.allowed_models[candidateModel]?.provider;
    if (candProvider && isProviderInCooldown(candProvider, now)) {
      const minRank = TIER_RANK[policy.allowed_models[candidateModel].tier] ?? 1;
      const fallbackModel = findFallbackModelForCooldown(candProvider, minRank, now);
      if (fallbackModel) {
        candidateModel = fallbackModel;
        candidateEffort = policy.allowed_models[fallbackModel].default_effort;
        ruleFired = "provider_402_cooldown_fallback";
        mandatoryOverride = true;
      }
    }

    // 5c. Soft per-task provider budget rebalance so 5 tasks fit inside daily free-tier caps
    const postCooldownProvider = policy.allowed_models[candidateModel]?.provider;
    if (postCooldownProvider && !hasRemainingSoftBudget(postCooldownProvider)) {
      const altEntry = Object.entries(policy.allowed_models)
        .filter(
          ([, cfg]) =>
            cfg.provider !== postCooldownProvider &&
            hasProviderKey(cfg.provider) &&
            !isProviderInCooldown(cfg.provider, now) &&
            hasRemainingSoftBudget(cfg.provider)
        )
        .sort((a, b) => Number(Boolean(a[1].optional_backup)) - Number(Boolean(b[1].optional_backup)))[0];
      if (altEntry) {
        candidateModel = altEntry[0];
        candidateEffort = altEntry[1].default_effort;
        ruleFired = "provider_soft_budget_rebalance";
        mandatoryOverride = true;
      }
    }

    // 5d. Enforce latency target when previous call exceeded latency_target_ms
    if (
      !mandatoryOverride &&
      lastCallLatencyMs !== null &&
      lastCallLatencyMs > policy.latency_target_ms &&
      consecutiveCleanTurns >= 1 &&
      !isCacheWarm
    ) {
      const slowProvider = policy.allowed_models[candidateModel]?.provider;
      const fasterAlt = Object.entries(policy.allowed_models)
        .filter(
          ([k, cfg]) =>
            k !== candidateModel &&
            cfg.provider !== slowProvider &&
            hasProviderKey(cfg.provider) &&
            !isProviderInCooldown(cfg.provider, now) &&
            hasRemainingSoftBudget(cfg.provider) &&
            TIER_RANK[cfg.tier] >= (requiredTier ? TIER_RANK[requiredTier] : 1)
        )
        .sort((a, b) => Number(Boolean(a[1].optional_backup)) - Number(Boolean(b[1].optional_backup)))[0];
      if (fasterAlt) {
        candidateModel = fasterAlt[0];
        candidateEffort = fasterAlt[1].default_effort;
        ruleFired = "latency_target_rebalance";
      }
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

    const selectedProvider = policy.allowed_models[candidateModel]?.provider ?? "openrouter";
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
      model: candidateModel,
      provider: selectedProvider,
      key_label: getActiveKeyLabel(selectedProvider),
      reason: `${ruleFired}: ${advice.reason}`,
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

  // Treat Pi 1.8.0 compaction lifecycle events explicitly as a prompt cache reset
  pi.on("session_before_compact", () => {
    compactionResetPending = true;
  });

  pi.on("session_compact", () => {
    compactionResetPending = true;
    lastCallTimestampMs = null;
  });

  // Flatten unsigned non-Google toolCall / toolResult turns before Google calls (avoids HTTP 400 missing thought_signature)
  pi.on("context", (event: any, ctx: any) => {
    const activeProvider = ctx?.model?.provider ?? policy.allowed_models[currentModel]?.provider;
    if (activeProvider !== "google" || !Array.isArray(event?.messages)) return undefined;
    const flattenedIds = new Set<string>();
    let changed = false;

    const messages = event.messages.map((msg: any) => {
      if (msg?.role === "assistant" && Array.isArray(msg.content) && msg.provider !== "google") {
        const hasUnsignedTool = msg.content.some(
          (p: any) => p?.type === "toolCall" && !p?.thoughtSignature
        );
        if (!hasUnsignedTool) return msg;
        changed = true;
        const content = msg.content
          .filter((p: any) => p?.type !== "thinking")
          .map((p: any) => {
            if (p?.type !== "toolCall" || p?.thoughtSignature) return p;
            if (p.id) flattenedIds.add(p.id);
            return {
              type: "text",
              text: `[Prior tool call ${p.name}: ${JSON.stringify(p.arguments ?? {})}]`,
            };
          });
        return {
          ...msg,
          content: content.length ? content : [{ type: "text", text: "[Prior assistant turn]" }],
        };
      }
      if (msg?.role === "toolResult" && flattenedIds.has(msg.toolCallId)) {
        changed = true;
        const text = (msg.content ?? []).map((p: any) => p?.text ?? "").join("\n").slice(0, 4000);
        return {
          role: "user",
          content: [
            {
              type: "text",
              text: `[Prior tool result (${msg.toolName}${msg.isError ? ", error" : ""}): ${text}]`,
            },
          ],
          timestamp: msg.timestamp ?? Date.now(),
        };
      }
      return msg;
    });

    return changed ? { messages } : undefined;
  });

  // Route right before the outgoing provider request so model changes take effect on the NEXT call
  pi.on("before_provider_request", async (event: any, ctx: any) => {
    turnIndex += 1;
    requestStartMs = Date.now();
    const messages = event?.messages ?? event?.payload?.messages;
    if (Array.isArray(messages)) {
      const approxChars = JSON.stringify(messages).length;
      const estimatedTokens = Math.max(500, Math.ceil(approxChars / 4));
      if (estimatedTokens < lastKnownPrefixTokens * 0.6) {
        compactionResetPending = true;
      }
      lastKnownPrefixTokens = estimatedTokens;
    }

    const boundProvider = ctx?.model?.provider;
    const prevModel = currentModel;
    const prevEffort = currentEffort;
    const decision = await evaluateRouting("turn");
    const desiredModel = decision.selected_model;
    const desiredEffort = decision.selected_effort;
    const desiredCfg = policy.allowed_models[desiredModel];

    // If Pi already bound this HTTP request to a different provider transport, keep the current
    // request on the bound provider and stage the cross-provider switch for the next turn.
    if (boundProvider && desiredCfg && boundProvider !== desiredCfg.provider) {
      const boundCfg = policy.allowed_models[prevModel];
      const stayModel =
        boundCfg && boundCfg.provider === boundProvider
          ? prevModel
          : (Object.entries(policy.allowed_models).find(([, cfg]) => cfg.provider === boundProvider)?.[0] ?? prevModel);
      const stayCfg = policy.allowed_models[stayModel];

      pendingCrossProviderTarget = { model: desiredModel, effort: desiredEffort };
      decision.selected_model = stayModel;
      decision.model = stayModel;
      decision.provider = boundProvider;
      decision.key_label = getActiveKeyLabel(boundProvider);
      decision.selected_effort = stayCfg?.default_effort ?? prevEffort;
      decision.switched = false;
      decision.context_lost_on_switch = [];
      decision.policy_rule_fired = "staged_cross_provider_switch_next_turn";
      decision.reason = `Bound to ${boundProvider} for current request; staging switch to ${desiredModel} for next turn.`;

      pendingDecision = decision;
      recentDecisions.push(decision);
      if (recentDecisions.length > 20) recentDecisions.shift();

      currentModel = stayModel;
      currentEffort = decision.selected_effort;
      compactionResetPending = false;
      callsTotal += 1;
      modelTurnCounts.set(currentModel, (modelTurnCounts.get(currentModel) ?? 0) + 1);
      providerRequestCounts.set(
        boundProvider,
        (providerRequestCounts.get(boundProvider) ?? 0) + 1
      );
      if (boundProvider === "google") {
        await paceGoogleRequestIfNeeded();
      }

      if (event?.payload && stayCfg) {
        event.payload.model = stayCfg.model_id;
        if (event.payload.reasoning_effort !== undefined) {
          event.payload.reasoning_effort = currentEffort;
        }
        if (
          stayCfg.provider === "openrouter" &&
          openrouterMaxTokensCap !== null &&
          typeof event.payload.max_tokens === "number"
        ) {
          event.payload.max_tokens = Math.min(event.payload.max_tokens, openrouterMaxTokensCap);
        }
      }

      // Apply the target provider model so Pi's session model is ready for the next turn
      await applyModelSelection(ctx, desiredModel, desiredEffort);
      return undefined;
    }

    pendingCrossProviderTarget = null;
    pendingDecision = decision;
    recentDecisions.push(decision);
    if (recentDecisions.length > 20) recentDecisions.shift();

    currentModel = desiredModel;
    currentEffort = desiredEffort;
    compactionResetPending = false;
    callsTotal += 1;
    if (decision.switched) switchCount += 1;
    modelTurnCounts.set(currentModel, (modelTurnCounts.get(currentModel) ?? 0) + 1);

    // Resolve the Model object from ctx.modelRegistry before calling pi.setModel(model)
    const modelCfg = policy.allowed_models[currentModel];
    const effectiveProvider = boundProvider ?? modelCfg?.provider;
    if (effectiveProvider) {
      providerRequestCounts.set(
        effectiveProvider,
        (providerRequestCounts.get(effectiveProvider) ?? 0) + 1
      );
      if (effectiveProvider === "google") {
        await paceGoogleRequestIfNeeded();
      }
    }
    if (modelCfg) {
      await applyModelSelection(ctx, currentModel, currentEffort);
    }

    if (event?.payload && modelCfg) {
      if (!boundProvider || boundProvider === modelCfg.provider) {
        event.payload.model = modelCfg.model_id;
      }
      if (event.payload.reasoning_effort !== undefined) {
        event.payload.reasoning_effort = currentEffort;
      }
      if (
        modelCfg.provider === "openrouter" &&
        openrouterMaxTokensCap !== null &&
        typeof event.payload.max_tokens === "number"
      ) {
        event.payload.max_tokens = Math.min(event.payload.max_tokens, openrouterMaxTokensCap);
      }
    }
    return undefined;
  });

  // Inject active API key from multi-key rotation pools (or strip Authorization on public Kilo :free)
  pi.on("before_provider_headers", (event: any, ctx: any) => {
    const provider =
      ctx?.model?.provider ?? policy.allowed_models[currentModel]?.provider;
    if (!provider || !event?.headers) return;
    const pool = providerKeyPools[provider];
    const activeIdx = pool && pool.length > 0 ? (activeKeyIndices[provider] ?? 0) % pool.length : 0;
    const active = pool && pool.length > 0 ? pool[activeIdx] : undefined;

    if (provider === "kilo") {
      if (active) {
        event.headers["Authorization"] = `Bearer ${active.key}`;
      } else {
        event.headers["Authorization"] = null;
        event.headers["authorization"] = null;
      }
    } else if (provider === "openrouter" && active) {
      event.headers["Authorization"] = `Bearer ${active.key}`;
    } else if (provider === "google" && activeIdx > 0 && active) {
      event.headers["x-goog-api-key"] = active.key;
    }
  });

  // Track HTTP 402 / 413 / 429 / 503 and Retry-After headers directly from provider responses
  pi.on("after_provider_response", (event: any, ctx: any) => {
    const status = Number(event?.status ?? 0);
    lastHttpStatus = status > 0 ? status : null;
    lastHttpRetryAfterSec = parseRetryAfterSeconds(event?.headers?.["retry-after"]);

    if (status === 402 || status === 413 || status === 429 || status === 503) {
      const failedProvider =
        ctx?.model?.provider ?? policy.allowed_models[currentModel]?.provider;
      if (status === 413 && failedProvider) {
        // 413 Request Too Large: never retry the same provider blindly
        providerCooldownUntilMs.set(failedProvider, Date.now() + 300_000);
      } else if (status === 402 && failedProvider) {
        const retrySec = lastHttpRetryAfterSec ?? 60;
        providerCooldownUntilMs.set(failedProvider, Date.now() + retrySec * 1000);
      }
      compactionResetPending = true;
      lastCallTimestampMs = null;
    }
  });

  // Record provider-reported token usage, cache hits, and error stopReasons after each LLM response
  pi.on("message_end", (event: any) => {
    const msg = event?.message;
    if (!msg || msg.role !== "assistant") return;

    const usage = msg.usage ?? {};
    const inTok = Number(usage.input ?? 0);
    const outTok = Number(usage.output ?? 0);
    const cRead = Number(usage.cacheRead ?? 0);
    const cWrite = Number(usage.cacheWrite ?? 0);
    const activeModelKey = pendingDecision?.selected_model ?? currentModel;
    const rawProviderCost = Number(usage.cost?.total ?? 0);
    const actualCostUsd = isFreeTierZeroUsd(activeModelKey) ? 0 : rawProviderCost;
    const referenceCostUsd = computeReferenceCostUsd(
      activeModelKey,
      inTok,
      outTok,
      cRead,
      cWrite
    );

    totalInputTokens += inTok;
    totalOutputTokens += outTok;
    totalCacheReadTokens += cRead;
    totalCacheWriteTokens += cWrite;
    cumulativeCostUsd += actualCostUsd;
    cumulativeReferenceCostUsd += referenceCostUsd;

    if (inTok + cRead + cWrite > 0) {
      lastKnownPrefixTokens = inTok + cRead + cWrite + outTok;
    }

    const isErrorStop = msg.stopReason === "error";
    if (isErrorStop) {
      const errInfo = parseProviderErrorInfo(msg.errorMessage);
      const failedProvider =
        msg.provider ?? policy.allowed_models[activeModelKey]?.provider ?? "kilo";
      consecutiveFailures += 1;
      consecutiveCleanTurns = 0;
      lastToolFailed = true;
      compactionResetPending = true;
      lastCallTimestampMs = null;

      let actionTaken = "logged_error";
      if (errInfo.httpStatus === 401 || errInfo.httpStatus === 403) {
        // 401/403 Auth failure: rotate key if pool has another key, else fail over to alternate provider
        const rot = rotateProviderKey(failedProvider);
        if (rot.rotated) {
          pendingBackoffMs = 500;
          pendingErrorRecovery = true;
          actionTaken = `http_${errInfo.httpStatus}_rotated_key_${rot.label}`;
        } else {
          providerCooldownUntilMs.set(failedProvider, Date.now() + 300_000);
          pendingBackoffMs = 500;
          pendingErrorRecovery = true;
          actionTaken = `http_${errInfo.httpStatus}_auth_failed_switch_provider`;
        }
      } else if (errInfo.httpStatus === 413) {
        // 413 Request Too Large: never blindly retry; switch provider immediately
        providerCooldownUntilMs.set(failedProvider, Date.now() + 300_000);
        pendingBackoffMs = 0;
        pendingErrorRecovery = true;
        actionTaken = "http_413_payload_too_large_switch_provider";
      } else if (errInfo.httpStatus === 429) {
        // 429 Rate/Daily Limit: skip pointless same-key retry if daily cap is 0 remaining
        const isDailyExhausted = /free-models-per-day|openrouter_free_tier_daily|"X-RateLimit-Remaining"\s*:\s*"0"/i.test(
          String(msg.errorMessage ?? "")
        );
        const retrySec = errInfo.retryAfterSeconds ?? 5;
        const count = (provider429Counts.get(failedProvider) ?? 0) + 1;
        provider429Counts.set(failedProvider, count);
        if (!isDailyExhausted && count <= 1) {
          pendingBackoffMs = Math.min(15_000, Math.max(1_000, retrySec * 1000));
          pendingErrorRecovery = true;
          actionTaken = `http_429_backoff_retry_${Math.round(pendingBackoffMs / 1000)}s`;
        } else {
          const rot = rotateProviderKey(failedProvider);
          if (rot.rotated) {
            pendingBackoffMs = 1_500;
            pendingErrorRecovery = true;
            actionTaken = `http_429_rotated_key_${rot.label}`;
          } else {
            providerCooldownUntilMs.set(
              failedProvider,
              Date.now() + (isDailyExhausted ? 300_000 : (errInfo.retryAfterSeconds ?? 60) * 1000)
            );
            pendingBackoffMs = 1_000;
            pendingErrorRecovery = true;
            actionTaken = "http_429_keys_exhausted_switch_provider";
          }
        }
      } else if (errInfo.httpStatus === 503) {
        // 503 Overloaded: retry with bounded backoff (<=2), then rotate key or switch provider
        const count = (provider503Counts.get(failedProvider) ?? 0) + 1;
        provider503Counts.set(failedProvider, count);
        if (count <= 2) {
          pendingBackoffMs = Math.min(8_000, 1_000 * count);
          pendingErrorRecovery = true;
          actionTaken = `http_503_backoff_retry_${count}`;
        } else {
          const rot = rotateProviderKey(failedProvider);
          if (rot.rotated) {
            provider503Counts.set(failedProvider, 0);
            pendingBackoffMs = 1_500;
            pendingErrorRecovery = true;
            actionTaken = `http_503_rotated_key_${rot.label}`;
          } else {
            providerCooldownUntilMs.set(failedProvider, Date.now() + 30_000);
            pendingBackoffMs = 1_000;
            pendingErrorRecovery = true;
            actionTaken = "http_503_overloaded_switch_provider";
          }
        }
      } else if (errInfo.httpStatus === 404) {
        providerCooldownUntilMs.set(failedProvider, Date.now() + 300_000);
        pendingBackoffMs = 0;
        pendingErrorRecovery = true;
        actionTaken = "http_404_model_not_found_switch_provider";
      } else if (errInfo.httpStatus === 402) {
        const retrySec = errInfo.retryAfterSeconds ?? 60;
        providerCooldownUntilMs.set(failedProvider, Date.now() + retrySec * 1000);
        if (errInfo.affordableTokens !== null) {
          openrouterMaxTokensCap = Math.max(512, Math.floor(errInfo.affordableTokens * 0.8));
        }
        pendingBackoffMs = 500;
        pendingErrorRecovery = true;
        actionTaken = "http_402_cooldown_switch_provider";
      }

      if (pendingDecision) {
        pendingDecision.key_label =
          pendingDecision.key_label || getActiveKeyLabel(failedProvider);
        pendingDecision.reason = `${actionTaken}: ${errInfo.reason ?? "provider_error"}`;
        pendingDecision.task_outcome = "error";
        pendingDecision.error_detail = {
          stop_reason: String(msg.stopReason),
          http_status: errInfo.httpStatus,
          retry_after_seconds: errInfo.retryAfterSeconds,
          action_taken: actionTaken,
          reason: errInfo.reason,
        };
      }
    } else {
      provider429Counts.clear();
      provider503Counts.clear();
      keyRotationsInTurn.kilo = 0;
      keyRotationsInTurn.openrouter = 0;
      keyRotationsInTurn.google = 0;
      if (cRead === 0 && cWrite === 0) {
        // Provider returned cacheRead === 0 with no cache write: reset warm-cache assumption
        compactionResetPending = true;
        lastCallTimestampMs = null;
      } else {
        lastCallTimestampMs = Date.now();
      }
    }

    lastHttpStatus = null;
    lastHttpRetryAfterSec = null;

    const latencyMs =
      Number(msg.durationMs ?? 0) > 0
        ? Number(msg.durationMs)
        : requestStartMs !== null
          ? Math.max(1, Date.now() - requestStartMs)
          : 0;
    lastCallLatencyMs = latencyMs > 0 ? latencyMs : null;
    requestStartMs = null;

    if (pendingDecision) {
      if (!pendingDecision.task_outcome) {
        pendingDecision.task_outcome = isErrorStop
          ? "error"
          : String(msg.stopReason ?? "completed");
      }
      pendingDecision.reported_usage = {
        input_tokens: inTok,
        output_tokens: outTok,
        cache_read_tokens: cRead,
        cache_write_tokens: cWrite,
        actual_cost_usd: actualCostUsd,
        reference_cost_usd: referenceCostUsd,
        latency_ms: latencyMs,
      };
      appendTrace(tracePath, pendingDecision);
      pendingDecision = null;
    }
  });

  // Guard Turn-0 bailouts and pre-stage mid-run model switches safely at turn boundaries
  pi.on("turn_end", async (event: any, ctx: any) => {
    const msg = event?.message;
    const outcome = event?.outcome;
    const toolResults = Array.isArray(event?.toolResults) ? event.toolResults : [];

    // Error and aborted responses remain hard exits; never emit continue: true
    if (
      outcome === "error" ||
      outcome === "aborted" ||
      msg?.stopReason === "error" ||
      msg?.stopReason === "aborted"
    ) {
      const activeProvider =
        msg?.provider ?? ctx?.model?.provider ?? policy.allowed_models[currentModel]?.provider;
      if (activeProvider && isProviderInCooldown(activeProvider)) {
        const fallbackKey = findFallbackModelForCooldown(activeProvider, 1);
        if (fallbackKey) {
          const fallbackCfg = policy.allowed_models[fallbackKey];
          if (await applyModelSelection(ctx, fallbackKey, fallbackCfg.default_effort)) {
            currentModel = fallbackKey;
            currentEffort = fallbackCfg.default_effort;
          }
        }
      }
      return undefined;
    }

    // Turn-0 zero-tool cheap bailout guard: escalate only if a runnable model context exists
    if (
      routingEnabled &&
      event?.turnIndex === 0 &&
      outcome === "completed" &&
      msg?.stopReason === "stop" &&
      toolResults.length === 0 &&
      !turn0RecoveryAttempted &&
      policy.allowed_models[currentModel]?.tier === "cheap"
    ) {
      turn0RecoveryAttempted = true;
      const targetTierOrder: Array<"frontier"> = ["frontier"];
      for (const tier of targetTierOrder) {
        const candidateKey = findModelByTier(tier);
        const candidateCfg = policy.allowed_models[candidateKey];
        if (!candidateCfg || isProviderInCooldown(candidateCfg.provider)) continue;
        const switched = await applyModelSelection(ctx, candidateKey, candidateCfg.default_effort);
        if (switched && ctx?.model) {
          turn0BailoutEscalated = true;
          currentModel = candidateKey;
          currentEffort = candidateCfg.default_effort;
          return {
            entries: [
              ...(Array.isArray(event?.entries) ? event.entries : []),
              {
                type: "custom_message",
                customType: "copperline-turn0-guard",
                content:
                  "Do not stop after an initial text response. Use tools (read, bash, edit) to inspect the repository and complete the task.",
                display: false,
              },
            ],
            continue: true,
          };
        }
      }
      return undefined;
    }

    // When tool calls will naturally continue the loop, pre-stage cross-provider step-up before turn_start
    if (routingEnabled && outcome === "completed" && toolResults.length > 0) {
      const maxEditsOnSingleFile = Math.max(0, ...Array.from(fileEditCounts.values()));
      const { requiredTier } = detectSensitiveFloor();
      const projectedToolTokens = Math.ceil(JSON.stringify(toolResults).length / 4);
      const projectedPrefixTokens = lastKnownPrefixTokens + projectedToolTokens;
      let desiredModel = pendingCrossProviderTarget?.model ?? currentModel;
      let desiredEffort: "low" | "medium" | "high" =
        pendingCrossProviderTarget?.effort ?? currentEffort;
      pendingCrossProviderTarget = null;

      const escalateOnEditErr =
        (policy.provider_budget_rules?.escalate_on_edit_or_write_error ?? true) &&
        sawEditOrWriteError;
      const prefixEscalateThreshold =
        policy.provider_budget_rules?.escalate_prefix_tokens_threshold ?? 20000;

      if (
        consecutiveFailures >= policy.step_up_rules.consecutive_failures_threshold ||
        maxEditsOnSingleFile >= policy.step_up_rules.repeated_file_edits_threshold ||
        turnsWithoutProgress >= policy.step_up_rules.turns_without_progress_threshold ||
        escalateOnEditErr
      ) {
        desiredModel = findModelByTier(policy.step_up_rules.target_tier_on_escalation);
        desiredEffort = "high";
        sawEditOrWriteError = false;
      } else if (requiredTier) {
        const floorModel = findModelByTier(requiredTier);
        if (
          TIER_RANK[policy.allowed_models[floorModel].tier] >
          TIER_RANK[policy.allowed_models[desiredModel].tier]
        ) {
          desiredModel = floorModel;
          desiredEffort = "high";
        }
      } else if (
        projectedPrefixTokens > prefixEscalateThreshold &&
        TIER_RANK[policy.allowed_models[desiredModel].tier] < TIER_RANK["frontier"]
      ) {
        desiredModel = findModelByTier("frontier");
        desiredEffort = "high";
      }

      let desiredProvider = policy.allowed_models[desiredModel]?.provider;
      if (desiredProvider && !hasRemainingSoftBudget(desiredProvider)) {
        const altEntry = Object.entries(policy.allowed_models).find(
          ([, cfg]) =>
            cfg.provider !== desiredProvider &&
            hasProviderKey(cfg.provider) &&
            !isProviderInCooldown(cfg.provider) &&
            hasRemainingSoftBudget(cfg.provider)
        );
        if (altEntry) {
          desiredModel = altEntry[0];
          desiredEffort = altEntry[1].default_effort;
          desiredProvider = altEntry[1].provider;
        }
      }

      if (desiredProvider && isProviderInCooldown(desiredProvider)) {
        const fallback = findFallbackModelForCooldown(
          desiredProvider,
          TIER_RANK[policy.allowed_models[desiredModel].tier] ?? 1
        );
        if (fallback) {
          desiredModel = fallback;
          desiredEffort = policy.allowed_models[fallback].default_effort;
        }
      }

      if (desiredModel !== currentModel) {
        if (await applyModelSelection(ctx, desiredModel, desiredEffort)) {
          currentModel = desiredModel;
          currentEffort = desiredEffort;
        }
      }
    }

    return undefined;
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
      if (toolName === "edit" || toolName === "write") {
        sawEditOrWriteError = true;
      }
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

  // Bounded error-recovery boundary after provider failover / key rotation on 413/429/503/402
  pi.on("agent_before_settle", async (event: any, ctx: any) => {
    if (!pendingErrorRecovery || errorRecoveryAttempts >= 3 || !ctx?.model) {
      pendingErrorRecovery = false;
      return undefined;
    }
    const backoff = pendingBackoffMs;
    pendingErrorRecovery = false;
    pendingBackoffMs = 0;
    errorRecoveryAttempts += 1;

    if (backoff > 0) {
      await new Promise((resolve) => setTimeout(resolve, backoff));
    }

    return {
      entries: [
        ...(Array.isArray(event?.entries) ? event.entries : []),
        {
          type: "custom_message",
          customType: "copperline-error-recovery",
          content: "Provider failover or key rotation applied; continue the task cleanly.",
          display: false,
        },
      ],
      continue: true,
    };
  });

  // End-of-task receipt comparing actual ($0) and reference routed cost against Baseline A reference cost
  pi.on("agent_end", () => {
    const totalPromptTokens = totalInputTokens + totalCacheReadTokens + totalCacheWriteTokens;
    const cacheHitRate =
      totalPromptTokens > 0
        ? Number(((totalCacheReadTokens / totalPromptTokens) * 100).toFixed(2))
        : 0;

    const baselineACfg = policy.allowed_models[policy.pinned_baseline_a_model];
    const estimatedBaselineAReferenceCostUsd = baselineACfg
      ? computeReferenceCostUsd(
          policy.pinned_baseline_a_model,
          totalInputTokens,
          totalOutputTokens,
          totalCacheReadTokens,
          totalCacheWriteTokens
        )
      : 0;

    const receipt = {
      type: "routing_receipt",
      plugin_loaded: true,
      policy_version: policy.policy_version,
      actual_billing_mode: policy.actual_billing_mode ?? "standard",
      engine_name: engine.name,
      calls_total: callsTotal,
      switch_count: switchCount,
      model_mix_turns: Object.fromEntries(modelTurnCounts),
      actual_cost_usd: Number(cumulativeCostUsd.toFixed(6)),
      reference_cost_usd: Number(cumulativeReferenceCostUsd.toFixed(6)),
      estimated_pinned_baseline_a_cost_usd: estimatedBaselineAReferenceCostUsd,
      estimated_pinned_baseline_a_note:
        "Estimated counterfactual published reference cost if pinned to Baseline A; actual_cost_usd is $0 under free_tier_zero_usd.",
      estimated_savings_usd: Number(
        (estimatedBaselineAReferenceCostUsd - cumulativeReferenceCostUsd).toFixed(6)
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

