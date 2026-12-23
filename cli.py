# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""POSCHAT CLI(2.4): 터미널에서 쓰는 POSCHAT.

    poschat                         대화형(현재 폴더가 작업 폴더, 에이전트가 읽고·고치고·실행)
    poschat "질문"                  한 번 실행하고 답만 출력
    git diff | poschat "커밋 메시지"  표준 입력을 질문에 붙여 한 번 실행
    poschat --chat "질문"           에이전트 없이 채팅만
    poschat -c                      이 폴더의 마지막 세션 이어 하기(2.8, -r <id>로 골라서)
    poschat -p "질문" --output-format json   스크립트·CI용(답·도구 단계·시간을 JSON으로, stream-json은 한 줄씩)

- 엔진은 앱과 같다: 에이전트 모드는 code_agent.CodeAgent(Code 화면의 에이전트), 채팅은 agent.Agent.
  설정·API 키·모델·MCP·스킬·메모리는 앱의 데이터 폴더(storage.APP_DIR)를 그대로 쓴다.
- 대화 기록은 앱의 대화 목록에 넣지 않는다(이 실행 동안만 이어진다).
- 답은 표준 출력, 진행 상황·도구 단계·승인 질문은 표준 오류로 쓴다(파이프로 답만 받을 수 있게).
- 파일 수정·명령 실행은 터미널에서 y/n으로 묻는다. 표준 입력이 파이프면 터미널(/dev/tty, Windows는 CON)에서 묻고,
  터미널이 없으면 거부한다.
- 에이전트는 작업 스레드에서 돌고, 승인 질문과 Ctrl+C는 메인 스레드가 받는다(Ctrl+C는 지금 작업만 멈춘다).
- 2.8: 세션 저장·이어 하기, 권한 규칙(--allow·--deny·.poschat/settings.json), @파일 첨부, /compact·/status·/diff·/resume,
  Tab 자동완성, --output-format json|stream-json. 보조 코드는 cli_support.py.
"""
import argparse
import json
import os
import subprocess
import time
import queue
import sys
import threading
from pathlib import Path

import app_core
import cli_support
import code_runner
import connectors
import storage
from adaptive_api import AdaptiveApi
from agent import INIT_TASK, SERVER_COMMENT_RE, Agent, discover_skills
from app_core import ConfigMixin
from version import APP_VERSION

MODES = ("plan", "ask", "auto_edit")
MODE_LABELS = {"plan": "계획(읽기만)", "ask": "매번 묻기", "auto_edit": "수정 자동(명령은 묻기)"}
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130
DETAIL_LINES = 12      # 도구 단계의 자세한 내용(diff·출력)을 몇 줄까지 보일지(-v면 전부)
MAX_STDIN = 400_000    # 표준 입력으로 받는 글의 상한(글자)
OUTPUT_FORMATS = ("text", "json", "stream-json")
COMPACT_KEEP = 2       # /compact 뒤에도 그대로 둘 최근 메시지 수

HELP_TEXT = """명령
  /help                 이 도움말
  /exit, /quit          끝내기 (Ctrl+D도 됨)
  /clear                대화 기록 지우기
  /model [ID]           모델 보기·바꾸기
  /mode [plan|ask|auto_edit]
                        권한 모드 보기·바꾸기
  /chat, /agent         채팅만 / 에이전트(작업 폴더) 모드로 바꾸기
  /skills               쓸 수 있는 스킬 목록 (/<스킬 이름> [요청]으로 실행)
  /init                 작업 폴더를 살펴 INIT.md 만들기
  /memory               메모리(memory.md) 보기
  /mcp                  MCP 서버 목록
  /status               모델·모드·작업 폴더·세션·권한 규칙·샌드박스·훅
  /resume [번호|ID]     지난 세션 목록 / 이어 하기
  /compact [지시]       지난 대화를 요약해 문맥을 줄이기
  /diff                 작업 폴더의 git 변경(diff) 보기
  /allow 규칙, /deny 규칙
                        이번 세션의 권한 규칙 더하기 (예: /allow run:pytest*)
입력
  줄 끝에 \\ 를 쓰면 다음 줄로 이어서 입력합니다.
  @경로 로 파일 내용을 요청에 붙입니다 (예: @src/app.py 설명해 줘). Tab으로 명령·경로를 채웁니다.
  작업 중 Ctrl+C는 지금 작업만 멈춥니다."""


# ---- 출력 ----

class Printer:
    """표준 출력(답)과 표준 오류(진행 상황)를 나눠 쓴다. 상태 줄은 터미널일 때만 한 줄을 덮어쓰며 보인다."""

    def __init__(self, out=None, err=None, verbose=False, color=None):
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.verbose = verbose
        tty = _isatty(self.err)
        self.color = tty and not os.environ.get("NO_COLOR") if color is None else color
        self.live = tty           # 상태 줄을 덮어쓸 수 있는지
        self._status = False
        self._lock = threading.RLock()
        self._answer = ""         # 이번 답에서 표준 출력에 이미 쓴 글
        self._answer_open = False
        self.format = "text"      # 2.8: json·stream-json이면 표준 출력에는 JSON만 쓴다
        self.events = []          # json 출력용 도구 단계 기록

    def emit(self, obj):
        """stream-json: 사건 하나를 표준 출력에 한 줄 JSON으로."""
        if self.format == "stream-json":
            with self._lock:
                self.out.write(json.dumps(obj, ensure_ascii=False) + "\n")
                self.out.flush()

    def paint(self, text, code):
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def _clear_status(self):
        if self._status:
            self.err.write("\r\033[2K")
            self.err.flush()
            self._status = False

    def status(self, text):
        if not self.live:
            return
        with self._lock:
            if self._answer_open:
                return   # 답을 쓰는 중에는 상태 줄로 덮지 않는다
            width = 100
            try:
                width = max(20, os.get_terminal_size(self.err.fileno()).columns - 2)
            except (OSError, ValueError, AttributeError):
                pass
            line = " ".join(str(text).split())
            line = "· " + (line if len(line) < width - 2 else line[:width - 3] + "…")
            self.err.write("\r\033[2K" + self.paint(line, "2"))
            self.err.flush()
            self._status = True

    def note(self, text, code="2"):
        """표준 오류에 한 줄(들) 알림."""
        with self._lock:
            self._clear_status()
            self._end_answer_line()
            self.err.write(self.paint(str(text), code) + "\n")
            self.err.flush()

    def error(self, text):
        self.note("오류: " + str(text), "31")

    def tool(self, summary, detail=""):
        if self.format != "text":
            self.events.append({"type": "tool", "summary": str(summary), "detail": str(detail or "")[:4000]})
            self.emit(self.events[-1])
        with self._lock:
            self._clear_status()
            self._end_answer_line()
            self.err.write(self.paint("● ", "36") + str(summary) + "\n")
            detail = str(detail or "").rstrip()
            if detail:
                lines = detail.splitlines()
                shown = lines if self.verbose else lines[:DETAIL_LINES]
                for line in shown:
                    self.err.write("  " + self._detail_line(line) + "\n")
                if len(shown) < len(lines):
                    self.err.write(self.paint(f"  … ({len(lines) - len(shown)}줄 더, -v로 전부 보기)", "2") + "\n")
            self.err.flush()

    def _detail_line(self, line):
        if line.startswith("+") and not line.startswith("+++"):
            return self.paint(line, "32")
        if line.startswith("-") and not line.startswith("---"):
            return self.paint(line, "31")
        if line.startswith("@@"):
            return self.paint(line, "36")
        return self.paint(line, "2")

    def run_output(self, text):
        """에이전트가 실행한 명령의 출력(실시간)."""
        with self._lock:
            self._clear_status()
            self._end_answer_line()
            self.err.write(self.paint(str(text), "2"))
            self.err.flush()

    # 답(표준 출력)은 스트리밍으로 조금씩 온다. 서버가 붙이는 <!-- … --> 주석은 보이지 않게 한다.

    @staticmethod
    def _visible(text):
        shown = SERVER_COMMENT_RE.sub("", str(text or ""))
        cut = shown.rfind("<!--")      # 아직 닫히지 않은 주석은 닫힐 때까지 보류
        if cut >= 0:
            return shown[:cut]
        for n in (3, 2, 1):            # 주석이 막 시작되는 중("<", "<!", "<!-")이면 그 조각도 보류
            if shown.endswith("<!--"[:n]):
                return shown[:-n]
        return shown

    def answer_delta(self, text):
        if self.format != "text":
            return
        with self._lock:
            shown = self._visible(text).lstrip("\n")
            if not shown.startswith(self._answer) or len(shown) == len(self._answer):
                return
            self._clear_status()
            self.out.write(shown[len(self._answer):])
            self.out.flush()
            self._answer = shown
            self._answer_open = True

    def answer_final(self, text):
        if self.format != "text":
            return
        with self._lock:
            self._clear_status()
            shown = self._visible(text).strip("\n")
            if self._answer and shown.startswith(self._answer):
                rest = shown[len(self._answer):]
            elif self._answer:
                rest = "\n" + shown   # 스트리밍한 글과 최종 답이 다르면(정리됨) 최종 답을 다시 쓴다
            else:
                rest = shown
            self.out.write(rest + "\n")
            self.out.flush()
            self._answer, self._answer_open = "", False

    def _end_answer_line(self):
        if self._answer_open:
            self.out.write("\n")
            self.out.flush()
            self._answer, self._answer_open = "", False


def _isatty(stream):
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def _enable_windows_ansi():
    if os.name == "nt":
        os.system("")  # 콘솔의 VT(ANSI) 처리를 켠다


# ---- 승인 ----

class Asker:
    """승인 질문에 답할 터미널. 표준 입력이 터미널이면 그대로, 아니면 /dev/tty(Windows는 CONIN$)를 연다."""

    def __init__(self, stdin=None, printer=None):
        self.stdin = stdin or sys.stdin
        self.printer = printer
        self._tty = None
        self._opened = False

    def _stream(self):
        if _isatty(self.stdin):
            return self.stdin
        if not self._opened:
            self._opened = True
            try:
                self._tty = open("CONIN$" if os.name == "nt" else "/dev/tty", "r", encoding="utf-8", errors="replace")
            except OSError:
                self._tty = None
        return self._tty

    def available(self):
        return self._stream() is not None

    def ask(self, prompt):
        """한 줄을 받는다. 터미널이 없으면 None. Ctrl+C는 KeyboardInterrupt로 올린다."""
        stream = self._stream()
        if stream is None:
            return None
        self.printer.err.write(prompt)
        self.printer.err.flush()
        if stream is sys.stdin:
            try:
                return input()
            except EOFError:
                return None
        line = stream.readline()
        return line.rstrip("\r\n") if line else None


class ConfirmRequest:
    def __init__(self, kind, title, detail, allow_session):
        self.kind, self.title, self.detail, self.allow_session = kind, title, detail, allow_session
        self.done = threading.Event()
        self.answer = "deny"


# ---- 세션 ----

class Session(ConfigMixin, AdaptiveApi):
    """CLI 한 번 실행 동안의 상태: 설정, 작업 폴더, 모드, 모델, 대화 기록, '이번 세션 동안 허용'."""

    def __init__(self, config, workspace=None, chat_only=False, mode="ask", model=None, printer=None, asker=None,
                 rules=None, store=None, max_steps=0, save=True, hooks=None, sandbox=None):
        self._config = config
        self._lock = threading.RLock()
        self.workspace = Path(workspace).resolve() if workspace else Path.cwd()
        self.chat_only = chat_only
        self.mode = mode if mode in MODES else "ask"
        self.thread = {"model": model} if model else {}
        self.printer = printer or Printer()
        self.asker = asker or Asker(printer=self.printer)
        self.history = []
        self.session_allow = set()
        self.ai_memory_state = None
        self._requests = queue.Queue()
        self._cancel = threading.Event()
        self._runner = None
        self._mcp = None
        self._streamed_runs = set()
        self._approved = ""       # 방금 승인한 내용(diff) — 적용 단계에서 같은 diff를 다시 보이지 않는다
        # 2.8
        self.rules = rules or cli_support.Rules()
        self._agent_rules = False   # 2.9.7: Code 에이전트 실행 중(명령 규칙은 에이전트의 allowed로 본다)
        self.store = store or cli_support.SessionStore()
        self.sid = cli_support.SessionStore.new_id()
        self.created = time.time()
        self.max_steps = int(max_steps or 0)
        self.save_sessions = bool(save)
        # 2.9
        import hooks as hooks_mod
        import sandbox as sandbox_mod

        self.hooks = hooks_mod.Hooks(hooks or {}, self.workspace, self.sid, note=lambda t: self.printer.note(t, "33"))
        self.sandbox = sandbox if sandbox in sandbox_mod.MODES else sandbox_mod.mode_of(config)

    # -- 세션 저장·이어 하기 (2.8) --

    def save(self):
        if not self.save_sessions or not self.history:
            return
        try:
            self.store.save(self.sid, {"workspace": str(self.workspace), "chat_only": self.chat_only, "mode": self.mode,
                                       "model": self.thread.get("model") or "", "title": cli_support.title_of(self.history),
                                       "created": self.created, "history": self.history})
        except (OSError, ValueError) as e:
            self.printer.note(f"세션을 저장하지 못했습니다: {e}", "33")

    def restore(self, data):
        self.sid = data["id"]
        self.created = data.get("created") or time.time()
        self.history = list(data.get("history") or [])
        if data.get("model") and self.model_ok(data["model"]):
            self.thread["model"] = data["model"]
        if data.get("mode") in MODES:
            self.mode = data["mode"]
        self.chat_only = bool(data.get("chat_only"))

    # -- 모델 --

    def model_ok(self, model):
        return model in self._model_ids(self._mode()) or self._routed_model_ok(model)

    def current_model(self):
        model = self.thread.get("model")
        if model and self._thread_routed(model):
            return model
        return self._thread_api_settings(self.thread).model

    def key_problem(self):
        """보낼 수 없으면 그 까닭(키 없음·Local Only), 아니면 빈 글."""
        model = self.thread.get("model")
        if not self._api_key() and self._api_needed(self._config, model):
            if self._mode() == "chatgpt":   # 2.9.7: 키가 아니라 앱에서 ChatGPT 로그인
                return "ChatGPT에 로그인하지 않았습니다. POSCHAT 앱 설정 → AI 모델 이용 방식 '일반 AI 모델 (GPT) — 내 ChatGPT 요금제'에서 'ChatGPT로 계속하기'를 누르세요."
            env = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}.get(self._mode(), "POSTECH_GENAI_API_KEY")
            return (self._missing_key_error().replace("설정에서", "POSCHAT 앱 설정에서")
                    + f" (또는 환경 변수 {env})")
        import adaptive_engine
        if adaptive_engine.local_only(self._config) and not self._thread_routed(model):
            return "Local Only 정책이라 Cloud 모델을 부르지 않습니다. --model auto 또는 로컬 모델(local:…)을 고르세요."
        return ""

    # -- 실행 --

    def runner(self):
        if self._runner is None:
            from code_api import CodeApi
            self._runner = code_runner.RunManager(
                on_event=self._on_run_event, log_path=str(storage.APP_DIR / "code" / "runs.jsonl"),
                secrets=lambda: CodeApi._code_secrets(self))
        return self._runner

    def _on_run_event(self, event):
        if event.get("kind") == "run_output" and not self._cancel.is_set():
            self._streamed_runs.add(event.get("id"))
            self.printer.run_output(event.get("text", ""))

    def confirm(self, kind, title, detail, remember=""):
        """에이전트 스레드에서 부른다. 메인 스레드가 터미널에서 묻고 답을 돌려준다."""
        if self._cancel.is_set():
            return False
        verdict, rule = self.rules.decide(kind, title, detail)
        if verdict == "deny":
            self.printer.note(f"규칙으로 거부했습니다({rule}): {title}", "33")
            return False
        if self._auto(kind):
            return True
        if verdict == "allow" and title == "명령 실행" and self._agent_rules:
            verdict = ""   # 2.9.7 보안: Code 에이전트의 명령은 에이전트가 규칙을 본다(allowed — 이번에 파일을 바꿨으면 다시 묻는다)
        if verdict == "allow":
            self.printer.note(f"규칙으로 허용했습니다({rule}): {title}")
            self._approved = str(detail or "")
            return True
        req = ConfirmRequest(kind, title, detail, kind not in connectors.ALWAYS_ASK)
        self._requests.put(req)
        while not req.done.wait(0.1):
            if self._cancel.is_set():
                return False
        if req.answer == "always":
            self.session_allow.add(kind)
        ok = req.answer in ("allow", "always") and not self._cancel.is_set()
        self._approved = str(detail or "") if ok else ""
        return ok

    def _rule_allows_command(self, command):
        """2.9.7: Code 에이전트가 부른다. 허용 규칙이 명령 전체와 맞고 셸 연결·여러 줄이 없을 때만 True."""
        verdict, rule = self.rules.decide("run", "명령 실행", f"{self.workspace}>\n{command}")
        if verdict == "allow":
            self.printer.note(f"규칙으로 허용했습니다({rule}): 명령 실행")
            return True
        return False

    def _auto(self, kind):
        permission = {"auto_edit": "auto_edit"}.get(self.mode, "ask")
        return app_core.auto_allowed({"permission": permission}, kind, self.session_allow)

    def _ask_confirm(self, req):
        p = self.printer
        p.tool(p.paint(f"승인 필요 — {req.title}", "33"), req.detail)
        if not self.asker.available():
            p.note("터미널이 없어 묻지 못해 거부했습니다. --mode auto_edit 또는 대화형으로 실행하세요.", "33")
            return "deny"
        choices = "[y] 예  [a] 이번 세션 동안 허용  [n] 아니오" if req.allow_session else "[y] 예  [n] 아니오"
        while True:
            line = self.asker.ask(p.paint(f"  허용할까요? {choices} > ", "33"))
            if line is None:
                return "deny"
            c = line.strip().lower()
            if c in ("y", "yes", "예", "ㅛ"):
                return "allow"
            if c in ("a", "always", "ㅁ") and req.allow_session:
                return "always"
            if c in ("", "n", "no", "아니오", "ㅜ"):
                return "deny"

    def run(self, task, forced=None, attached=()):
        """요청 하나를 실행하고 답을 돌려준다. Ctrl+C면 멈추고 None."""
        problem = self.key_problem()
        if problem:
            raise SessionError(problem)
        self._cancel.clear()
        self._streamed_runs.clear()
        result = {}

        def work():
            try:
                result["answer"] = self._work(task, forced, attached)
            except Exception as e:  # API 오류 등
                result["error"] = f"{type(e).__name__}: {e}"

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        interrupted = False
        while worker.is_alive():
            try:
                try:
                    req = self._requests.get(timeout=0.1)
                except queue.Empty:
                    continue
                req.answer = self._ask_confirm(req)
                req.done.set()
            except KeyboardInterrupt:
                if not interrupted:
                    interrupted = True
                    self._cancel.set()
                    self.printer.note("\n멈추는 중…", "33")
        worker.join()
        while not self._requests.empty():   # 멈춘 뒤 남은 질문은 거부
            req = self._requests.get_nowait()
            req.done.set()
        if interrupted:
            self.printer.note("멈췄습니다.", "33")
            return None
        if "error" in result:
            raise SessionError(result["error"])
        answer = result.get("answer") or ""
        self.history.append(storage.make_message("user", task))
        self.history.append(storage.make_message("assistant", answer))
        self.save()
        return answer

    def _agent_kwargs(self, area):
        api_key = self._api_key()
        alive = lambda: not self._cancel.is_set()  # noqa: E731
        p = self.printer

        def on_tool(summary, detail):
            if not alive() and not summary.startswith("▶"):
                return
            if summary.startswith("▶ run") and self._streamed_runs:
                detail = ""    # 출력은 이미 실시간으로 보였다
                self._streamed_runs.clear()
            if detail and self._approved and str(detail).strip() and str(detail).strip() in self._approved:
                detail = ""    # 승인할 때 이미 보인 diff
            self._approved = ""
            p.tool(summary, detail)

        def save_memory_state(state):
            self.ai_memory_state = state

        return dict(
            api_key=api_key, on_status=p.status, on_tool=on_tool, confirm=self.confirm,
            cancelled=lambda: not alive(), thread_id=None, share_threads=False,
            history_messages=int(self._config.get("history_messages", 20)),
            api_settings=self._thread_api_settings(self.thread),
            ai_memory_state=self.ai_memory_state, on_ai_memory_state=save_memory_state,
            policy=connectors.Policy(dict(self._config)),
            engine=self._make_engine(self.thread, api_key, lambda: not alive(), area=area),
            prompt_cache=__import__("adaptive_engine").settings(self._config)["prompt_cache"],
            web=app_core.web_enabled(self._config),
        )

    def mcp_manager(self):
        """MCP 서버는 세션 동안 한 번 띄워 둔다(요청마다 다시 연결하지 않는다). close()에서 끈다."""
        if self._mcp is None:
            import mcp_client
            self._mcp = mcp_client.Manager()
        return self._mcp

    def close(self):
        if self._mcp is not None:
            self._mcp.shutdown()
            self._mcp = None
        if self._runner is not None:
            for rec in self._runner.running():
                try:
                    self._runner.stop(rec.id)
                except code_runner.RunnerError:
                    pass

    def _work(self, task, forced, attached):
        """2.9: UserPromptSubmit 훅(막기·맥락 더하기), Stop 훅(피드백이면 한 번 더 일하기)."""
        self.hooks.session_id = self.sid
        if self.hooks:
            reason, extra = self.hooks.prompt(task)
            if reason:
                self.printer.note(f"훅이 요청을 막았습니다: {reason}", "33")
                return f"(사용자 훅이 요청을 막았습니다: {reason})"
            if extra:
                task = f"{task}\n\n[훅이 더한 맥락]\n{extra}"
        answer = self._work_once(self.history, task, forced, attached)
        history = list(self.history)
        for _ in range(__import__("hooks").STOP_ROUNDS):
            if not self.hooks or self._cancel.is_set():
                break
            feedback = self.hooks.stop(answer)
            if not feedback:
                break
            self.printer.tool("🪝 Stop 훅 피드백 — 이어서 고칩니다", feedback)
            history = history + [storage.make_message("user", task), storage.make_message("assistant", answer)]
            task = f"[사용자 훅(Stop)이 작업을 마치기 전에 확인을 요청했습니다]\n{feedback}\n\n위 문제를 고치고 다시 답하세요."
            forced, attached = None, ()
            answer = self._work_once(history, task, forced, attached)
        return answer

    def _work_once(self, history, task, forced, attached):
        if self.chat_only:
            agent = Agent(workspace=None, agent_mode=False, max_steps=self.max_steps or int(self._config.get("max_steps", 25)),
                          mcp=None, on_delta=self.printer.answer_delta, **self._agent_kwargs("chat"))
            agent.hooks = self.hooks if self.hooks else None
            return agent.run(history, task, forced, attached)

        from code_agent import CodeAgent

        manager = self.mcp_manager()
        use_mcp = self.mode != "plan" and not app_core.tools_blocked(self._config)
        agent = CodeAgent(
            workspace=self.workspace, agent_mode=True,
            max_steps=self.max_steps or int((self._config.get("code") or {}).get("agent_max_steps") or 40),
            mcp=(lambda: manager.ensure(self._config, str(self.workspace), self.printer.status)) if use_mcp else None,
            on_delta=None, browser=None, paper=None, review=None,
            runner=self.runner(), on_plan=None, mode=self.mode,
            project_note="터미널(POSCHAT CLI)에서 일합니다. 사용자는 답을 터미널에서 읽습니다.",
            sandbox=self.sandbox, make_engine=self._sub_engine, allowed=self._rule_allows_command,
            **self._agent_kwargs("code_agent"))
        agent.hooks = self.hooks if self.hooks else None
        self._agent_rules = True
        try:
            return agent.run(history, task, forced, attached)
        finally:
            self._agent_rules = False

    def _sub_engine(self):
        """2.9: 하위 에이전트마다 새 엔진(호출 상태를 나눠 쓰지 않게)."""
        return self._make_engine(self.thread, self._api_key(), lambda: self._cancel.is_set(), area="code_agent")

    # -- 문맥 줄이기·변경 보기 (2.8) --

    def compact(self, instruction=""):
        """지난 대화를 모델로 요약해 기록을 [요약 + 최근 COMPACT_KEEP개]로 바꾼다. 줄인 메시지 수."""
        old = self.history[:-COMPACT_KEEP] if len(self.history) > COMPACT_KEEP else []
        if not old:
            return 0
        problem = self.key_problem()
        if problem:
            raise SessionError(problem)
        transcript = "\n\n".join(f"{'사용자' if m['role'] == 'user' else '어시스턴트'}: {m['content']}" for m in old)
        prompt = ("다음 대화를 이어서 일할 수 있게 요약하세요. 사용자의 목표, 정한 결정, 바꾼 파일과 그 이유, 남은 일, 중요한 사실(경로·명령·오류)을 "
                  "빠짐없이 짧은 글머리표로 쓰세요. 인사말은 쓰지 마세요." + (f"\n특히: {instruction}" if instruction else "")
                  + "\n\n[대화]\n" + transcript[-120_000:])
        agent = Agent(workspace=None, agent_mode=False, max_steps=1, mcp=None, on_delta=None, **self._agent_kwargs("chat"))
        self.printer.status("지난 대화를 요약하는 중…")
        summary = agent._ask(prompt, purpose="chat").strip()
        if not summary:
            raise SessionError("요약을 받지 못했습니다.")
        keep = self.history[len(old):]
        self.history = [storage.make_message("user", "(앞의 대화는 아래처럼 요약했습니다.)"),
                        storage.make_message("assistant", "[이전 대화 요약]\n" + summary)] + keep
        self.save()
        return len(old)

    def git_diff(self):
        try:
            r = subprocess.run(["git", "-C", str(self.workspace), "diff", "HEAD", "--stat", "--patch", "--no-color"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SessionError(f"git을 실행하지 못했습니다: {e}")
        if r.returncode != 0:
            raise SessionError((r.stderr or "git 저장소가 아닙니다.").strip()[:300])
        return r.stdout

    # -- 슬래시 명령 --

    def skills(self):
        return discover_skills(None if self.chat_only else str(self.workspace))

    def mcp_servers(self):
        import mcp_client
        return mcp_client.Manager().specs(self._config, str(self.workspace))


class SessionError(Exception):
    pass


# ---- 대화형 ----

def _banner(session):
    p = session.printer
    where = "채팅만" if session.chat_only else f"작업 폴더 {session.workspace}"
    p.note(p.paint(f"POSCHAT {APP_VERSION}", "1") + p.paint(f"  ·  {where}  ·  모델 {session.current_model()}"
                                                          + ("" if session.chat_only else f"  ·  {MODE_LABELS[session.mode]}"), "2"), "0")
    p.note("/help 도움말 · /exit 끝내기", "2")


def _read_input(printer):
    """한 요청을 읽는다(줄 끝 \\ 로 이어 쓰기). EOF면 None."""
    lines = []
    prompt = printer.paint("> ", "1;36")
    while True:
        try:
            line = input(prompt if not lines else printer.paint(". ", "2"))
        except EOFError:
            return None if not lines else "\n".join(lines)
        if line.endswith("\\"):
            lines.append(line[:-1])
            continue
        lines.append(line)
        return "\n".join(lines)


def handle_command(session, text):
    """슬래시 명령을 처리한다. ("exit"|"handled"|"run", 요청, 스킬)."""
    p = session.printer
    cmd, _, rest = text[1:].partition(" ")
    cmd, rest = cmd.strip().lower(), rest.strip()
    if cmd in ("exit", "quit", "q"):
        return "exit", None, None
    if cmd in ("help", "?"):
        p.note(HELP_TEXT, "0")
    elif cmd == "clear":
        session.history.clear()
        session.ai_memory_state = None
        p.note("대화 기록을 지웠습니다.")
    elif cmd == "model":
        if rest:
            if not session.model_ok(rest):
                p.error(f"고를 수 없는 모델입니다: {rest}")
            else:
                session.thread["model"] = rest
                p.note(f"모델: {session.current_model()}")
        else:
            current = session.current_model()
            for model_id, label in session._models(session._mode()):
                mark = "*" if model_id == current else " "
                p.note(f" {mark} {model_id}" + (f"  ({label})" if label and label != model_id else ""), "0")
            if __import__("adaptive_engine").active(session._config):
                p.note("   auto  (PO 모드)", "0")
            p.note("/model <ID>로 바꿉니다.")
    elif cmd == "mode":
        if rest:
            if rest not in MODES:
                p.error("모드는 plan, ask, auto_edit 중 하나입니다.")
            else:
                session.mode = rest
                p.note(f"권한 모드: {MODE_LABELS[rest]}")
        else:
            p.note(f"권한 모드: {MODE_LABELS[session.mode]} (plan·ask·auto_edit)")
    elif cmd == "chat":
        session.chat_only = True
        p.note("채팅만 모드입니다(파일·명령 도구를 쓰지 않음). /agent로 돌아갑니다.")
    elif cmd == "agent":
        session.chat_only = False
        p.note(f"에이전트 모드입니다. 작업 폴더: {session.workspace}")
    elif cmd == "skills":
        skills = session.skills()
        if not skills:
            p.note("스킬이 없습니다.")
        for skill in sorted(skills.values(), key=lambda s: s.name.lower()):
            p.note(f"  /{skill.name}  " + p.paint(f"{skill.description[:90]} [{skill.source}]", "2"), "0")
    elif cmd == "memory":
        text = storage.read_memory_md().strip()
        p.note(text or "메모리가 비었습니다.", "0")
    elif cmd == "mcp":
        specs = session.mcp_servers()
        if not specs:
            p.note("MCP 서버가 없습니다.")
        for name, spec in specs.items():
            state = "켜짐" if spec.get("enabled") else "꺼짐"
            p.note(f"  {name}  " + p.paint(f"{state} · {str(spec.get('description') or '')[:80]}", "2"), "0")
        p.note(f"서버 설정: {storage.MCP_PATH}")
    elif cmd == "status":
        p.note(f"모델 {session.current_model()} · {'채팅만' if session.chat_only else MODE_LABELS[session.mode]}", "0")
        p.note(f"작업 폴더 {session.workspace}", "0")
        chars = sum(len(str(m.get('content') or '')) for m in session.history)
        p.note(f"세션 {session.sid} · 메시지 {len(session.history)}개(약 {chars:,}자)"
               + ("" if session.save_sessions else " · 저장 안 함"), "0")
        rules = session.rules.describe()
        p.note("권한 규칙: " + (", ".join(rules) if rules else "없음"), "0")
        import sandbox as sandbox_mod

        p.note("샌드박스: " + sandbox_mod.describe({"code": {"sandbox": session.sandbox}}), "0")
        hooks_on = [f"{ev} {len(items)}개" for ev, items in session.hooks.config.items() if items]
        p.note("훅: " + (", ".join(hooks_on) if hooks_on else "없음"), "0")
    elif cmd in ("resume", "sessions"):
        if rest:
            data = session.store.find(rest, str(session.workspace))
            if not data:
                p.error(f"세션을 찾지 못했습니다: {rest}")
            else:
                session.restore(data)
                p.note(f"세션 {session.sid}을(를) 이어 합니다 · 메시지 {len(session.history)}개 · {data.get('title', '')}")
        else:
            items = session.store.list(str(session.workspace), 15)
            if not items:
                p.note("이 작업 폴더의 지난 세션이 없습니다.")
            for i, d in enumerate(items, 1):
                when = time.strftime("%m-%d %H:%M", time.localtime(d.get("updated", 0)))
                p.note(f"  {i:>2}. {d['id']}  {when}  " + p.paint(f"{d.get('title') or '(제목 없음)'} · {len(d.get('history') or [])}개", "2"), "0")
            if items:
                p.note("/resume <번호|ID>로 이어 합니다.")
    elif cmd == "compact":
        try:
            n = session.compact(rest)
        except SessionError as e:
            p.error(e)
        else:
            p.note(f"지난 메시지 {n}개를 요약으로 줄였습니다." if n else "줄일 대화가 없습니다.")
    elif cmd == "diff":
        if session.chat_only:
            p.error("/diff는 에이전트 모드에서 씁니다(/agent).")
        else:
            try:
                text = session.git_diff()
            except SessionError as e:
                p.error(e)
            else:
                if not text.strip():
                    p.note("바뀐 것이 없습니다(git diff HEAD).")
                else:
                    for line in text.splitlines():
                        p.err.write(p._detail_line(line) if line[:1] in "+-@" else line)
                        p.err.write("\n")
                    p.err.flush()
    elif cmd in ("allow", "deny"):
        if not rest:
            p.note("예: /allow run:pytest*  /deny edit:secrets/**  (/status로 지금 규칙 보기)")
        else:
            try:
                session.rules.extend(*(([rest], ()) if cmd == "allow" else ((), [rest])))
            except ValueError as e:
                p.error(e)
            else:
                p.note(f"이번 세션 규칙에 더했습니다: {'허용' if cmd == 'allow' else '거부'} {rest}")
    elif cmd == "init":
        if session.chat_only:
            p.error("/init은 에이전트 모드에서 씁니다(/agent).")
        else:
            return "run", INIT_TASK + (f"\n추가 요청: {rest}" if rest else ""), None
    else:
        skill = session.skills().get(cmd)
        if skill is None:
            p.error(f"알 수 없는 명령 또는 스킬입니다: /{cmd} (/help)")
        else:
            return "run", rest or f"'{skill.name}' 스킬을 실행해 주세요.", skill
    return "handled", None, None


def interactive(session):
    _setup_readline(session)
    _banner(session)
    while True:
        try:
            text = _read_input(session.printer)
        except KeyboardInterrupt:
            session.printer.note("")
            continue
        if text is None:
            session.printer.note("")
            return EXIT_OK
        text = text.strip()
        if not text:
            continue
        forced = None
        if text.startswith("/"):
            action, task, forced = handle_command(session, text)
            if action == "exit":
                return EXIT_OK
            if action == "handled":
                continue
            text = task
        text = _with_mentions(session, text)
        try:
            answer = session.run(text, forced)
        except SessionError as e:
            session.printer.error(e)
            continue
        if answer is not None:
            session.printer.answer_final(answer)
            session.printer.note("")


def _with_mentions(session, text):
    text, used = cli_support.expand_mentions(text, session.workspace)
    if used:
        session.printer.note("붙인 파일: " + ", ".join(used))
    return text


COMMANDS = ("help", "exit", "quit", "clear", "model", "mode", "chat", "agent", "skills", "init", "memory", "mcp",
            "status", "resume", "compact", "diff", "allow", "deny")


def completions(session, line, text):
    """Tab 자동완성 후보. line은 지금까지의 줄, text는 채울 낱말."""
    if line.lstrip().startswith("/") and " " not in line.lstrip():
        names = list(COMMANDS) + sorted(session.skills())
        return ["/" + n for n in names if ("/" + n).startswith(text)]
    if line.lstrip().startswith(("/mode ",)):
        return [m for m in MODES if m.startswith(text)]
    if text.startswith("@"):
        base = Path(session.workspace)
        rel = text[1:]
        folder, _, stem = rel.rpartition("/")
        try:
            entries = sorted((base / folder).iterdir()) if (base / folder).is_dir() else []
        except OSError:
            entries = []
        out = []
        for e in entries:
            if e.name.startswith(".") and not stem.startswith("."):
                continue
            if e.name.startswith(stem):
                out.append("@" + (f"{folder}/" if folder else "") + e.name + ("/" if e.is_dir() else ""))
        return out[:200]
    return []


def _setup_readline(session=None):
    try:
        import readline
    except ImportError:   # Windows: 콘솔 자체 줄 편집을 쓴다
        return
    if session is not None:
        def complete(text, state):
            try:
                options = completions(session, readline.get_line_buffer(), text)
            except Exception:
                options = []
            return options[state] if state < len(options) else None
        readline.set_completer(complete)
        readline.set_completer_delims(" \t\n")
        readline.parse_and_bind("bind ^I rl_complete" if "libedit" in (readline.__doc__ or "") else "tab: complete")
    path = storage.APP_DIR / "cli_history"
    try:
        readline.read_history_file(str(path))
    except OSError:
        pass
    readline.set_history_length(1000)
    import atexit

    def save():
        try:
            readline.write_history_file(str(path))
        except OSError:
            pass
    atexit.register(save)


# ---- 진입점 ----

def build_parser():
    parser = argparse.ArgumentParser(
        prog="poschat", description="POSCHAT CLI — 터미널에서 POSCHAT 에이전트와 채팅",
        epilog="질문 없이 실행하면 대화형으로 시작합니다. 표준 입력을 파이프로 주면 질문에 붙여 한 번 실행합니다.")
    parser.add_argument("prompt", nargs="*", help="질문(주면 한 번 실행하고 끝)")
    parser.add_argument("-m", "--model", help="모델 ID(앱에서 고를 수 있는 모델, auto, local:<이름>)")
    parser.add_argument("-C", "--dir", help="작업 폴더(기본: 현재 폴더)")
    parser.add_argument("--chat", action="store_true", help="에이전트 없이 채팅만(파일·명령 도구를 쓰지 않음)")
    parser.add_argument("--mode", choices=MODES, default="ask",
                        help="권한 모드: plan(읽기만), ask(수정·명령 매번 묻기, 기본), auto_edit(수정은 바로, 명령은 묻기)")
    parser.add_argument("-p", "--print", dest="print_mode", action="store_true",
                        help="한 번 실행하고 끝(질문이 없으면 표준 입력을 질문으로). 스크립트·CI용")
    parser.add_argument("--output-format", choices=OUTPUT_FORMATS, default="text",
                        help="한 번 실행의 출력: text(답만), json(답·도구 단계·시간), stream-json(사건마다 한 줄 JSON)")
    parser.add_argument("-c", "--continue", dest="cont", action="store_true", help="이 작업 폴더의 마지막 세션 이어 하기")
    parser.add_argument("-r", "--resume", metavar="ID", help="세션 이어 하기(ID 앞부분)")
    parser.add_argument("--no-session", action="store_true", help="세션을 저장하지 않기")
    parser.add_argument("--allow", action="append", default=[], metavar="규칙",
                        help="묻지 않고 허용할 승인(여러 번): run:<명령 패턴>, edit:<경로 패턴>, web:<주소 패턴>. 예: --allow 'run:pytest*'")
    parser.add_argument("--deny", action="append", default=[], metavar="규칙", help="묻지 않고 거부할 승인(여러 번, allow보다 앞섬)")
    parser.add_argument("--max-steps", type=int, default=0, help="에이전트 단계 수 상한(기본: 앱 설정)")
    parser.add_argument("--sandbox", choices=("auto", "off", "strict"), default=None,
                        help="명령 샌드박스(2.9): auto(있으면 씀, 기본), off, strict(네트워크 늘 차단)")
    parser.add_argument("-v", "--verbose", action="store_true", help="도구 단계의 자세한 내용(diff·출력)을 모두 보이기")
    parser.add_argument("--no-color", action="store_true", help="색 쓰지 않기")
    parser.add_argument("--version", action="version", version=f"POSCHAT {APP_VERSION}")
    return parser


def _stdin_text(stdin):
    if _isatty(stdin):
        return ""
    try:
        data = stdin.read(MAX_STDIN + 1)
    except (OSError, ValueError):
        return ""
    if len(data) > MAX_STDIN:
        data = data[:MAX_STDIN] + "\n…(입력이 길어 뒷부분을 잘랐습니다)"
    return data


def main(argv=None, stdin=None, stdout=None, stderr=None):
    args = build_parser().parse_args(argv)
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    _enable_windows_ansi()
    printer = Printer(stdout, stderr, verbose=args.verbose, color=False if args.no_color else None)
    workspace = args.dir or os.getcwd()
    if not os.path.isdir(workspace):
        printer.error(f"작업 폴더가 없습니다: {workspace}")
        return EXIT_USAGE

    printer.format = args.output_format
    storage.ensure_dirs()
    config = storage.load_config()
    asker = Asker(stdin, printer)

    def ask_trust(allow):
        if not asker.available():
            return False
        printer.note("이 폴더의 .poschat/settings.json이 묻지 않고 허용할 규칙·실행할 훅을 정해 두었습니다:\n  " + "\n  ".join(allow), "33")
        line = asker.ask(printer.paint("  이 프로젝트 설정을 믿고 쓸까요? (파일이 바뀌면 다시 묻습니다) [y/N] > ", "33"))
        return (line or "").strip().lower() in ("y", "yes", "예", "ㅛ")

    try:
        rules = cli_support.load_rules(workspace, args.allow, args.deny, ask_trust, printer.note)
        hook_config = cli_support.load_hooks(workspace, ask_trust, printer.note)
    except ValueError as e:
        printer.error(e)
        return EXIT_USAGE
    session = Session(config, workspace, chat_only=args.chat, mode=args.mode, model=args.model,
                      printer=printer, asker=asker, rules=rules, max_steps=args.max_steps, save=not args.no_session,
                      hooks=hook_config, sandbox=args.sandbox)
    if args.model and not session.model_ok(args.model):
        printer.error(f"고를 수 없는 모델입니다: {args.model}. 대화형에서 /model로 목록을 볼 수 있습니다.")
        return EXIT_USAGE
    if args.cont or args.resume:
        data = session.store.find(args.resume, None) if args.resume else session.store.latest(str(session.workspace))
        if not data:
            printer.error("이어 할 세션이 없습니다." if args.cont else f"세션을 찾지 못했습니다: {args.resume}")
            return EXIT_USAGE
        session.restore(data)
        if args.model:
            session.thread["model"] = args.model
        printer.note(f"세션 {session.sid}을(를) 이어 합니다 · 메시지 {len(session.history)}개")

    try:
        return _run(args, session, stdin, printer)
    finally:
        session.close()


def _run(args, session, stdin, printer):
    question = " ".join(args.prompt).strip()
    piped = _stdin_text(stdin)
    if not question and not piped and (args.print_mode or args.output_format != "text"):
        printer.error("질문이 없습니다. poschat -p \"질문\" 또는 파이프로 입력을 주세요.")
        return EXIT_USAGE
    if not question and not piped:
        if not _isatty(stdin):
            printer.error("질문이 없습니다. poschat \"질문\" 또는 파이프로 입력을 주세요.")
            return EXIT_USAGE
        problem = session.key_problem()
        if problem:
            printer.error(problem)
            return EXIT_USAGE
        return interactive(session)

    if piped.strip():
        task = f"{question}\n\n[입력]\n{piped.rstrip()}" if question else piped.rstrip()
    else:
        task = question
    task = _with_mentions(session, task)
    started = time.monotonic()
    error, code = "", EXIT_OK
    try:
        answer = session.run(task)
    except SessionError as e:
        answer, error = None, str(e)
        code = EXIT_USAGE if session.key_problem() else EXIT_ERROR
        if args.output_format == "text":
            printer.error(e)
            return code
    if answer is None and not error:
        code = EXIT_INTERRUPTED
    if args.output_format == "text":
        if answer is not None:
            printer.answer_final(answer)
        return code
    result = {"type": "result", "is_error": code != EXIT_OK, "result": answer or "", "error": error or ("멈춤" if code == EXIT_INTERRUPTED else ""),
              "session_id": session.sid if session.save_sessions else None, "model": session.current_model(),
              "duration_ms": int((time.monotonic() - started) * 1000), "exit_code": code}
    if args.output_format == "json":
        result["tools"] = [e["summary"] for e in printer.events]
        printer.out.write(json.dumps(result, ensure_ascii=False) + "\n")
        printer.out.flush()
    else:
        printer.emit(result)
    return code


def run(argv=None):
    """실행 파일(main.py의 CLI 진입, python cli.py)에서 부른다. 종료 코드를 돌려준다."""
    if sys.stdout is None or sys.stdin is None:
        return EXIT_USAGE   # 창 앱 실행 파일(콘솔 없음). Windows는 poschat.exe를 쓴다
    for stream in (sys.stdout, sys.stderr):
        try:
            # Windows에서 파이프·파일로 보낼 때 cp949가 못 쓰는 글자(●·✏️ 등)로 멈추지 않게
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    try:
        return main(argv)
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(run())
