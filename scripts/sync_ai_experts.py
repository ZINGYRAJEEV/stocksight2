#!/usr/bin/env python3
"""Mirror Claude Code experts (.claude/) into GitHub Copilot format (.github/).

Source of truth: .claude/agents/*.md and .claude/skills/<name>/SKILL.md.
Generates:       .github/agents/<name>.agent.md and .github/skills/<name>/SKILL.md.

Edit the .claude/ files, then run:  python scripts/sync_ai_experts.py
Use --check in CI to fail when the mirrors are out of date.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_AGENTS = ROOT / ".claude" / "agents"
SRC_SKILLS = ROOT / ".claude" / "skills"
DST_AGENTS = ROOT / ".github" / "agents"
DST_SKILLS = ROOT / ".github" / "skills"
SKILLS = ("validate-strategy", "new-strategy")

TOOL_MAP = {"Read": "read", "Grep": "search", "Glob": "search", "Bash": "execute", "Write": "edit", "Edit": "edit"}
BANNER = "<!-- Generated from {src} by scripts/sync_ai_experts.py — edit the source, not this file. -->\n"


def _split(text: str) -> tuple[dict[str, str], str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError("missing frontmatter")
    meta = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta, m.group(2)


def _title(slug: str) -> str:
    return " ".join(w.capitalize() for w in slug.split("-"))


def _agent(path: Path) -> tuple[Path, str]:
    meta, body = _split(path.read_text(encoding="utf-8"))
    tools = []
    for t in (meta.get("tools") or "").split(","):
        mapped = TOOL_MAP.get(t.strip())
        if mapped and mapped not in tools:
            tools.append(mapped)
    desc = meta["description"].replace('"', "'")
    out = (
        "---\n"
        f"name: {_title(meta['name'])}\n"
        f'description: "{desc}"\n'
        f"tools: [{', '.join(tools)}]\n"
        "user-invocable: true\n"
        "---\n"
        + BANNER.format(src=path.relative_to(ROOT).as_posix())
        + body
    )
    return DST_AGENTS / f"{meta['name']}.agent.md", out


def _skill(name: str) -> tuple[Path, str]:
    src = SRC_SKILLS / name / "SKILL.md"
    text = src.read_text(encoding="utf-8")
    meta, body = _split(text)
    # Relative template paths must point at the single copy under .claude/.
    body = re.sub(r"`templates/", f"`.claude/skills/{name}/templates/", body)
    desc = meta["description"].replace('"', "'")
    out = (
        f"---\nname: {meta['name']}\ndescription: \"{desc}\"\n---\n"
        + BANNER.format(src=src.relative_to(ROOT).as_posix())
        + body
    )
    return DST_SKILLS / name / "SKILL.md", out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="exit 1 if any mirror is missing or stale")
    args = ap.parse_args()

    targets = [_agent(p) for p in sorted(SRC_AGENTS.glob("*.md"))] + [_skill(n) for n in SKILLS]
    stale = []
    for dst, content in targets:
        current = dst.read_text(encoding="utf-8") if dst.exists() else None
        if current == content:
            continue
        stale.append(dst.relative_to(ROOT).as_posix())
        if not args.check:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8", newline="\n")
    verb = "out of date" if args.check else "written"
    print(f"{len(stale)} file(s) {verb}" + (":\n  " + "\n  ".join(stale) if stale else ""))
    return 1 if (args.check and stale) else 0


if __name__ == "__main__":
    sys.exit(main())
