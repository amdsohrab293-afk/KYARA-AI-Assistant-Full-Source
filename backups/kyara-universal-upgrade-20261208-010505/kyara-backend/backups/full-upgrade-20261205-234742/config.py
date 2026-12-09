from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"


def _load_env(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


_load_env(ENV_FILE)


def _str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _int_tuple(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    items: list[int] = []
    for chunk in value.replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            items.append(int(chunk))
        except ValueError:
            continue
    return tuple(items)


@dataclass(frozen=True)
class Settings:
    opencode_bin: str
    model: str
    agent: str
    workdir: Path
    timeout: int
    auto_approve: bool
    archived: bool
    host: str
    port: int
    max_chars: int
    retries: int
    fallback_models: tuple[str, ...]
    log_path: Path
    max_concurrency: int
    tts_enabled: bool
    tts_voice: str
    tts_rate: int
    pc_skill: Path
    telegram_token: str
    telegram_enabled: bool
    telegram_allowed: tuple[int, ...]
    telegram_api: str
    telegram_poll: int
    telegram_chunk: int
    telegram_speak: bool
    backend_url: str
    tts_engine: str
    tts_chunk_chars: int
    tts_chunk_timeout: float
    tts_total_timeout: float
    fastpath_enabled: bool
    autoroute_enabled: bool
    timing_enabled: bool
    stream_tools: bool
    pocket_voice: str
    pocket_sample: str
    pocket_language: str
    cloud_skill: Path
    rclone_bin: str
    rclone_config: str
    pair_timeout: int
    pair_port: int
    nvidia_enabled: bool
    nvidia_base_url: str
    nvidia_key_1: str
    nvidia_key_2: str
    nvidia_key_3: str
    nvidia_key_4: str
    nvidia_model_1: str
    nvidia_model_2: str
    nvidia_model_3: str
    nvidia_model_4: str
    nvidia_rpm: int
    nvidia_window: float
    nvidia_cooldown: float
    nvidia_timeout: float
    nvidia_timeouts: tuple[float, ...]
    nvidia_cooldowns: tuple[float, ...]
    nvidia_queue_timeout: float
    nvidia_max_attempts: int
    tools_enabled: bool
    tools_allow_side_effects: bool
    tools_auto_approve: bool
    tools_max_rounds: int
    tools_approval_timeout: float
    research_max_searches: int
    research_max_pages: int
    research_rounds: int
    research_page_timeout: float
    research_page_chars: int
    research_dir: Path


def load_settings() -> Settings:
    return Settings(
        opencode_bin=_str("OPENCODE_BIN", "opencode"),
        model=_str("KYARA_MODEL", "opencode/hy4-flash-free"),
        agent=_str("KYARA_AGENT", "kyara"),
        workdir=Path(_str("KYARA_WORKDIR", str(BASE_DIR))).expanduser().resolve(),
        timeout=_int("KYARA_TIMEOUT", 120),
        auto_approve=_bool("KYARA_AUTO_APPROVE", True),
        archived=_bool("KYARA_ARCHIVED", False),
        host=_str("HOST", "127.0.0.1"),
        port=_int("PORT", 8787),
        max_chars=_int("KYARA_MAX_CHARS", 0),
        retries=_int("KYARA_RETRIES", 2),
        fallback_models=tuple(
            item.strip()
            for item in _str(
                "KYARA_FALLBACK_MODELS",
                "opencode/hy4-flash-free,opencode/deepseek-v4.1-flash-free,"
                "opencode/mimo-v2.6-flash-free,opencode/longcat-2.5-free",
            ).split(",")
            if item.strip()
        ),
        log_path=Path(_str("KYARA_LOG", str(BASE_DIR / "logs" / "opencode.log"))).expanduser(),
        max_concurrency=_int("KYARA_MAX_CONCURRENCY", 4),
        tts_enabled=_bool("KYARA_TTS_ENABLED", False),
        tts_voice=_str("KYARA_TTS_VOICE", ""),
        tts_rate=_int("KYARA_TTS_RATE", 0),
        pc_skill=Path(
            _str(
                "KYARA_PC_SKILL",
                str(BASE_DIR / ".opencode" / "skills" / "pc-control" / "scripts" / "pc.py"),
            )
        ).expanduser().resolve(),
        telegram_token=_str("TELEGRAM_BOT_TOKEN", ""),
        telegram_enabled=_bool("KYARA_TELEGRAM_ENABLED", True),
        telegram_allowed=_int_tuple("KYARA_TELEGRAM_ALLOWED", ()),
        telegram_api=_str("KYARA_TELEGRAM_API", "https://api.telegram.org"),
        telegram_poll=_int("KYARA_TELEGRAM_POLL", 25),
        telegram_chunk=_int("KYARA_TELEGRAM_CHUNK", 4000),
        telegram_speak=_bool("KYARA_TELEGRAM_SPEAK", False),
        backend_url=_str("KYARA_BACKEND_URL", f"http://127.0.0.1:{_int('PORT', 8787)}"),
        tts_engine=_str("KYARA_TTS_ENGINE", "sapi"),
        tts_chunk_chars=_int("KYARA_TTS_CHUNK_CHARS", 160),
        tts_chunk_timeout=_float("KYARA_TTS_CHUNK_TIMEOUT", 20.0),
        tts_total_timeout=_float("KYARA_TTS_TOTAL_TIMEOUT", 45.0),
        fastpath_enabled=_bool("KYARA_FASTPATH_ENABLED", True),
        autoroute_enabled=_bool("KYARA_AUTOROUTE_ENABLED", True),
        timing_enabled=_bool("KYARA_TIMING_ENABLED", True),
        stream_tools=_bool("KYARA_STREAM_TOOLS", True),
        pocket_voice=_str("KYARA_POCKET_VOICE", "kyara-realvoice"),
        pocket_sample=_str("KYARA_POCKET_SAMPLE", ""),
        pocket_language=_str("KYARA_POCKET_LANGUAGE", "hinglish"),
        cloud_skill=Path(
            _str(
                "KYARA_CLOUD_SKILL",
                str(BASE_DIR / ".opencode" / "skills" / "cloud-drive" / "scripts" / "cloud.py"),
            )
        ).expanduser().resolve(),
        rclone_bin=_str("KYARA_RCLONE_BIN", ""),
        rclone_config=_str("KYARA_RCLONE_CONFIG", ""),
        pair_timeout=_int("KYARA_PAIR_TIMEOUT", 300),
        pair_port=_int("KYARA_PAIR_PORT", 53682),
        nvidia_enabled=_bool("KYARA_NVIDIA_ENABLED", False),
        nvidia_base_url=_str("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"),
        nvidia_key_1=_str("NVIDIA_API_KEY_1", ""),
        nvidia_key_2=_str("NVIDIA_API_KEY_2", ""),
        nvidia_key_3=_str("NVIDIA_API_KEY_3", ""),
        nvidia_key_4=_str("NVIDIA_API_KEY_4", ""),
        nvidia_model_1=_str("KYARA_NVIDIA_MODEL_1", "nvidia/nemotron-3-ultra-550b-a55b"),
        nvidia_model_2=_str("KYARA_NVIDIA_MODEL_2", "minimaxai/minimax-m3.1-flash"),
        nvidia_model_3=_str("KYARA_NVIDIA_MODEL_3", "z-ai/glm-5.3-flash"),
        nvidia_model_4=_str("KYARA_NVIDIA_MODEL_4", "moonshotai/kimi-k3.1-pro"),
        nvidia_rpm=_int("KYARA_NVIDIA_RPM", 38),
        nvidia_window=float(_int("KYARA_NVIDIA_WINDOW", 60)),
        nvidia_cooldown=float(_int("KYARA_NVIDIA_COOLDOWN", 30)),
        nvidia_timeout=float(_int("KYARA_NVIDIA_TIMEOUT", 30)),
        nvidia_timeouts=tuple(
            float(_int(f"KYARA_NVIDIA_TIMEOUT_{index}", _int("KYARA_NVIDIA_TIMEOUT", 30)))
            for index in (1, 2, 3, 4)
        ),
        nvidia_cooldowns=tuple(
            float(_int(f"KYARA_NVIDIA_COOLDOWN_{index}", _int("KYARA_NVIDIA_COOLDOWN", 30)))
            for index in (1, 2, 3, 4)
        ),
        nvidia_queue_timeout=float(_int("KYARA_NVIDIA_QUEUE_TIMEOUT", 45)),
        nvidia_max_attempts=_int("KYARA_NVIDIA_MAX_ATTEMPTS", 8),
        tools_enabled=_bool("KYARA_TOOLS_ENABLED", True),
        tools_allow_side_effects=_bool("KYARA_TOOLS_ALLOW_SIDE_EFFECTS", True),
        tools_auto_approve=_bool("KYARA_TOOLS_AUTO_APPROVE", True),
        tools_max_rounds=_int("KYARA_TOOLS_MAX_ROUNDS", 10),
        tools_approval_timeout=_float("KYARA_TOOLS_APPROVAL_TIMEOUT", 900.0),
        research_max_searches=_int("KYARA_RESEARCH_MAX_SEARCHES", 8),
        research_max_pages=_int("KYARA_RESEARCH_MAX_PAGES", 10),
        research_rounds=_int("KYARA_RESEARCH_ROUNDS", 2),
        research_page_timeout=_float("KYARA_RESEARCH_PAGE_TIMEOUT", 20.0),
        research_page_chars=_int("KYARA_RESEARCH_PAGE_CHARS", 12000),
        research_dir=Path(_str("KYARA_RESEARCH_DIR", str(Path(__file__).parent / "research_reports"))),
    )


settings = load_settings()
