# POSCHAT 개인정보 처리방침

시행일: 2026년 12월 22일(2.9.7: 비밀번호를 회원 서버에 보내지 않음, ChatGPT 요금제로 쓰기) · 적용 대상: POSCHAT 데스크톱 앱(Windows·macOS)과 안드로이드 앱(Microsoft Store판 포함)

POSCHAT은 PIDS Tech. 팀이 만들고 관리하는 비공식 프로젝트입니다(포항공과대학교(POSTECH)의 공식 제품이 아닙니다).
이 문서는 앱이 어떤 정보를 어디에 저장하고, 어디로 보내는지 설명합니다.

## 1. 요약
- **우리(개발자)는 사용자의 대화·파일을 받거나 모으지 않습니다.** 개발자가 운영하는 서버는 업데이트 서버와, 2.9.1부터 **선택 회원 서버**입니다. 앱은 이 서버들에 대화·파일·API 키를 보내지 않습니다.
- 회원 가입은 선택입니다(고급 베타 기능용). 가입하면 **이메일과 비밀번호에서 만든 인증 값의 해시**만 회원 서버에 저장합니다(2.9.7부터 비밀번호 자체는 PC 밖으로 보내지 않습니다). 가입하지 않으면 회원 서버에 아무것도 보내지 않습니다.
- 회원이 **대화 공유**(2.9.3 베타, 에이전트 우편은 2.9.11에서 뺌)를 쓰면, 받는 사람 기기에서만 열리는 **암호문**이 회원 서버를 거쳐 전달됩니다(종단간 암호화, 서버는 내용을 읽을 수 없음, 받지 않으면 30일 뒤 삭제).
- 회원이 **에이전트 공용 작업 공간**(2.9.4 베타)을 쓰면, 공간 이름과 메시지가 참가자 기기에서만 열리는 **암호문**으로 회원 서버를 거쳐 참가자에게 전달됩니다. 2.9.5부터 내 메시지는 내 PC에서 내 API 키로 내가 쓰는 AI 서비스에 보내지고(2.9.4에서는 호스트의 PC·API 키), 공간의 지난 대화(다른 참가자의 글과 에이전트 답)도 맥락으로 함께 보내집니다. 따라서 내가 쓴 글은 다른 참가자와, 참가자들이 각자 쓰는 AI 서비스에 전달될 수 있습니다. 공간에 보낸 **파일·이미지**와 에이전트가 만든 결과 파일도 같은 방식(암호문)으로 참가자에게 전달되고, 보낸 사람의 AI 서비스에 첨부로 보내질 수 있습니다. 2.9.6부터 공간의 파일은 **공유 드라이브**에 모입니다. 공간 폴더의 파일(숨김 파일·10MB 넘는 파일 제외)은 이름·경로까지 암호문으로 회원 서버에 올라가 모든 참가자의 PC에 같게 맞춰지고, 참가자의 에이전트가 그 파일을 읽어 AI 서비스에 보낼 수 있습니다.
- 사용자가 보낸 질문과 첨부는 **사용자가 고른 AI 모델 서비스**로 바로 전송됩니다.
- 대화·설정·기록은 **사용자의 기기**에 저장되고, API 키·토큰은 운영체제의 보안 저장소에 둡니다.
- 연결(커넥터)·동기화·외부 전송 기능은 **사용자가 켰을 때만** 동작합니다.

## 2. 기기에 저장하는 정보
| 무엇 | 어디 |
|---|---|
| 대화 내용, 첨부한 파일의 사본, 메모리, PO노트(녹음·받아쓰기), 연구 라이브러리, Lab 실험 기록, Code 에이전트 작업 기록 | 앱 데이터 폴더(Windows `%APPDATA%\PostechChat`, macOS `~/Library/Application Support/PostechChat`) |
| API 키, 커넥터 토큰(GitHub·Google·Notion 등), 회원 로그인 토큰 | 운영체제 보안 저장소(Windows 자격 증명 관리자, macOS 키체인). 쓸 수 없을 때만 데이터 폴더의 권한 제한 파일 |
| 관측 기록(모델 이름, 걸린 시간, 토큰 수, 성공 여부) | 데이터 폴더의 `telemetry/events.jsonl`, 90일 보관. 질문·답변 내용은 남기지 않습니다 |

앱을 지워도 데이터 폴더는 남습니다. 지우려면 데이터 폴더를 직접 지우세요.

## 3. 외부로 보내는 정보

### 사용자가 요청할 때(기본 기능)
| 받는 곳 | 보내는 것 | 언제 |
|---|---|---|
| 사용자가 고른 AI 모델 서비스: POSTECH GenAI API(기본), Anthropic Claude API, 사용자가 넣은 호환 API 주소 | 질문, 대화 맥락, 첨부한 파일·코드의 내용, 에이전트가 읽은 파일의 일부. 2.9.11부터 스캔 PDF·사진을 판독할 때는 그 쪽을 그린 그림(판독한 글은 이 PC의 `ocr-cache`에만 저장) | 질문을 보내거나 에이전트에게 일을 맡길 때 |
| OpenAI(`auth.openai.com`·`api.openai.com`) — 2.9.7 'ChatGPT 요금제'로 로그인한 사람만 | 로그인: 브라우저에서 OpenAI 계정으로 로그인(비밀번호는 POSCHAT이 보지 않음), 이 PC의 무작위 식별자(이메일·사용자 id 아님)와 앱 이름 'POSCHAT'. 사용: 질문·대화 맥락·첨부 등 위와 같은 내용 | 'ChatGPT로 계속하기'를 누를 때와, 그 방식으로 질문을 보낼 때. OpenAI가 준 로그인 토큰과 계정 이메일은 이 PC의 보안 저장소에만 두고 PIDS Tech. 서버로 보내지 않습니다. 요청은 사용자의 ChatGPT 요금제 사용량으로 처리되며(OpenAI의 약관·개인정보 처리방침이 적용됨) POSCHAT은 돈을 받지 않습니다. 저장하지 않는 방식(store=false)으로 보냅니다. 로그아웃하면 OpenAI에서 토큰을 폐기하고 이 PC에서 지웁니다 |
| 로컬 AI(Ollama, 이 기기 안) | 위와 같음 | 'AI 실행 정책'에서 로컬 모델을 쓸 때. 기기 밖으로 나가지 않습니다 |
| Ollama(`ollama.com`·`registry.ollama.ai`) | 일반적인 HTTP 정보 | '로컬 모델 간편 설정'이나 모델 받기를 누를 때 설치 파일(Windows)·모델 받기. 대화 내용은 보내지 않습니다 |
| 회원 서버(PIDS Tech.가 운영, `pidstech.com/api/account`, HTTPS) — 가입·로그인한 사람만 | 이메일, 비밀번호에서 PC가 만든 인증 값(2.9.7부터, 비밀번호는 보내지 않음. 서버에는 그 해시만 저장. 2.9.6 이하에서 가입한 회원은 2.9.7에서 처음 로그인할 때 한 번만 비밀번호를 보내 새 방식으로 바뀝니다), 로그인 토큰 | 가입·로그인·로그아웃·탈퇴할 때와, 베타 기능 확인(6시간에 한 번). 대화·파일·설정은 보내지 않습니다. 서버에는 이메일·비밀번호 해시·가입 시각·토큰 해시(30일 만료)만 남고, **설정 → POSCHAT 회원 → 회원 탈퇴**로 바로 지울 수 있습니다. 서버 기록에는 이메일을 남기지 않습니다. **2.9.3 대화 공유·에이전트 우편을 쓸 때만**: 우편 암호화용 공개키와 비밀번호로 잠근 개인키(서버는 풀 수 없음), 그리고 보낸 우편의 암호문·보낸 사람과 받는 사람 이메일·크기·시각을 받는 사람이 받거나 지울 때까지(최대 30일) 보관합니다. 받는 사람에게는 보낸 사람의 이메일이 보입니다. 탈퇴하면 키와 받은 우편도 지웁니다. **2.9.4 공용 작업 공간을 쓸 때만**: 공간마다 참가자 이메일 목록과 참가자별로 봉인한 공간 키, 공간 이름과 메시지의 암호문·보낸 사람 이메일·시각을 둡니다(서버는 내용을 읽을 수 없음). 메시지는 공간마다 최근 2000개, 최대 30일까지만 두고, 호스트가 공간을 닫거나 탈퇴하면 바로 지웁니다. 참가자가 나가거나 내보내지면 그 사람의 목록 항목과 봉인한 키를 지웁니다. 2.9.5 공간의 파일은 암호문과 크기·올린 시각만 두고, 모든 참가자가 받으면 바로, 받지 않아도 7일 뒤 지웁니다. 2.9.6 공유 드라이브는 파일마다 최신본의 암호문과 크기·바뀐 시각·올린 회원만 두고(2.9.7부터 올린 회원의 이메일을 참가자에게 보여 줍니다)(이름·경로도 암호문, 호스트 계정마다 그 사람이 연 모든 공간 합 200MB), 지운 파일은 내용 없이 지웠다는 기록만 남기며, 공간을 닫거나 호스트가 탈퇴하면 모두 지웁니다 |
| 업데이트 서버(PIDS Tech.가 운영) | 일반적인 HTTP 정보(IP 주소·시각·`POSCHAT` 이름표). 앱 버전·사용자 정보는 보내지 않습니다 | 새 버전 확인(설정에서 끌 수 있음)과 설치 파일 받기. Microsoft Store판은 확인만 하고 내려받지 않습니다 |
| GitHub(`raw.githubusercontent.com`), 받지 못하면 업데이트 서버 | 일반적인 HTTP 정보(IP 주소·시각·`POSCHAT` 이름표) | 하루에 한 번 모델 목록(공개 저장소의 `models.json`) 받기(설정 → 업데이트에서 끌 수 있음). 받기만 하고 아무것도 보내지 않습니다 |
| Hugging Face(`huggingface.co`) | 일반적인 HTTP 정보 | PO노트의 음성 인식 모델을 처음 받을 때. 음성은 이 기기 안에서만 처리합니다 |
| PyPI(`pypi.org`·`files.pythonhosted.org`), GitHub(`github.com`) | 일반적인 HTTP 정보, 설치할 패키지 이름 | Lab·에이전트 자동화에서 Python 스크립트를 실행할 때: 빠진 패키지 확인·설치(2.9), 2.9.10부터 실행 전에 미리 설치. 이 PC에 Python이 없으면 처음 한 번 POSCHAT 전용 Python(python-build-standalone, 약 25MB)을 GitHub에서 받습니다. 코드·데이터는 보내지 않습니다 |
| 사용자가 키를 넣어 둔 Anthropic·OpenAI의 웹 검색 기능 | 에이전트·채팅이 찾는 검색어(대화 내용은 보내지 않음) | 2.9.2: 키 없는 웹 검색(DuckDuckGo)이 막혔을 때만. 그 키의 사용량으로 청구됩니다(Claude는 검색 1회 약 $0.01) |
| arXiv·Semantic Scholar·Crossref·OpenAlex | 사용자가 찾는 논문 검색어·식별자 | 논문 열기·찾기를 쓸 때 |
| 사용자가 연 웹사이트 | 일반적인 웹 브라우징 정보 | 앱 안의 브라우저로 사이트를 열 때 |
| 대화에 쓰는 AI 서비스(POSTECH GenAI·Anthropic·OpenAI) | 주 모니터의 화면 이미지(줄인 것) | '컴퓨터 조작'(2.5, Windows, 기본 꺼짐)을 켜고 보낸 작업의 각 단계. 앱은 이미지를 저장하지 않습니다. 로컬 모델로 조작하면(2.6) 이 PC 밖으로 보내지 않습니다 |

각 서비스는 받은 정보를 그 서비스의 정책에 따라 처리합니다(예: Anthropic, POSTECH GenAI). 모델 서비스에 보내기 싫은 내용은 보내지 마세요.
'AI 실행 정책'의 Local Only를 켜면 모델 호출이 이 기기의 로컬 AI로만 갑니다.

### 사용자가 켰을 때만(선택 기능)
| 기능 | 받는 곳 | 보내는 것 |
|---|---|---|
| GitHub 커넥터 | GitHub | 저장소·이슈·PR 조회와 사용자가 승인한 쓰기 |
| Google Drive·Docs·Sheets·Slides·Gmail·Calendar 커넥터 | Google | 사용자가 요청한 파일·메일·일정 조회와 승인한 쓰기·전송 |
| Google Drive 동기화 | Google Drive의 앱 전용 숨김 폴더 | 기기 사이에 맞출 데이터(암호화) |
| Notion·Firecrawl·Zotero 커넥터 | 각 서비스 | 사용자가 요청한 조회·쓰기 |
| Langfuse 내보내기(기본 꺼짐) | 사용자가 넣은 Langfuse 주소 | 관측 메타데이터. '내용 포함'을 따로 켜면 질문·답변 앞부분(비밀·이메일은 가림) |
| 외부 MCP 서버 | 사용자가 추가한 서버 | 그 서버의 도구에 넘긴 인자 |
| 부적절한 응답 신고 | GitHub 이슈(공개) | 사용자가 고르고 확인한 내용만. 앱이 따로 보내지 않고 브라우저에서 사용자가 직접 올립니다 |

전송·삭제·외부 쓰기처럼 되돌리기 어려운 동작은 실행 전에 승인을 받습니다.

## 4. 마이크·파일·명령
- **마이크**는 PO노트에서 녹음을 시작할 때와, 입력창의 마이크 버튼을 눌렀을 때(2.6 음성 입력)만 씁니다. 음성 인식은 기기 안에서 하고, PO노트 녹음은 데이터 폴더에 저장합니다. 음성 입력의 소리는 저장하지 않고 글만 입력창에 넣습니다.
- **답변 읽어 주기**(2.6)는 OS에 설치된 이 PC 안의 음성만 씁니다(온라인 음성은 쓰지 않음).
- **파일**은 사용자가 고른 작업 폴더와 첨부한 파일만 읽습니다.
- **명령 실행**(Code·Lab·에이전트)은 사용자가 승인하거나 권한 모드에서 허용한 것만 실행하며, API 키 같은 비밀 환경 변수는 넘기지 않습니다.

## 5. 아동
POSCHAT은 만 14세 미만 아동을 대상으로 하지 않으며, 아동의 정보를 일부러 모으지 않습니다.

## 6. 바뀔 때
이 문서를 바꾸면 이 페이지에 새 시행일과 함께 올리고, 바뀐 내용은 [변경 기록](https://github.com/pidstech/POSCHAT/commits/main/docs/privacy-policy.md)에서 볼 수 있습니다.

## 7. 문의
- 개발: PIDS Tech. 팀 · 서비스 대표자: 김범준
- 메일: [beomjoon@pidstech.com](mailto:beomjoon@pidstech.com)
- 소스 코드(AGPL-3.0-only): https://github.com/pidstech/POSCHAT

---

## Privacy Policy (English summary)
POSCHAT is an unofficial project by the PIDS Tech. team; it is not an official product of POSTECH. **The developer runs an update server and, since 2.9.1, an optional account server; the app sends neither any chats, files, or API keys.** Signing up is optional (for beta features): the account server stores only your email, a hash of an authentication value derived from your password on your PC (since 2.9.7 the password itself never leaves your PC; accounts created earlier send it once, at the first 2.9.7 sign-in, to switch over), and hashed login tokens (30-day expiry). You can delete your account at any time in Settings → POSCHAT account. If you use the 2.9.3 beta conversation sharing or agent mail, the account server also relays end-to-end encrypted messages (it cannot read them), keeps your public key and a password-locked private key, and stores each message with the sender/recipient emails until it is received or deleted (at most 30 days). If you use the 2.9.4 beta shared agent workspace, the account server relays the workspace name and messages encrypted end to end (it cannot read them), with the member email list, sender emails and timestamps; messages are kept for at most 30 days (latest 2,000 per workspace) and deleted when the host closes the workspace or deletes their account. Messages you write in a workspace are seen by the other members; since 2.9.5 each member's own app answers that member's messages with their own API key, sending the workspace conversation as context to the AI service that member uses (in 2.9.4 the host's app answered every message). Since 2.9.6 each workspace has a shared drive on the account server: the latest version of every file in the workspace folder (except hidden files and files over 10 MB) is stored encrypted end to end, including its name and path, until the workspace is closed (200 MB per host account, across all workspaces that member hosts). Files and images shared in a workspace are relayed the same way (encrypted; deleted from the server once every member has received them, or after 7 days at most). Since 2.9.7 you can optionally sign in with ChatGPT to use your own ChatGPT plan instead of an API key: you sign in on OpenAI's site in your browser, the app sends a random per-device identifier (not your email) and the app name to OpenAI, keeps the resulting tokens and your account email only on your device (never on our servers), and sends your questions and context directly to OpenAI with storage turned off (store=false). Requests count against your ChatGPT plan under OpenAI's terms and privacy policy; POSCHAT charges nothing for this. Signing out revokes the token at OpenAI and deletes it from your device.
Your prompts and attachments are sent directly to the AI model service you choose (POSTECH GenAI API by default, Anthropic Claude API, a compatible endpoint you enter, or a local Ollama model that stays on your device).
Chats, settings, and logs stay on your device; API keys and tokens are kept in the operating system's secure storage.
The app contacts the update server to check for new versions (can be turned off; the Microsoft Store edition only checks; the server sees only your IP address and a generic HTTP request), GitHub (or the update server) once a day to download the public model list `models.json` (can be turned off; nothing is sent), Hugging Face to download the on-device speech model once, and paper services (arXiv, Semantic Scholar, Crossref, OpenAlex) when you search papers.
Connectors (GitHub, Google, Notion, Firecrawl, Zotero), Google Drive sync (encrypted), Langfuse export (off by default), external MCP servers, and content reports (public GitHub issues you submit yourself in the browser) work only when you enable or use them.
The microphone is used only while recording in PO Note, and speech recognition runs on the device. Contact: beomjoon@pidstech.com.
