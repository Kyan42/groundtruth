import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import groundtruth
from service import codex
from service.harness import Draft
from service.server import make_server


class CodexVerifier(unittest.TestCase):
    def test_draft_uses_codex_with_only_its_submit_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Draft({"said": "Remove an item."}, "codex-model", Path(tmp), "http://127.0.0.1:8790", verifier="codex")
            with mock.patch.object(codex, "run", return_value={"error": "fake failure"}) as run:
                draft, _, cause = job.work()
            self.assertIsNone(draft)
            self.assertEqual(cause, "fake failure")
            self.assertIsNone(job.conv)
            _, system, model, _, _, mcp = run.call_args.args
            self.assertEqual(model, "codex-model")
            self.assertEqual(mcp["env"]["GT_ROLE"], "draft")
            self.assertEqual(mcp["env"]["GT_MAX_TOOL_CALLS"], "12")
            config = tomllib.loads("\n".join(codex.configuration(system, mcp)))
            self.assertEqual(set(config["mcp_servers"]), {"gt"})
            self.assertEqual(config["mcp_servers"]["gt"]["enabled_tools"], ["submit_draft"])
            self.assertEqual(config["mcp_servers"]["gt"]["default_tools_approval_mode"], "approve")
            self.assertNotIn(job.token, json.dumps(config))
            self.assertEqual(config["permissions"]["groundtruth"]["filesystem"][":root"], "deny")
            self.assertFalse(config["features"]["shell_tool"])

    def test_short_label_has_no_mcp_tools(self):
        config = tomllib.loads("\n".join(codex.configuration("label this hit", None)))
        self.assertEqual(config["mcp_servers"], {})

    def test_codex_errors_and_final_text(self):
        output = "\n".join(json.dumps(event) for event in [
            {"type": "thread.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
            {"type": "turn.completed", "usage": {"input_tokens": 17, "output_tokens": 1}},
        ])
        self.assertEqual(codex.decode_result(output, "", 0),
                         {"result": "done", "usage": {"input_tokens": 17, "output_tokens": 1}})
        failure = json.dumps({"type": "turn.failed", "error": {"message": "sign in first"}})
        self.assertEqual(codex.decode_result(failure, "", 1), {"error": "Codex: sign in first"})

    def test_rejects_hosted_codex(self):
        with self.assertRaisesRegex(ValueError, "local verifier service"):
            make_server(hosted=True, verifier="codex")

    def test_verifier_home_cannot_have_global_instructions(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GT_CODEX_HOME": tmp}):
            self.assertEqual(codex.verifier_home(), Path(tmp).resolve())
            (Path(tmp) / "AGENTS.md").write_text("Builder instructions")
            with self.assertRaisesRegex(ValueError, "Codex would load .*AGENTS.md"):
                codex.verifier_home()

    def test_explicit_choice_does_not_silently_reuse_another_verifier(self):
        said = []
        with mock.patch.object(groundtruth, "health", return_value=("service", {"version": "3", "model": "claude"})):
            self.assertFalse(groundtruth.bring_up(verifier="codex", say=said.append))
        self.assertIn("claude is already running", said[0])


if __name__ == "__main__":
    unittest.main()
