import sys
from dataclasses import dataclass
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings

HARNESS_PRESETS: dict[str, dict] = {
    "qwencli+qwen3.7-plus": {
        "display_name": "QwenCLI + Qwen3.7+",
        "binary": "qwen",
        "args_template": ["-p", "-m", "qwen3.7-plus", "-o", "stream-json"],
        "stdin_prompt": True,
    },
    "qwencli+qwen3-coder-plus": {
        "display_name": "QwenCLI + Qwen3-Coder+",
        "binary": "qwen",
        "args_template": ["-p", "-m", "qwen3-coder-plus", "-o", "stream-json"],
        "stdin_prompt": True,
    },
    "qwencli+qwen3-max": {
        "display_name": "QwenCLI + Qwen3-Max",
        "binary": "qwen",
        "args_template": ["-p", "-m", "qwen3-max", "-o", "stream-json"],
        "stdin_prompt": True,
    },
    "opencode+glm-5.2": {
        "display_name": "OpenCode + GLM-5.2",
        "binary": "opencode",
        "args_template": ["run", "--dangerously-skip-permissions", "-m", "zhipuai-coding-plan/glm-5.2", "--"],
        "stdin_prompt": False,
        "cwd_arg": "--dir",
    },
    "opencode+minimax-m3": {
        "display_name": "OpenCode + MiniMax-M3",
        "binary": "opencode",
        "args_template": ["run", "--dangerously-skip-permissions", "-m", "minimax-cn-coding-plan/MiniMax-M3", "--"],
        "stdin_prompt": False,
        "cwd_arg": "--dir",
    },
    "opencode+step-3.7-flash": {
        "display_name": "OpenCode + Step-3.7-Flash",
        "binary": "opencode",
        "args_template": ["run", "--dangerously-skip-permissions", "-m", "stepfun/step-3.7-flash", "--"],
        "stdin_prompt": False,
        "cwd_arg": "--dir",
    },
    "opencode+mimo-v2.5-pro": {
        "display_name": "OpenCode + MiMo-V2.5-Pro",
        "binary": "opencode",
        "args_template": ["run", "--dangerously-skip-permissions", "-m", "xiaomi-token-plan-cn/mimo-v2.5-pro", "--"],
        "stdin_prompt": False,
        "cwd_arg": "--dir",
    },
    "qodercli+qwen3.8-max-preview": {
        "display_name": "QoderCLI + Qwen3.8-Max-Preview",
        "binary": "qodercli",
        "args_template": ["--print", "--dangerously-skip-permissions", "-m", "Qwen3.8-Max-Preview"],
        "stdin_prompt": False,
    },
    "qodercli+qwen3.7-max": {
        "display_name": "QoderCLI + Qwen3.7-Max",
        "binary": "qodercli",
        "args_template": ["--print", "--dangerously-skip-permissions", "-m", "Qwen3.7-Max"],
        "stdin_prompt": False,
    },
    "qoderclicn+qwen3.8-max-preview": {
        "display_name": "QoderCLI-CN + Qwen3.8-Max-Preview",
        "binary": "qoderclicn",
        "args_template": ["--print", "--dangerously-skip-permissions", "-m", "Qwen3.8-Max-Preview"],
        "stdin_prompt": False,
    },
    "qoderclicn+default": {
        "display_name": "QoderCLI-CN + Default Model",
        "binary": "qoderclicn",
        "args_template": ["--print", "--dangerously-skip-permissions"],
        "stdin_prompt": False,
    },
    "qoderclicn+qwen3.7-max": {
        "display_name": "QoderCLI-CN + Qwen3.7-Max",
        "binary": "qoderclicn",
        "args_template": ["--print", "--dangerously-skip-permissions", "-m", "Qwen3.7-Max"],
        "stdin_prompt": False,
    },
    "codex+gpt-5.6-sol": {
        "display_name": "Codex + GPT-5.6-Sol",
        "binary": "codex",
        "args_template": ["exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-m", "gpt-5.6-sol"],
        "stdin_prompt": False,
    },
    "codex+gpt-5.6-terra": {
        "display_name": "Codex + GPT-5.6-Terra",
        "binary": "codex",
        "args_template": ["exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-m", "gpt-5.6-terra"],
        "stdin_prompt": False,
    },
    "codex+gpt-5.5": {
        "display_name": "Codex + GPT-5.5",
        "binary": "codex",
        "args_template": ["exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-m", "gpt-5.5"],
        "stdin_prompt": False,
    },
    "kimi+kimi-k3": {
        "display_name": "Kimi CLI + K3",
        "binary": "kimi",
        "args_template": ["-p", "--yolo"],
        "stdin_prompt": True,
    },
}


@dataclass(frozen=True, slots=True)
class HarnessSpec:
    """Typed, read-only view of one CLI integration."""

    id: str
    display_name: str
    binary: str
    args_template: tuple[str, ...]
    stdin_prompt: bool
    cwd_arg: str | None = None


@dataclass(frozen=True, slots=True)
class AuthoringAdapterSpec:
    """Server-owned authoring adapter metadata; never derived from client input."""

    id: str
    display_name: str
    kind: str
    binary: str
    argv: tuple[str, ...]
    prompt_transport: str
    cwd_binding: str
    environment_policy_id: str
    environment_allowlist: tuple[str, ...]
    version_probe_argv: tuple[str, ...]
    generation_parameters: dict[str, dict[str, float | int]]
    capabilities: dict[str, bool]


AUTHORING_ADAPTER_SPECS: tuple[AuthoringAdapterSpec, ...] = (
    AuthoringAdapterSpec(
        id="builtin-python",
        display_name="Built-in Python Probe",
        kind="built_in",
        binary=sys.executable,
        argv=(),
        prompt_transport="stdin",
        cwd_binding="workspace",
        environment_policy_id="builtin-minimal",
        environment_allowlist=("PATH",),
        version_probe_argv=("--version",),
        generation_parameters={
            "temperature": {"min": 0.0, "max": 1.0, "step": 0.1},
        },
        capabilities={"filesystem": True, "network": False},
    ),
)


def get_harness_spec(harness_id: str) -> HarnessSpec | None:
    raw = HARNESS_PRESETS.get(harness_id)
    if raw is None:
        return None
    return HarnessSpec(
        id=harness_id,
        display_name=raw["display_name"],
        binary=raw["binary"],
        args_template=tuple(raw["args_template"]),
        stdin_prompt=bool(raw["stdin_prompt"]),
        cwd_arg=raw.get("cwd_arg"),
    )


# Per-invocation generation controls supported by each CLI integration.  These
# are deliberately capability-gated: passing an unknown flag to an agent CLI
# can either fail the run or, worse, be silently ignored and make two variants
# look comparable when they were actually identical.
GENERATION_PARAMETER_SPECS: dict[str, dict[str, dict[str, float | int]]] = {
    "qwen": {
        "max_tokens": {"min": 1, "max": 1_000_000, "step": 1024},
        "temperature": {"min": 0.0, "max": 2.0, "step": 0.1},
    },
    "opencode": {
        "max_tokens": {"min": 1, "max": 1_000_000, "step": 1024},
        "temperature": {"min": 0.0, "max": 2.0, "step": 0.1},
    },
    "kimi": {
        "max_tokens": {"min": 1, "max": 1_000_000, "step": 1024},
        "temperature": {"min": 0.0, "max": 2.0, "step": 0.1},
    },
}


def generation_parameter_specs(harness_id: str) -> dict[str, dict[str, float | int]]:
    harness = get_harness_spec(harness_id)
    if harness is None:
        return {}
    return GENERATION_PARAMETER_SPECS.get(harness.binary, {})


def validate_generation_parameters(
    harness_id: str,
    *,
    max_tokens: int | None,
    temperature: float | None,
) -> str | None:
    specs = generation_parameter_specs(harness_id)
    supplied = {"max_tokens": max_tokens, "temperature": temperature}
    for name, value in supplied.items():
        if value is None:
            continue
        spec = specs.get(name)
        if not spec:
            return f"Harness '{harness_id}' does not support {name}"
        if value < spec["min"] or value > spec["max"]:
            return f"{name} must be between {spec['min']} and {spec['max']}"
    return None


class Settings(BaseSettings):
    cliproxy_base_url: str = "http://127.0.0.1:8317/v1"
    cliproxy_api_key: str = "sk-local-dev"
    sandbox_dir: Path = Path("./sandbox")
    data_dir: Path = Path("./data")
    judge_model: str = "qwen3.7-plus"
    judge_max_steps: int = 15
    judge_timeout: int = 3600
    max_concurrent_runs: int = 3
    cli_timeout: int = 3600
    # Seconds allowed for one authoring harness attempt.
    authoring_attempt_wall_timeout_seconds: int = Field(default=3600, ge=1, le=86400)
    # Bytes retained from authoring harness output; the UI contract caps this at 24 KiB.
    authoring_log_max_bytes: int = Field(default=24576, ge=1024, le=24576)
    # Aggregate regular-file bytes eligible for one published authoring checkpoint.
    authoring_checkpoint_max_bytes: int = Field(default=536870912, ge=1048576, le=4294967296)
    # Deterministic author-kit export limits; source files are counted before ZIP publication.
    authoring_export_max_files: int = Field(default=20000, ge=1, le=50000)
    authoring_export_max_bytes: int = Field(default=2147483648, ge=1048576, le=4294967296)
    authoring_export_build_timeout_seconds: int = Field(default=300, ge=10, le=3600)
    playwright_headless: bool = True
    playwright_viewport_width: int = 1280
    playwright_viewport_height: int = 720
    # Headless Chromium defaults to SwiftShader (software WebGL). Measured on this host: a
    # 300-cube scene runs at 18 FPS software vs 120 FPS on the real GPU, and a scene with one
    # Draco GLB drops to 0.5 FPS — slow enough that Playwright input dispatch takes seconds and
    # a working app looks frozen. Every FPS figure and every input timing is then a property of
    # the harness, not the generated code, so the browser must be given a hardware GL path.
    playwright_gpu: bool = True
    server_port: int = 8400
    preview_host: str = "127.0.0.1"
    preview_port: int = 8401
    preview_origin: str | None = None
    preview_server_enabled: bool = True

    model_config = {"env_prefix": "ARENA_"}


def browser_launch_args() -> list[str]:
    """Chromium flags that get headless WebGL onto the real GPU. Empty if playwright_gpu=False.

    ANGLE's backend has to be named per platform; asking for Metal on Linux makes Chromium fall
    back to software silently, which is the failure this is meant to prevent. Whatever happens,
    `_collect_evidence` records the renderer string it actually got in `host_gl`, so a run is
    never scored on an unverified assumption about the GL path.
    """
    if not settings.playwright_gpu:
        return []
    common = ["--enable-gpu", "--ignore-gpu-blocklist", "--enable-unsafe-webgpu"]
    if sys.platform == "darwin":
        return ["--use-gl=angle", "--use-angle=metal", *common]
    if sys.platform.startswith("linux"):
        return ["--use-gl=angle", "--use-angle=gl", "--enable-features=Vulkan", *common]
    return common


settings = Settings()
