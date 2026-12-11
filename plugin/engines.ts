export interface RoutingContextInput {
  level: "turn" | "subtask";
  turnIndex: number;
  taskPromptSnippet: string;
  lastToolName: string | null;
  lastToolFailed: boolean;
  consecutiveFailures: number;
  maxEditsOnSingleFile: number;
  turnsWithoutProgress: number;
  prefixTokensEstimate: number;
  currentModel: string;
  availableModels: string[];
  modelTiers?: Record<string, "cheap" | "standard" | "frontier">;
}

export interface EngineRecommendation {
  engineName: string;
  suggestedModel: string;
  suggestedEffort: "low" | "medium" | "high";
  confidence: number;
  reason: string;
  inputsSummary: Record<string, unknown>;
}

export interface DecisionEngine {
  readonly name: string;
  recommend(input: RoutingContextInput): Promise<EngineRecommendation>;
}

const DEFAULT_CHEAP_MODEL = "requesty/nvidia/nemotron-3.5-lightning-30b-a3b";
const DEFAULT_FRONTIER_MODEL = "gemini/gemini-3.8-flash";

function pickEngineModel(
  input: RoutingContextInput,
  tier: "cheap" | "frontier",
  fallback: string
): string {
  if (input.modelTiers) {
    const match = input.availableModels.find((m) => input.modelTiers?.[m] === tier);
    if (match) return match;
  }
  return input.availableModels.includes(fallback)
    ? fallback
    : (input.availableModels[0] ?? fallback);
}

export class HeuristicFeatureEngine implements DecisionEngine {
  public readonly name = "heuristic-v1";

  async recommend(input: RoutingContextInput): Promise<EngineRecommendation> {
    const cheapModel = pickEngineModel(input, "cheap", DEFAULT_CHEAP_MODEL);
    const frontierModel = pickEngineModel(input, "frontier", DEFAULT_FRONTIER_MODEL);
    const inputsSummary = {
      level: input.level,
      turnIndex: input.turnIndex,
      consecutiveFailures: input.consecutiveFailures,
      maxEditsOnSingleFile: input.maxEditsOnSingleFile,
      turnsWithoutProgress: input.turnsWithoutProgress,
      prefixTokensEstimate: input.prefixTokensEstimate,
    };

    if (input.level === "subtask") {
      const looksComplex =
        /traceback|deadlock|race condition|concurrency|migration|architecture/i.test(
          input.taskPromptSnippet
        );
      return {
        engineName: this.name,
        suggestedModel: looksComplex ? frontierModel : cheapModel,
        suggestedEffort: looksComplex ? "high" : "low",
        confidence: 0.78,
        reason: looksComplex
          ? "Fresh sub-task spec contains complex debugging keywords; recommending frontier tier."
          : "Isolated sub-task with bounded spec; recommending cheap tier.",
        inputsSummary,
      };
    }

    if (
      input.consecutiveFailures >= 2 ||
      input.maxEditsOnSingleFile >= 3 ||
      input.turnsWithoutProgress >= 4
    ) {
      return {
        engineName: this.name,
        suggestedModel: frontierModel,
        suggestedEffort: "high",
        confidence: 0.91,
        reason: `Session struggle detected (failures=${input.consecutiveFailures}, maxFileEdits=${input.maxEditsOnSingleFile}, stalledTurns=${input.turnsWithoutProgress}).`,
        inputsSummary,
      };
    }

    if (input.consecutiveFailures === 1 || input.prefixTokensEstimate > 20000) {
      return {
        engineName: this.name,
        suggestedModel: frontierModel,
        suggestedEffort: "high",
        confidence: 0.74,
        reason: `Single failure or >20K context suggests escalation to ${frontierModel}.`,
        inputsSummary,
      };
    }

    return {
      engineName: this.name,
      suggestedModel: cheapModel,
      suggestedEffort: "low",
      confidence: 0.82,
      reason: "Routine turn with no failure signals; cheap tier is sufficient.",
      inputsSummary,
    };
  }
}

export class LlmAdvisorEngine implements DecisionEngine {
  public readonly name = "llm-advisor-v1";

  async recommend(input: RoutingContextInput): Promise<EngineRecommendation> {
    const cheapModel = pickEngineModel(input, "cheap", DEFAULT_CHEAP_MODEL);
    const frontierModel = pickEngineModel(input, "frontier", DEFAULT_FRONTIER_MODEL);
    const collectKeys = (poolEnv: string | undefined, singleEnv: string | undefined): string[] =>
      Array.from(
        new Set(
          [...(poolEnv ?? "").split(","), singleEnv ?? ""]
            .map((k) => k.trim().replace(/^["']+|["']+$/g, "").trim())
            .filter(Boolean)
        )
      );
    const rqKeys = collectKeys(process.env.REQUESTY_API_KEYS, process.env.REQUESTY_API_KEY);
    const orKeys = collectKeys(process.env.OPENROUTER_API_KEYS, process.env.OPENROUTER_API_KEY);
    const advisorProvider =
      rqKeys.length > 0
        ? {
            endpoint: "https://router.requesty.ai/v1/chat/completions",
            model: "nvidia/nemotron-3.5-lightning-30b-a3b",
            keys: rqKeys,
          }
        : {
            endpoint: "https://openrouter.ai/api/v1/chat/completions",
            model: "nvidia/nemotron-3.5-super-vl:free",
            keys: orKeys,
          };
    const inputsSummary = {
      level: input.level,
      turnIndex: input.turnIndex,
      consecutiveFailures: input.consecutiveFailures,
      maxEditsOnSingleFile: input.maxEditsOnSingleFile,
      turnsWithoutProgress: input.turnsWithoutProgress,
    };

    if (advisorProvider.keys.length === 0) {
      return {
        engineName: this.name,
        suggestedModel: frontierModel,
        suggestedEffort: "high",
        confidence: 0.4,
        reason: "REQUESTY_API_KEY/OPENROUTER_API_KEY missing for LLM advisor; defaulting to higher tier.",
        inputsSummary,
      };
    }

    const prompt = [
      "You are a model routing advisor for a coding agent. Respond ONLY with valid JSON:",
      '{"tier":"cheap"|"standard"|"frontier","effort":"low"|"medium"|"high","confidence":0.0-1.0,"reason":"short reason"}',
      `Context: level=${input.level}, turn=${input.turnIndex}, consecutiveFailures=${input.consecutiveFailures}, maxEditsOnSingleFile=${input.maxEditsOnSingleFile}, stalledTurns=${input.turnsWithoutProgress}`,
      `Task snippet: ${input.taskPromptSnippet.slice(0, 400)}`,
    ].join("\n");

    try {
      let lastStatus = 0;
      let data: { choices?: Array<{ message?: { content?: string } }> } | null = null;

      for (let i = 0; i < advisorProvider.keys.length; i++) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 5000);

        const response = await fetch(advisorProvider.endpoint, {
          method: "POST",
          headers: {
            Authorization: `Bearer ${advisorProvider.keys[i]}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            model: advisorProvider.model,
            messages: [{ role: "user", content: prompt }],
            temperature: 0,
            max_tokens: 120,
          }),
          signal: controller.signal,
        });
        clearTimeout(timeout);

        lastStatus = response.status;
        if (response.ok) {
          data = (await response.json()) as {
            choices?: Array<{ message?: { content?: string } }>;
          };
          break;
        }
        // Rotate to next key on 429/503/402; never retry 413
        if ((response.status === 429 || response.status === 503 || response.status === 402) && i + 1 < advisorProvider.keys.length) {
          continue;
        }
        throw new Error(`HTTP ${response.status}`);
      }

      if (!data) {
        throw new Error(`HTTP ${lastStatus}`);
      }
      const rawText = data.choices?.[0]?.message?.content ?? "";
      const jsonMatch = rawText.match(/\{[\s\S]*\}/);
      if (!jsonMatch) {
        throw new Error("Non-JSON advisor response");
      }

      const parsed = JSON.parse(jsonMatch[0]) as {
        tier?: string;
        effort?: "low" | "medium" | "high";
        confidence?: number;
        reason?: string;
      };

      const modelMap: Record<string, string> = {
        cheap: cheapModel,
        standard: frontierModel,
        frontier: frontierModel,
      };

      const suggestedModel = modelMap[parsed.tier ?? "frontier"] ?? frontierModel;
      const suggestedEffort =
        parsed.effort === "low" || parsed.effort === "medium" || parsed.effort === "high"
          ? parsed.effort
          : "high";
      const confidence =
        typeof parsed.confidence === "number"
          ? Math.max(0, Math.min(1, parsed.confidence))
          : 0.7;

      return {
        engineName: this.name,
        suggestedModel,
        suggestedEffort,
        confidence,
        reason: parsed.reason ?? "LLM advisor recommendation.",
        inputsSummary,
      };
    } catch (err) {
      return {
        engineName: this.name,
        suggestedModel: frontierModel,
        suggestedEffort: "high",
        confidence: 0.35,
        reason: `LLM advisor fallback (${err instanceof Error ? err.message : "error"}).`,
        inputsSummary,
      };
    }
  }
}

export function createDecisionEngine(engineId?: string): DecisionEngine {
  if (engineId === "llm" || engineId === "llm-advisor-v1") {
    return new LlmAdvisorEngine();
  }
  return new HeuristicFeatureEngine();
}
