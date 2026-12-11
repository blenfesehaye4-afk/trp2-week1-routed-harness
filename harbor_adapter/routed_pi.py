import json
import os
import shlex
from pathlib import Path
from typing import Any, override

from harbor.agents.installed.pi import Pi
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

_REMOTE_ROUTER_DIR = "/tmp/harbor-pi-router"
_PINNED_PI_VERSION = "1.8.0"

_KILO_BASELINE_SHIM_TS = """export default function kiloPublicAuthShim(pi: any) {
  pi.on("before_provider_headers", (event: any, ctx: any) => {
    if (ctx?.model?.provider !== "kilo" || !event?.headers) return;
    const raw = (process.env.KILO_API_KEY ?? "").trim();
    if (!raw || raw.toLowerCase() === "public") {
      event.headers["Authorization"] = null;
      event.headers["authorization"] = null;
    }
  });
}
"""


def _build_kilo_models_json() -> dict[str, Any]:
    return {
        "providers": {
            "kilo": {
                "baseUrl": "https://api.kilo.ai/api/gateway",
                "apiKey": "$KILO_API_KEY",
                "api": "openai-completions",
                "authHeader": False,
                "models": [
                    {
                        "id": "nvidia/nemotron-3.5-lightning:free",
                        "name": "NVIDIA Nemotron 3.5 Lightning (Kilo Free)",
                        "reasoning": True,
                        "input": ["text"],
                        "cost": {
                            "input": 0,
                            "output": 0,
                            "cacheRead": 0,
                            "cacheWrite": 0,
                        },
                        "contextWindow": 1000000,
                        "maxTokens": 65536,
                    }
                ],
            }
        }
    }


def _forward_provider_env(merged_env: dict[str, str]) -> dict[str, str]:
    for key_name in (
        "KILO_API_KEY",
        "KILO_API_KEYS",
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
    ):
        val = os.environ.get(key_name)
        if val and key_name not in merged_env:
            cleaned = val.strip().strip('"').strip("'")
            if (
                key_name in ("KILO_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
                and cleaned.lower().startswith("bearer ")
            ):
                cleaned = cleaned[7:].strip()
            if cleaned:
                merged_env[key_name] = cleaned

    for single_key, pool_key in (
        ("KILO_API_KEY", "KILO_API_KEYS"),
        ("GEMINI_API_KEY", "GEMINI_API_KEYS"),
        ("OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"),
    ):
        if single_key not in merged_env and pool_key in merged_env:
            first_key = next(
                (
                    k.strip().strip('"').strip("'")
                    for k in merged_env[pool_key].split(",")
                    if k.strip().strip('"').strip("'")
                ),
                "",
            )
            if first_key:
                merged_env[single_key] = first_key

    # Kilo public :free pool needs no real key; supply placeholder "public" only for Pi schema checks
    if not merged_env.get("KILO_API_KEY"):
        merged_env["KILO_API_KEY"] = "public"
    return merged_env


async def _install_kilo_models_json(agent: Pi, environment: BaseEnvironment) -> None:
    await agent._upload_config_text(
        environment,
        content=json.dumps(_build_kilo_models_json(), indent=2) + "\n",
        remote_path=f"{_REMOTE_ROUTER_DIR}/models.json",
        filename="models.json",
    )
    await super(Pi, agent).exec_as_agent(
        environment,
        command=(
            'mkdir -p "$HOME/.pi/agent" && chmod 700 "$HOME/.pi/agent" && '
            f'cp {shlex.quote(f"{_REMOTE_ROUTER_DIR}/models.json")} "$HOME/.pi/agent/models.json" && '
            'chmod 600 "$HOME/.pi/agent/models.json"'
        ),
    )


class BaselineBPiAgent(Pi):
    """Un-routed Pi adapter pinned to Kilo Gateway's public :free Model B without routing policy."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self._version:
            self._version = _PINNED_PI_VERSION

    @override
    def build_cli_flags(self) -> str:
        base_flags = super().build_cli_flags()
        shim_flag = f"--extension {shlex.quote(f'{_REMOTE_ROUTER_DIR}/kilo_auth_shim.ts')}"
        return f"{base_flags} {shim_flag}".strip()

    @override
    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        *,
        command: str,
        env: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        merged_env = _forward_provider_env(dict(env or {}))
        return await super().exec_as_agent(
            environment,
            command=command,
            env=merged_env,
            **kwargs,
        )

    @override
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        await super().exec_as_agent(
            environment,
            command=f"mkdir -p {shlex.quote(_REMOTE_ROUTER_DIR)}",
        )
        await self._upload_config_text(
            environment,
            content=_KILO_BASELINE_SHIM_TS,
            remote_path=f"{_REMOTE_ROUTER_DIR}/kilo_auth_shim.ts",
            filename="kilo_auth_shim.ts",
        )
        await _install_kilo_models_json(self, environment)
        await super().run(instruction, environment, context)


class RoutedPiAgent(Pi):
    """Harbor adapter that installs and runs the Copperline model-routing Pi extension."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self._version:
            self._version = _PINNED_PI_VERSION

    @override
    def build_cli_flags(self) -> str:
        base_flags = super().build_cli_flags()
        ext_flag = f"--extension {shlex.quote(f'{_REMOTE_ROUTER_DIR}/plugin/index.ts')}"
        return f"{base_flags} {ext_flag}".strip()

    @override
    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        *,
        command: str,
        env: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        merged_env = _forward_provider_env(dict(env or {}))
        merged_env["PI_ROUTER_POLICY_PATH"] = f"{_REMOTE_ROUTER_DIR}/policy.json"
        merged_env["PI_ROUTER_TRACE_PATH"] = (
            f"{self.environment_logs_dir}/router_traces/decisions.jsonl"
        )
        if "PI_ROUTER_ENGINE" in os.environ:
            merged_env["PI_ROUTER_ENGINE"] = os.environ["PI_ROUTER_ENGINE"]
        if "PI_ROUTER_DISABLED" in os.environ:
            merged_env["PI_ROUTER_DISABLED"] = os.environ["PI_ROUTER_DISABLED"]

        return await super().exec_as_agent(
            environment,
            command=command,
            env=merged_env,
            **kwargs,
        )

    @override
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        files_to_upload = [
            (repo_root / "policy.json", f"{_REMOTE_ROUTER_DIR}/policy.json", "policy.json"),
            (
                repo_root / "plugin" / "engines.ts",
                f"{_REMOTE_ROUTER_DIR}/plugin/engines.ts",
                "engines.ts",
            ),
            (
                repo_root / "plugin" / "index.ts",
                f"{_REMOTE_ROUTER_DIR}/plugin/index.ts",
                "index.ts",
            ),
        ]

        await super().exec_as_agent(
            environment,
            command=f"mkdir -p {shlex.quote(f'{_REMOTE_ROUTER_DIR}/plugin')}",
        )

        for local_path, remote_path, filename in files_to_upload:
            if not local_path.exists():
                raise FileNotFoundError(f"Missing required router file: {local_path}")
            # utf-8-sig strips any Windows PowerShell BOM before uploading to Linux
            await self._upload_config_text(
                environment,
                content=local_path.read_text(encoding="utf-8-sig"),
                remote_path=remote_path,
                filename=filename,
            )

        await _install_kilo_models_json(self, environment)
        await super().run(instruction, environment, context)
