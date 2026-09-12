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

from relay_task import (  # noqa: E402
    STATES,
    approve_files,
    create_task,
    load_state,
    transition_task,
)


class RelayTaskTests(unittest.TestCase):
    def setUp(self):
        self.work = TMP_ROOT / "thinking-relay-test-fixture"
        shutil.rmtree(self.work, ignore_errors=True)
        self.project = self.work / "project"
        self.templates = self.work / "templates"
        self.project.mkdir(parents=True)
        self.templates.mkdir()
        (self.templates / "planning-request.md").write_text(
            "# 规划请求\n任务: {{TASK_ID}}\n目标: {{GOAL}}\n验收:\n{{ACCEPTANCE}}\n项目: {{PROJECT_SUMMARY}}\n",
            encoding="utf-8",
        )
        (self.templates / "execution-record.md").write_text(
            "# 执行记录\n任务: {{TASK_ID}}\n目标: {{GOAL}}\n",
            encoding="utf-8",
        )
        (self.templates / "review-request.md").write_text(
            "# 复核请求\n任务: {{TASK_ID}}\n目标: {{GOAL}}\n验收:\n{{ACCEPTANCE}}\n",
            encoding="utf-8",
        )

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def new_task(self):
        return create_task(self.project, "复杂任务", ["通过"], self.templates)

    def advance(self, task_dir, *states):
        for state in states:
            transition_task(task_dir, state)

    def test_repository_templates_satisfy_contract(self):
        template_root = REPO_ROOT / "assets" / "templates"
        template_names = (
            "planning-request.md",
            "execution-record.md",
            "review-request.md",
        )
        templates = {}

        for template_name in template_names:
            template_path = template_root / template_name
            self.assertTrue(
                template_path.is_file(), f"missing template: {template_name}"
            )
            content = template_path.read_text(encoding="utf-8")
            self.assertNotIn("TODO", content.upper())
            self.assertNotIn("TBD", content.upper())
            templates[template_name] = content

        planning_template = templates["planning-request.md"]
        for marker in (
            "{{TASK_ID}}", "{{GOAL}}", "{{ACCEPTANCE}}", "{{PROJECT_SUMMARY}}"
        ):
            self.assertIn(marker, planning_template)

    def test_reference_docs_preserve_privacy_and_acceptance_contracts(self):
        references = REPO_ROOT / "skills" / "thinking-relay" / "references"
        skill = (REPO_ROOT / "skills" / "thinking-relay" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        browser = (references / "browser-handoff.md").read_text(encoding="utf-8")
        privacy = (references / "privacy-boundaries.md").read_text(encoding="utf-8")
        acceptance = (references / "acceptance-rules.md").read_text(encoding="utf-8")

        self.assertIn(
            "自动接力、手动接力，以及任何本地可复制或待发送接力包",
            privacy,
        )
        self.assertIn("用户确认不能覆盖此禁令", privacy)
        self.assertIn("只检查文件结构、状态对应关系和已知占位内容", acceptance)
        self.assertIn("`ok: true` 不代表完整验收", acceptance)
        self.assertIn(
            "逐项检查每个必需部分是否包含具体、可复核的真实证据",
            acceptance,
        )
        for vague_text in ("稍后补充", "待确认", "尚未记录"):
            self.assertIn(vague_text, acceptance)
        self.assertIn(
            "python scripts/validate_relay.py task --task-dir PATH --stage STAGE",
            acceptance,
        )
        self.assertNotIn("validate_relay.py validate", acceptance)
        self.assertIn("`plan-received` 只表示规划结果已经保存", acceptance)
        plan_received = (
            "python scripts/relay_task.py transition --task-dir TASK_DIR "
            "--to plan-received"
        )
        self.assertNotIn(plan_received, skill)
        self.assertEqual(browser.count(plan_received), 1)
        self.assertNotIn("逐字写入 `02-规划结果.md`", skill)
        self.assertNotIn("逐字写入 `05-复核结果.md`", skill)
        execute = (
            "python scripts/relay_task.py transition --task-dir TASK_DIR "
            "--to executing"
        )
        self.assertIn(execute, skill)
        review_passed = (
            "python scripts/relay_task.py transition --task-dir TASK_DIR --to passed"
        )
        review_revising = (
            "python scripts/relay_task.py transition --task-dir TASK_DIR "
            "--to revising"
        )
        self.assertEqual(skill.count(review_passed), 1)
        self.assertNotIn(review_passed, browser)
        self.assertNotIn(review_revising, browser)
        self.assertIn("本协议不作复核决定", browser)
        self.assertIn("规划阶段的全部浏览器发送或提交动作合计最多 2 次", browser)
        self.assertIn("复核阶段的全部浏览器发送或提交动作合计最多 2 次", browser)
        self.assertIn("澄清会消耗第二次也是最后一次额度", browser)
        self.assertEqual(browser.count("第二次额度已用于澄清时不得再重试完整请求"), 2)
        self.assertNotIn("回答明显不完整时最多补问一次", browser)

    def test_create_task_writes_utf8_contract(self):
        task_dir = create_task(
            self.project,
            "优化中文工作流",
            ["测试通过", "可以恢复"],
            self.templates,
        )
        state = json.loads((task_dir / "state.json").read_text(encoding="utf-8"))

        self.assertEqual(state["status"], "received")
        self.assertEqual(state["route"], "relay")
        self.assertEqual(state["handoff_mode"], "automatic")
        self.assertEqual(state["project_root"], str(self.project.resolve()))
        self.assertEqual(state["planning_attempts"], 0)
        self.assertEqual(state["review_attempts"], 0)
        self.assertEqual(state["revision_count"], 0)
        self.assertEqual(state["approved_files"], [])
        self.assertEqual(state["last_error"], "")
        self.assertEqual(set(state).issuperset({
            "schema_version", "task_id", "created_at", "updated_at"
        }), True)
        planning = (task_dir / "01-规划请求.md").read_text(encoding="utf-8")
        self.assertIn("优化中文工作流", planning)
        self.assertIn("- 测试通过\n- 可以恢复", planning)
        self.assertNotIn("{{", planning)
        self.assertTrue((task_dir / "02-规划结果.md").exists())
        self.assertTrue((task_dir / "03-执行记录.md").exists())
        self.assertTrue((task_dir / "04-复核请求.md").exists())
        self.assertTrue((task_dir / "05-复核结果.md").exists())

    def test_create_task_honors_output_root(self):
        output_root = self.work / "custom-output"
        task_dir = create_task(
            self.project, "自定义目录", ["完成"], self.templates, output_root
        )

        self.assertEqual(task_dir.parent, output_root.resolve())
        self.assertTrue(task_dir.is_dir())

    def test_rejects_illegal_transition(self):
        task_dir = self.new_task()

        with self.assertRaisesRegex(ValueError, "received.*passed"):
            transition_task(task_dir, "passed")

    def test_rejects_unknown_state(self):
        task_dir = self.new_task()

        with self.assertRaisesRegex(ValueError, "Unknown state"):
            transition_task(task_dir, "not-a-state")

        self.assertEqual(load_state(task_dir)["status"], "received")

    def test_attempt_and_revision_counters_have_limits(self):
        task_dir = self.new_task()
        self.advance(task_dir, "routing", "planning-ready", "planning-sent")
        self.assertEqual(load_state(task_dir)["planning_attempts"], 1)
        transition_task(task_dir, "planning-sent")
        self.assertEqual(load_state(task_dir)["planning_attempts"], 2)

        with self.assertRaisesRegex(ValueError, "planning_attempts.*2"):
            transition_task(task_dir, "planning-sent")

        self.assertEqual(load_state(task_dir)["planning_attempts"], 2)

    def test_review_attempt_limit_does_not_corrupt_state(self):
        task_dir = self.new_task()
        self.advance(
            task_dir,
            "routing",
            "planning-ready",
            "planning-sent",
            "plan-received",
            "executing",
            "review-ready",
            "review-sent",
            "review-sent",
        )

        with self.assertRaisesRegex(ValueError, "review_attempts.*2"):
            transition_task(task_dir, "review-sent")

        state = load_state(task_dir)
        self.assertEqual(state["review_attempts"], 2)
        self.assertEqual(state["status"], "review-sent")

    def test_revision_limit_does_not_corrupt_state(self):
        task_dir = self.new_task()
        self.advance(
            task_dir,
            "routing",
            "planning-ready",
            "planning-sent",
            "plan-received",
            "executing",
            "review-ready",
            "review-sent",
            "revising",
            "review-ready",
            "review-sent",
            "revising",
            "review-ready",
            "manual-review",
        )

        with self.assertRaisesRegex(ValueError, "revision_count.*2"):
            transition_task(task_dir, "revising")

        state = load_state(task_dir)
        self.assertEqual(state["revision_count"], 2)
        self.assertEqual(state["status"], "manual-review")

    def test_transition_records_error_and_clears_temporary_files(self):
        task_dir = self.new_task()
        state = transition_task(task_dir, "failed", "中文错误")

        self.assertEqual(state["last_error"], "中文错误")
        self.assertEqual(load_state(task_dir), state)
        self.assertEqual(list(task_dir.glob("*.tmp")), [])

    def test_approve_files_is_deduplicated_and_deterministic(self):
        task_dir = self.new_task()

        state = approve_files(
            task_dir,
            ["b.md", "evidence\\.\\sub\\..\\proof.md", "a.md", "b.md"],
        )
        state = approve_files(task_dir, ["folder//../c.md", "a.md"])

        self.assertEqual(
            state["approved_files"],
            ["a.md", "b.md", "c.md", "evidence/proof.md"],
        )
        self.assertEqual(load_state(task_dir), state)

    def test_approve_files_rejects_non_relative_or_escaping_paths(self):
        task_dir = self.new_task()
        invalid_paths = [
            "",
            "   ",
            str(self.project / "absolute.md"),
            "/absolute.md",
            r"C:\absolute.md",
            r"C:drive-qualified.md",
            r"\\server\share\file.md",
            "../outside.md",
            "safe/../../outside.md",
            r"safe\..\..\outside.md",
        ]

        for invalid_path in invalid_paths:
            with self.subTest(path=invalid_path):
                with self.assertRaisesRegex(ValueError, "relative path"):
                    approve_files(task_dir, [invalid_path])
                self.assertEqual(load_state(task_dir)["approved_files"], [])

    def test_cli_approve_files_enforces_relative_paths(self):
        task_dir = self.new_task()
        base_command = [
            sys.executable,
            str(SCRIPTS_ROOT / "relay_task.py"),
            "approve-files",
            "--task-dir",
            str(task_dir),
        ]

        rejected = subprocess.run(
            [*base_command, "--file", "../outside.md"],
            check=False,
            capture_output=True,
            encoding="utf-8",
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(rejected.stdout, "")
        self.assertFalse(json.loads(rejected.stderr)["ok"])
        self.assertEqual(load_state(task_dir)["approved_files"], [])

        approved = subprocess.run(
            [*base_command, "--file", r"证据\.\子目录\..\记录.md"],
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        payload = json.loads(approved.stdout)
        self.assertEqual(payload["state"]["approved_files"], ["证据/记录.md"])

    def test_cli_create_and_resume_emit_one_json_object(self):
        command = [
            sys.executable,
            str(SCRIPTS_ROOT / "relay_task.py"),
            "create",
            "--project-root",
            str(self.project),
            "--goal",
            "规划中文测试任务",
            "--acceptance",
            "状态可以恢复",
            "--template-root",
            str(self.templates),
        ]
        created = subprocess.run(
            command, check=True, capture_output=True, encoding="utf-8"
        )
        payload = json.loads(created.stdout)
        self.assertEqual(created.stdout.count("\n"), 1)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "received")
        self.assertEqual(payload["state"]["status"], "received")

        resumed = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_ROOT / "relay_task.py"),
                "resume",
                "--task-dir",
                payload["task_dir"],
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        resume_payload = json.loads(resumed.stdout)
        self.assertEqual(resume_payload["task_dir"], payload["task_dir"])
        self.assertEqual(resume_payload["state"], payload["state"])

    def test_constants_expose_exact_state_names(self):
        self.assertEqual(
            STATES,
            {
                "received", "routing", "planning-ready", "planning-sent",
                "manual-planning", "plan-received", "executing", "review-ready",
                "review-sent", "manual-review", "revising", "passed", "stopped",
                "failed",
            },
        )


if __name__ == "__main__":
    unittest.main()
