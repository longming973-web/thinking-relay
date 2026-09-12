import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
TMP_ROOT = Path(r"E:\Codex\tmp")
sys.path.insert(0, str(SCRIPTS_ROOT))

from validate_relay import build_send_preview, scan_text, validate_task  # noqa: E402


class ValidateRelayTests(unittest.TestCase):
    def setUp(self):
        self.work = TMP_ROOT / "thinking-relay-validation-fixture"
        shutil.rmtree(self.work, ignore_errors=True)
        self.project = self.work / "project"
        self.task_dir = self.project / ".thinking-relay" / "relay-test"
        self.task_dir.mkdir(parents=True)
        self.write_state("planning-ready", ["src/证据.md"])

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def write_state(self, status, approved_files=None):
        state = {
            "schema_version": 1,
            "task_id": "relay-test",
            "created_at": "2026-09-12T00:00:00Z",
            "updated_at": "2026-09-12T00:00:00Z",
            "project_root": str(self.project.resolve()),
            "status": status,
            "route": "relay",
            "handoff_mode": "automatic",
            "planning_attempts": 0,
            "review_attempts": 0,
            "revision_count": 0,
            "approved_files": approved_files or [],
            "last_error": "",
        }
        (self.task_dir / "state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8"
        )

    def write_valid_execution_record(self):
        (self.task_dir / "03-执行记录.md").write_text(
            """# 执行记录
## 修改文件
- scripts/app.py
## 执行测试
- python -m unittest
## 测试结果
- 12 tests passed
## 未解决问题
- 无
""",
            encoding="utf-8",
        )

    def test_scanner_masks_secret_value(self):
        findings = scan_text("OPENAI_API_KEY=sk-test-secret-value")

        self.assertEqual(findings[0]["kind"], "api_key")
        self.assertNotIn("secret-value", findings[0]["masked_sample"])
        self.assertEqual(findings[0]["line"], 1)

    def test_scanner_detects_bounded_secret_contexts(self):
        text = """password = hunter2
access_token: abcdefghijkl
Authorization: Bearer bearer-secret-value
Cookie: session=private-cookie-value
-----BEGIN PRIVATE KEY-----
plain credential sk-live-secret-value
"""

        findings = scan_text(text)

        self.assertEqual(
            [finding["kind"] for finding in findings],
            ["password", "token", "bearer_token", "cookie", "private_key", "api_key"],
        )
        serialized = json.dumps(findings)
        for secret in [
            "hunter2", "abcdefghijkl", "bearer-secret-value",
            "private-cookie-value", "sk-live-secret-value",
        ]:
            self.assertNotIn(secret, serialized)

    def test_scanner_ignores_ordinary_secret_words(self):
        self.assertEqual(
            scan_text("Document the token format and password rotation policy."), []
        )

    def test_scanner_handles_quoted_password_and_precise_common_prefix(self):
        findings = scan_text('password="two word secret"\nvalue=ghp_1234567890abcdef')

        self.assertEqual([item["kind"] for item in findings], ["password", "api_key"])
        serialized = json.dumps(findings)
        self.assertNotIn("two word secret", serialized)
        self.assertNotIn("ghp_1234567890abcdef", serialized)

    def test_preview_accepts_approved_relative_utf8_path(self):
        evidence = self.project / "src" / "证据.md"
        evidence.parent.mkdir()
        content = "中文验收证据\n"
        evidence.write_text(content, encoding="utf-8")

        result = build_send_preview(self.task_dir, [Path("src/证据.md")])

        self.assertTrue(result["ok"])
        self.assertEqual(result["destination"], "https://chatgpt.com/")
        self.assertEqual(result["findings"], [])
        self.assertTrue(result["requires_confirmation"])
        self.assertEqual(result["files"][0]["path"], "src/证据.md")
        self.assertEqual(result["files"][0]["chars"], len(content))
        self.assertEqual(
            result["files"][0]["sha256"],
            hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )

    def test_preview_rejects_path_outside_project(self):
        with self.assertRaises(ValueError):
            build_send_preview(self.task_dir, [Path("C:/Windows/win.ini")])

    def test_preview_rejects_unapproved_or_missing_file(self):
        unapproved = self.project / "other.md"
        unapproved.write_text("safe", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "approved_files"):
            build_send_preview(self.task_dir, [unapproved])

        self.write_state("planning-ready", ["missing.md"])
        with self.assertRaises(FileNotFoundError):
            build_send_preview(self.task_dir, [Path("missing.md")])

    def test_preview_reads_strict_utf8_and_reports_masked_findings(self):
        evidence = self.project / "src" / "证据.md"
        evidence.parent.mkdir()
        evidence.write_bytes(b"password=secret-value")
        result = build_send_preview(self.task_dir, [evidence])
        self.assertFalse(result["ok"])
        self.assertNotIn("secret-value", json.dumps(result))

        evidence.write_bytes(b"\xff\xfe")
        with self.assertRaises(UnicodeDecodeError):
            build_send_preview(self.task_dir, [evidence])

    def test_planning_stage_requires_request_evidence_and_exact_status(self):
        missing = validate_task(self.task_dir, "planning-ready")
        self.assertFalse(missing["ok"])
        self.assertIn("01-规划请求.md", " ".join(missing["errors"]))

        (self.task_dir / "01-规划请求.md").write_text(
            "# 规划请求\n## 任务目标\n", encoding="utf-8"
        )
        self.assertFalse(validate_task(self.task_dir, "planning-ready")["ok"])

        (self.task_dir / "01-规划请求.md").write_text(
            "# 规划请求\n## 任务目标\n实现中文接力\n", encoding="utf-8"
        )
        self.assertTrue(validate_task(self.task_dir, "planning-ready")["ok"])

        self.write_state("received")
        invalid = validate_task(self.task_dir, "planning-ready")
        self.assertFalse(invalid["ok"])
        self.assertIn("状态", " ".join(invalid["errors"]))

    def test_review_stage_requires_execution_evidence(self):
        self.write_state("review-ready")
        (self.task_dir / "03-执行记录.md").write_text(
            """# 执行记录
## 修改文件
- 待填写
## 执行测试
- 无内容
## 测试结果
[]
## 未解决问题
- 待填写
""",
            encoding="utf-8",
        )
        (self.task_dir / "04-复核请求.md").write_text(
            "# 复核请求\n## 真实执行证据\n见执行记录\n", encoding="utf-8"
        )

        result = validate_task(self.task_dir, "review-ready")

        self.assertFalse(result["ok"])
        errors = " ".join(result["errors"])
        for heading in ["修改文件", "执行测试", "测试结果", "未解决问题"]:
            self.assertIn(heading, errors)

    def test_review_stage_accepts_execution_and_review_evidence(self):
        self.write_state("review-ready")
        self.write_valid_execution_record()
        (self.task_dir / "04-复核请求.md").write_text(
            "# 复核请求\n## 真实执行证据\n已附测试结果和文件清单\n",
            encoding="utf-8",
        )

        self.assertTrue(validate_task(self.task_dir, "review-ready")["ok"])

    def test_review_stage_rejects_checkbox_placeholders_but_accepts_evidence(self):
        self.write_state("review-ready")
        (self.task_dir / "04-复核请求.md").write_text(
            "# 复核请求\n## 真实执行证据\n见执行记录\n", encoding="utf-8"
        )
        (self.task_dir / "03-执行记录.md").write_text(
            """# 执行记录
## 修改文件
- [ ]
## 执行测试
- [ ] 待填写
## 测试结果
  -   [   ]   TODO
## 未解决问题
- [ ] tBd
""",
            encoding="utf-8",
        )

        rejected = validate_task(self.task_dir, "review-ready")

        self.assertFalse(rejected["ok"])
        errors = " ".join(rejected["errors"])
        for heading in ["修改文件", "执行测试", "测试结果", "未解决问题"]:
            self.assertIn(heading, errors)

        (self.task_dir / "03-执行记录.md").write_text(
            """# 执行记录
## 修改文件
- [x] scripts/validate_relay.py
## 执行测试
- [X] python -m unittest discover -s tests -v
## 测试结果
- [ x ] 28 tests passed
## 未解决问题
- [x] 未发现阻断问题
""",
            encoding="utf-8",
        )

        self.assertTrue(validate_task(self.task_dir, "review-ready")["ok"])

    def test_review_stage_rejects_markdown_wrapped_placeholders_and_rule(self):
        self.write_state("review-ready")
        (self.task_dir / "04-复核请求.md").write_text(
            "# 复核请求\n## 真实执行证据\n见执行记录\n", encoding="utf-8"
        )
        (self.task_dir / "03-执行记录.md").write_text(
            """# 执行记录
## 修改文件
**待填写**
## 执行测试
*待填写*
## 测试结果
- **待填写**
## 未解决问题
---
""",
            encoding="utf-8",
        )

        result = validate_task(self.task_dir, "review-ready")

        self.assertFalse(result["ok"])
        errors = " ".join(result["errors"])
        for heading in ["修改文件", "执行测试", "测试结果", "未解决问题"]:
            self.assertIn(heading, errors)

    def test_final_stage_requires_passed_status_and_review_result(self):
        self.write_state("passed")
        missing = validate_task(self.task_dir, "final")
        self.assertFalse(missing["ok"])
        self.assertIn("05-复核结果.md", " ".join(missing["errors"]))

        (self.task_dir / "05-复核结果.md").write_text(
            "# 复核结果\n结论：验收通过\n", encoding="utf-8"
        )
        self.assertTrue(validate_task(self.task_dir, "final")["ok"])

        self.write_state("review-ready")
        self.assertFalse(validate_task(self.task_dir, "final")["ok"])

    def test_validator_rejects_unknown_stage_and_invalid_state_status(self):
        with self.assertRaisesRegex(ValueError, "Unknown validation stage"):
            validate_task(self.task_dir, "unknown")

        self.write_state("invented")
        result = validate_task(self.task_dir, "planning-ready")
        self.assertFalse(result["ok"])
        self.assertIn("状态", " ".join(result["errors"]))

    def test_cli_uses_exit_two_for_findings_and_invalid_tasks(self):
        evidence = self.project / "src" / "证据.md"
        evidence.parent.mkdir()
        evidence.write_text("password=secret-value", encoding="utf-8")
        scan = subprocess.run(
            [sys.executable, str(SCRIPTS_ROOT / "validate_relay.py"), "scan", "--file", str(evidence)],
            check=False,
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(scan.returncode, 2)
        self.assertNotIn("secret-value", scan.stdout + scan.stderr)

        task = subprocess.run(
            [
                sys.executable, str(SCRIPTS_ROOT / "validate_relay.py"), "task",
                "--task-dir", str(self.task_dir), "--stage", "planning-ready",
            ],
            check=False,
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(task.returncode, 2)
        self.assertFalse(json.loads(task.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
