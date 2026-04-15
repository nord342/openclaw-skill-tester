# openclaw-skill-tester

Test and validate OpenClaw skills **locally** before publishing to ClawHub — no live agent required.

```bash
python3 test_skill.py --path ./my-skill
```

Checks triggers, env var requirements, binary dependencies, script executability, SKILL.md completeness, and directory structure — and gives you a clear **READY / NEEDS WORK / NOT READY** verdict.

---

## The problem it solves

Right now, the only way to test an OpenClaw skill is to:
1. Install it into your live agent
2. Send a message and hope it triggers
3. Manually check if the output is correct
4. Repeat

That's slow, messy, and breaks your agent while you're iterating. This script lets you test everything locally first — catch missing fields, broken scripts, unset env vars, and weak trigger descriptions before they ever reach your agent or ClawHub.

---

## What it checks

### 📄 SKILL.md & Frontmatter
- `SKILL.md` file exists (the only required file in an OpenClaw skill)
- `name` field present and valid
- `description` field present, rich enough to drive accurate trigger matching
- `homepage` and `emoji` fields (recommended for ClawHub listing)
- Body content is present and detailed enough

### 📁 Directory Structure
- `README.md` — user-facing documentation
- `scripts/` — executable scripts called by the skill
- `examples/` — sample prompts and expected outputs
- `references/` — API docs or reference material
- `.gitignore` — prevents secrets from being committed
- `LICENSE` — required for open-source ClawHub skills

### ⚙️ Requirements
- All `metadata.openclaw.requires.env` variables are set on this machine
- All `metadata.openclaw.requires.bins` binaries exist on PATH
- `metadata.openclaw.requires.anyBins` — at least one alternative binary found

### 📜 Scripts
- Each script in `scripts/` has the executable bit set (`chmod +x`)
- Each script has a valid shebang line
- Optional: dry-run each script with `--help` to catch crashes

### 🎯 Trigger Simulation
- Simulate whether a user message would trigger the skill
- Keyword matching against `description` (weighted highest) and body
- Confidence score with a clear LIKELY / PARTIAL / UNLIKELY MATCH verdict
- Suggests which keywords to add to the description to improve trigger accuracy
- Auto-generates sample trigger phrases from your description

---

## Install

No dependencies. Pure Python standard library. Python 3.8+ required.

```bash
curl -O https://raw.githubusercontent.com/nord342/openclaw-skill-tester/main/test_skill.py
```

---

## Usage

### Run all checks
```bash
python3 test_skill.py --path ./my-skill
```

### Simulate a trigger message
```bash
python3 test_skill.py --path ./my-skill --trigger "summarise my emails from today"
```
Output tells you if that message would trigger the skill and why.

### Check env vars and binaries
```bash
python3 test_skill.py --path ./my-skill --check-env
```
Shows which required environment variables and system binaries are missing on your machine.

### Dry-run scripts
```bash
python3 test_skill.py --path ./my-skill --run-scripts
```
Executes each script in `scripts/` with `--help` to verify it runs without crashing.

### JSON output (for CI)
```bash
python3 test_skill.py --path ./my-skill --json
```

### Strict mode — fail CI if any checks fail
```bash
python3 test_skill.py --path ./my-skill --strict
echo $?   # non-zero if verdict is NOT READY
```

### All options combined
```bash
python3 test_skill.py \
  --path ./my-skill \
  --trigger "send me a daily summary" \
  --run-scripts \
  --strict
```

---

## Example output

```
==============================================================
  openclaw-skill-tester
  Skill : daily-email-summary
  Path  : /Users/you/my-skill
==============================================================

SKILL.MD & FRONTMATTER
  ✅  PASS    SKILL.md found.
  ✅  PASS    'name' present: daily-email-summary
  ✅  PASS    'description' present (67 chars).
  ✅  PASS    Description length is good for trigger matching.
  ℹ️   INFO    'homepage' not set — recommended for ClawHub listing.
               Fix: Add 'homepage: https://github.com/you/your-skill'
  ⚠️   WARN    Skill body is very short.
               Fix: Add specific steps, examples, error handling, and edge cases.

STRUCTURE
  ✅  PASS    'README.md' present.
  ℹ️   INFO    'examples/' not found (optional but recommended).
  ℹ️   INFO    'references/' not found (optional but recommended).
  ✅  PASS    '.gitignore' present.
  ℹ️   INFO    No LICENSE file found.

REQUIREMENTS
  ✅  PASS    Env var 'GMAIL_CLIENT_ID' is SET on this machine.
  ⚠️   WARN    Env var 'GMAIL_CLIENT_SECRET' is NOT set on this machine.
               Fix: export GMAIL_CLIENT_SECRET=your_value

SCRIPTS
  ✅  PASS    'fetch_emails.py' is executable.
  ✅  PASS    'fetch_emails.py' has a shebang: #!/usr/bin/env python3

TRIGGER SIMULATION
  ℹ️   INFO    Message: "send me a summary of my emails from today"
  ℹ️   INFO    Trigger keywords: emails, summary, send, today
  ℹ️   INFO    Matched in description: emails, summary
  ℹ️   INFO    Matched in body: today, send
  ✅  PASS    LIKELY MATCH (71%) — this message would probably trigger the skill.

==============================================================
VERDICT
  ALMOST READY
  Passed : 8  |  Warnings : 2  |  Failed : 0  |  Info : 5
==============================================================
```

---

## Verdict levels

| Verdict | Meaning |
|---|---|
| **READY TO PUBLISH** | No failures, no warnings. Safe to submit to ClawHub. |
| **ALMOST READY** | No failures, 1–2 warnings. Fix warnings for best results. |
| **NEEDS WORK** | No failures but many warnings. Review before publishing. |
| **NOT READY** | One or more failures. Fix before publishing. |

---

## Use in CI / GitHub Actions

Automatically test your skill on every push:

```yaml
# .github/workflows/test-skill.yml
name: Test OpenClaw Skill

on: [push, pull_request]

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Download tester
        run: curl -O https://raw.githubusercontent.com/nord342/openclaw-skill-tester/main/test_skill.py
      - name: Run skill tests
        run: python3 test_skill.py --path . --strict --no-colour
```

---

## Use as a pre-commit hook

```bash
# .git/hooks/pre-commit
#!/bin/sh
python3 /path/to/test_skill.py --path . --strict --no-colour
```

```bash
chmod +x .git/hooks/pre-commit
```

---

## Combine with openclaw-skill-validator

For complete pre-publish coverage, run both tools:

```bash
# Security scan
python3 validate.py --path ./my-skill --strict

# Functional test
python3 test_skill.py --path ./my-skill --strict
```

[openclaw-skill-validator](https://github.com/nord342/openclaw-skill-validator) focuses on **security** (secrets, dangerous code, exfiltration). This tool focuses on **functionality** (triggers, requirements, scripts, structure).

---

## All flags

| Flag | Default | Description |
|---|---|---|
| `--path` / `-p` | *(required)* | Skill directory containing SKILL.md |
| `--trigger` / `-t` | — | Simulate if a message would trigger this skill |
| `--check-env` | `False` | Highlight missing env vars and binaries |
| `--run-scripts` | `False` | Dry-run scripts in scripts/ with --help |
| `--json` | `False` | Output report as JSON |
| `--strict` | `False` | Exit code 1 if verdict is NOT READY |
| `--no-colour` | `False` | Disable coloured output |

---

## License

[MIT](LICENSE) — free to use, modify, and distribute.

---

## Contributing

Issues and PRs welcome. If you find a SKILL.md pattern or metadata field this tool doesn't handle, open an issue with an example and I'll add support for it.
