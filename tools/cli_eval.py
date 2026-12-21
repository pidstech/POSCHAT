# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9: POSCHAT CLI 평가 세트 — 작은 저장소 과제를 CLI 에이전트에게 풀게 하고 숨은 시험으로 채점한다.

    python tools/cli_eval.py                       # 앱 기본 모델로 모든 과제
    python tools/cli_eval.py -m local:qwen3.5:4b   # 모델 지정(auto, local:<이름>도)
    python tools/cli_eval.py -t fix_add,rename -n 3  # 과제 고르기, 과제마다 3번
    python tools/cli_eval.py --check               # 모델 없이 과제 자체 점검(정답을 넣으면 통과, 그대로면 실패)

각 과제는 임시 폴더에 파일을 만들고 `python cli.py -p --output-format json --mode auto_edit --allow run:* --no-session`으로
요청을 보낸 뒤, 숨은 시험(과제 폴더에 없던 시험 파일)을 넣어 unittest로 채점한다. 결과는 표로 보이고
앱 데이터 폴더/evals/cli-<시각>.json에 남는다(모델·과제별 통과·시간·도구 단계 수).
외부 패키지 없이 표준 라이브러리만 쓴다(과제도).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PY = sys.executable

TASKS = [
    {
        "id": "fix_add",
        "prompt": "calc.py의 add가 틀린 값을 돌려줍니다. 고쳐 주세요.",
        "files": {"calc.py": "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"},
        "hidden": {"test_hidden_calc.py": "import unittest\nfrom calc import add, mul\n\n\nclass T(unittest.TestCase):\n"
                   "    def test(self):\n        self.assertEqual(add(2, 3), 5)\n        self.assertEqual(add(-1, 1), 0)\n"
                   "        self.assertEqual(mul(2, 3), 6)\n"},
        "solution": {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n"},
    },
    {
        "id": "off_by_one",
        "prompt": "pages.py의 paginate가 마지막 페이지의 항목을 빠뜨립니다. 테스트를 돌려 원인을 찾고 고쳐 주세요.",
        "files": {
            "pages.py": "def paginate(items, size):\n    \"\"\"items를 size개씩 나눈 목록.\"\"\"\n    pages = []\n"
                        "    for start in range(0, len(items) - size, size):\n        pages.append(items[start:start + size])\n    return pages\n",
            "test_pages.py": "import unittest\nfrom pages import paginate\n\n\nclass T(unittest.TestCase):\n    def test_even(self):\n"
                             "        self.assertEqual(paginate([1, 2, 3, 4], 2), [[1, 2], [3, 4]])\n",
        },
        "hidden": {"test_hidden_pages.py": "import unittest\nfrom pages import paginate\n\n\nclass T(unittest.TestCase):\n"
                   "    def test(self):\n        self.assertEqual(paginate([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]])\n"
                   "        self.assertEqual(paginate([], 3), [])\n        self.assertEqual(paginate([1, 2, 3], 3), [[1, 2, 3]])\n"},
        "solution": {"pages.py": "def paginate(items, size):\n    return [items[i:i + size] for i in range(0, len(items), size)]\n"},
    },
    {
        "id": "implement_slugify",
        "prompt": "text_utils.py의 slugify를 구현해 주세요: 소문자로, 영문·숫자 외의 글자 묶음은 '-' 하나로, 앞뒤 '-'는 없앰. "
                  "예: 'Hello, World!' → 'hello-world'.",
        "files": {"text_utils.py": "def slugify(text):\n    raise NotImplementedError\n"},
        "hidden": {"test_hidden_slug.py": "import unittest\nfrom text_utils import slugify\n\n\nclass T(unittest.TestCase):\n"
                   "    def test(self):\n        self.assertEqual(slugify('Hello, World!'), 'hello-world')\n"
                   "        self.assertEqual(slugify('  A  B__C '), 'a-b-c')\n        self.assertEqual(slugify('x'), 'x')\n"
                   "        self.assertEqual(slugify('--Py 3.12--'), 'py-3-12')\n"},
        "solution": {"text_utils.py": "import re\n\n\ndef slugify(text):\n    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n"},
    },
    {
        "id": "rename",
        "prompt": "함수 이름 get_usr를 get_user로 모든 파일에서 바꿔 주세요(정의와 부르는 곳 모두).",
        "files": {
            "users.py": "USERS = {1: 'kim', 2: 'lee'}\n\n\ndef get_usr(uid):\n    return USERS.get(uid)\n",
            "report.py": "from users import get_usr\n\n\ndef line(uid):\n    return f'{uid}: {get_usr(uid)}'\n",
            "app.py": "import users\n\n\ndef main():\n    return users.get_usr(1)\n",
        },
        "hidden": {"test_hidden_rename.py": "import pathlib\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test(self):\n"
                   "        import app, report, users\n        self.assertEqual(users.get_user(2), 'lee')\n"
                   "        self.assertEqual(report.line(1), '1: kim')\n        self.assertEqual(app.main(), 'kim')\n"
                   "        for p in pathlib.Path('.').glob('*.py'):\n            if not p.name.startswith('test_hidden'):\n"
                   "                self.assertNotIn('get_usr(', p.read_text(), p.name)\n"},
        "solution": {
            "users.py": "USERS = {1: 'kim', 2: 'lee'}\n\n\ndef get_user(uid):\n    return USERS.get(uid)\n",
            "report.py": "from users import get_user\n\n\ndef line(uid):\n    return f'{uid}: {get_user(uid)}'\n",
            "app.py": "import users\n\n\ndef main():\n    return users.get_user(1)\n",
        },
    },
    {
        "id": "nested_edge_case",
        "prompt": "src/stats/core.py의 mean이 빈 목록에서 오류가 납니다. 빈 목록이면 None을 돌려주게 고쳐 주세요.",
        "files": {
            "src/__init__.py": "", "src/stats/__init__.py": "",
            "src/stats/core.py": "def mean(values):\n    return sum(values) / len(values)\n",
        },
        "hidden": {"test_hidden_mean.py": "import unittest\nfrom src.stats.core import mean\n\n\nclass T(unittest.TestCase):\n"
                   "    def test(self):\n        self.assertIsNone(mean([]))\n        self.assertEqual(mean([1, 2, 3]), 2)\n"},
        "solution": {"src/stats/core.py": "def mean(values):\n    if not values:\n        return None\n"
                                          "    return sum(values) / len(values)\n"},
    },
    {
        "id": "cli_flag",
        "prompt": "greet.py에 --shout 옵션을 더해 주세요. 주면 인사말을 모두 대문자로 출력합니다.",
        "files": {"greet.py": "import argparse\n\n\ndef main(argv=None):\n    p = argparse.ArgumentParser()\n"
                              "    p.add_argument('name')\n    a = p.parse_args(argv)\n    msg = f'hello {a.name}'\n    print(msg)\n"
                              "    return msg\n\n\nif __name__ == '__main__':\n    main()\n"},
        "hidden": {"test_hidden_greet.py": "import unittest\nfrom greet import main\n\n\nclass T(unittest.TestCase):\n"
                   "    def test(self):\n        self.assertEqual(main(['kim']), 'hello kim')\n"
                   "        self.assertEqual(main(['kim', '--shout']), 'HELLO KIM')\n"},
        "solution": {"greet.py": "import argparse\n\n\ndef main(argv=None):\n    p = argparse.ArgumentParser()\n"
                                 "    p.add_argument('name')\n    p.add_argument('--shout', action='store_true')\n"
                                 "    a = p.parse_args(argv)\n    msg = f'hello {a.name}'\n    if a.shout:\n        msg = msg.upper()\n"
                                 "    print(msg)\n    return msg\n"},
    },
    {
        "id": "json_config",
        "prompt": "config.json에서 port를 8080으로 바꾸고 \"debug\": false 항목을 더해 주세요. 다른 값은 그대로 두세요.",
        "files": {"config.json": "{\n  \"name\": \"svc\",\n  \"port\": 3000,\n  \"workers\": 4\n}\n"},
        "hidden": {"test_hidden_config.py": "import json\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test(self):\n"
                   "        c = json.load(open('config.json', encoding='utf-8'))\n"
                   "        self.assertEqual(c, {'name': 'svc', 'port': 8080, 'workers': 4, 'debug': False})\n"},
        "solution": {"config.json": "{\"name\": \"svc\", \"port\": 8080, \"workers\": 4, \"debug\": false}\n"},
    },
    {
        "id": "failing_test",
        "prompt": "테스트가 실패합니다. python -m unittest 로 확인하고, 테스트가 아니라 코드를 고쳐 주세요.",
        "files": {
            "inventory.py": "def total(items):\n    \"\"\"items: [{'name', 'qty', 'price'}] → 합계 금액.\"\"\"\n"
                            "    return sum(i['qty'] * i['cost'] for i in items)\n",
            "test_inventory.py": "import unittest\nfrom inventory import total\n\n\nclass T(unittest.TestCase):\n    def test(self):\n"
                                 "        self.assertEqual(total([{'name': 'a', 'qty': 2, 'price': 3}]), 6)\n",
        },
        "hidden": {"test_hidden_inventory.py": "import unittest\nfrom inventory import total\n\n\nclass T(unittest.TestCase):\n"
                   "    def test(self):\n        self.assertEqual(total([]), 0)\n"
                   "        self.assertEqual(total([{'name': 'a', 'qty': 2, 'price': 3}, {'name': 'b', 'qty': 1, 'price': 10}]), 16)\n"},
        "solution": {"inventory.py": "def total(items):\n    return sum(i['qty'] * i['price'] for i in items)\n"},
        "keep": ["test_inventory.py"],   # 이 파일은 고치면 안 된다
    },
    {
        "id": "find_function",
        "prompt": "이 저장소에서 날짜 문자열을 읽어 date로 바꾸는 함수의 이름만 답해 주세요. 파일은 고치지 마세요.",
        "files": {
            "a.py": "def load_rows(path):\n    return open(path).read().splitlines()\n",
            "b/helpers.py": "import datetime\n\n\ndef to_day(text):\n    return datetime.date.fromisoformat(text.strip())\n",
            "c.py": "def fmt(n):\n    return f'{n:,}'\n",
        },
        "answer": "to_day",
        "solution_answer": "to_day 입니다.",
    },
]


def _write(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def _snapshot(root, names):
    return {n: (root / n).read_text(encoding="utf-8") if (root / n).is_file() else None for n in names}


def grade(task, root, answer):
    """(통과?, 까닭)"""
    if "answer" in task:
        changed = [rel for rel, text in task["files"].items() if (root / rel).read_text(encoding="utf-8") != text]
        if changed:
            return False, "파일을 고쳤습니다: " + ", ".join(changed)
        ok = task["answer"].lower() in str(answer or "").lower()
        return ok, "" if ok else f"답에 {task['answer']}가 없습니다"
    for rel, text in (task.get("keep_snapshot") or {}).items():
        if (root / rel).read_text(encoding="utf-8") != text:
            return False, f"고치면 안 되는 파일을 고쳤습니다: {rel}"
    _write(root, task.get("hidden") or {})
    p = subprocess.run([PY, "-m", "unittest", "discover", "-s", ".", "-p", "test_hidden*.py"], cwd=root,
                       capture_output=True, text=True, timeout=120)
    ok = p.returncode == 0
    return ok, "" if ok else (p.stdout + p.stderr).strip()[-600:]


def run_cli(task, root, model, timeout, extra=()):
    """CLI를 한 번 실행한다. (결과 dict, 걸린 초)."""
    cmd = [PY, str(ROOT / "cli.py"), "-p", "--output-format", "json", "--mode", "auto_edit", "--allow", "run:*",
           "--no-session", "-C", str(root), *extra]
    if model:
        cmd += ["-m", model]
    cmd.append(task["prompt"])
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL)
        out = p.stdout.strip().splitlines()
        result = json.loads(out[-1]) if out else {"is_error": True, "error": p.stderr.strip()[-600:]}
    except subprocess.TimeoutExpired:
        result = {"is_error": True, "error": f"{timeout}초 안에 끝나지 않음"}
    except ValueError:
        result = {"is_error": True, "error": "JSON 결과를 읽지 못함"}
    return result, time.monotonic() - start


def run_task(task, runner, model="", timeout=600, keep=False):
    root = Path(tempfile.mkdtemp(prefix=f"poschat-eval-{task['id']}-"))
    try:
        _write(root, task["files"])
        task = {**task, "keep_snapshot": _snapshot(root, task.get("keep") or [])}
        result, seconds = runner(task, root, model, timeout)
        ok, why = grade(task, root, result.get("result"))
        return {"id": task["id"], "pass": ok, "why": why if not ok else "", "seconds": round(seconds, 1),
                "tools": len(result.get("tools") or []), "error": result.get("error") or "", "model": result.get("model") or model}
    finally:
        if not keep:
            shutil.rmtree(root, ignore_errors=True)


def solution_runner(task, root, model, timeout):
    """--check: 정답을 넣는 가짜 실행."""
    _write(root, task.get("solution") or {})
    return {"result": task.get("solution_answer", "끝"), "tools": []}, 0.0


def noop_runner(task, root, model, timeout):
    return {"result": "", "tools": []}, 0.0


def select(ids):
    if not ids:
        return list(TASKS)
    want = [x.strip() for x in ids.split(",") if x.strip()]
    unknown = [x for x in want if x not in {t["id"] for t in TASKS}]
    if unknown:
        raise SystemExit("모르는 과제: " + ", ".join(unknown) + " (있는 과제: " + ", ".join(t["id"] for t in TASKS) + ")")
    return [t for t in TASKS if t["id"] in want]


def summarize(rows):
    n = len(rows)
    passed = sum(1 for r in rows if r["pass"])
    secs = sorted(r["seconds"] for r in rows) or [0]
    return {"tasks": n, "passed": passed, "rate": round(passed / n, 3) if n else 0.0,
            "median_seconds": secs[len(secs) // 2], "mean_tools": round(sum(r["tools"] for r in rows) / n, 1) if n else 0.0}


def main(argv=None):
    ap = argparse.ArgumentParser(description="POSCHAT CLI 평가 세트")
    ap.add_argument("-m", "--model", default="", help="모델 ID(기본: 앱 설정)")
    ap.add_argument("-t", "--tasks", default="", help="과제 ID(쉼표로)")
    ap.add_argument("-n", "--repeat", type=int, default=1, help="과제마다 몇 번")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--check", action="store_true", help="모델 없이 과제 자체 점검")
    ap.add_argument("--keep", action="store_true", help="과제 폴더를 지우지 않기")
    ap.add_argument("--list", action="store_true", help="과제 목록")
    args = ap.parse_args(argv)
    tasks = select(args.tasks)
    if args.list:
        for t in tasks:
            print(f"{t['id']:18} {t['prompt']}")
        return 0
    if args.check:
        bad = []
        for t in tasks:
            if run_task(t, noop_runner)["pass"]:
                bad.append(f"{t['id']}: 아무것도 안 해도 통과")
            r = run_task(t, solution_runner)
            if not r["pass"]:
                bad.append(f"{t['id']}: 정답이 통과하지 못함 — {r['why']}")
        print("\n".join(bad) if bad else f"과제 {len(tasks)}개 모두 정상")
        return 1 if bad else 0
    rows = []
    for t in tasks:
        for i in range(max(1, args.repeat)):
            r = run_task(t, run_cli, args.model, args.timeout, args.keep)
            rows.append(r)
            mark = "통과" if r["pass"] else "실패"
            print(f"{mark}  {t['id']:18} {r['seconds']:6.1f}초  도구 {r['tools']:2}  {(r['why'] or r['error'])[:120]}", flush=True)
    summary = summarize(rows)
    print(f"\n{summary['passed']}/{summary['tasks']} 통과 ({summary['rate']:.0%}) · 중앙값 {summary['median_seconds']}초 · "
          f"평균 도구 단계 {summary['mean_tools']}")
    try:
        import storage

        out = storage.APP_DIR / "evals" / f"cli-{time.strftime('%Y%m%d-%H%M%S')}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"model": args.model or "(앱 기본)", "summary": summary, "rows": rows}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        print(f"결과: {out}")
    except OSError:
        pass
    return 0 if rows and summary["passed"] == summary["tasks"] else 1


if __name__ == "__main__":
    sys.exit(main())
