"""Settings + environment variables for Travel-Planner."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from travel_planner.identity_gate import parse_login_allowlist

# Environment variable holding the tailnet identity allowlist (comma-separated).
ALLOWED_TAILSCALE_LOGINS_ENV: Final[str] = "TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS"

_CHINA_KEYWORDS = frozenset(
    [
        "china",
        "中国",
        "beijing",
        "shanghai",
        "shenzhen",
        "guangzhou",
        "chengdu",
        "xi'an",
        "xian",
        "guilin",
        "zhangjiajie",
        "yunnan",
        "qinghai",
        "gansu",
        "青海",
        "甘肃",
        "西宁",
        "兰州",
        "敦煌",
        "张掖",
        "西藏",
        "新疆",
        "四川",
        "云南",
        "丽江",
        "香格里拉",
        "稻城",
        "格尔木",
        "冷湖",
        "茫崖",
        "翡翠湖",
        "门源",
        "祁连",
        "青海湖",
        "茶卡",
        # Pinyin / English equivalents for the places listed above in Chinese,
        # so an English-typed Qinghai-Gansu loop ("Zhangye", "Dunhuang", ...)
        # still resolves to Amap.
        "xining",
        "lanzhou",
        "dunhuang",
        "zhangye",
        "tibet",
        "xinjiang",
        "sichuan",
        "lijiang",
        "shangri-la",
        "shangrila",
        "daocheng",
        "golmud",
        "menyuan",
        "qilian",
        "chaka",
        "emerald lake",
        "qinghai lake",
    ]
)


def detect_map_provider(destination: str, timezone: str = "UTC") -> Literal["google", "amap"]:
    """Suggest 'amap' for China trips, 'google' for everything else."""
    if timezone == "Asia/Shanghai":
        return "amap"
    dest_lower = destination.lower()
    for kw in _CHINA_KEYWORDS:
        if kw.lower() in dest_lower:
            return "amap"
    return "google"


class Settings(BaseSettings):
    """Process-level settings loaded from .env / shell."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Maps + places (Google)
    GOOGLE_MAPS_API_KEY: str = ""

    # 百度全景静态图 — domestic street-level panorama previews
    BAIDU_MAPS_AK: str = ""

    # 高德地图 (Amap) — optional alternative for China trips
    AMAP_JS_KEY: str = ""
    AMAP_SERVICE_KEY: str = ""

    # LLM polish (optional)
    ANTHROPIC_API_KEY: str = ""
    TYPESAFE_API_KEY: str = ""

    # Travel APIs (optional, used only for price refresh workflows)
    DUFFEL_API_KEY_LIVE: str = ""
    LITEAPI_API_KEY: str = ""
    SERPAPI_API_KEY: str = ""
    RAPIDAPI_KEY: str = ""

    # Apify actors (optional, used for Xiaohongshu/RedNote research imports)
    APIFY_TOKEN: str = ""

    # Server
    TRAVEL_PLANNER_HOST: str = "127.0.0.1"
    TRAVEL_PLANNER_PORT: int = 8787
    # Comma-separated Tailscale logins allowed through the tailnet identity gate.
    # Empty (the default) disables the gate. Set it per process (or pass
    # `serve --allowed-tailscale-login`), not in a shared .env, or a plain
    # loopback instance will start rejecting header-less local requests.
    TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS: str = ""

    @property
    def allowed_tailscale_logins(self) -> frozenset[str]:
        """Return the normalized tailnet identity allowlist.

        Returns:
            frozenset[str]: Lower-cased, whitespace-trimmed logins; empty when
            the gate is disabled.
        """
        return parse_login_allowlist(self.TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS)

    @property
    def has_maps_key(self) -> bool:
        return bool(self.GOOGLE_MAPS_API_KEY)

    @property
    def has_baidu_panorama_key(self) -> bool:
        return bool(self.BAIDU_MAPS_AK)

    @property
    def has_amap_key(self) -> bool:
        return bool(self.AMAP_JS_KEY) and bool(self.AMAP_SERVICE_KEY)

    @property
    def has_llm_key(self) -> bool:
        return bool(self.ANTHROPIC_API_KEY)


PLANS_ROOT = Path("plans")
SNAPSHOTS_DIR = PLANS_ROOT / "snapshots"
ACTIVE_SYMLINK = PLANS_ROOT / "active"
CURRENT_FILE = PLANS_ROOT / "current.yaml"
OUTPUT_DIR = PLANS_ROOT / "output"
CACHE_DIR = PLANS_ROOT / "cache"


def active_snapshot_dir() -> Path:
    """Return the directory holding the currently-active trip data.

    Resolution order:
      1. ``plans/current.yaml`` → ``snapshot: <name>`` → ``plans/snapshots/<name>/``
      2. ``plans/active/`` if it exists (legacy / direct-edit mode)
      3. raise FileNotFoundError if nothing is set up yet
    """
    import yaml

    if CURRENT_FILE.exists():
        data = yaml.safe_load(CURRENT_FILE.read_text())
        snap = (data or {}).get("snapshot") if isinstance(data, dict) else None
        if isinstance(snap, str) and snap:
            d = SNAPSHOTS_DIR / snap
            if d.exists():
                return d
    if ACTIVE_SYMLINK.exists():
        return ACTIVE_SYMLINK
    raise FileNotFoundError(
        "No active trip configured. Run `travel-planner init` or "
        "`travel-planner snapshot load <name>`."
    )
