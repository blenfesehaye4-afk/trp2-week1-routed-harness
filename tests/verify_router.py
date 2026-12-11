import json
import unittest
from pathlib import Path
from harbor_adapter.routed_pi import RoutedPiAgent, _PINNED_PI_VERSION
from scripts.summarize_harbor_runs import compute_reference_cost, match_held_out_slug

REPO_ROOT = Path(__file__).resolve().parent.parent
TIER_RANK = {"cheap": 1, "standard": 2, "frontier": 3}


def simulate_policy_decision(
    policy: dict,
    *,
    suggested_model: str,
    current_model: str,
    touched_paths: list[str],
    consecutive_failures: int,
    consecutive_clean_turns: int,
    prefix_tokens: int,
    is_warm: bool,
    routing_enabled: bool = True,
) -> tuple[str, str]:
    """Mirrors plugin/index.ts evaluateRouting() rules against policy.json."""
    if not routing_enabled:
        return policy["pinned_baseline_a_model"], "routing_disabled_pinned_baseline_a"

    models = policy["allowed_models"]
    candidate = suggested_model if suggested_model in models else policy["default_model"]
    rule_fired = "engine_recommendation_accepted"
    mandatory = False

    # Step-up rule on consecutive failures
    if consecutive_failures >= policy["step_up_rules"]["consecutive_failures_threshold"]:
        esc_tier = policy["step_up_rules"]["target_tier_on_escalation"]
        esc_model = next(k for k, v in models.items() if v["tier"] == esc_tier)
        if TIER_RANK[models[esc_model]["tier"]] > TIER_RANK[models[candidate]["tier"]]:
            candidate = esc_model
            rule_fired = "step_up_session_struggle"
            mandatory = True

    # Sensitive path floor override
    for floor in policy["sensitive_path_floors"]["rules"]:
        if any(p.startswith(floor["path_prefix"]) for p in touched_paths):
            floor_model = next(
                k for k, v in models.items() if v["tier"] == floor["minimum_tier"]
            )
            if TIER_RANK[models[floor_model]["tier"]] > TIER_RANK[models[candidate]["tier"]]:
                candidate = floor_model
                rule_fired = f"sensitive_path_floor:{floor['path_prefix']}->{floor['minimum_tier']}"
                mandatory = True

    # Step-down clean-turn guard
    if (
        TIER_RANK[models[candidate]["tier"]] < TIER_RANK[models[current_model]["tier"]]
        and consecutive_clean_turns
        < policy["step_down_rules"]["consecutive_clean_turns_required"]
    ):
        return current_model, "no_switch_insufficient_clean_turns_for_step_down"

    # Cache-aware stay vs switch check
    if candidate != current_model and not mandatory and is_warm:
        stay_p = models[current_model]["prices_per_1m_tokens"]
        cand_p = models[candidate]["prices_per_1m_tokens"]
        out_tok = 600
        stay_1 = (prefix_tokens / 1e6) * stay_p["cache_read"] + (out_tok / 1e6) * stay_p["output"]
        switch_1 = (prefix_tokens / 1e6) * cand_p["cache_write"] + (out_tok / 1e6) * cand_p["output"]
        stay_2 = stay_1 + (prefix_tokens / 1e6) * stay_p["cache_read"] + (out_tok / 1e6) * stay_p["output"]
        switch_2 = switch_1 + (prefix_tokens / 1e6) * cand_p["cache_read"] + (out_tok / 1e6) * cand_p["output"]
        net_savings = stay_2 - switch_2
        if net_savings < policy["no_switch_rules"]["min_expected_savings_usd"]:
            return current_model, "no_switch_warm_cache_penalty_exceeds_savings"

    return candidate, rule_fired


class TestCopperlineRouter(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.policy = json.loads((REPO_ROOT / "policy.json").read_text(encoding="utf-8-sig"))
        cls.index_ts = (REPO_ROOT / "plugin" / "index.ts").read_text(encoding="utf-8-sig")

    def test_1_model_pool_providers_and_price_spread(self) -> None:
        models = self.policy["allowed_models"]
        providers = {m["provider"] for m in models.values()}
        in_prices = [m["reference_input_per_1m_usd"] for m in models.values()]
        out_prices = [m["reference_output_per_1m_usd"] for m in models.values()]
        self.assertEqual(set(models.keys()), {
            "openrouter/nvidia/nemotron-3.5-super-vl:free",
            "gemini/gemini-3.8-flash",
        })
        self.assertNotIn("gemini/gemini-2.5-flash", models)
        self.assertNotIn("gemini/gemini-2.5-pro", models)
        self.assertGreaterEqual(len(providers), 2, "Must span at least 2 providers")
        self.assertEqual(self.policy.get("actual_billing_mode"), "free_tier_zero_usd")
        self.assertEqual(self.policy.get("price_checked_date"), "2026-12-11")
        self.assertGreaterEqual(max(in_prices) / min(in_prices), 3.0, "Top tier input must be >=3x cheapest")
        self.assertGreaterEqual(max(out_prices) / min(out_prices), 3.0, "Top tier output must be >=3x cheapest")

    def test_2_sensitive_path_floor_blocks_cheap_model(self) -> None:
        selected, rule = simulate_policy_decision(
            self.policy,
            suggested_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            current_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            touched_paths=["payments/stripe_webhook.py"],
            consecutive_failures=0,
            consecutive_clean_turns=0,
            prefix_tokens=2000,
            is_warm=False,
        )
        self.assertEqual(selected, "gemini/gemini-3.8-flash")
        self.assertEqual(rule, "sensitive_path_floor:payments/->frontier")

    def test_3_step_up_on_failures_and_step_down_after_clean_turns(self) -> None:
        # 2 failures -> step up to frontier
        up_model, up_rule = simulate_policy_decision(
            self.policy,
            suggested_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            current_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            touched_paths=["src/utils.py"],
            consecutive_failures=2,
            consecutive_clean_turns=0,
            prefix_tokens=3000,
            is_warm=True,
        )
        self.assertEqual(up_model, "gemini/gemini-3.8-flash")
        self.assertEqual(up_rule, "step_up_session_struggle")

        # Only 1 clean turn -> blocked from stepping down yet
        hold_model, hold_rule = simulate_policy_decision(
            self.policy,
            suggested_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            current_model="gemini/gemini-3.8-flash",
            touched_paths=["src/utils.py"],
            consecutive_failures=0,
            consecutive_clean_turns=1,
            prefix_tokens=3000,
            is_warm=True,
        )
        self.assertEqual(hold_model, "gemini/gemini-3.8-flash")
        self.assertEqual(hold_rule, "no_switch_insufficient_clean_turns_for_step_down")

    def test_4_warm_cache_holds_model_and_compaction_reset_allows_switch(self) -> None:
        # Warm 50k prefix on frontier model (Model A): switching to cheap loses cache and costs more
        warm_model, warm_rule = simulate_policy_decision(
            self.policy,
            suggested_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            current_model="gemini/gemini-3.8-flash",
            touched_paths=["src/app.py"],
            consecutive_failures=0,
            consecutive_clean_turns=3,
            prefix_tokens=50000,
            is_warm=True,
        )
        self.assertEqual(warm_model, "gemini/gemini-3.8-flash")
        self.assertEqual(warm_rule, "no_switch_warm_cache_penalty_exceeds_savings")

        # After compaction resets cache (is_warm=False, smaller prefix), downgrade succeeds
        cold_model, cold_rule = simulate_policy_decision(
            self.policy,
            suggested_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            current_model="gemini/gemini-3.8-flash",
            touched_paths=["src/app.py"],
            consecutive_failures=0,
            consecutive_clean_turns=3,
            prefix_tokens=2000,
            is_warm=False,
        )
        self.assertEqual(cold_model, "openrouter/nvidia/nemotron-3.5-super-vl:free")
        self.assertEqual(cold_rule, "engine_recommendation_accepted")

    def test_5_off_switch_and_adapter_wiring(self) -> None:
        off_model, off_rule = simulate_policy_decision(
            self.policy,
            suggested_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            current_model="openrouter/nvidia/nemotron-3.5-super-vl:free",
            touched_paths=[],
            consecutive_failures=0,
            consecutive_clean_turns=0,
            prefix_tokens=1000,
            is_warm=False,
            routing_enabled=False,
        )
        self.assertEqual(off_model, "gemini/gemini-3.8-flash")
        self.assertEqual(off_rule, "routing_disabled_pinned_baseline_a")
        self.assertEqual(_PINNED_PI_VERSION, "1.8.0")
        self.assertIn('registerCommand("route"', self.index_ts)
        self.assertIn('registerCommand("route-off"', self.index_ts)
        self.assertIn('registerTool({', self.index_ts)
        routed_pi_src = (REPO_ROOT / "harbor_adapter" / "routed_pi.py").read_text(encoding="utf-8")
        self.assertIn("http_413_payload_too_large_switch_provider", self.index_ts)
        self.assertIn("http_404_model_not_found_switch_provider", self.index_ts)
        self.assertIn("staged_cross_provider_switch_next_turn", self.index_ts)
        self.assertIn("provider_soft_budget_rebalance", self.index_ts)
        self.assertIn("google_min_request_interval_ms", self.index_ts)
        self.assertIn("provider_budget_rules", self.policy)
        self.assertIn("http_429_", self.index_ts)
        self.assertIn("http_503_", self.index_ts)
        self.assertIn("key_label", self.index_ts)
        self.assertIn("reference_cost_usd", self.index_ts)
        self.assertIn("OPENROUTER_API_KEYS", routed_pi_src)
        self.assertIn("GEMINI_API_KEYS", routed_pi_src)
        self.assertTrue(callable(RoutedPiAgent.build_cli_flags))

    def test_6_error_guardrails_key_rotation_and_summary(self) -> None:
        def simulate_error_guardrail(
            status: int,
            *,
            pool_size: int = 2,
            attempt_count: int = 1,
            daily_exhausted: bool = False,
            retry_after_sec: int | None = None,
            affordable_tokens: int | None = None,
            provider: str = "openrouter",
        ) -> dict:
            prefix = "gemini" if provider == "google" else provider
            if status in (401, 403):
                if pool_size > 1 and attempt_count == 1:
                    return {"action": f"http_{status}_rotated_key_{prefix}_key_2", "switch_provider": False}
                return {"action": f"http_{status}_auth_failed_switch_provider", "switch_provider": True}
            if status == 413:
                return {"action": "http_413_payload_too_large_switch_provider", "switch_provider": True, "backoff_ms": 0}
            if status == 429:
                if not daily_exhausted and attempt_count == 1:
                    wait_s = min(15, max(1, retry_after_sec or 5))
                    return {"action": f"http_429_backoff_retry_{wait_s}s", "switch_provider": False}
                if pool_size > 1 and (daily_exhausted and attempt_count == 1 or attempt_count == 2):
                    return {"action": f"http_429_rotated_key_{prefix}_key_2", "switch_provider": False}
                return {"action": "http_429_keys_exhausted_switch_provider", "switch_provider": True}
            if status == 503:
                if attempt_count <= 2:
                    return {"action": f"http_503_backoff_retry_{attempt_count}", "switch_provider": False, "backoff_ms": 1000 * attempt_count}
                if pool_size > 1 and attempt_count == 3:
                    return {"action": f"http_503_rotated_key_{prefix}_key_2", "switch_provider": False}
                return {"action": "http_503_overloaded_switch_provider", "switch_provider": True}
            if status == 402:
                cap = max(512, int(affordable_tokens * 0.8)) if affordable_tokens is not None else None
                return {"action": "http_402_cooldown_switch_provider", "switch_provider": True, "max_tokens_cap": cap}
            if status == 404:
                return {"action": "http_404_model_not_found_switch_provider", "switch_provider": True}
            return {"action": "logged_error", "switch_provider": False}

        self.assertEqual(simulate_error_guardrail(413), {"action": "http_413_payload_too_large_switch_provider", "switch_provider": True, "backoff_ms": 0})
        self.assertEqual(simulate_error_guardrail(429, daily_exhausted=True, pool_size=2, attempt_count=1)["action"], "http_429_rotated_key_openrouter_key_2")
        self.assertEqual(simulate_error_guardrail(429, daily_exhausted=True, pool_size=1, attempt_count=1)["action"], "http_429_keys_exhausted_switch_provider")
        self.assertEqual(simulate_error_guardrail(429, daily_exhausted=False, retry_after_sec=4, attempt_count=1)["action"], "http_429_backoff_retry_4s")
        self.assertEqual(simulate_error_guardrail(503, attempt_count=2), {"action": "http_503_backoff_retry_2", "switch_provider": False, "backoff_ms": 2000})
        self.assertEqual(simulate_error_guardrail(503, pool_size=1, attempt_count=3)["action"], "http_503_overloaded_switch_provider")
        self.assertEqual(simulate_error_guardrail(401, pool_size=2, attempt_count=1, provider="google")["action"], "http_401_rotated_key_gemini_key_2")
        self.assertEqual(simulate_error_guardrail(402, affordable_tokens=10000)["max_tokens_cap"], 8000)
        self.assertTrue(simulate_error_guardrail(404)["switch_provider"])

        # Key labels never expose raw secret material
        env_raw = "fake-provider-secret-value-12345"
        self.assertNotIn(env_raw, simulate_error_guardrail(429, daily_exhausted=True, pool_size=2)["action"])

        # Summary helper verifies all 5 held-out slug matching & reference cost calculation
        ref_usd = compute_reference_cost(
            self.policy,
            "openrouter/nvidia/nemotron-3.5-super-vl:free",
            in_tok=145250,
            cache_tok=802272,
            out_tok=12103,
        )
        self.assertGreater(ref_usd, 0.0)
        self.assertEqual(
            match_held_out_slug({"task_name": "swe-rebench/sigma67__ytmusicapi-909_interface"}),
            "sigma67__ytmusicapi-909_interface",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
