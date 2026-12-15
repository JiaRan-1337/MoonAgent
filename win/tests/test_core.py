import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openmoon.agent import Agent
from openmoon.config import Config, load_config
from openmoon.process import run_process
from openmoon.providers.openai_compat import StreamChunk
from openmoon.storage import atomic_write_text, store_lock
from openmoon.tools import build_default_registry


class Offline:
    def stream(self, messages, **kwargs):
        return StreamChunk(content="ok", finish_reason="stop")


class Core(unittest.TestCase):
    def test_factory(self):
        with patch.dict(os.environ, {}, clear=True):
            config = load_config()
        self.assertFalse(config.model or config.api_key or config.base_url)
        self.assertNotIn("run_command", build_default_registry(config).names())

    def test_files(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "项目 测试.txt"
            with store_lock(path), store_lock(path):
                atomic_write_text(path, "中文\n")
                atomic_write_text(path, "新内容\n")
            self.assertEqual(path.read_bytes(), "新内容\n".encode())

    def test_turn(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch("openmoon.handoff.SESSIONS_DIR", Path(root)),
            patch("openmoon.project_cost.add"),
        ):
            config = Config(workspace=root)
            agent = Agent(config, Offline(), build_default_registry(config))
            try:
                self.assertEqual(agent.run("hello"), "ok")
                self.assertFalse(agent._execute_tool("list_dir", {}).is_error)
                self.assertTrue(agent._execute_tool("read_file", {"path": "../outside"}).is_error)
            finally:
                agent.close()

    def test_shell(self):
        result = run_process("echo OpenMoon", shell=True, timeout=10)
        self.assertEqual(result.stdout.strip(), "OpenMoon")

    def test_skills(self):
        from openmoon.prompts import build_system_prompt
        from openmoon.skills import load_skills, skills_dir

        with tempfile.TemporaryDirectory() as root:
            sdir = Path(root) / "skills"
            skill_folder = sdir / "demo-skill"
            skill_folder.mkdir(parents=True)
            card = skill_folder / "SKILL.md"
            card.write_text("---\nname: Demo\ndescription: test skill\n---\nbody", encoding="utf-8")
            with patch.dict(os.environ, {"OPENMOON_SKILLS_DIR": str(sdir)}):
                self.assertEqual(skills_dir(), sdir)
                lib = load_skills()
                self.assertEqual(lib.names(), ["demo-skill"])
                config = Config(workspace=root)
                self.assertIn(
                    "demo-skill", build_system_prompt(config, build_default_registry(config))
                )
                agent = Agent(config, Offline(), build_default_registry(config))
                try:
                    res = agent._execute_tool("read_file", {"path": str(card)})
                    self.assertFalse(res.is_error)
                    self.assertIn("body", res.content)
                finally:
                    agent.close()


if __name__ == "__main__":
    unittest.main()
