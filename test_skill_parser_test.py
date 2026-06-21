import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("skill_tester", ROOT / "test_skill.py")
skill_tester = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = skill_tester
SPEC.loader.exec_module(skill_tester)


class FrontmatterParserTest(unittest.TestCase):
    def test_nested_requires_metadata_is_preserved(self):
        frontmatter = skill_tester._simple_yaml_parse(
            """
name: nested-requirements
metadata:
  openclaw:
    requires:
      env:
        - API_KEY
      bins:
        - git
      anyBins:
        - rg
        - grep
"""
        )

        self.assertEqual(
            frontmatter["metadata"]["openclaw"]["requires"],
            {"env": ["API_KEY"], "bins": ["git"], "anyBins": ["rg", "grep"]},
        )

    def test_inline_openclaw_env_vars_are_preserved(self):
        frontmatter = skill_tester._simple_yaml_parse(
            """
name: inline-env-vars
metadata:
  openclaw: {"envVars":[{"name":"REQUIRED_KEY","required":true},{"name":"OPTIONAL_KEY","required":false}]}
"""
        )

        env_vars = frontmatter["metadata"]["openclaw"]["envVars"]
        self.assertEqual(env_vars[0]["name"], "REQUIRED_KEY")
        self.assertTrue(env_vars[0]["required"])
        self.assertEqual(env_vars[1]["name"], "OPTIONAL_KEY")
        self.assertFalse(env_vars[1]["required"])

    def test_requirement_results_include_required_and_optional_env_vars(self):
        frontmatter = {
            "metadata": {
                "openclaw": {
                    "envVars": [
                        {"name": "REQUIRED_KEY", "required": True},
                        {"name": "OPTIONAL_KEY", "required": False},
                    ]
                }
            }
        }

        messages = [
            result.message
            for result in skill_tester.check_requirements(frontmatter)
        ]

        self.assertIn("Env var 'REQUIRED_KEY' is NOT set on this machine.", messages)
        self.assertIn("Optional env var 'OPTIONAL_KEY' is NOT set on this machine.", messages)


class EndToEndFrontmatterTest(unittest.TestCase):
    def test_inline_env_var_skill_reports_optional_setup_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = Path(temp_dir)
            (skill_dir / "SKILL.md").write_text(
                """---
name: inline-env-vars
description: Validate inline OpenClaw environment metadata for local skill testing.
metadata:
  openclaw: {"envVars":[{"name":"OPTIONAL_KEY","required":false}]}
---

# Inline Env Vars

Use this skill to validate optional setup metadata.
""",
                encoding="utf-8",
            )
            frontmatter, body = skill_tester.parse_skill_md(skill_dir / "SKILL.md")

        requirement_messages = [
            result.message
            for result in skill_tester.check_requirements(frontmatter)
        ]

        self.assertIn("Optional env var 'OPTIONAL_KEY' is NOT set on this machine.", requirement_messages)
        self.assertIn("optional setup metadata", body)


if __name__ == "__main__":
    unittest.main()
