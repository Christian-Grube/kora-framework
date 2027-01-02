"""Skills: folders with a SKILL.md (YAML front matter + instruction)."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import yaml

PROFILES = {"read": {"read"}, "draft": {"read", "draft"}, "act": {"read", "draft", "act"}}
RANK = {"read": 0, "draft": 1, "act": 2}


@dataclass
class Skill:
    name: str
    description: str
    instruction: str
    not_for: str = ""                                         # what this skill does NOT do; helps the orchestrator choose
    model: str = "sonnet"
    permission: str = "read"
    gateway_commands: list = field(default_factory=list)     # ["warehouse.stock.list", ...]
    knowledge: list = field(default_factory=list)
    precheck: str | None = None                              # gateway command returning a count
    activity: str = ""
    keywords: list = field(default_factory=list)              # used by the offline engine only
    path: Path | None = None
    version: int | None = None                                # set for a skill released in the skill library
    delegate: list = field(default_factory=list)              # 1.27: skills its worker may hand parts of the task to
    owner: str = ""                                           # 1.31: the person or team who answers for the skill
    draft_language: str = ""                                  # 1.33: drafts for outside: "recipient" or a language code
    companies: list = field(default_factory=list)             # 1.34: only people whose scope.company is listed; empty: all
    local_only: bool = False                                  # 1.35: its data reaches no model that is not local: true
    report: bool = False                                      # 1.42: its worker may show the result as a report page

    def allows(self, level: str) -> bool:
        return level in PROFILES.get(self.permission, set())


def parse(path: Path) -> Skill:
    return parse_text(path.read_text(), f"skill {path.parent.name} (SKILL.md)", path)


def parse_text(text: str, where: str, path: Path | None = None) -> Skill:
    if not text.startswith("---"):
        raise ValueError(f"{path or where}: SKILL.md must start with YAML front matter")
    from . import schema
    try:
        _, head, body = text.split("---", 2)
        meta = yaml.safe_load(head)
    except (ValueError, yaml.YAMLError):
        raise ValueError(f"{where}: the front matter between the two --- lines is not valid YAML") from None
    meta = schema.known(where, meta, schema.SKILL, required=("name",))
    cmds = []
    for gw, names in schema.items(f"{where}: gateways", meta.get("gateways"), "gateways").items():
        if not isinstance(names, list):
            raise ValueError(f"{where}: gateways.{gw} must be a list of commands")
        cmds += [f"{gw}.{n}" for n in names]
    for k in ("knowledge", "keywords", "delegate", "companies"):
        if meta.get(k) is not None and not isinstance(meta[k], list):
            raise ValueError(f"{where}: {k} must be a list")
    for k in ("name", "description", "not_for", "model", "permission", "precheck", "activity", "owner", "draft_language"):
        if meta.get(k) is not None and not isinstance(meta[k], str):
            raise ValueError(f"{where}: {k} must be text")
    for k in ("local_only", "report"):
        if meta.get(k) is not None and not isinstance(meta[k], bool):
            raise ValueError(f"{where}: {k} must be true or false")
    if meta.get("draft_language"):
        from .language import code
        if meta["draft_language"].strip() != "recipient" and not code(meta["draft_language"]):
            raise ValueError(f"{where}: draft_language is recipient or a language code such as de")
    return Skill(
        name=meta["name"], description=meta.get("description") or "", instruction=body.strip(), not_for=meta.get("not_for") or "",
        model=meta.get("model") or "sonnet", permission=meta.get("permission") or "read",
        gateway_commands=cmds, knowledge=meta.get("knowledge", []) or [], precheck=meta.get("precheck"),
        activity=meta.get("activity") or "", keywords=meta.get("keywords", []) or [], path=path,
        delegate=[str(x) for x in (meta.get("delegate") or [])], owner=(meta.get("owner") or "").strip(),
        draft_language=(meta.get("draft_language") or "").strip(),
        companies=[str(x).strip() for x in (meta.get("companies") or []) if str(x).strip()],
        local_only=meta.get("local_only") is True, report=meta.get("report") is True,
    )


MAX_DELEGATE = 10


def delegate_problems(skill: Skill, skills: dict) -> list[str]:
    """What is wrong with the skills a skill may hand work to (1.27). A delegated worker never has a wider
    profile than the one that hands the work over: a read skill cannot reach a draft skill through another one."""
    out = []
    if len(skill.delegate) > MAX_DELEGATE:
        out.append(f"skill {skill.name}: delegate lists more than {MAX_DELEGATE} skills")
    for n in skill.delegate:
        other = skills.get(n)
        if other is None:
            out.append(f"skill {skill.name}: delegate names the skill {n!r}, which does not exist")
        elif RANK.get(other.permission, 9) > RANK.get(skill.permission, -1):
            out.append(f"skill {skill.name}: may not delegate to {n}: its permission {other.permission} is wider than {skill.permission}")
    return out


def load_all(skills_dir: Path) -> dict[str, Skill]:
    out = {}
    for p in sorted(skills_dir.glob("*/SKILL.md")):
        s = parse(p)
        if s.permission not in PROFILES:
            raise ValueError(f"{p}: unknown permission profile {s.permission!r}")
        out[s.name] = s
    return out
