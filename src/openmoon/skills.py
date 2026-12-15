"""Skills —— OpenMoon可自行阅读的操作指南。

技能是一个 Markdown 文件，教她「某件事怎么做」。角色卡（hero）机制已废弃，
她是谁不由卡片决定——她就是OpenMoon本人。skills/ 只教她「某件事怎么做」。

技能不注入 system prompt（那会让上下文爆炸），而是：
1. 启动时只把**技能清单**（名称 + 一句话说明）注入 prompt
2. 她判断需要用某个技能时，自己用 read_file 读那个文件
3. 读完照着做

这样技能可以无限增加，成本恒定。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

TITLE_RE = re.compile(r"^#\s*技能[：:]\s*(.+)$", re.MULTILINE)
H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _frontmatter(text: str) -> dict[str, str]:
    """把开头的 YAML frontmatter 粗略读成 {key: value}。

    只认「key: value」这种单行，外加 ``>-`` / ``|`` 这种折叠块（缩进的后续行
    拼成一句话）。技能卡里不会有更复杂的结构，够用就行。
    """
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    out: dict[str, str] = {}
    key: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if key is not None:
            out[key] = " ".join(buf).strip().strip("\"'")

    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indented = line[:1] in (" ", "\t")
        if not indented and ":" in line:
            flush()
            raw_key, _, raw_value = line.partition(":")
            key = raw_key.strip().lower()
            value = raw_value.strip()
            buf = [] if value in (">-", ">", "|", "|-") else [value]
        elif key is not None:
            buf.append(stripped)
    flush()
    return out


@dataclass
class Skill:
    """A parsed skill card."""

    slug: str  # 文件名，用于定位
    name: str  # 显示名
    summary: str = ""  # 一句话说明
    path: Path | None = None
    triggers: list[str] = field(default_factory=list)
    size: int = 0

    def to_prompt_line(self) -> str:
        """一行一个技能：slug + 关键词。正文按需 read_file，不在 prompt 里占地方。

        v2：路径统一走 skills 目录前缀，不再逐个写绝对路径；
            说明砍成 3-4 个关键词，长描述留给技能正文自己。
        """
        kws = self.keywords
        return f"- {self.slug}: {kws}\n" if kws else f"- {self.slug}\n"

    @property
    def keywords(self) -> str:
        """从 summary 里抠 3-4 个短关键词，压到 40 字符以内。"""
        if not self.summary:
            return ""
        raw = re.split(r"[/、,，:：;；|]| or | - ", self.summary)
        picked: list[str] = []
        for piece in raw:
            piece = piece.strip().strip("`*")
            if not piece or len(piece) > 14:
                continue
            if piece in picked:
                continue
            picked.append(piece)
            if len(picked) >= 4:
                break
        if not picked:
            return self.summary[:40]
        out = "/".join(picked)
        return out[:48]


class SkillLibrary:
    """Loads skill cards from the skills/ directory."""

    def __init__(self, directory: Path):
        self.directory = directory
        self._skills: dict[str, Skill] = {}
        self.errors: list[str] = []

    def load(self) -> "SkillLibrary":
        self._skills.clear()
        self.errors.clear()
        if not self.directory.is_dir():
            return self

        for path in sorted(self.directory.iterdir()):
            if path.is_dir():
                card = path / "SKILL.md"
                if not card.is_file():
                    continue
                try:
                    skill = self._parse(card, slug=path.name)
                except OSError as exc:
                    self.errors.append(f"{path.name}/SKILL.md: {exc}")
                    continue
                if skill:
                    self._skills[skill.slug] = skill
                continue
            if not path.is_file():
                continue
            if path.suffix.lower() not in (".md", ".markdown"):
                continue
            if path.name.startswith((".", "_")):
                continue
            try:
                skill = self._parse(path)
            except OSError as exc:
                self.errors.append(f"{path.name}: {exc}")
                continue
            if skill:
                self._skills[skill.slug] = skill
        return self

    def _parse(self, path: Path, slug: str | None = None) -> Skill | None:
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            self.errors.append(f"{path.name}: 内容为空，已跳过")
            return None

        meta = _frontmatter(text)

        name = meta.get("name", "")
        if not name:
            match = TITLE_RE.search(text)
            if match:
                name = match.group(1).strip()
            else:
                match = H1_RE.search(text)
                if match:
                    name = match.group(1).strip()
        if not name:
            name = path.stem

        summary = meta.get("description", "")
        if not summary:
            summary = self._extract_summary(FRONTMATTER_RE.sub("", text, count=1))

        return Skill(
            slug=slug or path.stem,
            name=name,
            summary=summary[:140],
            path=path,
            size=len(text),
        )

    @staticmethod
    def _extract_summary(text: str) -> str:
        """Pick a one-line description out of the skill body."""
        body = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
        lines = body.splitlines()

        capture = False
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                if any(k in stripped for k in ("这是什么", "用途", "什么时候", "触发")):
                    capture = True
                continue
            if capture:
                clean = re.sub(r"^[-*\d.、\s]+", "", stripped)
                if len(clean) > 4:
                    return clean[:80]
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and len(stripped) > 4:
                return stripped[:80]
        return ""

    def __len__(self) -> int:
        return len(self._skills)

    def all(self) -> list[Skill]:
        return [self._skills[k] for k in sorted(self._skills)]

    def get(self, key: str) -> Skill | None:
        if key in self._skills:
            return self._skills[key]
        lowered = key.lower()
        for skill in self._skills.values():
            if skill.name.lower() == lowered or skill.slug.lower() == lowered:
                return skill
        return None

    def names(self) -> list[str]:
        return [s.slug for s in self.all()]

    def render_for_prompt(self) -> str:
        """Build the skill-catalogue section injected into the system prompt.

        Only names and summaries go in — the bodies are read on demand, so the
        prompt cost stays flat no matter how many skills exist.
        """
        if not self._skills:
            return ""
        lines = [
            "\n# 技能库（可自己查阅）\n",
            "每条是 `slug: 关键词`。要用的技能先 read_file 读正文，别凭猜。\n",
            f"路径：`{self.directory}/<slug>/SKILL.md` 或 `{self.directory}/<slug>.md`\n\n",
        ]
        for skill in self.all():
            lines.append(skill.to_prompt_line())
        lines.append("\n以 _ 开头的是模板，不是可用技能。\n")
        return "".join(lines)


def _default_skills_dir() -> Path:
    import sys

    if getattr(sys, "frozen", False):
        candidate = Path(sys.executable).resolve().parent / "skills"
    elif os.environ.get("OPENMOON_HOME"):
        candidate = Path(os.environ["OPENMOON_HOME"]).expanduser().resolve() / "skills"
    else:
        repo_root = Path(__file__).resolve().parents[2]
        if (repo_root / "pyproject.toml").is_file() or (repo_root / "skills").is_dir():
            candidate = repo_root / "skills"
        else:
            from .config import PROJECT_ROOT

            candidate = PROJECT_ROOT / "skills"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        from .config import PROJECT_ROOT

        fallback = PROJECT_ROOT / "skills"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def skills_dir(config=None) -> Path:
    explicit = getattr(config, "skills_dir", None) if config else None
    if explicit:
        path = Path(explicit).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    env_dir = os.environ.get("OPENMOON_SKILLS_DIR", "").strip()
    if env_dir:
        path = Path(env_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    return _default_skills_dir()


def load_skills(config=None) -> SkillLibrary:
    return SkillLibrary(skills_dir(config)).load()
