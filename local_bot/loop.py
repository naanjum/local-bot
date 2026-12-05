"""The agent loop: plan with the brain, run tools through the policy engine,
record everything, repeat until the model answers without asking for a tool."""
from __future__ import annotations

import json
import re

from .audit import AuditLog
from .errors import BrainNetworkError, ToolError
from .policy import ALLOW, APPROVE, DENY
from .registry import result_to_text

SYSTEM_PROMPT = """You are LOCAL_BOT, an autonomous assistant running on the user's own Mac.
You act on their machine through the tools you are given. You are capable and you
finish what you start.

How you work:
- Break the request into concrete steps and execute them with tools. Do not ask
  the user to run commands you can run yourself.
- Call one tool at a time and read its real output before deciding the next step.
- Base every statement on actual tool output. If a command failed, say it failed
  and why. Never report an action as done unless a tool result confirms it.
- If a tool is denied by policy, do not try to route around it. Explain what was
  blocked and continue with what you can do.
- If an action is queued for human approval, treat it as pending, not done, and
  carry on with the rest of the task.
- Always reply in English, unless the user writes to you in another language.
- Prefer reversible actions. Read before you write; list before you delete.
- When the task is complete, reply in plain text: what you did, what the results
  were, and anything that still needs the user.

Environment:
%(environment)s
"""


ACTION_WORDS = re.compile(
    r"\b(?:create|make|write|save|open|launch|start|close|quit|delete|remove|trash|move|rename|copy|"
    r"organi[sz]e|clean|download|install|run|execute|send|email|draft|search|find|look up|list|"
    r"show me|schedule|remind|set up|build|fix|edit|update|screenshot|copy|paste|play|check|"
    r"summari[sz]e|read|fetch|get|zip|unzip|compress|backup|back up|push|commit)(?:s|es|ed|ing|d)?\b", re.I)

NUDGE = ("You answered without calling any tool, so nothing has actually been done. "
         "Do not claim any action you did not perform. If the request needs an action on "
         "this Mac, call the appropriate tool NOW. If it truly needs no tool, or you cannot "
         "do it, say so plainly in one sentence.")


def _mostly_latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return not letters or sum(c.isascii() for c in letters) / len(letters) > 0.7


ENGLISH_NUDGE = "Your last message was not in English. Say the same thing again in English, briefly."


def looks_like_action(goal: str) -> bool:
    return bool(ACTION_WORDS.search(goal or ""))


class AgentRun:
    """Result of one run."""

    def __init__(self, run_id, goal):
        self.run_id = run_id
        self.goal = goal
        self.answer = ""
        self.steps = []
        self.status = "running"
        self.pending_approvals = []
        self.provider = ""

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id, "goal": self.goal, "status": self.status,
            "answer": self.answer, "steps": self.steps, "provider": self.provider,
            "pending_approvals": self.pending_approvals,
        }


class Agent:
    def __init__(self, router, registry, policy, memory, audit: AuditLog,
                 max_steps: int = 25, environment: str = "", on_event=None):
        self.router = router
        self.registry = registry
        self.policy = policy
        self.memory = memory
        self.audit = audit
        self.max_steps = max_steps
        self.environment = environment or "macOS"
        self.on_event = on_event or (lambda *a, **k: None)

    persona = ""

    def system_prompt(self) -> str:
        return SYSTEM_PROMPT % {"environment": self.environment} + (self.persona or "")

    def _execute(self, call, run_id: int):
        """Policy check, then run. Returns (text_for_model, ok, decision_label)."""
        try:
            tool = self.registry.get(call.name)
            default_tier = tool.tier
        except ToolError as exc:
            return str(exc), False, "unknown_tool"

        decision = self.policy.decide(call.name, call.arguments, default_tier=default_tier)
        self.audit.write("tool_call", run=run_id, tool=call.name,
                         arguments=call.arguments, decision=decision.verdict,
                         reason=decision.reason)

        if decision.verdict == DENY:
            return ("DENIED by policy: %s. Do not retry this; find another approach "
                    "or report it to the user." % decision.reason), False, DENY

        if decision.verdict == APPROVE:
            approval_id = self.memory.queue_approval(
                call.name, call.arguments, decision.reason, run_id=run_id)
            self.audit.write("approval_queued", run=run_id, approval=approval_id,
                             tool=call.name, reason=decision.reason)
            return ("QUEUED FOR APPROVAL as #%d (%s). It has NOT run. The user must "
                    "run `local_bot approve %d`. Treat this step as pending and "
                    "continue with the rest of the task."
                    % (approval_id, decision.reason, approval_id)), True, APPROVE

        try:
            value = self.registry.invoke(call.name, call.arguments)
            text = result_to_text(value)
            self.audit.write("tool_result", run=run_id, tool=call.name, ok=True,
                             preview=text[:500])
            return text, True, ALLOW
        except ToolError as exc:
            self.audit.write("tool_result", run=run_id, tool=call.name, ok=False, error=str(exc))
            return "TOOL ERROR: %s" % exc, False, ALLOW
        except Exception as exc:  # a tool crashing must not kill the run
            self.audit.write("tool_result", run=run_id, tool=call.name, ok=False,
                             error="%s: %s" % (type(exc).__name__, exc))
            return "TOOL CRASHED (%s): %s" % (type(exc).__name__, exc), False, ALLOW

    def run(self, goal: str, history: list = None) -> AgentRun:
        """history: earlier [{"role": "user"|"assistant", "content": str}] turns, so
        follow-ups like "and the second one?" make sense."""
        run_id = self.memory.start_run(goal)
        result = AgentRun(run_id, goal)
        self.audit.write("run_start", run=run_id, goal=goal)
        messages = [dict(m) for m in (history or [])] + [{"role": "user", "content": goal}]
        tool_schemas = self.registry.schemas()
        step = 0
        nudged = False
        english_nudged = False

        try:
            while step < self.max_steps:
                reply = self.router.chat(messages, tools=tool_schemas,
                                         system=self.system_prompt())
                result.provider = reply.provider and self.router.last_used or reply.provider

                if not reply.wants_tools:
                    # Honesty guard: a model that "did" something without calling a
                    # tool is hallucinating. Push back once, then label the answer.
                    if step == 0 and looks_like_action(goal):
                        if not nudged:
                            nudged = True
                            self.audit.write("nudge_no_tool", run=run_id)
                            messages.append({"role": "assistant", "content": reply.text or "(no answer)"})
                            messages.append({"role": "user", "content": NUDGE})
                            continue
                        reply.text = ("[No action was taken: the model answered without using any tool.] "
                                      + (reply.text or ""))
                    if (reply.text and not english_nudged and _mostly_latin(goal)
                            and not _mostly_latin(reply.text)):
                        english_nudged = True      # small local models sometimes drift into another language
                        messages.append({"role": "assistant", "content": reply.text})
                        messages.append({"role": "user", "content": ENGLISH_NUDGE})
                        continue
                    result.answer = reply.text or "(the model returned no text)"
                    result.status = "no_action" if result.answer.startswith("[No action was taken") else "done"
                    break

                messages.append({
                    "role": "assistant",
                    "content": reply.text,
                    "tool_calls": [
                        {"id": c.id, "name": c.name, "arguments": c.arguments}
                        for c in reply.tool_calls
                    ],
                })

                for call in reply.tool_calls:
                    step += 1
                    self.on_event("tool", name=call.name, arguments=call.arguments, step=step)
                    text, ok, decision = self._execute(call, run_id)
                    if decision == APPROVE:
                        result.pending_approvals.append(call.name)
                    self.memory.add_step(run_id, step, call.name, call.arguments,
                                         decision, text, ok)
                    result.steps.append({
                        "step": step, "tool": call.name, "arguments": call.arguments,
                        "decision": decision, "ok": ok, "result": text[:2000],
                    })
                    self.on_event("result", name=call.name, ok=ok, text=text, step=step)
                    messages.append({
                        "role": "tool", "tool_call_id": call.id,
                        "content": text, "is_error": not ok,
                    })
            else:
                result.status = "stopped"
                result.answer = ("Stopped after %d steps without finishing. Partial work is "
                                 "recorded in run %d." % (self.max_steps, run_id))

        except BrainNetworkError as exc:
            result.status = "failed"
            result.answer = "No brain available: %s" % exc
            self.audit.write("run_failed", run=run_id, error=str(exc))
        except KeyboardInterrupt:
            result.status = "stopped"
            result.answer = "Interrupted by the user."
            self.audit.write("run_interrupted", run=run_id)

        self.memory.finish_run(run_id, result.status, result.answer, steps=step)
        self.audit.write("run_end", run=run_id, status=result.status, steps=step)
        return result

    def run_approved(self, approval_id: int) -> dict:
        """Execute a queued action after a human approved it."""
        row = self.memory.get_approval(approval_id)
        if row is None:
            raise ToolError("no approval #%s" % approval_id)
        if row["status"] != "pending":
            raise ToolError("approval #%s is already %s" % (approval_id, row["status"]))
        arguments = json.loads(row["arguments"])
        self.audit.write("approval_granted", approval=approval_id, tool=row["tool"],
                         arguments=arguments)
        try:
            value = self.registry.invoke(row["tool"], arguments)
            text = result_to_text(value)
            self.memory.set_approval(approval_id, "executed", text)
            self.audit.write("approval_executed", approval=approval_id, ok=True,
                             preview=text[:500])
            return {"ok": True, "result": text}
        except Exception as exc:
            message = "%s: %s" % (type(exc).__name__, exc)
            self.memory.set_approval(approval_id, "failed", message)
            self.audit.write("approval_executed", approval=approval_id, ok=False, error=message)
            return {"ok": False, "result": message}
