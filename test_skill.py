#!/usr/bin/env python3
"""
openclaw-skill-tester
---------------------
Test and validate OpenClaw skills locally before publishing to ClawHub.

Checks triggers, environment variable requirements, binary dependencies,
script executability, SKILL.md completeness, and directory structure —
without needing a live agent or installing the skill.

Zero dependencies. Pure Python standard library.

Usage:
  # Run all checks on a skill directory:
  python3 test_skill.py --path ./my-skill

  # Simulate whether a user message would trigger the skill:
  python3 test_skill.py --path ./my-skill --trigger "summarise my emails from today"

  # Check what env vars and binaries are missing on this machine:
  python3 test_skill.py --path ./my-skill --check-env

  # Dry-run all scripts in the scripts/ directory:
  python3 test_skill.py --path ./my-skill --run-scripts

  # Output a JSON report (for CI):
  python3 test_skill.py --path ./my-skill --json

  # Strict mode — exit code 1 if any FAIL findings:
  python3 test_skill.py --path ./my-skill --strict
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

class Status(str, Enum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    INFO = "INFO"
    SKIP = "SKIP"

STATUS_COLOURS = {
    Status.PASS: "\033[92m",
    Status.WARN: "\033[93m",
    Status.FAIL: "\033[91m",
    Status.INFO: "\033[96m",
    Status.SKIP: "\033[90m",
}
RESET = "\033[0m"
BOLD  = "\033[1m"

STATUS_ICON = {
    Status.PASS: "✅",
    Status.WARN: "⚠️ ",
    Status.FAIL: "❌",
    Status.INFO: "ℹ️ ",
    Status.SKIP: "⏭️ ",
}


@dataclass
class Result:
    status: Status
    category: str
    message: str
    detail: str = ""
    fix: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status.value,
            "category": self.category,
            "message": self.message,
            "detail": self.detail,
            "fix": self.fix,
        }


# ---------------------------------------------------------------------------
# SKILL.md parser
# ---------------------------------------------------------------------------

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)", re.DOTALL)


def parse_skill_md(path: Path) -> tuple[dict, str]:
    """
    Parse a SKILL.md file.
    Returns (frontmatter_dict, body_markdown).
    """
    content = path.read_text(encoding="utf-8", errors="replace")
    m = FRONTMATTER_RE.match(content)
    if not m:
        return {}, content

    raw_yaml = m.group(1)
    body = m.group(2)
    frontmatter = _simple_yaml_parse(raw_yaml)
    return frontmatter, body


def _simple_yaml_parse(yaml_str: str) -> dict:
    """
    Minimal YAML parser for simple key: value and nested structures.
    Handles the subset used in SKILL.md frontmatter without requiring PyYAML.
    """
    lines = []
    for raw_line in yaml_str.splitlines():
        line = raw_line.rstrip()
        if not line or line.strip().startswith("#"):
            continue
        lines.append((len(line) - len(line.lstrip()), line.strip()))

    def parse_mapping(index: int, indent: int) -> tuple[dict, int]:
        result: dict = {}
        while index < len(lines):
            line_indent, stripped = lines[index]
            if line_indent < indent:
                break
            if line_indent > indent:
                index += 1
                continue
            if stripped.startswith("- ") or ":" not in stripped:
                break

            key, _, raw_val = stripped.partition(":")
            key = key.strip().strip("\"'")
            raw_val = raw_val.strip()
            index += 1

            if raw_val:
                result[key] = _coerce(raw_val)
                continue

            if index >= len(lines) or lines[index][0] <= line_indent:
                result[key] = {}
                continue

            next_indent, next_stripped = lines[index]
            if next_stripped.startswith("- "):
                result[key], index = parse_list(index, next_indent)
            else:
                result[key], index = parse_mapping(index, next_indent)

        return result, index

    def parse_list(index: int, indent: int) -> tuple[list, int]:
        result: list = []
        while index < len(lines):
            line_indent, stripped = lines[index]
            if line_indent < indent or not stripped.startswith("- "):
                break
            if line_indent > indent:
                index += 1
                continue

            raw_item = stripped[2:].strip()
            index += 1
            item = _coerce(raw_item) if raw_item else {}

            if isinstance(item, str) and _looks_like_key_value(item):
                key, _, raw_val = item.partition(":")
                item = {key.strip().strip("\"'"): _coerce(raw_val.strip())}

            if index < len(lines) and lines[index][0] > line_indent:
                nested, index = parse_mapping(index, lines[index][0])
                if isinstance(item, dict):
                    item.update(nested)
                elif nested:
                    item = nested

            result.append(item)

        return result, index

    parsed, _ = parse_mapping(0, lines[0][0] if lines else 0)
    return parsed


def _looks_like_key_value(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*\s*:", value))


def _coerce(val: str):
    if not val:
        return ""
    if val[0] in "[{":
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            pass
    if val[0] in "\"'" and val[-1:] == val[0]:
        return val[1:-1]
    if val.lower() in ("true", "yes"):
        return True
    if val.lower() in ("false", "no"):
        return False
    if val.lower() in ("null", "none"):
        return None
    try:
        return int(val)
    except ValueError:
        pass
    if val[0] == "[" and val[-1:] == "]":
        return [item.strip().strip("\"'") for item in val[1:-1].split(",") if item.strip()]
    return val.strip("\"'")


def get_nested(d: dict, *keys, default=None):
    """Safely traverse nested dict keys."""
    for key in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(key, {})
    return d if d != {} else default


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def check_skill_md_exists(skill_dir: Path) -> list[Result]:
    skill_md = skill_dir / "SKILL.md"
    if skill_md.exists():
        return [Result(Status.PASS, "Structure", "SKILL.md found.")]
    return [Result(
        Status.FAIL, "Structure",
        "SKILL.md not found — this is the only required file for an OpenClaw skill.",
        fix="Create a SKILL.md with YAML frontmatter containing at least 'name' and 'description'.",
    )]


def check_frontmatter(frontmatter: dict, body: str) -> list[Result]:
    results = []

    # Required fields
    name = frontmatter.get("name", "")
    desc = frontmatter.get("description", "")

    if name:
        results.append(Result(Status.PASS, "Frontmatter", f"'name' present: {name}"))
    else:
        results.append(Result(
            Status.FAIL, "Frontmatter",
            "'name' field is missing.",
            fix="Add 'name: your-skill-name' to the YAML frontmatter.",
        ))

    if desc:
        results.append(Result(Status.PASS, "Frontmatter", f"'description' present ({len(desc)} chars)."))
    else:
        results.append(Result(
            Status.FAIL, "Frontmatter",
            "'description' field is missing.",
            fix="Add a rich description — it drives trigger matching and ClawHub search indexing.",
        ))

    # Description quality
    if desc:
        words = desc.split()
        if len(words) < 5:
            results.append(Result(
                Status.WARN, "Frontmatter",
                f"Description is very short ({len(words)} words). "
                "A richer description improves trigger accuracy and discoverability.",
                fix="Aim for 10-20 words that describe when and how the skill is invoked.",
            ))
        if len(words) >= 10:
            results.append(Result(Status.PASS, "Frontmatter",
                                  "Description length is good for trigger matching."))

    # Optional but recommended fields
    if frontmatter.get("homepage"):
        results.append(Result(Status.PASS, "Frontmatter",
                              f"'homepage' present: {frontmatter['homepage']}"))
    else:
        results.append(Result(Status.INFO, "Frontmatter",
                              "'homepage' not set — recommended for ClawHub listing.",
                              fix="Add 'homepage: https://github.com/you/your-skill'"))

    if frontmatter.get("emoji"):
        results.append(Result(Status.PASS, "Frontmatter",
                              f"'emoji' present: {frontmatter['emoji']}"))
    else:
        results.append(Result(Status.INFO, "Frontmatter",
                              "'emoji' not set — adds a visual icon in the macOS Skills UI.",
                              fix="Add 'emoji: 🔧' (or any relevant emoji) to the frontmatter."))

    # Body content
    if not body or not body.strip():
        results.append(Result(
            Status.FAIL, "Frontmatter",
            "SKILL.md body is empty — the body contains the instructions the agent follows.",
            fix="Write clear step-by-step instructions below the closing '---' delimiter.",
        ))
    else:
        word_count = len(body.split())
        results.append(Result(
            Status.PASS, "Frontmatter",
            f"Skill body present ({word_count} words of instructions).",
        ))
        if word_count < 20:
            results.append(Result(
                Status.WARN, "Frontmatter",
                "Skill body is very short. More detailed instructions improve reliability.",
                fix="Add specific steps, examples, error handling, and edge cases to the body.",
            ))

    return results


def check_requirements(frontmatter: dict) -> list[Result]:
    results = []

    # Look for requires under various metadata keys
    meta = (
        frontmatter.get("metadata", {})
        or {}
    )
    claw_meta = (
        meta.get("openclaw")
        or meta.get("clawdbot")
        or meta.get("clawdis")
        or {}
    )
    requires = claw_meta.get("requires") if isinstance(claw_meta, dict) else {}

    env_vars = _as_list(requires.get("env")) if isinstance(requires, dict) else []
    optional_env_vars: list[str] = []

    env_var_metadata = claw_meta.get("envVars", []) if isinstance(claw_meta, dict) else []
    if isinstance(env_var_metadata, list):
        for item in env_var_metadata:
            if isinstance(item, dict):
                name = item.get("name")
                if not name:
                    continue
                if item.get("required", True):
                    env_vars.append(str(name))
                else:
                    optional_env_vars.append(str(name))
            elif item:
                env_vars.append(str(item))

    if not requires and not env_vars and not optional_env_vars:
        results.append(Result(
            Status.INFO, "Requirements",
            "No 'requires' block found — skill will load on any platform without gating.",
        ))
        return results

    # Env vars
    if env_vars:
        for var in env_vars:
            val = os.environ.get(str(var))
            if val:
                results.append(Result(
                    Status.PASS, "Requirements",
                    f"Env var '{var}' is SET on this machine.",
                ))
            else:
                results.append(Result(
                    Status.WARN, "Requirements",
                    f"Env var '{var}' is NOT set on this machine.",
                    detail=f"The skill requires ${var} to be available.",
                    fix=f"Run: export {var}=your_value  (or add to ~/.zshrc / ~/.bashrc)",
                ))

    if optional_env_vars:
        for var in optional_env_vars:
            val = os.environ.get(str(var))
            if val:
                results.append(Result(
                    Status.PASS, "Requirements",
                    f"Optional env var '{var}' is SET on this machine.",
                ))
            else:
                results.append(Result(
                    Status.INFO, "Requirements",
                    f"Optional env var '{var}' is NOT set on this machine.",
                    detail="The skill declares this variable as optional metadata.",
                ))

    # Required binaries
    bins = _as_list(requires.get("bins")) if isinstance(requires, dict) else []
    if bins:
        for binary in bins:
            found = shutil.which(str(binary))
            if found:
                results.append(Result(
                    Status.PASS, "Requirements",
                    f"Binary '{binary}' found at: {found}",
                ))
            else:
                results.append(Result(
                    Status.FAIL, "Requirements",
                    f"Required binary '{binary}' not found on PATH.",
                    fix=f"Install '{binary}' (e.g. brew install {binary} or apt install {binary})",
                ))

    # Optional binaries (anyBins — at least one must exist)
    any_bins = _as_list(requires.get("anyBins")) if isinstance(requires, dict) else []
    if any_bins:
        found_any = [b for b in any_bins if shutil.which(str(b))]
        if found_any:
            results.append(Result(
                Status.PASS, "Requirements",
                f"At least one of {any_bins} found: {found_any[0]}",
            ))
        else:
            results.append(Result(
                Status.FAIL, "Requirements",
                f"None of the optional binaries found: {any_bins}",
                fix=f"Install at least one of: {', '.join(str(b) for b in any_bins)}",
            ))

    return results


def check_directory_structure(skill_dir: Path) -> list[Result]:
    results = []

    recommended = {
        "README.md":   "Helps users understand what the skill does before installing.",
        "scripts/":    "Directory for executable scripts called by the skill.",
        "examples/":   "Sample prompts and expected outputs.",
        "references/": "API docs, links, or reference material used in the skill body.",
        ".gitignore":  "Prevents secrets and build artifacts from being committed.",
    }

    for item, reason in recommended.items():
        path = skill_dir / item.rstrip("/")
        if path.exists():
            results.append(Result(Status.PASS, "Structure", f"'{item}' present."))
        else:
            results.append(Result(
                Status.INFO, "Structure",
                f"'{item}' not found (optional but recommended).",
                detail=reason,
                fix=f"Consider adding '{item}' — {reason}",
            ))

    # Check for a LICENSE file
    license_files = list(skill_dir.glob("LICENSE*"))
    if license_files:
        results.append(Result(Status.PASS, "Structure", f"License file found: {license_files[0].name}"))
    else:
        results.append(Result(
            Status.INFO, "Structure",
            "No LICENSE file found.",
            fix="Add a LICENSE file (MIT is common for open-source skills).",
        ))

    return results


def check_scripts(skill_dir: Path, dry_run: bool = False) -> list[Result]:
    results = []
    scripts_dir = skill_dir / "scripts"

    if not scripts_dir.exists():
        results.append(Result(Status.SKIP, "Scripts", "No scripts/ directory found."))
        return results

    script_files = sorted(
        f for f in scripts_dir.iterdir()
        if f.is_file() and not f.name.startswith(".")
    )

    if not script_files:
        results.append(Result(Status.INFO, "Scripts", "scripts/ directory is empty."))
        return results

    results.append(Result(
        Status.INFO, "Scripts",
        f"Found {len(script_files)} script(s) in scripts/.",
    ))

    for script in script_files:
        # Executable bit
        if os.access(script, os.X_OK):
            results.append(Result(
                Status.PASS, "Scripts",
                f"'{script.name}' is executable.",
            ))
        else:
            results.append(Result(
                Status.WARN, "Scripts",
                f"'{script.name}' is not executable.",
                fix=f"Run: chmod +x scripts/{script.name}",
            ))

        # Shebang check
        try:
            first_line = script.read_text(encoding="utf-8", errors="replace").splitlines()[0]
            if first_line.startswith("#!"):
                results.append(Result(
                    Status.PASS, "Scripts",
                    f"'{script.name}' has a shebang: {first_line}",
                ))
            else:
                results.append(Result(
                    Status.WARN, "Scripts",
                    f"'{script.name}' has no shebang line.",
                    fix=f"Add a shebang, e.g. #!/usr/bin/env python3 or #!/usr/bin/env bash",
                ))
        except (IndexError, OSError):
            pass

        # Dry-run execution
        if dry_run:
            try:
                proc = subprocess.run(
                    [str(script), "--help"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if proc.returncode in (0, 1, 2):  # --help often returns 0 or 1
                    results.append(Result(
                        Status.PASS, "Scripts",
                        f"'{script.name}' executed (--help) without crashing. "
                        f"exit={proc.returncode}",
                    ))
                else:
                    results.append(Result(
                        Status.WARN, "Scripts",
                        f"'{script.name}' exited with code {proc.returncode}.",
                        detail=proc.stderr[:200] if proc.stderr else "",
                    ))
            except subprocess.TimeoutExpired:
                results.append(Result(
                    Status.WARN, "Scripts",
                    f"'{script.name}' timed out after 5 seconds when run with --help.",
                ))
            except PermissionError:
                results.append(Result(
                    Status.FAIL, "Scripts",
                    f"'{script.name}' could not be executed (permission denied).",
                    fix=f"Run: chmod +x scripts/{script.name}",
                ))
            except Exception as e:
                results.append(Result(
                    Status.INFO, "Scripts",
                    f"'{script.name}' dry-run skipped: {e}",
                ))

    return results


# ---------------------------------------------------------------------------
# Trigger simulation
# ---------------------------------------------------------------------------

STOP_WORDS = {
    "a", "an", "the", "i", "my", "me", "to", "for", "of", "in",
    "on", "at", "by", "is", "it", "its", "this", "that", "and",
    "or", "but", "with", "from", "be", "was", "are", "will",
    "can", "do", "get", "let", "put", "use", "has", "have",
    "all", "any", "just", "up", "out", "now",
}


def _keywords(text: str) -> set[str]:
    words = re.findall(r"[a-zA-Z]+", text.lower())
    return {w for w in words if w not in STOP_WORDS and len(w) > 2}


def simulate_trigger(trigger_message: str, frontmatter: dict, body: str) -> list[Result]:
    results = []
    desc = str(frontmatter.get("description", ""))
    name = str(frontmatter.get("name", ""))

    if not desc:
        return [Result(
            Status.FAIL, "Trigger Simulation",
            "Cannot simulate trigger — 'description' field is missing from frontmatter.",
        )]

    trigger_kw = _keywords(trigger_message)
    desc_kw    = _keywords(desc)
    body_kw    = _keywords(body)
    name_kw    = _keywords(name.replace("-", " "))

    skill_kw = desc_kw | body_kw | name_kw

    overlap = trigger_kw & skill_kw
    desc_overlap = trigger_kw & desc_kw

    if not trigger_kw:
        return [Result(Status.WARN, "Trigger Simulation",
                       "Trigger message contains no meaningful keywords.")]

    # Score: weight description matches highest (they drive embedding),
    # then body matches
    desc_score = len(desc_overlap) / max(len(trigger_kw), 1)
    body_score = len(trigger_kw & body_kw) / max(len(trigger_kw), 1)
    combined   = (desc_score * 0.7) + (body_score * 0.3)

    results.append(Result(
        Status.INFO, "Trigger Simulation",
        f"Message: \"{trigger_message}\"",
    ))
    results.append(Result(
        Status.INFO, "Trigger Simulation",
        f"Trigger keywords: {', '.join(sorted(trigger_kw)) or 'none'}",
    ))
    results.append(Result(
        Status.INFO, "Trigger Simulation",
        f"Matched in description: {', '.join(sorted(desc_overlap)) or 'none'}",
    ))
    results.append(Result(
        Status.INFO, "Trigger Simulation",
        f"Matched in body: {', '.join(sorted(trigger_kw & body_kw)) or 'none'}",
    ))

    pct = int(combined * 100)
    if combined >= 0.5:
        status = Status.PASS
        verdict = f"LIKELY MATCH ({pct}%) — this message would probably trigger the skill."
    elif combined >= 0.25:
        status = Status.WARN
        verdict = (
            f"PARTIAL MATCH ({pct}%) — the skill might trigger, but confidence is low. "
            "Consider enriching the description with more trigger phrases."
        )
    else:
        status = Status.FAIL
        verdict = (
            f"UNLIKELY MATCH ({pct}%) — this message would probably NOT trigger the skill. "
            "The description doesn't contain enough matching keywords."
        )

    results.append(Result(
        status, "Trigger Simulation",
        verdict,
        fix=(
            "Add the missing keywords to the 'description' field to improve trigger accuracy: "
            + ", ".join(sorted(trigger_kw - desc_kw))
        ) if status != Status.PASS else "",
    ))

    # Suggest trigger phrases based on description
    desc_words = [w for w in desc.split() if w.lower() not in STOP_WORDS and len(w) > 3]
    if desc_words:
        suggestions = desc_words[:5]
        results.append(Result(
            Status.INFO, "Trigger Simulation",
            f"Key phrases in your description that will drive triggering: "
            f"{', '.join(suggestions)}",
        ))

    return results


# ---------------------------------------------------------------------------
# Generate sample trigger phrases
# ---------------------------------------------------------------------------

def generate_sample_triggers(frontmatter: dict, body: str) -> list[Result]:
    results = []
    desc = str(frontmatter.get("description", ""))
    name = str(frontmatter.get("name", "")).replace("-", " ")

    if not desc:
        return []

    # Extract key verbs/nouns from description to create sample phrases
    words = [w for w in re.findall(r"[a-zA-Z]+", desc) if w.lower() not in STOP_WORDS and len(w) > 3]
    if not words:
        return []

    samples = [
        f"Can you {desc.lower().rstrip('.')}?",
        f"Please {' '.join(words[:4]).lower()}",
        f"Help me {' '.join(words[:3]).lower()}",
        f"Use {name} to {' '.join(words[:3]).lower()}",
    ]

    results.append(Result(
        Status.INFO, "Sample Triggers",
        "Auto-generated sample trigger phrases based on your description:",
    ))
    for s in samples[:3]:
        results.append(Result(Status.INFO, "Sample Triggers", f"  → \"{s}\""))

    return results


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def compute_score(results: list[Result]) -> tuple[str, str]:
    fails = sum(1 for r in results if r.status == Status.FAIL)
    warns = sum(1 for r in results if r.status == Status.WARN)

    if fails > 0:
        return "NOT READY", "\033[91m"
    if warns > 2:
        return "NEEDS WORK", "\033[93m"
    if warns > 0:
        return "ALMOST READY", "\033[93m"
    return "READY TO PUBLISH", "\033[92m"


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def print_report(
    results: list[Result],
    skill_path: Path,
    skill_name: str,
    use_colour: bool,
) -> None:
    def c(text: str, col: str) -> str:
        return f"{col}{text}{RESET}" if use_colour else text

    print(f"\n{BOLD}{'='*62}{RESET}")
    print(f"{BOLD}  openclaw-skill-tester{RESET}")
    print(f"  Skill : {skill_name or '(unknown)'}")
    print(f"  Path  : {skill_path}")
    print(f"{'='*62}{RESET}")

    categories: dict[str, list[Result]] = {}
    for r in results:
        categories.setdefault(r.category, []).append(r)

    for category, items in categories.items():
        print(f"\n{BOLD}{category.upper()}{RESET}")
        for r in items:
            icon = STATUS_ICON.get(r.status, "  ")
            col  = STATUS_COLOURS.get(r.status, "")
            sev  = c(f"{r.status.value:<6}", col) if use_colour else r.status.value
            print(f"  {icon}  {sev}  {r.message}")
            if r.detail:
                print(f"             {r.detail}")
            if r.fix:
                print(f"             {BOLD}Fix:{RESET} {r.fix}" if use_colour
                      else f"             Fix: {r.fix}")

    counts = {s: sum(1 for r in results if r.status == s) for s in Status}
    score, score_col = compute_score(results)

    print(f"\n{'='*62}")
    print(f"{BOLD}VERDICT{RESET}")
    verdict_str = f"  {score}"
    print(c(f"{BOLD}{verdict_str}{RESET}", score_col) if use_colour else verdict_str)
    print(f"  Passed : {counts[Status.PASS]}  |  "
          f"Warnings : {counts[Status.WARN]}  |  "
          f"Failed : {counts[Status.FAIL]}  |  "
          f"Info : {counts[Status.INFO]}")
    print(f"{'='*62}\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="test_skill",
        description=(
            "Test and validate an OpenClaw skill locally before publishing to ClawHub."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "--path", "-p",
        required=True,
        help="Path to the skill directory (must contain SKILL.md).",
    )
    p.add_argument(
        "--trigger", "-t",
        default=None,
        help=(
            "Simulate whether a user message would trigger this skill. "
            "e.g. --trigger \"summarise my emails from today\""
        ),
    )
    p.add_argument(
        "--check-env",
        action="store_true",
        default=False,
        help="Check that all required env vars and binaries are present on this machine.",
    )
    p.add_argument(
        "--run-scripts",
        action="store_true",
        default=False,
        help="Dry-run each script in the scripts/ directory (runs with --help flag).",
    )
    p.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Output the report as JSON (for CI pipelines).",
    )
    p.add_argument(
        "--strict",
        action="store_true",
        default=False,
        help="Exit with code 1 if any FAIL findings are found.",
    )
    p.add_argument(
        "--no-colour", "--no-color",
        action="store_true",
        default=False,
        help="Disable coloured output.",
    )
    return p


def main() -> None:
    args = build_parser().parse_args()
    skill_dir = Path(args.path).expanduser().resolve()

    if not skill_dir.exists():
        sys.exit(f"Error: path does not exist: {skill_dir}")
    if skill_dir.is_file():
        skill_dir = skill_dir.parent

    use_colour = not args.no_colour and sys.stdout.isatty()
    all_results: list[Result] = []

    # 1. SKILL.md exists
    all_results += check_skill_md_exists(skill_dir)

    skill_md = skill_dir / "SKILL.md"
    frontmatter, body = {}, ""
    if skill_md.exists():
        frontmatter, body = parse_skill_md(skill_md)

    # 2. Frontmatter & body checks
    all_results += check_frontmatter(frontmatter, body)

    # 3. Directory structure
    all_results += check_directory_structure(skill_dir)

    # 4. Requirements (always run, but highlight if --check-env)
    all_results += check_requirements(frontmatter)

    # 5. Scripts
    all_results += check_scripts(skill_dir, dry_run=args.run_scripts)

    # 6. Trigger simulation
    if args.trigger:
        all_results += simulate_trigger(args.trigger, frontmatter, body)
    else:
        # Generate sample triggers so developer knows what phrases to test
        all_results += generate_sample_triggers(frontmatter, body)

    skill_name = frontmatter.get("name", skill_dir.name)

    # Output
    if args.json:
        score, _ = compute_score(all_results)
        output = {
            "skill": str(skill_name),
            "path": str(skill_dir),
            "verdict": score,
            "results": [r.to_dict() for r in all_results],
            "summary": {
                s.value: sum(1 for r in all_results if r.status == s)
                for s in Status
            },
        }
        print(json.dumps(output, indent=2))
    else:
        print_report(all_results, skill_dir, str(skill_name), use_colour)

    if args.strict:
        score, _ = compute_score(all_results)
        if score == "NOT READY":
            sys.exit(1)


if __name__ == "__main__":
    main()
