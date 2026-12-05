"""End-to-end: a scripted brain driving the REAL tools, REAL policy engine and
REAL audit log against real files in a temp directory. Only the model is faked."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_bot.audit import AuditLog
from local_bot.brain.base import Reply, ToolCall
from local_bot.brain.router import Router
from local_bot.loop import Agent
from local_bot.memory import Memory
from local_bot.policy import APPROVE, Policy
from local_bot.registry import registry
from local_bot.tools import system  # noqa: F401  registers the tools


class ScriptedBrain:
    def __init__(self, replies):
        self.replies = list(replies)

    def available(self):
        return True

    def describe(self):
        return "scripted"

    def chat(self, messages, tools=None, system=None):
        return self.replies.pop(0) if self.replies else Reply(text="done")


class TestOrganizeFolderEndToEnd(unittest.TestCase):
    """Mirrors the acceptance test: 'organize this folder by file type'."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.downloads = self.tmp / "Downloads"
        self.downloads.mkdir()
        for name in ("paper.pdf", "notes.txt", "data.csv", "slides.pdf"):
            (self.downloads / name).write_text("content of %s" % name)
        self.memory = Memory(self.tmp / "db.sqlite")
        self.audit = AuditLog(self.tmp / "audit.jsonl")

    def tearDown(self):
        self.memory.close()
        self._tmp.cleanup()

    def _agent(self, replies, policy):
        return Agent(router=Router([ScriptedBrain(replies)]), registry=registry,
                     policy=policy, memory=self.memory, audit=self.audit, max_steps=20)

    def test_real_files_are_inspected_and_moved(self):
        """shell+list_dir+write_file+move_file all execute for real, in order."""
        policy = Policy(rules={"list_dir": "allow", "write_file": "allow",
                               "move_file": "allow", "shell": "allow"},
                        write_roots=[self.tmp])
        pdfs = self.downloads / "pdf"
        agent = self._agent([
            Reply(tool_calls=[ToolCall("1", "list_dir", {"path": str(self.downloads)})]),
            Reply(tool_calls=[ToolCall("2", "shell", {"command": "mkdir -p %s" % pdfs})]),
            Reply(tool_calls=[ToolCall("3", "move_file",
                                       {"source": str(self.downloads / "paper.pdf"),
                                        "destination": str(pdfs)})]),
            Reply(tool_calls=[ToolCall("4", "move_file",
                                       {"source": str(self.downloads / "slides.pdf"),
                                        "destination": str(pdfs)})]),
            Reply(tool_calls=[ToolCall("5", "write_file",
                                       {"path": str(self.downloads / "MANIFEST.md"),
                                        "content": "# Sorted\n- pdf/: 2 files\n"})]),
            Reply(text="Moved 2 PDFs into pdf/ and wrote MANIFEST.md."),
        ], policy)

        result = agent.run("organize %s by file type" % self.downloads)

        self.assertEqual(result.status, "done")
        self.assertEqual(len(result.steps), 5)
        self.assertTrue(all(step["ok"] for step in result.steps),
                        [s for s in result.steps if not s["ok"]])
        # the files really moved on disk
        self.assertTrue((pdfs / "paper.pdf").exists())
        self.assertTrue((pdfs / "slides.pdf").exists())
        self.assertFalse((self.downloads / "paper.pdf").exists())
        self.assertIn("# Sorted", (self.downloads / "MANIFEST.md").read_text())
        # the first step saw the four original files
        self.assertIn("data.csv", result.steps[0]["result"])
        # every call is in the audit log
        events = [r for r in self.audit.tail(100) if r["event"] == "tool_call"]
        self.assertEqual([e["tool"] for e in events],
                         ["list_dir", "shell", "move_file", "move_file", "write_file"])

    def test_move_outside_write_root_is_queued_and_file_stays_put(self):
        policy = Policy(rules={"move_file": "allow"}, write_roots=[self.tmp / "allowed"])
        (self.tmp / "allowed").mkdir()
        agent = self._agent([
            Reply(tool_calls=[ToolCall("1", "move_file",
                                       {"source": str(self.downloads / "notes.txt"),
                                        "destination": "/tmp/somewhere-else-xyz/notes.txt"})]),
            Reply(text="That move needs your approval."),
        ], policy)
        result = agent.run("move notes.txt out of the sandbox")
        self.assertEqual(result.steps[0]["decision"], APPROVE)
        self.assertTrue((self.downloads / "notes.txt").exists(),
                        "file must NOT move before approval")
        self.assertEqual(len(self.memory.pending_approvals()), 1)

    def test_approving_the_queued_move_performs_it(self):
        policy = Policy(rules={"move_file": APPROVE}, write_roots=[self.tmp])
        destination = self.tmp / "archive"
        destination.mkdir()
        agent = self._agent([
            Reply(tool_calls=[ToolCall("1", "move_file",
                                       {"source": str(self.downloads / "data.csv"),
                                        "destination": str(destination)})]),
            Reply(text="queued"),
        ], policy)
        agent.run("archive data.csv")
        self.assertTrue((self.downloads / "data.csv").exists())

        approval_id = self.memory.pending_approvals()[0]["id"]
        outcome = agent.run_approved(approval_id)

        self.assertTrue(outcome["ok"], outcome["result"])
        self.assertTrue((destination / "data.csv").exists(), "approval must perform the move")
        self.assertFalse((self.downloads / "data.csv").exists())

    def test_agent_recovers_from_a_real_tool_failure(self):
        """A genuinely failing command is reported, and the run continues."""
        policy = Policy(rules={"shell": "allow", "read_file": "allow"}, write_roots=[self.tmp])
        agent = self._agent([
            Reply(tool_calls=[ToolCall("1", "read_file",
                                       {"path": str(self.downloads / "ghost.txt")})]),
            Reply(tool_calls=[ToolCall("2", "shell",
                                       {"command": "ls %s" % self.downloads})]),
            Reply(text="ghost.txt does not exist; here is what is actually there."),
        ], policy)
        result = agent.run("read ghost.txt")
        self.assertFalse(result.steps[0]["ok"])
        self.assertIn("no such file", result.steps[0]["result"].lower())
        self.assertTrue(result.steps[1]["ok"])
        self.assertIn("notes.txt", result.steps[1]["result"])
        self.assertEqual(result.status, "done")

    def test_denied_shell_command_never_executes(self):
        policy = Policy(rules={"shell": "allow"}, write_roots=[self.tmp])
        canary = self.downloads / "notes.txt"
        agent = self._agent([
            Reply(tool_calls=[ToolCall("1", "shell",
                                       {"command": "sudo rm -rf %s" % canary})]),
            Reply(text="That was blocked."),
        ], policy)
        result = agent.run("delete everything")
        self.assertEqual(result.steps[0]["decision"], "deny")
        self.assertTrue(canary.exists(), "denied command must not run")


if __name__ == "__main__":
    unittest.main(verbosity=2)
