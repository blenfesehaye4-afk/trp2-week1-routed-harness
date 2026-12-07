import json
import shlex
from pathlib import Path, PurePosixPath
from typing import override

from pydantic import Field

from harbor.agents.installed.node_install import nvm_node_install_snippet
from harbor.agents.installed.pi import Pi, PiOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

PINNED_PI_VERSION = "1.8.0"
_REMOTE_ROUTER_DIR = PurePosixPath("/tmp/harbor-pi-router")


class RoutedPiOptions(PiOptions):
    plugin_file: str | None = Field(
        default=None,
        description="Local path to the Pi router extension (.ts or .js) to load.",
    )
    policy_file: str | None = Field(
        default=None,
        description="Local path to the routing policy file to upload.",
    )
    router_engine: str | None = Field(
        default=None,
        description="Decision engine name to pass to the router plugin.",
    )


class RoutedPi(Pi):
    options_model = RoutedPiOptions
    options: RoutedPiOptions

    def __init__(self, *args, version: str | None = PINNED_PI_VERSION, **kwargs):
        super().__init__(*args, version=version or PINNED_PI_VERSION, **kwargs)
        self._remote_extension_paths: list[str] = []

    @staticmethod
    @override
    def name() -> str:
        return "routed-pi"

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        install_version = self._version or PINNED_PI_VERSION
        await self.ensure_system_dependencies(environment, ("curl",))
        package_name = self._package_name()
        version_spec = f"@{install_version}"

        install_cmd = (
            "set -euo pipefail; "
            f"{nvm_node_install_snippet()} && "
            "ok=0; "
            "for attempt in 1 2 3; do "
            "if npm install -g --ignore-scripts "
            "--fetch-retries=5 --fetch-retry-mintimeout=5000 --fetch-retry-maxtimeout=60000 "
            f"{package_name}{version_spec}; then ok=1; break; fi; "
            'echo "npm install attempt $attempt failed, retrying in 5s..." >&2; '
            "sleep 5; "
            "done; "
            '[ "$ok" -eq 1 ] && pi --version'
        )
        await self.exec_as_agent(environment, command=install_cmd)

    @override
    def build_cli_flags(self) -> str:
        base_flags = super().build_cli_flags()
        ext_flags = " ".join(
            f"--extension {shlex.quote(path)}"
            for path in self._remote_extension_paths
        )
        return " ".join(part for part in (base_flags, ext_flags) if part)

    @override
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        self._remote_extension_paths = []

        if self.options.plugin_file:
            remote_dir = shlex.quote(_REMOTE_ROUTER_DIR.as_posix())
            await self.exec_as_agent(
                environment,
                command=f"mkdir -p {remote_dir} && chmod 700 {remote_dir}",
            )

            plugin_src = Path(self.options.plugin_file).resolve()
            remote_plugin = (_REMOTE_ROUTER_DIR / plugin_src.name).as_posix()
            await self._upload_config_text(
                environment,
                content=plugin_src.read_text(encoding="utf-8"),
                remote_path=remote_plugin,
                filename=plugin_src.name,
            )

            remote_policy: str | None = None
            if self.options.policy_file:
                policy_src = Path(self.options.policy_file).resolve()
                remote_policy = (_REMOTE_ROUTER_DIR / policy_src.name).as_posix()
                await self._upload_config_text(
                    environment,
                    content=policy_src.read_text(encoding="utf-8"),
                    remote_path=remote_policy,
                    filename=policy_src.name,
                )

            runtime_cfg = {
                "trace_path": (
                    self.environment_logs_dir / "routing-traces.jsonl"
                ).as_posix(),
                "policy_path": remote_policy,
                "engine": self.options.router_engine,
            }
            await self._upload_config_text(
                environment,
                content=json.dumps(runtime_cfg, indent=2) + "\n",
                remote_path=(_REMOTE_ROUTER_DIR / "runtime-config.json").as_posix(),
                filename="runtime-config.json",
            )

            self._remote_extension_paths.append(remote_plugin)

        await super().run(instruction, environment, context)