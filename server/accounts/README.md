# POSCHAT 회원 서버 (2.9.1, 2.9.3 우편함)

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
베타 기능 목록은 `FEATURES`(지금 `["reasoning", "share", "agents"]`)로 모든 회원에게 같게 엽니다.
