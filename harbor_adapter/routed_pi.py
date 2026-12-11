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


def _build_requesty_models_json() -> dict[str, Any]:
    return {
        "providers": {
            "requesty": {
                "baseUrl": "https://router.requesty.ai/v1",
                "apiKey": "$REQUESTY_API_KEY",
                "api": "openai-completions",
                "models": [
                    {
                        "id": "nvidia/nemotron-3.5-lightning-30b-a3b",
                        "name": "NVIDIA Nemotron 3.5 Lightning 30B-A3B (Requesty Free)",
                        "reasoning": True,
                        "input": ["text"],
                        "cost": {
                            "input": 0,
                            "output": 0,
                            "cacheRead": 0,
                            "cacheWrite": 0,
                        },
                        "contextWindow": 1048576,
                        "maxTokens": 65536,
                    }
                ],
            }
        }
    }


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
        merged_env = dict(env or {})
        # Pass single and comma-separated provider keys so cross-provider routing & rotation work inside Docker
        for key_name in (
            "REQUESTY_API_KEY",
            "REQUESTY_API_KEYS",
            "GEMINI_API_KEY",
            "GEMINI_API_KEYS",
            "OPENROUTER_API_KEY",
            "OPENROUTER_API_KEYS",
        ):
            val = os.environ.get(key_name)
            if val and key_name not in merged_env:
                cleaned = val.strip().strip('"').strip("'")
                if (
                    key_name in ("REQUESTY_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
                    and cleaned.lower().startswith("bearer ")
                ):
                    cleaned = cleaned[7:].strip()
                if cleaned:
                    merged_env[key_name] = cleaned

        # Ensure primary single-key vars exist when only *_API_KEYS pools are provided
        for single_key, pool_key in (
            ("REQUESTY_API_KEY", "REQUESTY_API_KEYS"),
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

        # Pass router configuration and save traces inside Harbor's synced logs folder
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

        # Register Requesty provider in Pi's config dir so Turn 0 CLI startup resolves requesty/... cleanly
        await self._upload_config_text(
            environment,
            content=json.dumps(_build_requesty_models_json(), indent=2) + "\n",
            remote_path=f"{_REMOTE_ROUTER_DIR}/models.json",
            filename="models.json",
        )
        await super().exec_as_agent(
            environment,
            command=(
                'mkdir -p "$HOME/.pi/agent" && chmod 700 "$HOME/.pi/agent" && '
                f'cp {shlex.quote(f"{_REMOTE_ROUTER_DIR}/models.json")} "$HOME/.pi/agent/models.json" && '
                'chmod 600 "$HOME/.pi/agent/models.json"'
            ),
        )

        await super().run(instruction, environment, context)
