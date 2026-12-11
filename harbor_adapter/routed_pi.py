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
_NVM_VERSION = "v0.40.2"
_NODE_MAJOR = 22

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


def _build_hardened_pi_install_command(agent: Pi) -> str:
    """Build an HTTP/1.1, script-mode nvm + Node 22 + Pi install script with 3x/5s retries."""
    install_version = agent._version or _PINNED_PI_VERSION
    package_name = agent._package_name()
    version_spec = f"@{install_version}"

    mcp_install = ""
    if getattr(agent, "mcp_servers", None):
        from harbor.agents.installed.pi import (
            _PI_MCP_ADAPTER_PACKAGE,
            _REMOTE_PI_MCP_ADAPTER_DIR,
        )

        mcp_install = (
            " && npm install --prefix "
            f"{shlex.quote(_REMOTE_PI_MCP_ADAPTER_DIR.as_posix())} "
            f"--ignore-scripts --fetch-retries=5 --fetch-retry-mintimeout=5000 "
            f"--fetch-retry-maxtimeout=60000 {_PI_MCP_ADAPTER_PACKAGE}"
        )

    nvm_url = f"https://raw.githubusercontent.com/nvm-sh/nvm/{_NVM_VERSION}/install.sh"
    return (
        "set -euo pipefail; "
        "if command -v git >/dev/null 2>&1; then git config --global http.version HTTP/1.1 || true; fi; "
        'mkdir -p "$HOME" && printf "http1.1\\nretry = 5\\nretry-delay = 3\\n" > "$HOME/.curlrc"; '
        "ok=0; "
        "for attempt in 1 2 3; do "
        '  if [ "$attempt" -gt 1 ]; then rm -rf "$HOME/.nvm" || true; fi; '
        "  if ( "
        f"    curl --http1.1 --retry 5 --retry-delay 3 -fsSL {shlex.quote(nvm_url)} "
        "    | METHOD=script env -u NODE_VERSION bash && "
        '    export NVM_DIR="$HOME/.nvm" && '
        '    . "$NVM_DIR/nvm.sh" && '
        f"    nvm install {_NODE_MAJOR} && nvm alias default {_NODE_MAJOR} && "
        "    npm install -g --ignore-scripts "
        "--fetch-retries=5 --fetch-retry-mintimeout=5000 --fetch-retry-maxtimeout=60000 "
        f"{package_name}{version_spec}"
        f"{mcp_install} && "
        "    pi --version "
        "  ); then ok=1; break; fi; "
        '  echo "Harbor Pi install attempt $attempt/3 failed, retrying in 5s..." >&2; '
        "  sleep 5; "
        "done; "
        '[ "$ok" -eq 1 ]'
    )


async def _hardened_install_pi(agent: Pi, environment: BaseEnvironment) -> None:
    await agent.ensure_system_dependencies(environment, ("curl",))
    install_cmd = _build_hardened_pi_install_command(agent)
    await super(Pi, agent).exec_as_agent(environment, command=install_cmd)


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


class _HardenedPiInstallBase(Pi):
    """Shared Pi base overriding nvm/Node 22/Pi installation against GitHub HTTP/2 drops."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self._version:
            self._version = _PINNED_PI_VERSION

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        await _hardened_install_pi(self, environment)


class BaselineAPiAgent(_HardenedPiInstallBase):
    """Un-routed Pi adapter pinned to Baseline A (Google Gemini) with hardened container install."""

    @classmethod
    @override
    def resolve_model_connection_config(cls, model_name, resolve_env, **options):
        from dataclasses import replace

        access = super().resolve_model_connection_config(
            model_name, resolve_env, **options
        )
        # Pi 1.8.0 expects provider slug "google" (not Harbor alias "gemini")
        if access.provider == "gemini":
            return replace(access, provider="google")
        return access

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


class BaselineBPiAgent(_HardenedPiInstallBase):
    """Un-routed Pi adapter pinned to Kilo Gateway's public :free Model B without routing policy."""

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


class RoutedPiAgent(_HardenedPiInstallBase):
    """Harbor adapter that installs and runs the Copperline model-routing Pi extension."""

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
