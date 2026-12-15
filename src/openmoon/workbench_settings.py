"""Validated workbench appearance and OpenAI-compatible connection settings."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .storage import atomic_write_json

COLORS = {
    "logo-bg": "#83edc5",
    "logo-mark": "#101725",
    "paper": "#101725",
    "sidebar": "#182332",
    "surface": "#203041",
    "hover": "#304454",
    "ink": "#e7f5f0",
    "muted": "#acc3c5",
    "line": "#45596b",
    "accent": "#83edc5",
    "accent-soft": "#284b49",
    "code": "#132635",
    "error": "#ffa8af",
    "aurora-1": "#21caa4",
    "aurora-2": "#5379ee",
    "aurora-3": "#bb63dc",
    "shadow-color": "#030914",
    "user-bg": "#243948",
    "assistant-bg": "#122532",
    "selection": "#447c80",
    "button-text": "#112820",
    "success": "#82e6b6",
    "warning": "#efc780",
}
RANGES = {
    "panel-opacity": (25, 100, 78),
    "surface-opacity": (25, 100, 86),
    "aurora-opacity": (0, 100, 42),
    "window-opacity": (40, 100, 100),
    "border-opacity": (0, 100, 55),
    "message-opacity": (0, 100, 66),
    "motion-speed": (50, 200, 100),
    "blur": (0, 40, 20),
    "gradient-angle": (0, 360, 135),
}


def default_appearance():
    return {
        "theme": "aurora",
        "colors": dict(COLORS),
        "gradients": [COLORS[f"aurora-{i}"] for i in range(1, 4)],
        **{key: value[2] for key, value in RANGES.items()},
    }


def validate_appearance(value, *, nested=False):
    if not isinstance(value, dict):
        raise ValueError("调色板格式错误")
    out = default_appearance()
    theme = value.get("theme", "aurora")
    if not isinstance(theme, str) or (
        theme not in ("aurora", "light", "dark")
        and not re.fullmatch(r"custom:[a-z0-9_-]{1,32}", theme)
    ):
        raise ValueError("主题不存在")
    out["theme"] = theme
    if not nested:
        allowed = {"aurora", "dark", "light"}
        hidden = value.get("hiddenThemes", [])
        values = value.get("builtins", {})
        if not isinstance(hidden, list) or not all(
            isinstance(t, str) and t in allowed for t in hidden
        ):
            raise ValueError("内置主题列表无效")
        if not isinstance(values, dict) or not set(values) <= allowed:
            raise ValueError("内置主题配置无效")
        out["hiddenThemes"] = sorted(set(hidden))
        out["builtins"] = {}
        for key, palette in values.items():
            if not isinstance(palette, dict):
                raise ValueError("配色无效")
            out["builtins"][key] = validate_appearance({**palette, "theme": key}, nested=True)
        custom = value.get("customThemes", [])
        if not isinstance(custom, list) or len(custom) > 50:
            raise ValueError("自定义主题数量无效")
        out["customThemes"] = []
        for item in custom:
            if not isinstance(item, dict) or not re.fullmatch(
                r"custom:[a-z0-9_-]{1,32}", str(item.get("id", ""))
            ):
                raise ValueError("自定义主题格式错误")
            name = str(item.get("name", "")).strip()
            if not name or len(name) > 40:
                raise ValueError("主题名称需为 1 至 40 个字符")
            preset = validate_appearance(
                {**item.get("appearance", {}), "theme": item["id"]}, nested=True
            )
            out["customThemes"].append({"id": item["id"], "name": name, "appearance": preset})
        ids = {item["id"] for item in out["customThemes"]}
        visible = (allowed - set(hidden)) | ids
        if not visible:
            raise ValueError("至少保留一个主题")
        if theme not in visible or len(ids) != len(custom):
            raise ValueError("选中主题无效或编号重复")
    palette = value.get("colors", {})
    if not isinstance(palette, dict):
        raise ValueError("调色板格式错误")

    def rgba(color):
        if not isinstance(color, str) or not re.fullmatch(
            r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", color
        ):
            raise ValueError("颜色必须是六位或八位 HEX")
        return color.lower()

    for key, color in palette.items():
        if key not in COLORS:
            raise ValueError("未知调色项")
        out["colors"][key] = rgba(color)
    for name, source in [("logo-bg", "accent"), ("logo-mark", "button-text")]:
        if name not in palette:
            out["colors"][name] = out["colors"][source]
    stops = value.get("gradients", [out["colors"][f"aurora-{i}"] for i in range(1, 4)])
    if not isinstance(stops, list) or len(stops) > 128:
        raise ValueError("渐变最多支持 128 色")
    out["gradients"] = [rgba(stop) for stop in stops]
    for key, (low, high, default) in RANGES.items():
        n = float(value.get(key, default))
        if not low <= n <= high:
            raise ValueError(f"{key} 超出范围")
        out[key] = n
    return out


def validate_endpoint(value):
    value = str(value).strip().rstrip("/")
    url = urlsplit(value)
    if (
        url.scheme not in ("https", "http")
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("请输入完整 API Base URL，例如 服务地址（含版本路径）")
    if url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("远程 API 必须使用 HTTPS；本机接口可使用 HTTP")
    return value


class WorkbenchPreferences:
    def __init__(self, path: Path | None):
        self.path = path
        self.data = {}
        if path and path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))

    def update(self, **values):
        data = {**self.data, **values}
        if self.path:
            atomic_write_json(self.path, data)
        self.data = data

    def apply_connection(self, config):
        for key in ("base_url", "api_key", "model", "temperature", "max_tokens"):
            if key in self.data.get("connection", {}):
                setattr(config, key, self.data["connection"][key])


def resolve_credentials(config, body):
    endpoint = validate_endpoint(body.get("base_url", config.base_url))
    key = str(body.get("api_key", "")).strip()
    if not key and body.get("clear_key") is not True:
        if endpoint != config.base_url.rstrip("/") and config.api_key:
            raise ValueError("更换 API 地址时请重新填写 Key，或明确选择无 Key")
        key = config.api_key
    if len(key) > 8192 or any(c in key for c in "\r\n"):
        raise ValueError("API Key 格式错误")
    return endpoint, key


def fetch_models(endpoint, key):
    try:
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            with client.stream(
                "GET",
                endpoint + "/models",
                headers={"Authorization": "Bearer " + key} if key else {},
            ) as response:
                if response.status_code != 200:
                    raise ValueError(f"模型列表请求失败（HTTP {response.status_code}）")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 4 * 1024 * 1024:
                        raise ValueError("模型列表响应过大")
        data = json.loads(raw)
        models = sorted(
            {
                str(row["id"])
                for row in data.get("data", [])
                if isinstance(row, dict)
                and isinstance(row.get("id"), str)
                and len(row["id"]) <= 200
            }
        )
        if not models:
            raise ValueError("接口没有返回模型，可手动输入模型 ID")
        return models[:5000]
    except httpx.TimeoutException:
        raise ValueError("拉取超时，请检查 API 地址和网络") from None
    except (httpx.HTTPError, json.JSONDecodeError, AttributeError):
        raise ValueError("无法读取模型列表，请检查兼容接口与网络") from None
