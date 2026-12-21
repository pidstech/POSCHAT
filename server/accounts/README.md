# POSCHAT 회원 서버 (2.9.1)

고급 베타 기능을 여는 선택 회원. `pidstech.com` 서버에서 돕니다.

| 무엇 | 어디 |
|---|---|
| 코드 | `/opt/poschat-accounts/app/accounts_server.py` (root 소유, 644) |
| DB | `/opt/poschat-accounts/db/accounts.sqlite3` (서비스 계정 `poschat-acct`만, 폴더 0700·파일 0600) |
| 서비스 | `poschat-accounts.service` (127.0.0.1:8790, systemd 권한 축소) |
| 공개 주소 | `https://pidstech.com/api/account/` — nginx `pids-tls.conf`의 `location ^~ /api/account/`(HTTPS만, IP당 분당 30회, 본문 8KB) |
| SELinux | `semanage port -a -t http_port_t -p tcp 8790` (nginx가 이 포트에만 붙도록. `httpd_can_network_connect`는 켜지 않음) |

API: `POST signup|login {email,password}` → `{token,email,features,expires}`, `GET me`(Bearer), `POST logout`(Bearer), `POST delete {password}`(Bearer).

배포·갱신:

```bash
sudo install -o root -g root -m 644 server/accounts/accounts_server.py /opt/poschat-accounts/app/
sudo install -o root -g root -m 644 server/accounts/poschat-accounts.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl restart poschat-accounts
curl -s https://pidstech.com/api/account/me   # {"error": "로그인이 필요합니다."}
```

백업: `sudo sqlite3 /opt/poschat-accounts/db/accounts.sqlite3 ".backup /root/accounts-$(date +%F).sqlite3"`.
로그(`journalctl -u poschat-accounts`)에는 이벤트 종류와 사용자 번호만 남습니다(이메일·비밀번호·토큰 없음).
베타 기능 목록은 `FEATURES`(지금 `["reasoning"]`)로 모든 회원에게 같게 엽니다.
