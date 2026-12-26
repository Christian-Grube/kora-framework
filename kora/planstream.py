"""Jobs out of a plan that is still being written (1.26).

The orchestrator answers with one JSON object whose "jobs" list names the jobs. Waiting for the whole object
means the first worker starts only after the last character of the plan. Read as it arrives, a job is complete
as soon as its closing brace is there, and a job that waits for nothing can start while the orchestrator is
still writing the next one. This is the idea of LLMCompiler (Kim et al., 2023), applied to KORA's plan.

JobFeed is given the text in pieces and returns each job object once, as soon as it is complete. It reads the
JSON structure itself (strings, escapes, nesting), so a "jobs" inside a text value or a brace inside a task is
not mistaken for a job. Whatever it cannot read is left to the normal reading of the finished plan.
"""
from __future__ import annotations
import json


class JobFeed:
    def __init__(self):
        self.text = ""
        self.jobs: list[dict] = []          # every complete job object found so far, in order
        self._pos = 0                       # next character to read
        self._stack: list[str] = []         # open { and [
        self._in_str = self._esc = False
        self._str_start = -1
        self._last_str = None               # the last string closed at the level of the top object: a key, maybe "jobs"
        self._jobs_depth = None             # depth of the "jobs" list once it is open
        self._obj_start = -1                # start of the job object being read
        self._started = False               # the top object has begun

    def push(self, piece: str) -> list[dict]:
        """Add text; return the job objects completed by it."""
        self.text += piece or ""
        new: list[dict] = []
        t = self.text
        while self._pos < len(t):
            ch = t[self._pos]
            if self._in_str:
                if self._esc:
                    self._esc = False
                elif ch == "\\":
                    self._esc = True
                elif ch == '"':
                    self._in_str = False
                    if len(self._stack) == 1 and self._stack[0] == "{":
                        self._last_str = t[self._str_start + 1:self._pos]
            elif ch == '"':
                self._in_str, self._str_start = True, self._pos
            elif ch == "{":
                if not self._started:
                    self._started = True
                if self._jobs_depth is not None and len(self._stack) == self._jobs_depth:
                    self._obj_start = self._pos
                self._stack.append("{")
            elif ch == "[":
                self._stack.append("[")
                if len(self._stack) == 2 and self._stack[0] == "{" and self._last_str == "jobs" and self._jobs_depth is None:
                    self._jobs_depth = len(self._stack)
            elif ch in "}]":
                if self._stack:
                    self._stack.pop()
                if ch == "}" and self._jobs_depth is not None and self._obj_start >= 0 and len(self._stack) == self._jobs_depth:
                    try:
                        j = json.loads(t[self._obj_start:self._pos + 1])
                    except json.JSONDecodeError:
                        j = None
                    if isinstance(j, dict):
                        self.jobs.append(j); new.append(j)
                    self._obj_start = -1
                if ch == "]" and self._jobs_depth is not None and len(self._stack) == self._jobs_depth - 1:
                    self._jobs_depth = -1       # the list is closed: nothing after it is a job
            elif ch == ":" or ch == ",":
                pass
            self._pos += 1
        return new
