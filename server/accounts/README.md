# POSCHAT 회원 서버 (2.9.1, 2.9.3 우편함, 2.9.4 공용 작업 공간, 2.9.5 공간 파일)

고급 베타 기능을 여는 선택 회원. `pidstech.com` 서버에서 돕니다.

| 무엇 | 어디 |
|---|---|
| 코드 | `/opt/poschat-accounts/app/accounts_server.py` (root 소유, 644) |
| DB | `/opt/poschat-accounts/db/accounts.sqlite3` (서비스 계정 `poschat-acct`만, 폴더 0700·파일 0600) |
| 서비스 | `poschat-accounts.service` (127.0.0.1:8790, systemd 권한 축소) |
| 공개 주소 | `https://pidstech.com/api/account/` — nginx `pids-tls.conf`의 `location ^~ /api/account/`(HTTPS만, IP당 분당 30회, 본문 8KB). 2.9.3: `location = /api/account/send`만 본문 5MB |
| SELinux | `semanage port -a -t http_port_t -p tcp 8790` (nginx가 이 포트에만 붙도록. `httpd_can_network_connect`는 켜지 않음) |

API: `POST signup|login {email,password}` → `{token,email,features,expires}`, `GET me`(Bearer), `POST logout`(Bearer), `POST delete {password}`(Bearer).

2.9.3 우편함(대화 공유·에이전트 우편, 모두 Bearer). 서버는 공개키·비밀번호로 잠긴 개인키·암호문만 다룬다(종단간 암호화, `e2e.py`):
`GET|POST keys {public,wrapped,salt}`, `POST lookup {email}` → 공개키(회원당 시간당 120회), `POST send {to,kind: share|agent,body}`(시간당 60회, 암호문 4MB까지, 받는 사람 우편함 200통·64MB까지, 30일 보관),
`GET inbox`, `GET inbox/<id>`(받는 사람만), `POST inbox/<id>/delete`.
nginx: POST 허용 map에 `keys|lookup|send|inbox/[0-9]+/delete`를 더하고, 우편함 주소(`= keys|lookup|send|inbox`, `^~ /api/account/inbox/`)는
따로 `zone=poschat_mail`(IP당 분당 120회, burst 40)로 받는다. 가입·로그인·탈퇴는 그대로 분당 30회. 2026-12-22 배포(백업 `pids-tls.conf.bak-20261222-1159`).

2.9.4 공용 작업 공간(모두 Bearer). 서버는 중계만 한다 — 공간 이름(meta)·메시지는 공간 키로 잠근 암호문, 공간 키는 참가자마다 공개키로 봉인(wrapped):
`GET rooms` → 내 공간 목록(meta·내 wrapped·역할·참가자 이메일·호스트 연결), `GET rooms/feed?after=<id>&serve=<id,…>` → 새 메시지 200개씩
(serve: 호스트가 그 기기에서 에이전트를 돌리는 공간 — 그 공간만 '호스트 연결됨'을 갱신, 40초),
`POST rooms/create {id,meta,wrapped}`(id는 앱이 정한 16~32자), `POST rooms/<id>/invite {email,wrapped}`·`remove {email}`·`close`·`meta {meta}`(호스트만),
`POST rooms/<id>/leave`(참가자), `POST rooms/<id>/post {kind: user|agent|system, body}`(agent·system은 호스트만, 암호문 256KB까지).
상한: 공간당 20명, 호스트당 20개, 공간당 최근 2000개·30일, 글 시간당 600회, 관리 시간당 120회. 호스트가 탈퇴하면 공간째 지운다(ON DELETE CASCADE).
nginx: POST 허용 map에 `rooms/create|rooms/[A-Za-z0-9_-]+/(invite|remove|leave|close|meta|post)`를 더하고,
`location ^~ /api/account/rooms`는 `zone=poschat_room`(IP당 분당 600회, burst 100 — 화면에 연 공간은 3초마다 받으므로 학교 NAT 뒤 여러 명), 본문 300KB.

2.9.5: 참가자마다 자기 에이전트를 쓰므로 `kind: agent`·`notice`도 누구나(참가자) 자기 이름으로 올린다(쓴 사람이 크레딧 부담). 공간 파일: `POST rooms/<id>/file {body}`(참가자, 공간 키로 잠근 암호문 14MB까지 — 원본 10MB) → `{id}`, `GET rooms/<id>/file/<n>` → `{body}`(참가자만).
이름·종류·해시는 메시지(암호문) 안에만 있다. 지금 참가자가 모두 받으면 바로 지우고, 아니어도 7일 뒤 지운다. 공간마다 150MB, 서버 전체 800MB,
디스크 여유 1GB 아래면 받지 않는다(507). 올리기 시간당 200회. nginx: POST map에 `file`, rooms location 안에 `location ~ /file$`(본문 15MB).

배포·갱신:

```bash
sudo install -o root -g root -m 644 server/accounts/accounts_server.py /opt/poschat-accounts/app/
sudo install -o root -g root -m 644 server/accounts/poschat-accounts.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl restart poschat-accounts
curl -s https://pidstech.com/api/account/me   # {"error": "로그인이 필요합니다."}
```

백업(서버에 sqlite3 명령이 없으므로 파이썬으로, 서비스 계정으로 읽는다):

```bash
sudo /usr/bin/python3 -I -c "import sqlite3; s=sqlite3.connect('file:/opt/poschat-accounts/db/accounts.sqlite3?mode=ro', uri=True); d=sqlite3.connect('/root/accounts-$(date +%F).sqlite3'); s.backup(d)"
```

DB를 직접 고칠 때는 `sudo -u poschat-acct`로 연다(root로 열면 -wal·-shm 파일이 root 소유가 되어 서비스가 쓰지 못할 수 있다).
로그(`journalctl -u poschat-accounts`)에는 이벤트 종류와 사용자 번호만 남습니다(이메일·비밀번호·토큰 없음).
베타 기능 목록은 `FEATURES`(지금 `["reasoning", "share", "agents", "rooms"]`)로 모든 회원에게 같게 엽니다.
