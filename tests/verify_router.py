import json
import tempfile
import unittest
from pathlib import Path
from harbor.agents.installed.pi import Pi
from harbor_adapter.routed_pi import (
    BaselineAPiAgent,
    BaselineBPiAgent,
    RoutedPiAgent,
    _PINNED_PI_VERSION,
    _build_hardened_pi_install_command,
    _build_kilo_models_json,
)
from scripts.export_runs_and_traces import export_from_jobs, sanitize_text
from scripts.summarize_harbor_runs import (
    compute_reference_cost,
    compute_reference_cost_split,
    match_held_out_slug,
    summarize_runs,
)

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
    last_call_latency_ms: int | None = None,
    cumulative_cost_usd: float = 0.0,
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

    # Cost ceiling enforcement (mirrors plugin/index.ts; sensitive-path floor takes strict precedence)
    if (
        policy["no_switch_rules"].get("block_switch_if_cost_ceiling_exceeded")
        and cumulative_cost_usd >= policy["cost_ceiling_usd_per_task"]
    ):
        sensitive_hit = next(
            (
                floor["minimum_tier"]
                for floor in policy["sensitive_path_floors"]["rules"]
                if any(p.startswith(floor["path_prefix"]) for p in touched_paths)
            ),
            None,
        )
        cheap_model = policy["pinned_baseline_b_model"]
        if sensitive_hit and TIER_RANK[models[cheap_model]["tier"]] < TIER_RANK[sensitive_hit]:
            floor_model = next(k for k, v in models.items() if v["tier"] == sensitive_hit)
            return floor_model, "cost_ceiling_sensitive_floor_fail_closed"
        return cheap_model, "cost_ceiling_fallback_to_cheap"

    # Latency target rebalance when previous call exceeded latency_target_ms
    if (
        not mandatory
        and last_call_latency_ms is not None
        and last_call_latency_ms > policy["latency_target_ms"]
        and consecutive_clean_turns >= 1
        and not is_warm
    ):
        slow_provider = models[candidate]["provider"]
        alts = [
            (k, v)
            for k, v in models.items()
            if k != candidate and v["provider"] != slow_provider and not v.get("optional_backup")
        ]
        if not alts:
            alts = [(k, v) for k, v in models.items() if k != candidate and v["provider"] != slow_provider]
        if alts:
            candidate = alts[0][0]
            rule_fired = "latency_target_rebalance"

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
        frontier = models[self.policy["pinned_baseline_a_model"]]
        cheap_models = [m for k, m in models.items() if m["tier"] == "cheap"]
        self.assertEqual(
            self.policy["default_model"],
            "kilo/nvidia/nemotron-3.5-lightning:free",
        )
        self.assertEqual(
            self.policy["pinned_baseline_b_model"],
            "kilo/nvidia/nemotron-3.5-lightning:free",
        )
        self.assertEqual(self.policy["pinned_baseline_a_model"], "gemini/gemini-3.8-flash")
        self.assertIn("kilo/nvidia/nemotron-3.5-lightning:free", models)
        self.assertIn("gemini/gemini-3.8-flash", models)
        self.assertGreaterEqual(len(providers), 2, "Must span at least 2 providers")
        self.assertIn("kilo", providers)
        self.assertIn("google", providers)
        self.assertEqual(self.policy.get("actual_billing_mode"), "free_tier_zero_usd")
        self.assertEqual(self.policy.get("price_checked_date"), "2026-12-11")
        for cheap in cheap_models:
            self.assertGreaterEqual(
                frontier["reference_input_per_1m_usd"] / cheap["reference_input_per_1m_usd"],
                3.0,
                "Model A input must be >=3x every cheap tier",
            )
            self.assertGreaterEqual(
                frontier["reference_output_per_1m_usd"] / cheap["reference_output_per_1m_usd"],
                3.0,
                "Model A output must be >=3x every cheap tier",
            )

    def test_2_sensitive_path_floor_blocks_cheap_model(self) -> None:
        selected, rule = simulate_policy_decision(
            self.policy,
            suggested_model="kilo/nvidia/nemotron-3.5-lightning:free",
            current_model="kilo/nvidia/nemotron-3.5-lightning:free",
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
            suggested_model="kilo/nvidia/nemotron-3.5-lightning:free",
            current_model="kilo/nvidia/nemotron-3.5-lightning:free",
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
            suggested_model="kilo/nvidia/nemotron-3.5-lightning:free",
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
        # Warm 50k prefix on Kilo (Model B): non-mandatory switch to Model A pays 0.9375 cache_write
        warm_model, warm_rule = simulate_policy_decision(
            self.policy,
            suggested_model="gemini/gemini-3.8-flash",
            current_model="kilo/nvidia/nemotron-3.5-lightning:free",
            touched_paths=["src/app.py"],
            consecutive_failures=0,
            consecutive_clean_turns=3,
            prefix_tokens=50000,
            is_warm=True,
        )
        self.assertEqual(warm_model, "kilo/nvidia/nemotron-3.5-lightning:free")
        self.assertEqual(warm_rule, "no_switch_warm_cache_penalty_exceeds_savings")

        # After compaction resets cache (is_warm=False, smaller prefix), downgrade succeeds
        cold_model, cold_rule = simulate_policy_decision(
            self.policy,
            suggested_model="kilo/nvidia/nemotron-3.5-lightning:free",
            current_model="gemini/gemini-3.8-flash",
            touched_paths=["src/app.py"],
            consecutive_failures=0,
            consecutive_clean_turns=3,
            prefix_tokens=2000,
            is_warm=False,
        )
        self.assertEqual(cold_model, "kilo/nvidia/nemotron-3.5-lightning:free")
        self.assertEqual(cold_rule, "engine_recommendation_accepted")

    def test_5_off_switch_and_adapter_wiring(self) -> None:
        off_model, off_rule = simulate_policy_decision(
            self.policy,
            suggested_model="kilo/nvidia/nemotron-3.5-lightning:free",
            current_model="kilo/nvidia/nemotron-3.5-lightning:free",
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
        self.assertIn('registerProvider("kilo"', self.index_ts)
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
        self.assertIn("latency_target_rebalance", self.index_ts)
        self.assertIn("modelTiers", self.index_ts)
        self.assertIn("calls_total", self.index_ts)
        self.assertIn("switch_count", self.index_ts)
        self.assertIn("plugin_loaded", self.index_ts)
        self.assertIn("KILO_API_KEY", routed_pi_src)
        self.assertIn("KILO_API_KEYS", routed_pi_src)
        self.assertIn("OPENROUTER_API_KEYS", routed_pi_src)
        self.assertIn("GEMINI_API_KEYS", routed_pi_src)
        kilo_models = _build_kilo_models_json()
        self.assertEqual(
            kilo_models["providers"]["kilo"]["baseUrl"],
            "https://api.kilo.ai/api/gateway",
        )
        self.assertFalse(kilo_models["providers"]["kilo"]["authHeader"])
        self.assertTrue(callable(RoutedPiAgent.build_cli_flags))
        self.assertTrue(callable(BaselineAPiAgent.build_cli_flags))
        self.assertTrue(callable(BaselineBPiAgent.build_cli_flags))
        for cls in (BaselineAPiAgent, BaselineBPiAgent, RoutedPiAgent):
            self.assertIsNot(cls.install, Pi.install)
        with tempfile.TemporaryDirectory() as tmp_logs:
            install_cmd = _build_hardened_pi_install_command(
                RoutedPiAgent(logs_dir=Path(tmp_logs), model_name="kilo/nvidia/nemotron-3.5-lightning:free")
            )
        self.assertIn("METHOD=script", install_cmd)
        self.assertIn("curl --http1.1 --retry 5 --retry-delay 3", install_cmd)
        self.assertIn("git config --global http.version HTTP/1.1", install_cmd)
        self.assertIn("for attempt in 1 2 3", install_cmd)
        self.assertIn("sleep 5", install_cmd)
        self.assertIn("@earendil-works/pi-coding-agent@1.8.0", install_cmd)
        runner_ps1 = (REPO_ROOT / "scripts" / "run_week1_final.ps1").read_text(encoding="utf-8")
        self.assertIn("n_errored_trials", runner_ps1)
        self.assertIn("BaselineAPiAgent", runner_ps1)
        self.assertIn("google/gemini-3.8-flash", runner_ps1)
        google_split = compute_reference_cost_split(
            self.policy,
            "google/gemini-3.8-flash",
            uncached_in_tok=100000,
            cache_read_tok=0,
            out_tok=10000,
        )
        self.assertAlmostEqual(google_split["uncached_in"], 0.075, places=6)
        self.assertAlmostEqual(google_split["output"], 0.0375, places=6)
        renv = lambda *names: next(((n, "dummy_val") for n in names if n == "GEMINI_API_KEY"), None)
        conn_google = BaselineAPiAgent.resolve_model_connection_config(
            "google/gemini-3.8-flash", renv, model_api_key_name="GEMINI_API_KEY"
        )
        self.assertIn("GEMINI_API_KEY", conn_google.env)
        conn_gemini = BaselineAPiAgent.resolve_model_connection_config("gemini/gemini-3.8-flash", renv)
        self.assertEqual(conn_gemini.provider, "google")
        self.assertIn("GEMINI_API_KEY", conn_gemini.env)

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
            "kilo/nvidia/nemotron-3.5-lightning:free",
            in_tok=145250,
            cache_tok=802272,
            out_tok=12103,
        )
        self.assertGreater(ref_usd, 0.0)
        alias_split = compute_reference_cost_split(
            self.policy,
            "nvidia/nemotron-3.5-lightning:free",
            uncached_in_tok=100000,
            cache_read_tok=0,
            out_tok=10000,
        )
        self.assertGreater(alias_split["total"], 0.0)
        self.assertEqual(
            match_held_out_slug({"task_name": "swe-rebench/sigma67__ytmusicapi-909_interface"}),
            "sigma67__ytmusicapi-909_interface",
        )

    def test_7_next_call_switch_latency_and_exporter_sanitization(self) -> None:
        # 1. Policy latency_target_ms rebalance after engine advice on slow cold call
        lat_model, lat_rule = simulate_policy_decision(
            self.policy,
            suggested_model="kilo/nvidia/nemotron-3.5-lightning:free",
            current_model="kilo/nvidia/nemotron-3.5-lightning:free",
            touched_paths=["src/cli.py"],
            consecutive_failures=0,
            consecutive_clean_turns=1,
            prefix_tokens=2000,
            is_warm=False,
            last_call_latency_ms=self.policy["latency_target_ms"] + 500,
        )
        self.assertEqual(lat_model, "gemini/gemini-3.8-flash")
        self.assertEqual(lat_rule, "latency_target_rebalance")

        # 2. Next-call switch verification: same-provider updates payload immediately;
        # cross-provider stages at turn_end so the very next call binds target provider
        def simulate_next_call_switch(bound_provider: str, desired_model: str) -> dict:
            cfg = self.policy["allowed_models"][desired_model]
            if bound_provider == cfg["provider"]:
                return {"immediate_payload_model": cfg["model_id"], "staged_next_turn": False}
            return {
                "immediate_payload_model": None,
                "staged_next_turn": True,
                "next_turn_bound_provider": cfg["provider"],
                "next_turn_model_id": cfg["model_id"],
            }

        same = simulate_next_call_switch("google", "gemini/gemini-3.8-flash")
        self.assertFalse(same["staged_next_turn"])
        self.assertEqual(same["immediate_payload_model"], "gemini-3.8-flash")

        cross = simulate_next_call_switch("kilo", "gemini/gemini-3.8-flash")
        self.assertTrue(cross["staged_next_turn"])
        self.assertEqual(cross["next_turn_bound_provider"], "google")
        self.assertEqual(cross["next_turn_model_id"], "gemini-3.8-flash")

        # 3. Export sanitization + summarize_harbor_runs direct runs/ & traces/ metrics
        self.assertEqual(sanitize_text("Bearer secretToken1234567890"), "Bearer [REDACTED]")
        self.assertEqual(sanitize_text("https://x.test?key=abcDEF1234567890"), "https://x.test?key=[REDACTED]")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trial_dir = root / "jobs" / "week1-final-best" / "trial_1"
            (trial_dir / "agent" / "router_traces").mkdir(parents=True)
            (trial_dir / "verifier").mkdir(parents=True)
            (trial_dir / "result.json").write_text(
                json.dumps(
                    {
                        "task_name": "swe-rebench/copier-org__copier-2646",
                        "trial_name": "trial_1",
                        "started_at": "2026-12-11T10:00:00Z",
                        "finished_at": "2026-12-11T10:02:00Z",
                        "config": {"agent": {"model_name": "kilo/nvidia/nemotron-3.5-lightning:free"}},
                        "agent_result": {"n_input_tokens": 10000, "n_cache_tokens": 6000, "n_output_tokens": 500},
                        "verifier_result": {"rewards": {"reward": 1.0}},
                        "exception_info": None,
                    }
                ),
                encoding="utf-8",
            )
            (trial_dir / "agent" / "router_traces" / "receipt.json").write_text(
                json.dumps(
                    {
                        "plugin_loaded": True,
                        "actual_cost_usd": 0.0,
                        "switch_count": 1,
                        "tokens": {"uncached_input": 4000, "cache_read": 6000, "cache_write": 0, "output": 500},
                    }
                ),
                encoding="utf-8",
            )
            (trial_dir / "agent" / "router_traces" / "decisions.jsonl").write_text(
                json.dumps(
                    {
                        "plugin_loaded": True,
                        "selected_model": "gemini/gemini-3.8-flash",
                        "switched": True,
                        "reported_usage": {"input_tokens": 4000, "cache_read_tokens": 6000, "cache_write_tokens": 0, "output_tokens": 500, "latency_ms": 1400},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (trial_dir / "verifier" / "test-stdout.txt").write_text("Bearer leakedToken123456\nPASSED\n", encoding="utf-8")

            counts = export_from_jobs(root / "jobs", root / "runs", root / "traces")
            self.assertEqual(counts, {"runs_exported": 1, "traces_exported": 1})
            self.assertNotIn("leakedToken123456", (root / "runs" / "best" / "copier-org__copier-2646" / "test_stdout.txt").read_text(encoding="utf-8"))

            summary_rows, task_rows = summarize_runs(root / "runs", root / "traces", self.policy)
            self.assertEqual(len(summary_rows), 1)
            self.assertEqual(summary_rows[0]["median_latency"], "1400 ms")
            self.assertEqual(summary_rows[0]["wall_clock_avg"], "120.0s")
            self.assertEqual(summary_rows[0]["switches"], 1)
            self.assertEqual(summary_rows[0]["cache_hit_pct"], "60.00%")
            self.assertEqual(len(task_rows), 1)
            split = compute_reference_cost_split(self.policy, "gemini/gemini-3.8-flash", 4000, 6000, 500)
            self.assertAlmostEqual(split["uncached_in"] + split["cached_in"] + split["output"], split["total"], places=8)



    def test_8_cost_ceiling_heuristic_parity_and_context_integrity(self) -> None:
        # $1.50 cost ceiling reverts to cheap pinned Baseline B model
        ceil_model, ceil_rule = simulate_policy_decision(
            self.policy,
            suggested_model="gemini/gemini-3.8-flash",
            current_model="gemini/gemini-3.8-flash",
            touched_paths=["src/app.py"],
            consecutive_failures=2,
            consecutive_clean_turns=0,
            prefix_tokens=8000,
            is_warm=True,
            cumulative_cost_usd=1.50,
        )
        self.assertEqual(ceil_model, "kilo/nvidia/nemotron-3.5-lightning:free")
        self.assertEqual(ceil_rule, "cost_ceiling_fallback_to_cheap")

        # Conflict case: sensitive-path floor + $1.50 cost ceiling must fail closed (never downgrade to cheap)
        conflict_model, conflict_rule = simulate_policy_decision(
            self.policy,
            suggested_model="kilo/nvidia/nemotron-3.5-lightning:free",
            current_model="gemini/gemini-3.8-flash",
            touched_paths=["payments/stripe_webhook.py"],
            consecutive_failures=0,
            consecutive_clean_turns=3,
            prefix_tokens=8000,
            is_warm=False,
            cumulative_cost_usd=1.50,
        )
        self.assertEqual(conflict_model, "gemini/gemini-3.8-flash")
        self.assertEqual(conflict_rule, "cost_ceiling_sensitive_floor_fail_closed")
        self.assertIn("cost_ceiling_sensitive_floor_fail_closed", self.index_ts)

        # Context integrity: plugin/index.ts must NEVER hook pi.on("context") to mutate shared history
        self.assertNotIn('pi.on("context"', self.index_ts)
        self.assertNotIn("custom_message", self.index_ts)
        self.assertIn("step_up_edit_or_write_error", self.index_ts)
        self.assertIn("step_up_prefix_tokens_threshold", self.index_ts)
        self.assertIn('pi.on("session_before_compact"', self.index_ts)
        self.assertIn('pi.on("session_compact"', self.index_ts)

        # Heuristic parity: HeuristicFeatureEngine must align with POLICY.md (>=2 failures, not ===1)
        engines_ts = (REPO_ROOT / "plugin" / "engines.ts").read_text(encoding="utf-8")
        self.assertNotIn("consecutiveFailures === 1", engines_ts)
        self.assertIn("consecutiveFailures >= 2", engines_ts)
        self.assertIn("prefixTokensEstimate > 20000", engines_ts)


if __name__ == "__main__":
    unittest.main(verbosity=2)
