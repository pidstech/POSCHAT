# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""로컬 모델 간편 설정(2.6): 이 PC 사양에 맞는 모델을 추천하고, 버튼 하나로 Ollama 설치 → 모델 받기 → 설정까지 한다.

- 추천 목록(RECOMMENDED)은 Ollama 공개 저장소에서 2026-12-20에 크기·라이선스를 확인한 모델만 둔다(모두 Apache-2.0).
- 2.7 MAMBA: 하이브리드 Mamba 모델(Granite 4.0 -h, Nemotron 3 Nano). 고를 수만 있고 자동 추천하지 않는다.
- 2.9.12 CODING: 다른 일은 덜해도 코딩을 잘하는 모델(사용자 요청). 받으면 '코딩 담당'(roles.code)이 되어 PO 모드의 코드 작업·
  Code 화면을 맡는다(기본 로컬 모델은 그대로). 이 PC에 맞는 것 하나에 '코딩 추천'을 단다(coding_pick).
  실제로 받기 전에는 local_ai.pull_preview로 크기를 다시 확인한다.
- 추천 기준(recommend): 모델 실행에 드는 메모리(local_ai.estimate_memory)가 '이 PC에서 빠르게 쓸 수 있는 메모리' 안에 드는 가장 큰 모델.
  · NVIDIA GPU: VRAM 전체의 95%  · Apple Silicon: RAM 전체의 65%(통합 메모리)
  · 그 밖(CPU만): RAM 전체의 50%, 그리고 CPU로는 큰 모델이 너무 느려 CPU_CAP까지만.
  남은 RAM(ram_available)은 그때그때 바뀌므로 추천에는 전체 RAM을 쓴다.
- Ollama 설치: Windows는 공식 설치 파일(OllamaSetup.exe)을 받아 Authenticode 서명(유효 + 서명자 Ollama)을 확인한 뒤
  조용히(/SILENT) 설치한다. macOS·Linux는 공식 다운로드 페이지를 열어 사용자가 설치하게 한다(needs_manual).
- 설정 주소가 이 PC(127.0.0.1·localhost)가 아니면 설치·실행하지 않는다(원격 Ollama는 사용자가 관리).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import requests

import local_ai

GB = 2**30
CPU_CAP = 5 * GB                  # GPU 없이 CPU로 돌릴 때 추천하는 모델 메모리 상한(이보다 크면 답이 너무 느리다)
CODING_CPU_DENSE = 6 * GB         # 2.9.12 코딩 모델(통짜)을 CPU로: 7B까지(그보다 크면 한 단계에 몇 분)
OLLAMA_PAGE = "https://ollama.com/download"
OLLAMA_WIN_SETUP = "https://ollama.com/download/OllamaSetup.exe"
LINUX_INSTALL = "curl -fsSL https://ollama.com/install.sh | sh"
START_WAIT = 60                   # Ollama를 켠 뒤 응답을 기다리는 시간(초)

# 작은 것부터. size는 받을 크기(바이트, 2026-12-20 저장소 기준), 모두 이미지 입력 가능(projector 포함), Apache-2.0
RECOMMENDED = [
    {"id": "qwen3.5:0.8b", "name": "Qwen3.5 0.8B", "size": int(1.23 * GB), "tier": "아주 가벼움",
     "note": "메모리가 아주 적은 PC용. 짧은 요약·번역 정도"},
    {"id": "qwen3.5:2b", "name": "Qwen3.5 2B", "size": int(2.50 * GB), "tier": "가벼움",
     "note": "GPU 없는 RAM 8GB 노트북에 알맞음. 요약·번역·분류"},
    {"id": "qwen3.5:4b", "name": "Qwen3.5 4B", "size": int(3.10 * GB), "tier": "기본",
     "note": "GPU 없는 RAM 16GB 이상 PC에 권장. 일상 대화·요약·간단한 글쓰기"},
    {"id": "qwen3.5:9b", "name": "Qwen3.5 9B", "size": int(6.10 * GB), "tier": "표준",
     "note": "NVIDIA GPU 8GB 이상. 더 정확한 답"},
    {"id": "gemma4:12b", "name": "Gemma 4 12B", "size": int(7.47 * GB), "tier": "고급",
     "note": "NVIDIA GPU 12GB 이상이나 Apple Silicon 16GB 이상. 한국어 글쓰기·긴 문서"},
    {"id": "qwen3.5:27b", "name": "Qwen3.5 27B", "size": int(16.28 * GB), "tier": "최고",
     "note": "NVIDIA GPU 24GB 이상이나 Apple Silicon 32GB 이상. 가장 좋은 품질"},
]
LICENSE = "Apache-2.0"

# 2.7 Mamba 계열(하이브리드 Mamba-2 + 어텐션): 문맥이 길어도 메모리가 덜 늘어 긴 문서·대화에 강하다. 이미지는 읽지 못한다.
# 자동 추천에는 넣지 않고(이미지 입력·한국어 품질이 위 목록과 다르다) 사용자가 고를 수 있게만 보인다.
# 2026-12-20 Ollama 공개 저장소·모델 카드 확인. moe는 실행할 때 쓰는 매개변수가 작아 CPU로도 빠르다.
MAMBA = [
    {"id": "granite4:micro-h", "name": "Granite 4.0 Micro (Mamba)", "size": int(1.9e9), "tier": "Mamba · 가벼움",
     "license": "Apache-2.0", "vision": False, "korean": True,
     "note": "IBM 3B. 문맥 최대 1M 토큰, 한국어 공식 지원. 긴 문서 요약·검색에 가벼움"},
    {"id": "granite4:tiny-h", "name": "Granite 4.0 Tiny (Mamba)", "size": int(4.2e9), "tier": "Mamba · 기본",
     "license": "Apache-2.0", "vision": False, "korean": True, "moe": True,
     "note": "IBM 7B(실행 1B, MoE). GPU 없는 PC에서도 빠르고 긴 문서에 강함. 한국어 공식 지원"},
    {"id": "granite4:small-h", "name": "Granite 4.0 Small (Mamba)", "size": int(19e9), "tier": "Mamba · 고급",
     "license": "Apache-2.0", "vision": False, "korean": True, "moe": True,
     "note": "IBM 32B(실행 9B, MoE). GPU 24GB 이상이나 Apple Silicon 32GB 이상. 도구 호출·긴 문서"},
    {"id": "nemotron-3-nano:30b", "name": "Nemotron 3 Nano 30B (Mamba)", "size": int(24e9), "tier": "Mamba · 최고",
     "license": "NVIDIA Open Model License", "vision": False, "korean": False, "moe": True,
     "note": "NVIDIA 30B(실행 3.5B, MoE). 추론·수학·코드가 강함(GPQA 73, AIME25 89). 한국어는 공식 지원 언어가 아님. "
             "RAM·통합 메모리 32GB 이상"},
]

# 2.9.12 코딩 전용(사용자 요청: "딴건 잘 못해도 코딩은 엄청 잘하는 모델"). 2026-12-23 Ollama 공개 저장소에서 크기·라이선스 확인
# (devstral-small-2는 저장소에 라이선스 파일이 없고 모델 페이지에 Apache 2.0). 작은 것부터 — coding_pick이 맞는 것 중 가장 큰 것을 고른다.
CODING = [
    {"id": "qwen2.5-coder:7b", "name": "Qwen2.5 Coder 7B", "size": 4_683_087_074, "tier": "코딩 · 가벼움",
     "license": "Apache-2.0", "vision": False, "korean": True,
     "note": "코딩 전용. RAM 8GB 노트북에서도 돌아감. 코드 작성·수정·설명(문맥 32K, 2024년 모델)"},
    {"id": "qwen2.5-coder:14b", "name": "Qwen2.5 Coder 14B", "size": 8_988_123_810, "tier": "코딩 · 기본",
     "license": "Apache-2.0", "vision": False, "korean": True,
     "note": "코딩 전용. RAM 16GB 노트북에 알맞음. 7B보다 정확한 코드"},
    {"id": "gpt-oss:20b", "name": "gpt-oss 20B", "size": 13_793_441_427, "tier": "코딩 · 표준",
     "license": "Apache-2.0", "vision": False, "korean": True, "moe": True, "think_levels": True,
     "note": "OpenAI 공개 모델(MoE, 실행 약 3.6B)이라 GPU 없이도 빠름. 코딩·도구 호출에 강함. RAM 16GB면 다른 앱을 줄여야 빠듯하게 돎"},
    {"id": "devstral-small-2:24b", "name": "Devstral Small 2 24B", "size": 15_177_373_679, "tier": "코딩 · 고급",
     "license": "Apache-2.0", "vision": True, "korean": True,
     "note": "Mistral의 코딩 에이전트 모델(SWE-bench Verified 65.8%, Mistral 발표). 통짜 24B라 NVIDIA GPU 24GB 이상이나 Apple Silicon 32GB 이상"},
    {"id": "qwen3-coder:30b", "name": "Qwen3 Coder 30B", "size": 18_556_700_222, "tier": "코딩 · 최고",
     "license": "Apache-2.0", "vision": False, "korean": True, "moe": True,
     "note": "코딩 전용 MoE(실행 3.3B)라 빠름. RAM 32GB 노트북이나 Apple Silicon 32GB 이상"},
]

# 2.7 Auto 판정(adaptive_gate)용 작은 모델. 대화 모델이 이보다 크면 함께 받아 roles.gate로 정한다
GATE_MODEL = "qwen3.5:0.8b"
GATE_SELF = ("qwen3.5:0.8b", "qwen3.5:2b")   # 이 대화 모델은 그 자체로 판정에 쓴다(따로 받지 않음)


def gate_for(model):
    """대화 모델 → 판정 모델(따로 받을 것이 없으면 model 그대로)."""
    return model if model in GATE_SELF else GATE_MODEL


class SetupError(Exception):
    """kind: needs_manual(사용자가 직접 설치) | remote(원격 주소) | install | start | disk | model | cancelled"""

    def __init__(self, message, kind="install", **extra):
        super().__init__(message)
        self.kind = kind
        self.extra = extra


# ---- 추천 ----

def fast_budget(res):
    """(빠르게 쓸 수 있는 메모리 바이트, 방식 'gpu'|'apple'|'cpu', 설명)."""
    res = res or {}
    total = res.get("ram_total") or 0
    vram = max((g.get("vram_total") or 0 for g in res.get("gpus") or []), default=0)
    if vram >= 3 * GB:
        name = next((g.get("name") for g in res["gpus"] if (g.get("vram_total") or 0) == vram), "GPU")
        return int(vram * 0.95), "gpu", f"{name} (VRAM {vram / GB:.0f}GB)"
    if res.get("apple_silicon") and total:
        return int(total * 0.65), "apple", f"Apple Silicon 통합 메모리 {total / GB:.0f}GB"
    if total:
        return min(int(total * 0.5), CPU_CAP), "cpu", f"GPU 없이 CPU로 실행 (RAM {total / GB:.0f}GB)"
    return local_ai.CONSERVATIVE_BUDGET, "cpu", "사양을 알아내지 못해 보수적으로 봄"


def coding_room(res, budget, mode, m):
    """2.9.12 코딩 모델이 이 PC에서 쓸 만한 메모리. 코딩은 조금 느려도 받아들이므로 CPU에서는 RAM을 더 쓴다:
    통짜 모델은 RAM 70%와 6GB(7B) 중 작은 쪽, MoE는 RAM 75%까지. GPU·Apple Silicon은 대화 모델과 같은 기준."""
    if mode != "cpu":
        return budget
    total = (res or {}).get("ram_total") or 0
    if not total:
        return budget
    return int(total * 0.75) if m.get("moe") else min(int(total * 0.7), CODING_CPU_DENSE)


def recommend(res, disk_free=None, num_ctx=8192):
    """{"budget", "mode", "basis", "pick", "options"}. options의 각 모델에 need(메모리 추정)·fits·disk_ok를 붙인다."""
    budget, mode, basis = fast_budget(res)
    # MoE는 메모리는 전체만큼 들지만 실행은 일부만 하므로, CPU 속도 상한(CPU_CAP) 대신 RAM 절반까지 본다
    moe_budget = int(((res or {}).get("ram_total") or 0) * 0.5) if mode == "cpu" else budget
    options = []
    for m in RECOMMENDED + CODING + MAMBA:
        need = local_ai.estimate_memory(m["size"], num_ctx)
        disk_ok = disk_free is None or disk_free >= m["size"] + 2 * GB   # 받는 동안 쓰는 여유 공간
        room = max(budget, moe_budget) if m.get("moe") else budget
        if m in CODING:
            room = coding_room(res, budget, mode, m)
        options.append({"license": LICENSE, "vision": True, "korean": True, "family": "transformer", **m,
                        **({"family": "mamba"} if m in MAMBA else {}), **({"family": "coding"} if m in CODING else {}),
                        "need": need, "fits": need <= room, "disk_ok": disk_ok, "size_label": f"{m['size'] / GB:.1f}GB"})
    fitting = [o for o in options if o["fits"] and o["disk_ok"] and o["family"] == "transformer"]   # 자동 추천은 기존 목록에서만
    pick = fitting[-1]["id"] if fitting else (options[0]["id"] if options[0]["disk_ok"] else "")
    coders = [o for o in options if o["family"] == "coding" and o["fits"] and o["disk_ok"]]
    coding_pick = coders[-1]["id"] if coders else ""     # 2.9.12: 이 PC에 맞는 가장 큰 코딩 모델
    for o in options:
        o["recommended"] = o["id"] == pick
        o["coding_recommended"] = o["id"] == coding_pick
    if mode == "cpu" and res and res.get("ram_total"):
        why = "GPU가 없어 CPU로 돌리므로, 답이 너무 느리지 않은 크기까지만 권합니다."
    elif mode == "gpu":
        why = "모델 전체가 GPU 메모리에 들어가는 가장 큰 모델입니다(그래야 빠릅니다)."
    elif mode == "apple":
        why = "통합 메모리의 65% 안에 드는 가장 큰 모델입니다(다른 앱이 쓸 몫을 남깁니다)."
    else:
        why = "사양을 몰라 작은 모델을 권합니다."
    if not pick:
        why = "디스크 공간이 모자라 받을 수 있는 모델이 없습니다. 공간을 비운 뒤 다시 여세요."
    return {"budget": budget, "mode": mode, "basis": basis, "why": why, "pick": pick, "coding_pick": coding_pick, "options": options}


def find(model_id):
    return next((m for m in RECOMMENDED + MAMBA + CODING if m["id"] == model_id), None)


def is_coding(model_id):
    """2.9.12: 코딩 전용 목록의 모델인지(받으면 코딩 담당 roles.code로 정한다)."""
    return any(m["id"] == model_id for m in CODING)


# ---- Ollama 찾기·켜기·설치 ----

def is_loopback(endpoint):
    host = (urlsplit(endpoint or local_ai.DEFAULT_ENDPOINT).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def ollama_paths():
    """이 PC에 설치된 Ollama 실행 파일 후보(있는 것만). [(종류 'app'|'cli', 경로)]"""
    found = []
    if os.name == "nt":
        base = os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs", "Ollama")
        for kind, name in (("app", "ollama app.exe"), ("cli", "ollama.exe")):
            p = os.path.join(base, name)
            if os.path.isfile(p):
                found.append((kind, p))
    elif sys.platform == "darwin":
        for p in ("/Applications/Ollama.app", os.path.expanduser("~/Applications/Ollama.app")):
            if os.path.isdir(p):
                found.append(("app", p))
    cli = shutil.which("ollama")
    if cli and not any(p == cli for _, p in found):
        found.append(("cli", cli))
    return found


def _detached(cmd):
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def start_ollama(paths=None):
    """설치된 Ollama를 켠다. 켤 수 있는 것이 없으면 False."""
    paths = ollama_paths() if paths is None else paths
    app = next((p for k, p in paths if k == "app"), None)
    cli = next((p for k, p in paths if k == "cli"), None)
    try:
        if app and sys.platform == "darwin":
            _detached(["open", "-a", app])
        elif app:
            _detached([app])
        elif cli:
            _detached([cli, "serve"])
        else:
            return False
    except OSError:
        return False
    return True


def verify_windows_signature(path):
    """Authenticode 서명이 유효하고 서명자가 Ollama인지. (ok, 설명). 경로는 환경 변수로 넘겨 명령에 끼워 넣지 않는다."""
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:POSCHAT_VERIFY_FILE; "
              "'{0}|{1}' -f $s.Status, $s.SignerCertificate.Subject")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                           timeout=60, env={**os.environ, "POSCHAT_VERIFY_FILE": str(path)}, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"서명을 확인하지 못했습니다: {type(e).__name__}"
    status, _, subject = r.stdout.decode("utf-8", errors="replace").strip().partition("|")
    if status != "Valid":
        return False, f"설치 파일 서명이 유효하지 않습니다({status or '확인 실패'})."
    if "ollama" not in subject.lower():
        return False, f"설치 파일 서명자가 Ollama가 아닙니다({subject[:80]})."
    return True, subject


def download(url, dest, on_progress=None, cancelled=None, http=None):
    """url을 dest로 받는다(리다이렉트는 https만 따라간다). on_progress(받은 바이트, 전체 바이트)."""
    get = http or requests.get
    with get(url, stream=True, timeout=(10, 60), allow_redirects=True) as r:
        if r.status_code != 200:
            raise SetupError(f"Ollama 설치 파일을 받지 못했습니다(HTTP {r.status_code}).", "install")
        if not str(getattr(r, "url", url)).startswith("https://"):
            raise SetupError("설치 파일 주소가 https가 아니어서 받지 않았습니다.", "install")
        total = int(r.headers.get("content-length") or 0)
        done = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                if cancelled and cancelled():
                    raise SetupError("멈췄습니다.", "cancelled")
                f.write(chunk)
                done += len(chunk)
                if on_progress:
                    on_progress(done, total)
    return dest


def install_windows(on_progress=None, cancelled=None, http=None, verify=None, run=None):
    """공식 설치 파일을 받아 서명을 확인하고 조용히 설치한다."""
    verify = verify or verify_windows_signature
    run = run or (lambda cmd: subprocess.run(cmd, timeout=900, stdin=subprocess.DEVNULL).returncode)
    folder = tempfile.mkdtemp(prefix="poschat-ollama-")
    path = os.path.join(folder, "OllamaSetup.exe")
    try:
        download(OLLAMA_WIN_SETUP, path, on_progress, cancelled, http)
        ok, detail = verify(path)
        if not ok:
            raise SetupError(detail + " 설치하지 않았습니다.", "install")
        if cancelled and cancelled():
            raise SetupError("멈췄습니다.", "cancelled")
        code = run([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
        if code != 0:
            raise SetupError(f"Ollama 설치가 끝나지 않았습니다(종료 코드 {code}). {OLLAMA_PAGE}에서 직접 설치해 보세요.", "install")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def ensure_ollama(provider_health, endpoint, on_step, cancelled=None, platform=None, wait=START_WAIT, **hooks):
    """Ollama가 응답하게 만든다. provider_health()는 {"ok", ...}. on_step(단계, 상태, 정보)."""
    platform = platform or sys.platform
    if provider_health().get("ok"):
        on_step("ollama", "done", {"message": "Ollama가 실행 중입니다."})
        return
    if not is_loopback(endpoint):
        raise SetupError("설정된 Ollama 주소가 이 PC가 아닙니다. 그 서버에서 Ollama를 켠 뒤 다시 시도하세요.", "remote")
    paths = hooks.get("paths", ollama_paths)()
    if not paths:
        if platform != "win32":
            manual = {"url": OLLAMA_PAGE}
            if platform.startswith("linux"):
                manual["command"] = LINUX_INSTALL
            raise SetupError("Ollama를 먼저 설치해야 합니다. 다운로드 페이지에서 설치한 뒤 '다시 시도'를 누르세요.",
                             "needs_manual", **manual)
        on_step("ollama", "running", {"message": "Ollama 설치 파일을 받는 중…"})
        hooks.get("install", install_windows)(
            on_progress=lambda done, total: on_step("ollama", "running", {"message": "Ollama 설치 파일을 받는 중…",
                                                                          "done": done, "total": total}),
            cancelled=cancelled)
        on_step("ollama", "running", {"message": "Ollama를 설치했습니다. 켜는 중…"})
        paths = hooks.get("paths", ollama_paths)()
    else:
        on_step("ollama", "running", {"message": "Ollama를 켜는 중…"})
    if not hooks.get("start", start_ollama)(paths):
        raise SetupError("Ollama를 켜지 못했습니다. 시작 메뉴에서 Ollama를 직접 켠 뒤 '다시 시도'를 누르세요.", "start")
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if cancelled and cancelled():
            raise SetupError("멈췄습니다.", "cancelled")
        if provider_health().get("ok"):
            on_step("ollama", "done", {"message": "Ollama가 실행 중입니다."})
            return
        hooks.get("sleep", time.sleep)(1)
    raise SetupError(f"Ollama가 {wait}초 안에 응답하지 않습니다. 잠시 뒤 '다시 시도'를 누르세요.", "start")
