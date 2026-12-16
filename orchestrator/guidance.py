"""Inline kit skills and rules into prompts when they are not installed in the repo."""
import os
import re

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDANCE_LIMIT = 12_000

ROLE_DOCS = {
    "planner": ["skills/task-breakdown/SKILL.md"],
    "coder": ["skills/implement-task/SKILL.md"],
    "verifier": ["skills/qa-review/SKILL.md", "skills/testing-standards/SKILL.md"],
}
RULES = ["rules/core.mdc", "rules/pr-workflow.mdc"]
COMMIT_AS_USER = [
    "rules/commit-as-user.mdc",
    "rules/commit-as-user.md",
    "skills/commit-as-user/SKILL.md",
]


def trim_doc(text):
    """Drop YAML frontmatter and collapse blank lines. Keep the procedure itself."""
    text = (text or "").replace("\r\n", "\n")
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            text = text[end + 5:]
    lines = [line.rstrip() for line in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def inline_guidance(role, kit_dir=None, limit=GUIDANCE_LIMIT):
    """Return trimmed kit text for ``role``, capped at ``limit`` characters.

    ``commit-as-user`` is included only when that file exists in the kit.
    Missing skill or rule files are skipped. An empty string means there is
    nothing to inline.
    """
    kit_dir = kit_dir or KIT
    rels = list(ROLE_DOCS.get(role, [])) + list(RULES)
    for rel in COMMIT_AS_USER:
        if os.path.isfile(os.path.join(kit_dir, rel)):
            rels.append(rel)
            break
    chunks = []
    for rel in rels:
        path = os.path.join(kit_dir, rel)
        if not os.path.isfile(path):
            continue
        with open(path) as fh:
            body = trim_doc(fh.read())
        if body:
            chunks.append(f"### {rel}\n{body}")
    blob = "\n\n".join(chunks)
    if len(blob) <= limit:
        return blob
    return blob[:limit].rstrip() + "\n[kit guidance truncated]\n"
