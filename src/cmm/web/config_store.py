"""Read and write config.toml for the settings page without ever returning stored keys."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from cmm.config import Settings, _load_toml, model_supports_image_input, scoring_mode

MODEL_PRESETS: Dict[str, Dict[str, Any]] = {
    "deepseek": {
        "label": "DeepSeek（文本，价格低）", "provider": "deepseek", "model": "deepseek-v4-flash",
        "base_url": "https://api.deepseek.com", "supports_vision": False,
        "key_url": "https://platform.deepseek.com/api_keys",
    },
    "deepseek_vision": {
        "label": "DeepSeek 视觉（可看图片）", "provider": "deepseek", "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com", "supports_vision": True,
        "key_url": "https://platform.deepseek.com/api_keys",
    },
    "dashscope": {
        "label": "阿里云百炼 通义千问（文本）", "provider": "dashscope", "model": "qwen-plus",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "supports_vision": False,
        "key_url": "https://bailian.console.aliyun.com/",
    },
    "dashscope_vision": {
        "label": "阿里云百炼 通义千问 VL（可看图片）", "provider": "dashscope", "model": "qwen-vl-max",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "supports_vision": True,
        "key_url": "https://bailian.console.aliyun.com/",
    },
    "custom": {"label": "其他 OpenAI 兼容服务", "provider": "openai_compatible", "model": "", "base_url": "", "supports_vision": False, "key_url": ""},
}

EMBEDDING_PRESETS: Dict[str, Dict[str, Any]] = {
    "dashscope": {
        "label": "阿里云百炼 text-embedding-v4（推荐）", "model": "text-embedding-v4",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "batch_size": 10,
        "key_url": "https://bailian.console.aliyun.com/",
    },
    "siliconflow": {
        "label": "硅基流动 BAAI/bge-m3", "model": "BAAI/bge-m3",
        "base_url": "https://api.siliconflow.cn/v1", "batch_size": 32,
        "key_url": "https://cloud.siliconflow.cn/account/ak",
    },
    "openai": {
        "label": "OpenAI text-embedding-3-small（论文所用）", "model": "text-embedding-3-small",
        "base_url": "https://api.openai.com/v1", "batch_size": 64,
        "key_url": "https://platform.openai.com/api-keys",
    },
    "ollama": {
        "label": "本机 Ollama bge-m3（免费，需先安装 Ollama）", "model": "bge-m3",
        "base_url": "http://localhost:11434/v1", "batch_size": 16, "key_url": "",
    },
    "custom": {"label": "其他 OpenAI 兼容服务", "model": "", "base_url": "", "batch_size": 10, "key_url": ""},
}

SOURCE_INFO: Dict[str, Dict[str, Any]] = {
    "pexels": {"label": "Pexels（视频 + 图片）", "needs_key": True, "key_url": "https://www.pexels.com/api/"},
    "pixabay": {"label": "Pixabay（视频 + 图片）", "needs_key": True, "key_url": "https://pixabay.com/api/docs/"},
    "coverr": {"label": "Coverr（视频）", "needs_key": True, "key_url": "https://coverr.co/developers"},
    "nasa": {"label": "NASA 图像库（无需密钥）", "needs_key": False, "key_url": ""},
    "openverse": {"label": "Openverse 开放图片（无需密钥）", "needs_key": False, "key_url": ""},
    "commons": {"label": "Wikimedia Commons（无需密钥）", "needs_key": False, "key_url": ""},
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "planner_model": {"provider": "deepseek", "model": "deepseek-v4-flash", "api_key": "", "base_url": "https://api.deepseek.com",
                      "timeout_seconds": 60, "max_retries": 1},
    "judge_model": {"provider": "deepseek", "model": "deepseek-v4-flash", "api_key": "", "base_url": "https://api.deepseek.com",
                    "timeout_seconds": 60, "max_retries": 1},
    "sources": {"enabled": ["pexels", "pixabay", "nasa", "openverse", "commons"]},
    "judge": {"vision": False, "scoring": "auto"},
}


def mask(value: str) -> Dict[str, Any]:
    if not value:
        return {"configured": False, "hint": ""}
    hint = "*" * len(value) if len(value) <= 8 else "{0}…{1}".format(value[:3], value[-4:])
    return {"configured": True, "hint": hint}


def read_raw(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return json.loads(json.dumps(DEFAULT_CONFIG))
    return _load_toml(path)


def _preset_for(values: Dict[str, Any], presets: Dict[str, Dict[str, Any]]) -> str:
    for name, preset in presets.items():
        if name != "custom" and preset["model"] == values.get("model") and preset["base_url"].rstrip("/") == str(values.get("base_url", "")).rstrip("/"):
            return name
    return "custom"


def settings_view(path: Path) -> Dict[str, Any]:
    raw = read_raw(path)
    planner = raw.get("planner_model", {}) or {}
    judge_model = raw.get("judge_model", planner) or {}
    embedding = raw.get("embedding_model")
    judge = raw.get("judge", {}) or {}
    sources = raw.get("sources", {}) or {}
    same = all(str(planner.get(key, "")) == str(judge_model.get(key, "")) for key in ("provider", "model", "base_url", "api_key"))
    return {
        "planner": {
            "preset": _preset_for(planner, MODEL_PRESETS), "model": planner.get("model", ""),
            "base_url": planner.get("base_url", ""), "key": mask(str(planner.get("api_key", ""))),
        },
        "judge": {
            "same_as_planner": same, "preset": _preset_for(judge_model, MODEL_PRESETS),
            "model": judge_model.get("model", ""), "base_url": judge_model.get("base_url", ""),
            "key": mask(str(judge_model.get("api_key", ""))), "vision": bool(judge.get("vision", False)),
        },
        "embedding": {
            # New setups start with SSR switched on (it needs one more key); existing ones keep their choice.
            "enabled": bool(embedding) or not path.exists(), "preset": _preset_for(embedding or {}, EMBEDDING_PRESETS) if embedding else "dashscope",
            "model": (embedding or {}).get("model", EMBEDDING_PRESETS["dashscope"]["model"]),
            "base_url": (embedding or {}).get("base_url", EMBEDDING_PRESETS["dashscope"]["base_url"]),
            "key": mask(str((embedding or {}).get("api_key", ""))),
        },
        "scoring": {
            "mode": judge.get("scoring", "auto"),
            "independent": judge.get("independent", None),
            "video_frames": bool(judge.get("video_frames", True)),
        },
        "sources": {
            "enabled": list(sources.get("enabled", ["pexels", "pixabay"])),
            "keys": {name: mask(str((sources.get(name) or {}).get("api_key", ""))) for name in ("pexels", "pixabay", "coverr")},
        },
        "library": {"root": (raw.get("library") or {}).get("root", "")},
    }


def apply_form(path: Path, form: Dict[str, Any]) -> Dict[str, Any]:
    """Merge the settings form into config.toml; blank keys keep their stored values."""
    raw = read_raw(path)

    def model_section(name: str, values: Dict[str, Any], fallback: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        current = dict(raw.get(name) or fallback or {})
        preset = MODEL_PRESETS.get(values.get("preset") or "custom", MODEL_PRESETS["custom"])
        current["provider"] = preset["provider"]
        current["model"] = str(values.get("model") or preset["model"]).strip()
        current["base_url"] = str(values.get("base_url") or preset["base_url"]).strip()
        _apply_key(current, values)
        current.setdefault("timeout_seconds", 60)
        current.setdefault("max_retries", 1)
        return current

    planner = model_section("planner_model", form.get("planner") or {})
    raw["planner_model"] = planner
    judge_form = form.get("judge") or {}
    if judge_form.get("same_as_planner", True):
        judge_model = dict(planner)
        judge_model.pop("supports_vision", None)
    else:
        judge_model = model_section("judge_model", judge_form, planner)
    vision = bool(judge_form.get("vision", False))
    judge_model["supports_vision"] = vision
    judge_model["image_transport"] = "inline" if vision else str(judge_model.get("image_transport", "url"))
    raw["judge_model"] = judge_model

    embedding_form = form.get("embedding") or {}
    if embedding_form.get("enabled"):
        current = dict(raw.get("embedding_model") or {})
        preset = EMBEDDING_PRESETS.get(embedding_form.get("preset") or "custom", EMBEDDING_PRESETS["custom"])
        current["provider"] = "openai_compatible"
        current["model"] = str(embedding_form.get("model") or preset["model"]).strip()
        current["base_url"] = str(embedding_form.get("base_url") or preset["base_url"]).strip()
        current["batch_size"] = int(preset.get("batch_size", current.get("batch_size", 10)))
        _apply_key(current, embedding_form)
        raw["embedding_model"] = current
    else:
        raw.pop("embedding_model", None)

    judge = dict(raw.get("judge") or {})
    scoring = form.get("scoring") or {}
    judge["vision"] = vision
    mode = scoring.get("mode", "auto")
    if mode not in {"auto", "rubric", "ssr", "direct"}:
        raise ValueError("评分方式必须是 auto、rubric、ssr 或 direct。")
    judge["scoring"] = mode
    if scoring.get("independent") is None:
        judge.pop("independent", None)
    else:
        judge["independent"] = bool(scoring["independent"])
    judge["video_frames"] = bool(scoring.get("video_frames", True))
    raw["judge"] = judge

    sources_form = form.get("sources") or {}
    sources = dict(raw.get("sources") or {})
    enabled = [name for name in sources_form.get("enabled", sources.get("enabled", [])) if name in SOURCE_INFO]
    sources["enabled"] = enabled
    for name, values in (sources_form.get("keys") or {}).items():
        if name not in ("pexels", "pixabay", "coverr"):
            continue
        section = dict(sources.get(name) or {})
        _apply_key(section, values or {})
        sources[name] = section
    raw["sources"] = sources

    library = dict(raw.get("library") or {})
    library["root"] = str((form.get("library") or {}).get("root", library.get("root", ""))).strip()
    raw["library"] = library
    write_config(path, raw)
    return raw


def _apply_key(section: Dict[str, Any], values: Dict[str, Any]) -> None:
    if values.get("clear_key"):
        section["api_key"] = ""
        return
    key = str(values.get("api_key") or "").strip()
    if key:
        if any(char.isspace() for char in key):
            raise ValueError("API Key 不能包含空格或换行。")
        section["api_key"] = key
    section.setdefault("api_key", "")


def write_config(path: Path, data: Dict[str, Any]) -> None:
    content = "# ScriptMate 配置；包含 API Key，不要提交或分享此文件。\n\n" + dump_toml(data)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex[:8] + ".tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        if os.name != "nt":
            os.chmod(temporary, 0o600)
        Settings.from_file(str(temporary))  # never replace a working file with an invalid one
        if path.exists():
            shutil.copyfile(path, path.with_name(path.name + ".bak"))
            if os.name != "nt":
                os.chmod(path.with_name(path.name + ".bak"), 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(name: str) -> str:
    return name if _BARE_KEY.match(name) else json.dumps(name, ensure_ascii=False)


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value if item is not None) + "]"
    raise TypeError("Unsupported TOML value: {0!r}".format(type(value)))


def dump_toml(data: Dict[str, Any], prefix: str = "") -> str:
    lines: List[str] = []
    tables = []
    arrays = []
    for name, value in data.items():
        if value is None:
            continue
        if isinstance(value, dict):
            tables.append((name, value))
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            arrays.append((name, value))
        else:
            lines.append("{0} = {1}".format(_key(name), _value(value)))
    output = "\n".join(lines) + ("\n" if lines else "")
    for name, value in tables:
        header = prefix + _key(name)
        scalars = {key: item for key, item in value.items() if not isinstance(item, dict)
                   and not (isinstance(item, list) and item and all(isinstance(entry, dict) for entry in item))}
        nested = {key: item for key, item in value.items() if key not in scalars}
        output += "\n[{0}]\n".format(header) + dump_toml(scalars) + dump_toml(nested, header + ".")
    for name, items in arrays:
        header = prefix + _key(name)
        for item in items:
            output += "\n[[{0}]]\n".format(header) + dump_toml(item)
    return output


def readiness(path: Path) -> Dict[str, Any]:
    """What is configured, judged from the effective settings (file plus environment)."""
    try:
        settings = Settings.from_file(str(path)) if path.exists() else Settings()
    except Exception as exc:  # broken TOML or invalid values
        return {"config_error": type(exc).__name__, "ready": False}
    planner = settings.planner_model
    judge = settings.judge_model
    keyed = {"pexels": settings.sources.pexels.api_key, "pixabay": settings.sources.pixabay.api_key,
             "coverr": settings.sources.coverr.api_key}
    usable_sources = [name for name in settings.sources.enabled
                      if name in SOURCE_INFO and (not SOURCE_INFO[name]["needs_key"] or keyed.get(name))]
    try:
        mode = scoring_mode(settings)
        mode_error = ""
    except ValueError as exc:
        mode, mode_error = "", str(exc)
    embedding_ready = bool(settings.embedding_model and settings.embedding_model.configured()
                           and (settings.embedding_model.api_key or "localhost" in settings.embedding_model.base_url))
    status = {
        "config_exists": path.exists(),
        "planner_ready": bool(planner.api_key and planner.model and planner.base_url),
        "judge_ready": bool(judge.api_key and judge.model and judge.base_url),
        "embedding_ready": embedding_ready,
        "usable_sources": usable_sources,
        "scoring_mode": mode,
        "scoring_error": mode_error,
        "vision": settings.judge.vision and model_supports_image_input(judge),
        "ffmpeg": bool(shutil.which("ffmpeg")),
    }
    if (mode == "ssr" or settings.judge.scoring == "ssr") and not embedding_ready:
        status["scoring_error"] = "SSR 评分需要向量模型的 API Key（例如阿里云百炼）；不想配置的话，把评分方式改回“自动”即可"
    status["ready"] = bool(status["planner_ready"] and status["judge_ready"] and usable_sources and not status["scoring_error"])
    return status
