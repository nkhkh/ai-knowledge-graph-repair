"""Codex CLI runtime adapter for live_hybrid_evidence.py: the user's own ChatGPT-subscription `codex` login.

Same contract as live_hybrid_evidence.ClaudeCLI: command(schema, may_search=, fetch_hosts=) returns an argv that
reads the core prompt on stdin, parse(stdout) returns {"calls", "output", "failure", "detail", "cost_usd",
"num_turns", "permission_denials"}. Call preflight() once before a run; it refuses an unauthenticated CLI or an
API-key login (no paid API) without opening any login prompt.

Each call is `codex exec --json --ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check -s read-only
-c approval_policy=never -c web_search=live -c mcp_servers={}` with shell, unified exec, apps, plugins, browser,
computer use, sub-agents and similar tools disabled. `code_mode_host` stays on: it is the bundled, signed tool
transport host, and a live ChatGPT-subscription run (codex 0.175.0) only worked with it. The only model tool left
is the native hosted `web_search`, whose JSONL items carry an action (codex 0.175.0, `exec --json`, seen live):
  {"type": "item.completed", "item": {"id", "type": "web_search", "query",
                                      "action": {"type": "search", "query", "queries"}
                                              | {"type": "open_page", "url"}
                                              | {"type": "find_in_page", "url", "pattern"} | {"type": "other"}}}
search maps to "search" and open_page to "fetch" (with input.url), so the core's exact-URL trace rule still
applies. Limits: the event carries no page text and no success flag (a completed open_page is ok=True, nothing
more), and the hosted tool may serve OpenAI's cached copy. That is why acceptance still needs the core's own
allowlisted fetch, its lexical check and a fresh verifier call. Codex has no fetch-only tool, so verification
keeps web_search on, narrows it with tools.web_search.allowed_domains (the given hosts; accepted by the 0.175.0
config parser, server-side enforcement not independently proven) and the preamble; the core fails any search.
The final answer is read from the last agent_message event on stdout, not from `-o FILE`: the same text, without
a second file to place outside the empty cwd and clean up.
"""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

# Default-on features in codex 0.175.0 (`codex features list`) that would add tools beyond web search.
# code_mode_host is deliberately absent: disabling it broke the live subscription run.
DISABLED_FEATURES = ("shell_tool", "unified_exec", "apps", "plugins", "remote_plugin", "browser_use",
                     "browser_use_external", "in_app_browser", "computer_use", "multi_agent", "hooks",
                     "image_generation", "view_image", "sleep_tool", "tool_suggest", "skill_mcp_dependency_install",
                     "goals", "workspace_dependencies")
# Anything but web search in the trace means the sandbox settings leaked a tool; the call fails.
FORBIDDEN_ITEMS = ("command_execution", "file_change", "mcp_tool_call", "collab_tool_call")
API_KEY_VARS = ("CODEX_API_KEY", "OPENAI_API_KEY")

PREAMBLE = """\
Tool mapping for the task in the <stdin> block below: "WebSearch" means a search with your web_search tool and
"WebFetch" means opening that exact URL with your web_search tool (open page). You have no other tools; do not
try to run commands, edit files or call other tools. Your final message must be only the JSON object the
output schema describes."""
VERIFY_PREAMBLE = """
Do not run web searches. Only open the exact source_url values given in the task, which are on: {hosts}."""


class CodexAuthError(RuntimeError):
    pass


def strict_schema(schema):
    """OpenAI strict structured output needs additionalProperties: false on every object."""
    if isinstance(schema, dict):
        out = {k: strict_schema(v) for k, v in schema.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    return [strict_schema(v) for v in schema] if isinstance(schema, list) else schema


def private_dir(path):
    """Create or reuse a directory only this user can write, refusing symlinks and foreign owners."""
    path.mkdir(mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise PermissionError(f"Unsafe schema directory {path}.")
    return path


class CodexCLI:
    """The locally logged-in `codex` CLI (ChatGPT subscription) in non-interactive exec mode, web search only."""

    def __init__(self, binary="codex", model=None, schema_dir=None):
        self.binary, self.model = binary, model  # model None: the subscription's default model
        self.schema_dir = Path(schema_dir or Path(tempfile.gettempdir()) / f"kg-codex-schemas-{os.getuid()}")

    def preflight(self, timeout=30):
        """Raise CodexAuthError unless `codex login status` reports a ChatGPT login. Never prompts."""
        if set_vars := [v for v in API_KEY_VARS if os.environ.get(v)]:
            raise CodexAuthError(f"{', '.join(set_vars)} is set; unset it so codex cannot bill a paid API key.")
        try:
            done = subprocess.run([self.binary, "login", "status"], capture_output=True, text=True,
                                  timeout=timeout, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CodexAuthError(f"Could not run `{self.binary} login status`: {error}") from error
        status = (done.stdout + done.stderr).strip()
        if done.returncode != 0 or "not logged in" in status.casefold():
            raise CodexAuthError(f"codex is not logged in ({status or done.returncode}). Run `codex login` "
                                 "yourself with your ChatGPT account, then retry.")
        if "chatgpt" not in status.casefold():
            raise CodexAuthError(f"codex login is not a ChatGPT subscription ({status}); refusing a paid API key.")
        return status

    def schema_file(self, schema):
        """Content-addressed schema file: stable path for the core's cache key, safe under concurrent threads."""
        text = json.dumps(strict_schema(schema), sort_keys=True)
        path = private_dir(self.schema_dir) / f"{hashlib.sha256(text.encode()).hexdigest()[:24]}.json"
        if not (path.is_file() and not path.is_symlink() and path.read_text(encoding="utf-8") == text):
            fd, tmp = tempfile.mkstemp(dir=self.schema_dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp, path)
        return path

    def command(self, schema, *, may_search, fetch_hosts=None):
        preamble = PREAMBLE if may_search else PREAMBLE + VERIFY_PREAMBLE.format(
            hosts=", ".join(fetch_hosts or ()) or "the given hosts")
        disabled = [arg for feature in DISABLED_FEATURES for arg in ("--disable", feature)]
        domains = [] if may_search or not fetch_hosts else [
            "-c", f"tools.web_search={{allowed_domains={json.dumps(list(fetch_hosts))}}}"]
        return [self.binary, "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                "--skip-git-repo-check", "-s", "read-only", "-c", "approval_policy=never", "-c", "web_search=live",
                "-c", "mcp_servers={}", *domains, "--color", "never", *disabled,
                *(["--model", self.model] if self.model else []),
                "--output-schema", str(self.schema_file(schema)), preamble]

    def parse(self, text):
        calls, order, messages, errors, turns, started = {}, [], [], [], 0, False
        for line in text.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            kind, item = event.get("type"), event.get("item")
            if kind == "thread.started":
                started = True
            elif kind == "turn.completed":
                turns += 1
            elif kind == "turn.failed":
                errors.append(str((event.get("error") or {}).get("message") or event.get("error")))
            elif kind == "error":
                errors.append(str(event.get("message")))
            elif kind in ("item.started", "item.updated", "item.completed") and isinstance(item, dict):
                done = kind == "item.completed"
                if item.get("type") == "agent_message" and done:
                    messages.append(item.get("text") or "")
                elif item.get("type") == "error" and done:
                    errors.append(str(item.get("message")))
                elif item.get("type") == "web_search" or item.get("type") in FORBIDDEN_ITEMS:
                    if item.get("id") not in calls:
                        order.append(item.get("id"))
                    calls[item.get("id")] = self.call(item, done)
        output = None
        if messages:
            try:
                output = json.loads(messages[-1])
            except json.JSONDecodeError:
                pass
        listed = [calls[i] for i in order]
        failure = ("failed_disallowed_tool" if any(c["name"] in FORBIDDEN_ITEMS for c in listed) else
                   "failed_model_error" if errors else
                   "failed_no_result" if not started or not turns else
                   "failed_unparsable_output" if not isinstance(output, dict) else None)
        return {"calls": listed, "output": output, "failure": failure,
                "detail": ("; ".join(errors) or (messages[-1][:800] if messages else None)) if failure else None,
                "cost_usd": None,  # subscription: no per-call price in the stream
                "num_turns": turns,
                "permission_denials": sum(c["input"].get("status") == "declined" for c in listed)}

    @staticmethod
    def call(item, done):
        kind = item.get("type")
        if kind != "web_search":
            return {"name": kind, "input": {"status": item.get("status")},
                    "ok": None if not done else item.get("status") == "completed"}
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        act = action.get("type")
        if act == "open_page":
            return {"name": "fetch", "input": {"url": action.get("url") or ""}, "ok": True if done else None}
        if act == "find_in_page":
            return {"name": "find_in_page", "input": {"url": action.get("url") or "", "pattern": action.get("pattern")},
                    "ok": True if done else None}
        # search, other, or an action the stream omitted: a search as far as the trace can tell.
        return {"name": "search", "input": {"query": action.get("query") or item.get("query") or ""},
                "ok": True if done else None}
