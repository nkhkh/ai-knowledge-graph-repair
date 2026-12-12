import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

import codex_evidence_runtime as codex
import live_hybrid_evidence as live


URL = "https://en.wikipedia.org/wiki/Jamaica_Inn_(1939_film)"
ANSWER = {"verdicts": [{"claim_id": "q1#1", "verdict": "supported", "reason": "infobox"}]}


def stream(*items, answer=ANSWER, turn="turn.completed"):
    events = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    for item in items:
        events += [{"type": "item.started", "item": item}, {"type": "item.completed", "item": item}]
    if answer is not None:
        text = answer if isinstance(answer, str) else json.dumps(answer)
        events.append({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": text}})
    events.append({"type": turn, **({"usage": {}} if turn == "turn.completed" else {"error": {"message": "boom"}})})
    return "\n".join(json.dumps(e) for e in events) + "\nnot json\n"


def search(i, **action):
    return {"id": f"ws{i}", "type": "web_search", "query": action.get("query", ""), "action": action}


# Stands in for `codex`: answers `login status` from FAKE_LOGIN, otherwise checks argv and replays a stream.
FAKE = r'''
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["login", "status"]:
    code, text = os.environ["FAKE_LOGIN"].split(":", 1)
    print(text); sys.exit(int(code))
assert args[0] == "exec" and "--search" not in args and "--json" in args and os.listdir(".") == [], args
schema = json.load(open(args[args.index("--output-schema") + 1]))
assert schema["additionalProperties"] is False and "Tool mapping" in args[-1]
prompt = sys.stdin.read()
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"stdin": prompt}) + "\n")
sys.stdout.write(os.environ["FAKE_STREAM"])
'''


class CodexRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "fake_codex.py").write_text(FAKE, encoding="utf-8")
        fake = self.dir / "codex"  # shell wrapper: the venv path may contain spaces, which break a shebang
        fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.dir}/fake_codex.py" "$@"\n')
        fake.chmod(0o755)
        self.runtime = codex.CodexCLI(str(fake), schema_dir=self.dir / "schemas")
        env = {"FAKE_LOGIN": "0:Logged in using ChatGPT", "FAKE_LOG": str(self.dir / "log.jsonl"),
               "FAKE_STREAM": stream(search(1, type="open_page", url=URL))}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        for var in codex.API_KEY_VARS:
            os.environ.pop(var, None)
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_preflight_accepts_chatgpt_and_refuses_everything_else(self):
        self.assertEqual(self.runtime.preflight(), "Logged in using ChatGPT")
        for login in ("1:Not logged in", "0:Not logged in", "0:Logged in using an API key - sk-***"):
            os.environ["FAKE_LOGIN"] = login
            with self.assertRaises(codex.CodexAuthError, msg=login):
                self.runtime.preflight()
        os.environ["FAKE_LOGIN"] = "0:Logged in using ChatGPT"
        with mock.patch.dict(os.environ, {"CODEX_API_KEY": "x"}), self.assertRaises(codex.CodexAuthError):
            self.runtime.preflight()
        with self.assertRaises(codex.CodexAuthError):
            codex.CodexCLI(str(self.dir / "missing")).preflight()

    def test_command_is_sandboxed_and_schema_file_is_stable(self):
        command = self.runtime.command(live.VERIFY_SCHEMA, may_search=False, fetch_hosts=["en.wikipedia.org"])
        self.assertEqual(command[1], "exec")
        self.assertNotIn("--search", command)
        for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--json", "--skip-git-repo-check"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("-s") + 1], "read-only")
        configs = [command[i + 1] for i, arg in enumerate(command) if arg == "-c"]
        self.assertEqual(configs, ["approval_policy=never", "web_search=live", "mcp_servers={}",
                                   'tools.web_search={allowed_domains=["en.wikipedia.org"]}'])
        disabled = {command[i + 1] for i, arg in enumerate(command) if arg == "--disable"}
        self.assertTrue({"shell_tool", "unified_exec", "apps", "plugins", "multi_agent"} <= disabled)
        self.assertNotIn("code_mode_host", disabled)  # the tool transport host the live run needs
        self.assertNotIn("--model", command)
        self.assertIn("Do not run web searches", command[-1])
        self.assertIn("en.wikipedia.org", command[-1])
        again = codex.CodexCLI(self.runtime.binary, schema_dir=self.runtime.schema_dir)
        self.assertEqual(again.command(live.VERIFY_SCHEMA, may_search=False, fetch_hosts=["en.wikipedia.org"]),
                         command)
        schema_path = Path(command[command.index("--output-schema") + 1])
        nested = json.loads(schema_path.read_text())["properties"]["verdicts"]["items"]
        self.assertIs(nested["additionalProperties"], False)
        self.assertEqual(stat.S_IMODE(os.stat(self.runtime.schema_dir).st_mode), 0o700)
        self.assertEqual(len(list(self.runtime.schema_dir.iterdir())), 1)
        research = codex.CodexCLI("codex", model="gpt-x", schema_dir=self.runtime.schema_dir)
        research_cmd = research.command(live.RESEARCH_SCHEMA, may_search=True)
        self.assertEqual(research_cmd[research_cmd.index("--model") + 1], "gpt-x")
        self.assertNotIn("Do not run web searches", research_cmd[-1])
        self.assertFalse(any("allowed_domains" in arg for arg in research_cmd))

    def test_parse_maps_web_search_actions(self):
        parsed = self.runtime.parse(stream(search(1, type="search", query="Jamaica Inn 1939"),
                                           search(2, type="open_page", url=URL),
                                           search(3, type="find_in_page", url=URL, pattern="Pommer"),
                                           {"id": "ws4", "type": "web_search", "query": "q", "action": None}))
        self.assertIsNone(parsed["failure"])
        self.assertEqual(parsed["output"], ANSWER)
        self.assertEqual([c["name"] for c in parsed["calls"]], ["search", "fetch", "find_in_page", "search"])
        self.assertEqual(parsed["calls"][3]["input"], {"query": "q"})
        self.assertEqual(live.fetched_urls(parsed["calls"]), {live.norm_url(URL)})
        self.assertEqual(parsed["num_turns"], 1)
        self.assertIsNone(parsed["cost_usd"])

    def test_parse_failures_are_never_success(self):
        self.assertEqual(self.runtime.parse("")["failure"], "failed_no_result")
        self.assertEqual(self.runtime.parse(stream(answer=None))["failure"], "failed_unparsable_output")
        self.assertEqual(self.runtime.parse(stream(answer="not json"))["failure"], "failed_unparsable_output")
        failed = self.runtime.parse(stream(answer=None, turn="turn.failed"))
        self.assertEqual((failed["failure"], failed["detail"]), ("failed_model_error", "boom"))
        shell = self.runtime.parse(stream({"id": "c", "type": "command_execution", "command": "ls",
                                           "status": "completed"}))
        self.assertEqual(shell["failure"], "failed_disallowed_tool")
        # an open_page that started but never completed is not a fetch
        started_only = "\n".join(json.dumps(e) for e in [
            {"type": "thread.started"}, {"type": "item.started", "item": search(1, type="open_page", url=URL)},
            {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": json.dumps(ANSWER)}},
            {"type": "turn.completed"}])
        self.assertEqual(live.fetched_urls(self.runtime.parse(started_only)["calls"]), set())

    def test_call_model_end_to_end_with_cache(self):
        cache = self.dir / "out" / "cache" / "verify" / "inv1.json"
        args = dict(runtime=self.runtime, may_search=False, fetch_hosts=["en.wikipedia.org"], timeout=30,
                    cache_file=cache)
        first = live.call_model("CORE PROMPT", live.VERIFY_SCHEMA, **args)
        self.assertEqual((first["status"], first["cached"], first["output"]), ("ok", False, ANSWER))
        self.assertEqual(first["tool_counts"], {"fetch": {"ok": 1, "error": 0, "no_result": 0}})
        second = live.call_model("CORE PROMPT", live.VERIFY_SCHEMA, **args)
        self.assertTrue(second["cached"])
        log = [json.loads(l) for l in (self.dir / "log.jsonl").read_text().splitlines()]
        self.assertEqual(log, [{"stdin": "CORE PROMPT"}])


if __name__ == "__main__":
    unittest.main()
