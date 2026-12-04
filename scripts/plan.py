"""Minimal parser for plan files (see templates/plan.md). Stdlib only."""
import re
from dataclasses import dataclass, field


@dataclass
class Plan:
    meta: dict = field(default_factory=dict)
    sections: dict = field(default_factory=dict)

    @property
    def max_lines(self) -> int:
        try:
            return int(self.meta.get("max_lines", 300))
        except ValueError:
            return 300

    @property
    def test_command(self) -> str:
        for line in self.sections.get("test command", "").splitlines():
            line = line.strip().strip("`")
            if line and not line.startswith("```"):
                return line
        return ""

    @property
    def files_to_change(self) -> list:
        paths = []
        for line in self.sections.get("files to change", "").splitlines():
            m = re.match(r"\s*[-*]\s+`?([^\s`]+)`?", line)
            if m:
                paths.append(m.group(1))
        return paths


def parse_plan(text: str) -> Plan:
    plan = Plan()
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            for line in parts[1].splitlines():
                line = line.split("#", 1)[0].strip()
                if ":" in line:
                    key, value = line.split(":", 1)
                    plan.meta[key.strip()] = value.strip()
            body = parts[2]

    current = None
    buf = []
    for line in body.splitlines():
        m = re.match(r"##\s+(.*?)\s*$", line)
        if m:
            if current is not None:
                plan.sections[current] = "\n".join(buf).strip()
            current = m.group(1).lower()
            current = re.sub(r"\s*\(.*\)$", "", current)
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        plan.sections[current] = "\n".join(buf).strip()
    return plan


def set_meta(text: str, key: str, value: str) -> str:
    """Set a frontmatter key, preserving any trailing comment on the old line."""
    if not text.startswith("---"):
        return f"---\n{key}: {value}\n---\n{text}"
    head, rest = text.split("---", 2)[1], text.split("---", 2)[2]
    lines = head.split("\n")
    for i, line in enumerate(lines):
        if re.match(rf"\s*{re.escape(key)}\s*:", line):
            comment = ""
            if "#" in line:
                comment = "  #" + line.split("#", 1)[1]
            lines[i] = f"{key}: {value}{comment}"
            break
    else:
        idx = len(lines)
        while idx > 0 and not lines[idx - 1].strip():
            idx -= 1
        lines.insert(idx, f"{key}: {value}")
    return "---" + "\n".join(lines) + "---" + rest
