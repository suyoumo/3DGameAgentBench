import json
import logging
from pathlib import Path

from app.config import settings

log = logging.getLogger(__name__)

BENCHMARKS_DIR = Path(__file__).parent.parent.parent / "benchmarks"


def list_suites() -> list[dict]:
    """List all available benchmark suites."""
    suites = []
    if not BENCHMARKS_DIR.exists():
        return suites
    for d in sorted(BENCHMARKS_DIR.iterdir()):
        suite_file = d / "suite.json"
        if d.is_dir() and suite_file.exists():
            try:
                data = json.loads(suite_file.read_text(encoding="utf-8"))
                suites.append({
                    "id": d.name,
                    "name": data.get("name", d.name),
                    "description": data.get("description", ""),
                    "prompt_count": len(data.get("prompts", [])),
                    "asset_count": len(data.get("assets", {})),
                    "version": data.get("version", "1.0"),
                })
            except Exception as e:
                log.warning(f"Failed to parse suite {d.name}: {e}")
    return suites


def get_suite(suite_id: str) -> dict | None:
    """Load a suite by ID."""
    suite_file = BENCHMARKS_DIR / suite_id / "suite.json"
    if not suite_file.exists():
        return None
    try:
        data = json.loads(suite_file.read_text(encoding="utf-8"))
        data["id"] = suite_id
        # Resolve asset URLs to absolute URLs
        base_url = f"http://127.0.0.1:{settings.server_port}"
        for asset in data.get("assets", {}).values():
            url = asset.get("url", "")
            if url.startswith("/"):
                asset["full_url"] = base_url + url
            else:
                asset["full_url"] = url
        return data
    except Exception as e:
        log.error(f"Failed to load suite {suite_id}: {e}")
        return None


def build_prompt_with_assets(suite: dict, prompt_entry: dict) -> str:
    """Build the full prompt text including asset references and constraints.

    The tech-stack constraint comes solely from the suite's system_constraints.
    The 3D-asset / GLTFLoader block is only injected when the suite actually
    declares assets, so asset-less (Canvas 2D / DOM) suites are not contradicted.
    """
    assets = suite.get("assets", {})
    constraints = suite.get("system_constraints", "")

    parts = [constraints, "", "## Task", prompt_entry['text']]

    if assets:
        asset_lines = ["## Available 3D Assets (GLB models - MUST use these, DO NOT create geometry substitutes)"]
        for key, asset in assets.items():
            anims = ""
            if asset.get("animations"):
                if isinstance(asset["animations"], list):
                    anims = f" Animations: {', '.join(asset['animations'])}"
                else:
                    anims = " Has animations."
            asset_lines.append(f"- **{key}**: URL = `{asset['full_url']}` — {asset['description']}{anims}")
        parts.insert(1, "\n".join(asset_lines))
        # Deliberately does not name a loader: 63 of the 65 asset-bearing suites tell the model in
        # their own rules to use Arena.AssetLoader and NOT raw GLTFLoader, so naming GLTFLoader here
        # contradicted the rules directly above it. The requirement that survives both is "load the
        # real GLBs, don't substitute boxes".
        parts.append("Remember: load these GLB files with the loader the rules above specify — "
                     "no primitive geometry substitutes for characters, vehicles or creatures.")

    return "\n\n".join(p for p in parts if p)
