# POSCHAT 로드맵과 다음 작업 (v1.16부터)

마지막 갱신: 2026-11-09, v2.3.1 개발 시점.

**플랫폼 정책(2026-10-26, 사용자 결정; 2026-11-05 Linux 추가)**: 앞으로 데스크톱(Windows·macOS·Linux)만 개발·빌드한다. Android APK 빌드·에뮬레이터 CI·업로드·릴리스는 중단한다. 기존 Android 소스는 보관하지만 새 기능을 맞추거나 공유 모듈 목록을 동기화하지 않는다. 사용자가 다시 요청하기 전에는 Android 빌드를 재개하지 않는다.

## 지금까지
| 버전 | 내용 | 상태 |
|---|---|---|
| 1.12 | 설치 프로그램 안정화, Knowledge Work Plugins, 접근성 | 릴리스 |
| 1.13 | 브라우저: 채팅 옆 네이티브 웹 뷰, 격리, 페이지 읽기·첨부, 에이전트 browser_read/open | 릴리스(B1은 1.15에서 수정) |
| 1.14 | 논문 읽기(POSCHAT Paper) | 릴리스 |
| 1.15 | B1 수정(ui_events 큐) + POSCHAT Code(편집기·변경 검토·Git·실행) | 릴리스 |
| 1.16 | Code 에이전트(작업 탭), POSCHAT Lab, AI 브라우저 에이전트, 사이드바 정리, 보안 검토 반영(사이트 승인 kind `site`, `.git` 수정 금지) | 릴리스 |
| 1.17 | Adaptive Hybrid AI Engine: 로컬 AI(Ollama)·자동 모델 선택(4정책)·3단계(경량 Cloud·프런티어 상담)·품질 검증·승격·비용 통계·벤치마크 | 릴리스(3단계는 기본 꺼짐, 캐싱은 1.18.8부터 기본 켜짐, 실제 모델 측정은 남음) |
| 1.17.1 | Code 에이전트 2(Claude Code·Codex처럼): 권한 모드 4가지·다시 묻지 않기 규칙·작업 중 지시·슬래시 명령·지시별 되돌리기·AGENTS.md·격리 작업 공간(git worktree)·새 도구, 손익분기 실험 도구 | 릴리스 |
| 1.17.2 | Code 에이전트 3(터미널처럼, 사용자 요청 '완벽히 CLI처럼'): 작업 탭 전체를 Claude Code 같은 터미널로 — `● Read(…) ⎿` 기록·줄 번호 diff·접힌 출력(Ctrl+O), 기록 안의 승인 선택지(1·2·3·Esc, 거부하며 다르게 하라고 알리기), Shift+Tab 모드(작업 중에도), Esc 멈춤·Esc 두 번 되돌리기, ↑↓ 지난 입력, `/`·`@` 자동 완성, `!명령`·`#메모`·`@파일`, 프로젝트 명령(.poschat/.claude commands), /clear /resume /status /diff /revert /todos /permissions /memory /worktree /apply /keep /discard /delete. 코드는 채팅과 나누지 않는 하나의 전체 화면 | 릴리스 |
| 1.18.1 | 에이전트 인터넷 도구(web_search·web_fetch·paper_search 저자별·web_download, `web_research.py`, 에이전트가 만든 주소는 승인·내부망 차단), `/usage`(채팅·작업 탭), 작업 탭 아래 회색 띠 없앰 | 릴리스 |
| 2.3.0 | 모델 목록 자동 동기화: 저장소 `models.json` 카탈로그를 하루 한 번 받아 기본 목록·이름·옛 ID 별칭을 맞춤(POSTECH 게이트웨이 포함), 불러온 서버 목록 매일 재조회, 설정에서 끄기·바로 확인, 주간 제공자 점검 워크플로(사라진 모델이면 이슈) | 릴리스(제공자 키 Secrets 등록·업데이트 서버 models.json 복사 남음) |
| 2.3.1 | 업데이트 속도·안정성: 끊기면 이어 받기(Range, GitHub↔업데이트 서버 사이에서도), 느린 출처는 다른 출처로 넘겨 이어 받기, 읽기 대기 120→30초, 받는 중 취소, Windows 업데이트 설치 자동 진행·새 버전 자동 실행, 지난 설치 파일 정리 | 릴리스 |
| 2.9.0 | 하네스: 명령 샌드박스(`sandbox.py`, bwrap·Seatbelt, auto_edit의 안전한 명령은 묻지 않음), 훅(`hooks.py`, Pre/PostToolUse·UserPromptSubmit·Stop), 하위 에이전트(`task`, 읽기 전용, 엔진을 따로 만들어 동시에), CLI 평가 세트(`tools/cli_eval.py`, 과제 9개·숨은 시험). 패키지 자동 설치(`py_packages.py`, Lab·자동화·Code 에이전트, PyPI 나이 확인·PEP 668이면 전용 환경). 대화마다 작업 폴더(`storage.session_dir`, 폴더 칩). 채팅 웹 검색을 Cloud에도·`[[검색: …]]`(사용자 제보). AI 커서(`ai_cursor_win.py`, 캡처 제외·시스템 커서는 빌렸다 돌려놓음) | 릴리스(AI 커서는 실제 Windows에서 손 확인 남음) |
| 2.9.1 | 기억 정책(`memory_policy.py`: 인계는 이어서 하자고 할 때만, 관계있는 항목만, GUARD). 선택 회원(`account.py`, 서버 `server/accounts`, scrypt·토큰 해시·속도 제한·잠금). 회원 베타 추론 강도(Claude effort·OpenAI reasoning effort)·빠른 모드(Opus 5.5 `speed: fast`, 429면 보통 속도). Rust는 측정 결과 이득이 작아 보류 | 릴리스 |
| 2.9.2 | 웹 검색 안정화(DuckDuckGo lite 재시도, 본인 Claude·OpenAI 키의 공식 웹 검색 `web_search_api.py`, 10분 기억). 웹 읽기 승인 없앰(사용자 요청, `_web_check`: 내부망 차단·데이터가 실린 주소만 거절), 도구 단계를 접힌 묶음 하나로(`placeMessage`, `.tool-group`) | 릴리스 |
| 2.9.3 | 추론 강도를 위쪽 막대의 모델 옆으로(사용자 요청). 회원 베타: 대화 공유·에이전트 우편(사용자 요청, 실험) — 종단간 암호화(`e2e.py`), 회원 서버의 키·우편함 API, `member_mail.py`, 에이전트 `agent_mail` 도구(매번 승인), 받는 쪽은 사람이 맡겨야 실행 | 릴리스 |
| 2.9.4 | 회원 베타: 에이전트 공용 작업 공간(사용자 요청, 실험) — 호스트의 에이전트 하나를 여러 회원이 단체 채팅방처럼 함께 씀. 우측 위 버튼, 회원 서버의 방 API(중계만, 방 키 종단간 암호화), `rooms.py`, 호스트 보호(방 전용 폴더·기억·다른 대화·커넥터 없이, 승인은 매번) | 릴리스 |
| 2.9.5 | 공용 작업 공간: 메시지를 쓴 사람이 자기 에이전트·API 키(크레딧)로 답받음(사용자 요청, 호스트 부담 → 쓴 사람 부담), 파일·이미지 입출력과 폴더 열기(사용자 요청) — 공간 키로 잠근 파일을 회원 서버가 잠깐 중계(모두 받으면 삭제·7일), 받은 파일은 각자의 공간 폴더 `받은 파일/`과 에이전트 첨부로, 에이전트의 결과 파일은 답과 함께 모든 참가자 폴더로 | 릴리스 |
| 2.9.6 | 공용 작업 공간의 공유 드라이브(사용자 요청): 회원 서버가 파일 최신본을 암호문으로 보관(이름도 암호화, 경로 HMAC id, 버전 충돌은 409 → 충돌 사본), 각 PC 공간 폴더는 자동 작업 사본, 오른쪽 트리 패널(VS Code 탐색기처럼) | 릴리스 |
| 2.9.7 | 내 ChatGPT 요금제로 GPT 쓰기(Sign in with ChatGPT, 오픈소스 앱 경로, 토큰은 PC에만), 전체 보안 점검 후 수정(비밀번호 미전송 로그인, 공유 드라이브·에이전트·샌드박스·웹 읽기 강화, 서명 키 보호 환경, 빌드 의존성 고정) | 릴리스 |
| 2.9.8 | ChatGPT 요금제 답이 '중간에 끊겼습니다'만 보이던 문제 수정(응답 형식 표시와 상관없이 스트림을 읽음·완료 이벤트 없이 끝나도 받은 글은 보임·빈 응답은 한 번 더·진단), 대화 모델을 입력란으로 옮기고 이름만 표시, 어느 이용 방식에서든 대화 모델 목록에서 ChatGPT 요금제 모델 선택(로그인 포함, 공용 작업 공간에서도), 'AI 모델 이용 방식', 공용 작업 공간 '관리'·'공유 드라이브' 버튼 왼쪽 정렬(모두 사용자 요청) | 릴리스 |
| 2.9.9 | 논문 화면이 오래된 웹뷰에서 "… is not a function"으로 멈추던 문제 수정(PDF.js에 빠진 기능 채움, 닫기는 항상 동작), 우편함 빨간 뱃지·새 우편 알림(1분마다 확인), 공용 작업 공간 '일반 메시지'(사람끼리, 에이전트 안 돎), Lab 스크립트 고르기·argparse 인자 자동 채우기, 사이드바에서 브라우저 빼고 플러그인은 연결·도구 탭으로(모두 사용자 요청) | 릴리스 |
| 2.9.10 | Lab: Python이 없으면 전용 Python 자동 받기(SHA-256 고정), 실행 전에 필요한 패키지를 한꺼번에 설치(import 읽기), 그래프 창 없이(MPLBACKEND=Agg), 새 실험에서 파일 고르고 바로 실행, 실행은 파라미터만 묻기, 순서 안내, 실패 원인 한 줄 안내·다시 실행, 재현성 기록 접기, 'null' 표시 수정. 공용 작업 공간: 나중에 초대해도 지난 기록을 보여 주고 그 사실을 알림(모두 사용자 요청) | 릴리스 |
| 2.9.11 | 스캔 PDF·사진 판독(OCR 프로그램 설치 없이 쪽을 그림으로 바꿔 지금 쓰는 모델이 옮겨 적음, `pdf_ocr` 단계, 첨부한 스캔 PDF는 자동 판독, 결과 저장 — 사용자 제보). Agents(`agents_store.py`·`web/agents.js`: 이름·지시문·모델·읽기 전용, 입력란에서 모델처럼 고르기, 위쪽 에이전트 스위치 없앰). 대화 폴더 패널(`session_files.py`, 공유 드라이브 패널 재사용). 사이드바: 공용 작업 공간을 따로 된 패널로, Lab 화면 뺌, 자동화는 연결·도구 탭으로. 에이전트 우편(`agent_mail`) 뺌(크레딧 양도로 보일 수 있음). 공용 공간의 @자동 응답·자동화(`room_auto.py`: 파일·키워드·AI 판단, 각자 자기 크레딧·하루 상한). 대화 안 이미지·PDF 뷰어(`web/viewer.js`). POSTECH 모델 목록을 Sonnet·Opus·GPT-6·Gemini 3.8만(모두 사용자 요청) | 릴리스 |
| 2.9.13 | 컴퓨터 조작 안전장치(사용자 요청: 오픈소스 Skydive 대안 34개 검토 후 1단계): 되돌리기 어려운 동작만 확인(`desktop_safety`, 확인 kind `desktop`은 늘 묻기 — 2.5 '묻지 않고 실행'을 바꿈), 사용자 개입 감지(입력에 TAG·저수준 훅, Esc 두 번), 동작 직전 앞 창·누를 곳 둘레 확인(`StaleScreen`), 화면이 멈출 때까지 기다리기·변화 없음 알림, UI Automation 요소 번호(`desktop_uia_win`, ctypes vtable)·`element` 누르기, 여러 모니터(`monitor`), UAC·관리자 창 미리 알림. 2단계: 모델별 좌표 형식(`coord_profile`, Qwen2.5-VL·UI-TARS는 28 배수 이미지)·`desktop_zoom`·여러 좌표 표기. 3단계 macOS(`desktop_mac`, pyobjc Quartz·AX ctypes, TCC 권한·ad-hoc 서명의 낡은 허용 `tccutil reset`). 4단계 Linux X11(`desktop_x11`, libX11·libXtst ctypes, Xvfb 시험). 남은 것: 실제 Windows·Mac에서 손으로 확인, Wayland(포털+jeepney), macOS 요소 번호(AX 트리), Developer ID 서명 | 개발 |
| 2.9.14 | POSTECH GenAI 장애 대응(2026-12-25 서버 무응답 사용자 제보): 연결 자체가 안 되면 `api.ServerUnreachable`(안내 문구, 다른 사이트 접속으로 인터넷 끊김과 구분), 도구 실행 전이면 기본 로컬 모델로 같은 요청을 한 번 다시(`_local_fallback_engine`, 공간·PO 모드 제외). 사이드바 라이브러리 버튼 제거(사용자 요청, 화면은 논문 뷰어·브라우저에서) | 개발 |
| 2.9.12 | 로컬 AI 고도화·효율화(사용자 요청: "지금 쓸 수 없는 수준"): 코딩 전용 모델 5개를 간편 설정에(`local_setup.CODING`, 사양별 '코딩 추천'), 받으면 코딩 담당(`roles.code`) — PO 모드의 코드 작업·코딩 목표의 에이전트 단계·Code 화면 단계를 맡음(`adaptive_router.route_coding`, 못 하면 예전 경로·검증 실패 시 Cloud), Code 화면 `/model`. 생각 단계(`think`: 에이전트 단계·JSON·쉬운 대화는 끔, gpt-oss는 단계) · `keep_alive` 30분 · 속도 측정(`tools/local_speed_bench.py`). '자동' → **PO 모드**로 이름 바꿈. 스캔 PDF 판독의 PDFium이 없으면 멈추던 문제(사용자 제보: 소스 실행은 자동 설치, 설치본은 pypdfium2_raw까지 묶고 --selftest가 한 쪽을 그려 봄). 공용 작업 공간 참가자의 알림이 조용히 사라지던 문제 수정(서버가 system 글을 호스트에게만 허락 → 참가자는 notice 표시를 단 일반 메시지로, 받는 쪽은 알림 줄로 보이고 자동화·팝업에서 뺌) | 개발 |
| 2.8.0 | 로컬 모델: 채팅 '검색 후 답하기'(`web_answer.py`, 로컬로 갈 때만, 출처 [n]), Ollama 도구 호출(`local_tools.py`, 프롬프트의 도구 줄 → tools 스키마, tool_calls → 기존 단계), 긴 대화 압축(`local_history.py`, 오래된 메시지는 뒤에서 만든 요약)·문맥 크기 유지(`LocalRuntime.sticky_ctx`). JSON 답을 글로(`agent.readable`·`answer_like`, 사용자 제보). CLI: 세션 저장·`-c`/`-r`/`/resume`, 권한 규칙(`cli_support.Rules`, 프로젝트 allow는 신뢰 확인), `@파일`, Tab 자동완성, `--output-format json|stream-json`, `/compact`·`/status`·`/diff`, AGENTS.md·CLAUDE.md | 릴리스(실제 로컬 모델로 손 확인 남음) |
| 2.7.0 | Mamba 계열 로컬 모델 선택(`local_setup.MAMBA`: Granite 4.0 micro-h·tiny-h·small-h, Nemotron 3 Nano 30B — 자동 추천은 그대로, MoE는 CPU에서 RAM 절반까지). 휴대폰 연결(LAN 원격 조작)은 보안 위험으로 넣지 않고 `archive/phone-remote` 브랜치에 보관(사용자 결정). 아티팩트 패널(`web/artifacts.js`: ```html·svg·markdown artifact 블록 → 격리된 iframe 미리보기·버전·저장, `agent.ARTIFACT_RULE`), Auto 출력에 단계 JSON이 그대로 보이던 문제 수정(엄격하지 않은 JSON 읽기·`clean_reply` 안전망·`<think>` 제거). Auto 고도화 1(꺼 둠 — 실측에서 0.8B가 거의 모두 Cloud로 보내 `ENABLED=False`): 로컬 판정 모델(`adaptive_gate.py`, JSON 스키마·생각 끔·속도에 따라 범위 자동 축소), 간편 설정이 판정 모델(Qwen3.5 0.8B)을 함께 받아 역할(roles.gate)로, 자연스러운 요청 평가 세트 134개(`tools/gate_eval*.py`)와 CI 실측(`gate-eval`) | 릴리스(판정 실측: 0.8B 라우팅 0.418·로컬 비율 0.015·4.2초, 2B·4B 시간 초과 → 판정 꺼 둠. Mamba·아티팩트는 손 확인 남음) |
| 2.6.1 | 로컬 모델 문맥 넘침(HTTP 400) 수정: 요청마다 num_ctx를 모델 한도·메모리 안에서 늘림, 넘치면 가운데 기록을 줄여 보냄, 실행기 거절 시 한 번 더 줄여 재시도, 이미지도 셈. 사용자 설정 없음 | 릴리스 |
| 2.6.0 | 음성 입출력(입력창 마이크: PO노트 로컬 음성 인식·말 끝나면 자동 종료·바로 보내기 선택, 답변 읽어 주기: OS 로컬 음성, `voice_api.py`·`web/voice.js`), 로컬 모델 컴퓨터 조작(이미지 읽는 로컬 모델 확인, Qwen3 계열 0~1000 비율 좌표, 이미지 1024px), 로컬 모델 간편 설정(사양별 추천·Ollama 자동 설치·모델 받기, `local_setup.py`), 기본 모델 Claude Sonnet 5.5 | 릴리스(실제 Windows의 Ollama 자동 설치·마이크·OS 음성·로컬 모델 조작 정확도 손 확인 남음) |
| 2.5.0 | 컴퓨터 조작(Windows): 화면 캡처를 이미지로 보내 JSON 단계로 누르기·입력·단축키·스크롤·끌기·창 전환(`desktop_agent.py`·`desktop_win.py`, ctypes). 승인 없이 실행 + 비상 정지(Ctrl+Alt+Esc·왼쪽 위 모서리·중지), 동작 150번·20분, 기본 꺼짐 | 릴리스(실제 Windows 손 확인 남음: 배율별 좌표·한글 입력·창 복원·모델별 정확도. 음성 지시는 2.5.x) |
| 2.4.1 | PO노트 고정밀 로컬 모델: Cohere Transcribe 2 Nano ONNX 변환본(whisperian, 커밋·SHA-256 고정, 바이트 섞기+gzip을 받아 풀기)을 onnxruntime 1.28.0으로 돌림(`stt_cohere.py`, 특징 추출·디코딩·토큰→글을 torch·tokenizers 없이). 토큰 확률 평균을 신뢰도로 내 하이브리드 보정 판단에 씀, 엔진별 신뢰도 문턱. `tools/asr_eval.py --models`·문턱별 통과율, CI `stt-eval`(Ubuntu·Windows) | 릴리스(CI 측정 Zeroth 8.2%·FLEURS 2.7%, 문턱 0.95. 실제 강의 녹음의 크레딧 절감·노트북 속도 손 확인 남음) |
| 2.4.0 | POSCHAT CLI: 터미널 `poschat`(대화형·한 번 실행·파이프 입력, 답은 stdout·진행은 stderr, y/a/n 승인·터미널 없으면 거부, plan·ask·auto_edit, /model /mode /chat /agent /skills /init /memory /mcp, Ctrl+C는 작업만 멈춤). 엔진은 앱과 같음(`app_core.py`로 설정 도우미 분리). 배포: Windows 콘솔용 `poschat.exe`(같은 `_internal`)·설치 프로그램의 사용자 PATH 선택, macOS·Linux `~/.local/bin/poschat` 실행 스크립트, CI 세 플랫폼 CLI 확인 | 릴리스(실제 API 키·Windows·macOS 터미널 손 확인 남음) |
| 2.2.0 | Linux(x86_64) AppImage: Qt WebEngine 창(PyQt6), PortAudio 함께 넣음, AppImage 자동 업데이트(서명 확인 뒤 파일 바꾸기), 앱 메뉴 등록, CI ubuntu-22.04 빌드·자가 진단·Xvfb 창 확인·릴리스 서명. Linux에는 브라우저 화면 없음 | 릴리스(실제 데스크톱 배포판 손 확인 남음) |
| 2.1.1 | PO노트: 녹음 중 크레딧 확인 뒤 예산 보호로 멈춘 서버 보정이 녹음 끝까지 돌아오지 않던 문제(멈춘 동안 2분마다 크레딧 재확인, 멈춘 구간 함께 보정, 멈춤·재시작 표시) | 릴리스(실제 서버 녹음 손 확인 남음) |
| 2.1.0 | PLMS 연결 제거(사용자 결정 2026-11-05): `plms.py`, 사이드바 PLMS 창, 설정의 PLMS 계정(자동 로그인), 숨은 웹 뷰 SSO 로그인·PLMS 쿠키 API, 에이전트의 `plms_*` 도구를 모두 없앰. 저장된 PLMS 계정은 첫 실행 때 지움. 1.18.4~2.0.0 기록의 PLMS 항목은 지난 기록으로만 남는다 | 릴리스 |
| 2.0.0 | 정식 공개판: 창 제목 표시줄(최소화·최대화·닫기) 복구 — 기본 창 크기 최대화, 1.19.x가 저장한 전체 화면 1회 초기화, F11 해제 시 최대화 복귀. 전체 코드 재검토 반영: 키체인 거부 뒤 API 키 삭제·동기화가 읽지 못한 파일을 삭제로 전파·원자적 저장, 브라우저 에이전트 비밀번호 노출·사이트 승인 우회, 수동 로컬 모델의 개인정보 설정 우회, 인터넷 MCP 도구 주소 확인·내부망 차단, 검색·색인의 링크 우회, 명령 시간 초과 시 프로세스 트리 종료, Code Git 안전 설정·worktree 하위 폴더·바이트 패치, 품질 검증 동작 목록, Lab 로컬 고정, 화면(모델 선택·Esc·탭 경합·이름 바꾸기·작업 폴더 바뀐 탭 저장) | 릴리스(창·네이티브 막대는 Windows·macOS 실기기 손 확인 남음) |
| 1.19.1 | 1.19 피드백 후속 6가지: 플러그인 스킬 설명 한국어(스킬 목록·/ 메뉴), 기본 전체 화면, 주소 칸·뒤로·앞으로·새로 고침을 웹페이지 위 네이티브 막대로(채팅 위 주소 줄 제거), 막대 윗부분 잘림 수정, 크레딧 사용량 막대, 링크 색 밝게·버튼 모양 링크(플러그인 '홈페이지') 색 | 릴리스(네이티브 막대는 Windows·macOS 실기기 손 확인 남음) |
| 1.19.0 | 공개 전 사용자 피드백 9가지: 시작 창 크기 설정·F11, 브라우저 '기본 브라우저로 열기'·닫기를 웹페이지 위 네이티브 막대로, Lab·라이브러리·자동화·플러그인에서 사이드바 유지, PLMS 창에서 계정 저장, 플러그인·스킬 설명 한국어(341개), 테마 맞춤 링크 색·다녀온 링크, 30일 토큰 그래프, 사용법 가이드 카드·목차, 설치 파일 줄이기(AVIF·setuptools 제외, 설치 중 이중 CRC 확인 제거) | 릴리스(네이티브 막대는 Windows·macOS 실기기 손 확인 남음) |
| 1.18.9 | 공개 배포 전 보안 보강: 명령 승인 우회(`&`) 차단, 채팅 답변의 외부 이미지·위험 링크 차단, 텍스트 첨부 앱 안에서 보기, 채팅 명령 비밀 환경 변수 제거·위험 명령 매번 확인, API 키 OS 보안 저장소, 업데이트 내려받기 대체 경로, 릴리스 태그 점검 | 릴리스 |
| 1.18.8 | PLMS를 베타로 표시(사이드바 맨 아래·베타 배지), 토큰 효율(프롬프트 줄이기·프롬프트 캐싱 기본 켜짐), 대화 검색 색인(`thread_index.py`), 공용 `net.py` 분리 | 실제 앱에서 토큰 절감폭·PLMS 손 확인 남음 |
| 1.18.7 | PLMS 수업 중복 제거·PDF 미리보기·PowerPoint 열기·AI 확인 범위 표시, 작업 화면에서 사이드바 자동 접기, Context7·RTK·ECC 안내 | 실제 학교 계정·Windows·macOS 앱 손 확인 남음 |
| 1.18.6 | PLMS 백그라운드: 저장된 계정으로 숨은 웹 뷰에서 로그인·조회(브라우저 안 열림), 채팅 에이전트가 브라우저 없이 PLMS 조회, 실패 시 10분 재시도 차단 | 실제 학교 계정 SSO·StonePASS 손 확인 남음 |
| 1.18.5 | PLMS 개선: 이번 학기 수업 먼저·지난 학기 접기, 설정에 저장한 계정으로 로그인 창 자동 입력(StonePASS는 직접), 수업 화면(종류 칩·주차별) 재구성 | 실제 학교 계정 자동 입력·학기 구분 손 확인 남음 |
| 1.18.4 | PLMS 로그인·수강 목록·공지·자료 읽기·에이전트 도구, 여러 세션 동시 실행, ponytail, 데스크톱 전용 빌드 | 실제 학교 계정 인증·자료 조회 손 확인 남음 |
| 1.18.3 | 업데이트 서버를 HTTPS 도메인(`https://pidstech.com`)으로. 서버는 IP 피드(1.18.2 앱용)와 도메인 피드를 따로 만든다 | 릴리스 |
| 1.18.2 | 자체 업데이트 서버(저장소 비공개 전환 준비): 새 버전 확인·설치 파일 받기를 PIDS Tech. 서버로, 설치 파일 Ed25519 서명 확인, 서명 도구·서버 동기화([update-server.md](update-server.md)). 서버는 아직 http(IP) | 릴리스 |
| 1.18.0 | 일반 AI 모델(GPT, 본인 OpenAI API 키·Responses API), 코드 화면 아래 패널을 진짜 터미널로(ConPTY·pty, xterm.js, Git·변경 검토는 왼쪽 탭), SSH 원격 작업 폴더(paramiko + 원격 도우미, 파일·Git·터미널·에이전트가 서버에서), 부적절한 응답 신고, Store 제출 준비 | 릴리스 |

## 지금 할 일

### 2.0 검토에서 다음으로 미룬 것 (2026-11-01)
2.0.0 공개 전 전체 코드 검토에서 찾았지만 영향이 작거나 실기기 확인이 필요해 미룬 항목.
- Gmail `send_draft` 승인 창에 숨은 참조(Bcc)·참조·본문 앞부분을 보이고, 초안의 Bcc를 확인한다(`google_mcp.py`).
- Content-Security-Policy(`web/index.html`): Windows(WebView2)·macOS(WKWebView) file:// 화면에서 pdf.js·KaTeX가 그대로 되는지 확인한 뒤 넣는다.
- 문서 읽기 압축 폭탄 크기 제한(`documents.py`의 docx·pptx·hwpx·hwp 압축 해제), 웹 읽기의 DNS 재바인딩(`web_research.py`).
- runner MCP 시간 초과: Docker 컨테이너(`docker kill`)·Windows 손자 프로세스까지 끝내기(`runner_mcp.py`).
- macOS 브라우저: 한글·공백이 든 주소 열기, iframe(srcdoc·blob) 허용(`browser_mac.py`).
- 마크다운 한국어 굵게 보정(`fixKoreanBold`)이 인라인 코드·수식 안을 건드리는 문제, Lab 실행 이벤트가 입력 중인 메모를 지우는 문제, Adaptive 임시 답이 다른 대화 것으로 보이는 문제.
- 안드로이드(빌드 중단): 내장 MCP 서버의 작업 폴더가 전역(`office_mcp.ROOT`)이라 동시 실행이 섞인다.
- 오래된 git(CentOS 7, git 1.8)의 원격 Git 화면(`status --porcelain=v2`).

### Future Work: 다운로드 경고(Chrome·Windows SmartScreen) 줄이기 — 2026-10-31 메모, 다음에 진행
공개 다운로드 때 Chrome·SmartScreen이 설치 파일에 경고를 띄우는 문제. 1.19.0에는 넣지 않았다(사용자 결정: 메모만 남기고 다음 날 진행).
- **코드 서명(가장 중요)**: 공인 CA 코드 서명 인증서로 설치 파일과 안의 exe·dll·pyd까지 서명. 일반(OV) 인증서는 다운로드 평판이 쌓일 때까지 경고가 남을 수 있고, EV는 처음부터 SmartScreen 평판을 받는다. 빌드 쪽은 이미 준비돼 있다: `build_installer.sign`·`sign_tree`가 `WINDOWS_SIGN_PFX`·`WINDOWS_SIGN_PASSWORD`가 있으면 모든 PE 파일에 서명한다(CI의 *Prepare code signing certificate* 단계). 인증서가 하드웨어 토큰·클라우드 HSM 방식이면(최근 CA 정책상 대부분) CI 서명 단계를 그 방식(예: Azure Trusted Signing·signtool + KSP)으로 바꾼다. macOS는 Apple Developer ID 서명·공증(notarization)이 따로 필요하다.
- **HTTPS·헤더 확인**: 다운로드 페이지(pidstech.com)와 실제 파일 주소(GitHub Releases·업데이트 서버)가 모두 https인지, 혼합 콘텐츠가 없는지, 응답이 `Content-Type: application/octet-stream`·`Content-Disposition: attachment`인지 확인.
- **오탐 신고**: Google Search Console에 도메인 등록 → 보안 문제 확인·검토 요청, Safe Browsing 오탐 신고(https://safebrowsing.google.com/safebrowsing/report_error/).
- **VirusTotal 사전 검사**: 새 빌드마다 올려 오탐 엔진(AhnLab·Avast·Defender 등)이 있으면 그 회사에 먼저 신고. PyInstaller 설치 파일은 오탐이 잦다.
- **배포 형식**: 지금처럼 단일 설치 파일(.exe·.dmg)로 배포하고 ZIP·이중 압축·스크립트 동봉은 하지 않는다.


### 0. Microsoft Store 제출 (EXE 방식, 개인 계정 — 사용자 결정 2026-10-25)
- 앱 쪽 준비는 했다(1.18.0에 들어감): Store 설치 파일 `POSCHAT-Store-Setup.exe`(Store판은 스스로 업데이트하지 않고 Store를 엶),
  모든 PE 파일 서명(`build_installer.sign_tree`), 부적절한 응답 신고(GitHub 이슈 `ai-report`), 개인정보 처리방침, 제출 안내 [microsoft-store.md](microsoft-store.md).
- 사용자가 할 일: 개발자 계정(개인)·이름 예약 → Store ID를 `updates.STORE_PRODUCT_ID`에, 코드 서명 인증서를 Secrets에,
  `ai-report` 라벨·Immutable releases → 서명된 릴리스 → 파트너 센터 제출. 인증서가 하드웨어 토큰·클라우드 HSM 방식이면 CI 서명 단계를 바꾼다.

### 1. 손익분기 실험으로 결정 함수 맞추기 (진행 중)
- 도구: `tools/breakeven_experiment.py`(방법은 [adaptive-ai-evaluation.md](adaptive-ai-evaluation.md#손익분기-실험-toolsbreakeven_experimentpy-117-뒤)).
- 사용자가 이 클라우드 환경에 API 키(`ANTHROPIC_API_KEY`, 선택 `POSTECH_GENAI_API_KEY`)를 넣으면 새 세션에서 1차(시범, 호출 약 900번)를 돌린다.
  모델 짝은 Claude Haiku 5.5 → Opus 5.5 먼저(캐싱까지 잼), 다음 Haiku → Sonnet, POSTECH GPT-5 mini → GPT-5.1.
- 분석 결과로 `adaptive_cost`의 기본 프로필·승격 확률·상담 비율(지금은 '언제나 상담'으로 봄)을 고치고, 표 정책이 이기면 엔진에 옮긴다.

### 2. v1.17 뒤: 실제 모델 측정
v1.17(Adaptive Hybrid AI Engine)은 릴리스했다(사용자 승인, 2026-10-24). 3단계는 기본 꺼짐, 프롬프트 캐싱은 1.18.8부터 기본 켜짐(다단계 작업·상담에서만), 단가를 넣으면 손익분기(`adaptive_cost`)로 경로를 고른다. 구조 [architecture/adaptive-ai.md](architecture/adaptive-ai.md), 결과 [adaptive-ai-benchmark-results.md](adaptive-ai-benchmark-results.md).
- 사용자 PC에서 `tools/local_ai_check.py`와 `tools/adaptive_benchmark.py --run`(A·B·E·F·G, Cloud 호출 상한)으로 실제 품질·비용을 재고 결과 문서에 적는다.
  성공률 하락이 2%p를 넘는 작업 유형은 `LOCAL_ELIGIBLE`·`LIGHT_DIRECT`에서 뺀다.
- 실제 Windows·macOS 앱에서 Ollama 연결·모델 받기·정책 창·라우팅 표시·상담을 손으로 확인한다.
- 개발자 모드(설정)의 실측 토큰·캐시 적중률로 상담·캐싱의 실제 이득을 확인하고, 손익분기 프로필의 기본값(O·C·A·승격 확률)을 실측으로 고친다.
- 1.16 실제 앱 손 확인(아래 '알려진 한계')은 계속 남아 있다.

### 3. 다음 후보(v1.18 이후)
- Code 에이전트: 하위 작업(서브에이전트), 긴 출력 요약, 이미지(스크린숏) 입력, MCP 도구, 훅(편집 뒤 포맷·린트 자동 실행), 실제 앱에서 worktree·백그라운드 명령 손 확인.
  (1.17.1에서 worktree 격리·테스트 명령 찾기·권한 모드·슬래시 명령은 했다)
- SystemVerilog 문법 트리, 원격(SSH) 작업 폴더에서 격리 작업(git worktree). (대화형 터미널과 SSH 원격 작업 폴더는 1.18.0에 들어갔다)
- Lab: papermill식 노트북 파라미터, 원격(SSH) 실행 기록, 실험 보고서 내보내기(Markdown·PDF), 지표 단위 변환 규칙.
- 브라우저 에이전트: iframe·shadow DOM 요소, 드래그·호버, 탭 여러 개, 사이트별 허용 목록 설정.

### 구현 기록
- 1.16 구조: [architecture/poschat-lab.md](architecture/poschat-lab.md), [architecture/browser-agent.md](architecture/browser-agent.md), [architecture/poschat-code.md](architecture/poschat-code.md)(Code 에이전트 절).
- 1.15 B1: 네이티브 이벤트 처리기(UI 스레드) → `Bridge._push()` → `evaluate_js()` 교착 → `ui_events.EventPump`로 해결. 시험 `tests/test_ui_events.py`, `tests/browser_spike.py`(`--legacy-push`로 재현).

## 알려진 한계·확인할 것
- 1.14 논문 화면은 Chromium 화면 시험과 CI 빌드만 통과했다. 실제 Windows(WebView2)·macOS(WKWebView)·안드로이드 앱에서 PDF 열기·드래그 선택·영역 자르기·파일 고르기를 손으로 확인하지 않았다.
  특히 macOS WKWebView의 ES 모듈 워커(`pdf.worker.min.js`)와 안드로이드 `appassets` 주소에서의 모듈 불러오기.
- 1.13 브라우저의 네이티브 붙이기는 CI 창에서 확인했다. B1은 1.15에서 고쳤고 CI 창 시험(열기·이동·이벤트 폭주·닫기 중 앱 응답)은 통과했지만, 실제 앱에서 손으로 확인하는 일은 남았다.
- 1.15 Code 화면은 Chromium 화면 시험과 CI 빌드만 통과했다. WebView2·WKWebView·안드로이드 WebView에서의 편집기 입력·IME·키보드는 손으로 확인해야 한다.
- macOS WKWebView 백엔드는 제목·주소가 바뀌어도(SPA의 pushState 등) 페이지가 다 열릴 때만 알린다(KVO 없음).
- 1.16 브라우저 에이전트·Lab·Code 에이전트 화면은 Chromium 화면 시험과 CI로 확인했다. 실제 앱에서 손으로 확인하는 일이 남았다.
- 1.17.2 터미널 작업 탭은 Chromium 화면 시험으로만 확인했다. 실제 WebView2·WKWebView에서 Shift+Tab·Esc·Ctrl+O·Ctrl+L이 앱(창) 단축키와 겹치지 않는지, 한글 IME 조합 중 Enter·↑↓, macOS의 Ctrl/Cmd 차이를 손으로 확인해야 한다.
- 1.18.1 인터넷 도구는 가짜 응답 시험만 했다(개발 환경에서 DuckDuckGo·OpenAlex·Semantic Scholar가 요청 한도로 거절). 실제 앱에서 조사 작업(예: 회사 창업자 논문 전수조사)을 손으로 돌려 검색 품질·한도를 확인할 것.
  키 없는 검색이 자주 막히면 검색 API 키(예: Brave Search) 설정을 더하는 것을 검토한다.
- 1.17 로컬 AI는 가짜 Ollama(시험)로만 확인했다. 개발 환경에서 실제 Ollama 실행 파일을 돌릴 수 없었고 Cloud 키도 없었다. 라우터의 test 세트 오류(paper-15 등)는 일부러 고치지 않았다.
