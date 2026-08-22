import json
import sys
from dataclasses import dataclass
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings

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
class CommandProfile:
    """One shell-free invocation contract for a harness in a specific product path."""

    argv: tuple[str, ...]
    prompt_transport: str
    prompt_flag: str | None = None
    cwd_binding: str = "workspace"
    cwd_flag: str | None = None
    environment_policy_id: str = "legacy-inherit"
    environment_allowlist: tuple[str, ...] = ()
    version_probe_argv: tuple[str, ...] = ("--version",)
    kind: str = "local_trusted"


@dataclass(frozen=True, slots=True)
class HarnessDefinition:
    """Canonical identity with explicit evaluation and authoring command profiles."""

    id: str
    display_name: str
    binary: str
    evaluation: CommandProfile | None
    authoring: CommandProfile | None
    capabilities: dict[str, bool]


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
    prompt_flag: str | None = None
    cwd_flag: str | None = None


LOCAL_TRUSTED_ENV = (
    "PATH", "PATHEXT", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "TEMP", "TMP", "SystemRoot", "SystemDrive", "ComSpec", "CODEX_HOME", "DSH_HOME",
    "DEEPSEEK_API_KEY", "QWEN_CODE_SUPPRESS_YOLO_WARNING",
    "QODER_MODEL_STREAM_IDLE_TIMEOUT_MS",
)


def _profile(
    argv: tuple[str, ...],
    prompt_transport: str,
    *,
    prompt_flag: str | None = None,
    cwd_flag: str | None = None,
    policy: str = "local-trusted-cli",
) -> CommandProfile:
    return CommandProfile(
        argv=argv,
        prompt_transport=prompt_transport,
        prompt_flag=prompt_flag,
        cwd_binding="argument" if cwd_flag else "workspace",
        cwd_flag=cwd_flag,
        environment_policy_id=policy,
        environment_allowlist=LOCAL_TRUSTED_ENV,
    )


def _definition(
    adapter_id: str,
    display_name: str,
    binary: str,
    argv: tuple[str, ...],
    transport: str,
    *,
    prompt_flag: str | None = None,
    cwd_flag: str | None = None,
    authoring: CommandProfile | None = None,
) -> HarnessDefinition:
    evaluation = _profile(
        argv,
        transport,
        prompt_flag=prompt_flag,
        cwd_flag=cwd_flag,
        policy=f"legacy-{binary}",
    )
    return HarnessDefinition(
        id=adapter_id,
        display_name=display_name,
        binary=binary,
        evaluation=evaluation,
        authoring=authoring or _profile(
            argv,
            transport,
            prompt_flag=prompt_flag,
            cwd_flag=cwd_flag,
            policy=f"local-trusted-{binary}",
        ),
        capabilities={"filesystem": True, "network": True},
    )


def _codex_definition(adapter_id: str, display_name: str, model: str) -> HarnessDefinition:
    return _definition(
        adapter_id,
        display_name,
        "codex",
        ("exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-m", model),
        "argv_append",
        authoring=_profile(
            ("exec", "--json", "--skip-git-repo-check", "--ignore-user-config", "-s", "danger-full-access", "-m", model),
            "stdin",
            policy="local-trusted-codex",
        ),
    )


HARNESS_DEFINITIONS: tuple[HarnessDefinition, ...] = (
    HarnessDefinition(
        id="builtin-python",
        display_name="Built-in Python Probe",
        binary=sys.executable,
        evaluation=None,
        authoring=CommandProfile(
            argv=(),
            prompt_transport="stdin",
            environment_policy_id="builtin-minimal",
            environment_allowlist=("PATH",),
            kind="built_in",
        ),
        capabilities={"filesystem": True, "network": False},
    ),
    _definition("qwencli+qwen3.7-plus", "QwenCLI + Qwen3.7+", "qwen", ("-p", "-m", "qwen3.7-plus", "-o", "stream-json"), "argv_after_flag", prompt_flag="-p"),
    _definition("qwencli+qwen3-coder-plus", "QwenCLI + Qwen3-Coder+", "qwen", ("-p", "-m", "qwen3-coder-plus", "-o", "stream-json"), "argv_after_flag", prompt_flag="-p"),
    _definition("qwencli+qwen3-max", "QwenCLI + Qwen3-Max", "qwen", ("-p", "-m", "qwen3-max", "-o", "stream-json"), "argv_after_flag", prompt_flag="-p"),
    _definition("opencode+glm-5.2", "OpenCode + GLM-5.2", "opencode", ("run", "--dangerously-skip-permissions", "-m", "zhipuai-coding-plan/glm-5.2", "--"), "argv_append", cwd_flag="--dir"),
    _definition("opencode+minimax-m3", "OpenCode + MiniMax-M3", "opencode", ("run", "--dangerously-skip-permissions", "-m", "minimax-cn-coding-plan/MiniMax-M3", "--"), "argv_append", cwd_flag="--dir"),
    _definition("opencode+step-3.7-flash", "OpenCode + Step-3.7-Flash", "opencode", ("run", "--dangerously-skip-permissions", "-m", "stepfun/step-3.7-flash", "--"), "argv_append", cwd_flag="--dir"),
    _definition("opencode+mimo-v2.5-pro", "OpenCode + MiMo-V2.5-Pro", "opencode", ("run", "--dangerously-skip-permissions", "-m", "xiaomi-token-plan-cn/mimo-v2.5-pro", "--"), "argv_append", cwd_flag="--dir"),
    _definition("qodercli+qwen3.8-max-preview", "QoderCLI + Qwen3.8-Max-Preview", "qodercli", ("--print", "--dangerously-skip-permissions", "-m", "Qwen3.8-Max-Preview"), "argv_append"),
    _definition("qodercli+qwen3.7-max", "QoderCLI + Qwen3.7-Max", "qodercli", ("--print", "--dangerously-skip-permissions", "-m", "Qwen3.7-Max"), "argv_append"),
    _definition("qoderclicn+qwen3.8-max-preview", "QoderCLI-CN + Qwen3.8-Max-Preview", "qoderclicn", ("--print", "--dangerously-skip-permissions", "-m", "Qwen3.8-Max-Preview"), "argv_append"),
    _definition("qoderclicn+default", "QoderCLI-CN + Default Model", "qoderclicn", ("--print", "--dangerously-skip-permissions"), "argv_append"),
    _definition("qoderclicn+qwen3.7-max", "QoderCLI-CN + Qwen3.7-Max", "qoderclicn", ("--print", "--dangerously-skip-permissions", "-m", "Qwen3.7-Max"), "argv_append"),
    _codex_definition("codex+gpt-5.6-sol", "Codex + GPT-5.6-Sol", "gpt-5.6-sol"),
    _codex_definition("codex+gpt-5.6-terra", "Codex + GPT-5.6-Terra", "gpt-5.6-terra"),
    _codex_definition("codex+gpt-5.5", "Codex + GPT-5.5", "gpt-5.5"),
    _definition(
        "kimi+kimi-k3",
        "Kimi CLI + K3",
        "kimi",
        ("-p",),
        "argv_after_flag",
        prompt_flag="-p",
        authoring=_profile(("-p",), "argv_after_flag", prompt_flag="-p", policy="local-trusted-kimi"),
    ),
    _definition("deepseek-harness+headless", "DeepSeek Harness + Headless", "dsh", ("--profile", "headless"), "argv_append"),
)


def get_harness_definition(harness_id: str) -> HarnessDefinition | None:
    return next((item for item in HARNESS_DEFINITIONS if item.id == harness_id), None)


HARNESS_PRESETS: dict[str, dict] = {
    item.id: {
        "display_name": item.display_name,
        "binary": item.binary,
        "args_template": list(item.evaluation.argv),
        "stdin_prompt": item.evaluation.prompt_transport in {"stdin", "argv_after_flag"},
        **({"cwd_arg": item.evaluation.cwd_flag} if item.evaluation.cwd_flag else {}),
    }
    for item in HARNESS_DEFINITIONS
    if item.evaluation is not None
}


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


AUTHORING_ADAPTER_SPECS: tuple[AuthoringAdapterSpec, ...] = tuple(
    AuthoringAdapterSpec(
        id=item.id,
        display_name=item.display_name,
        kind=item.authoring.kind,
        binary=item.binary,
        argv=item.authoring.argv,
        prompt_transport=item.authoring.prompt_transport,
        cwd_binding=item.authoring.cwd_binding,
        environment_policy_id=item.authoring.environment_policy_id,
        environment_allowlist=item.authoring.environment_allowlist,
        version_probe_argv=item.authoring.version_probe_argv,
        generation_parameters=(
            {"temperature": {"min": 0.0, "max": 1.0, "step": 0.1}}
            if item.id == "builtin-python"
            else GENERATION_PARAMETER_SPECS.get(item.binary, {})
        ),
        capabilities=item.capabilities,
        prompt_flag=item.authoring.prompt_flag,
        cwd_flag=item.authoring.cwd_flag,
    )
    for item in HARNESS_DEFINITIONS
    if item.authoring is not None
)


def load_authoring_adapter_specs(path: Path | None) -> tuple[AuthoringAdapterSpec, ...]:
    """Load operator-owned trusted-local adapters from a strict JSON vector schema."""
    if path is None:
        return ()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot load authoring adapter config: {error}") from error
    if not isinstance(payload, list):
        raise ValueError("authoring adapter config must contain a JSON array")
    allowed = {
        "id", "display_name", "binary", "argv", "prompt_transport", "prompt_flag",
        "cwd_binding", "cwd_flag", "environment_policy_id", "environment_allowlist",
        "version_probe_argv", "generation_parameters", "capabilities",
    }
    required = {
        "id", "display_name", "binary", "argv", "prompt_transport",
        "environment_policy_id", "environment_allowlist", "version_probe_argv",
    }
    specs = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict) or set(item) - allowed or required - set(item):
            raise ValueError(f"invalid authoring adapter config entry at index {index}")
        vector_fields = ("argv", "environment_allowlist", "version_probe_argv")
        if any(
            not isinstance(item[field], list)
            or not all(isinstance(value, str) and value for value in item[field])
            for field in vector_fields
        ):
            raise ValueError(f"adapter vectors must contain non-empty strings at index {index}")
        if (
            item["prompt_transport"] not in {"stdin", "argv_append", "argv_after_flag"}
            or item.get("cwd_binding", "workspace") not in {"workspace", "argument"}
            or not item["version_probe_argv"]
            or any(not isinstance(item[field], str) or not item[field] for field in ("id", "display_name", "binary", "environment_policy_id"))
        ):
            raise ValueError(f"invalid authoring adapter metadata at index {index}")
        prompt_flag = item.get("prompt_flag")
        cwd_flag = item.get("cwd_flag")
        if (
            (item["prompt_transport"] == "argv_after_flag") != bool(prompt_flag)
            or (item.get("cwd_binding", "workspace") == "argument") != bool(cwd_flag)
        ):
            raise ValueError(f"adapter transport flags do not match their strategies at index {index}")
        generation = item.get("generation_parameters", {})
        capabilities = item.get("capabilities", {"filesystem": True, "network": True})
        if not isinstance(generation, dict) or not isinstance(capabilities, dict):
            raise ValueError(f"adapter maps are invalid at index {index}")
        if any(not isinstance(name, str) or not isinstance(value, bool) for name, value in capabilities.items()):
            raise ValueError(f"adapter capabilities must map strings to booleans at index {index}")
        if generation:
            raise ValueError(f"external adapter generation parameters need a built-in materializer at index {index}")
        specs.append(AuthoringAdapterSpec(
            id=item["id"],
            display_name=item["display_name"],
            kind="local_trusted",
            binary=item["binary"],
            argv=tuple(item["argv"]),
            prompt_transport=item["prompt_transport"],
            prompt_flag=prompt_flag,
            cwd_binding=item.get("cwd_binding", "workspace"),
            cwd_flag=cwd_flag,
            environment_policy_id=item["environment_policy_id"],
            environment_allowlist=tuple(item["environment_allowlist"]),
            version_probe_argv=tuple(item["version_probe_argv"]),
            generation_parameters=generation,
            capabilities=capabilities,
        ))
    return tuple(specs)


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
    # Admits `local_trusted` authoring adapters: agent CLIs the operator installed, running as the
    # operator with no confinement this application enforces. Off by default; turning it on is the
    # operator accepting that a round can read and write anything their own account can.
    authoring_trusted_local_execution: bool = False
    # Optional server-owned JSON registry for additional trusted-local command profiles.
    authoring_adapter_config: Path | None = None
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
    control_origin: str | None = None
    preview_server_enabled: bool = True

    model_config = {"env_prefix": "ARENA_"}


def resolve_control_origin() -> str:
    """The one origin allowed to frame preview content, and nothing more.

    Generated content is still never served from this origin: it names the control application
    so that application's sandboxed iframe can frame a published checkpoint. `preview_host` is
    reused because it is the single loopback-host knob both servers are already reached on
    (`authoring_execution.get_execution_projection` composes the preview origin the same way),
    and `server_port` is the existing control port, so the default tracks `ARENA_SERVER_PORT`
    without introducing a second host setting.
    """
    return settings.control_origin or f"http://{settings.preview_host}:{settings.server_port}"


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
