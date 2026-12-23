# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9: 파이썬 스크립트가 'No module named X'로 실패하면 필요한 패키지를 알아서 설치한다(Lab·에이전트 자동화·Code 에이전트).

- 출력에서 빠진 모듈 이름을 찾고, 표준 라이브러리·작업 폴더의 내 모듈은 빼고, 모듈 이름 → PyPI 패키지 이름으로 바꾼다(cv2 → opencv-python 등).
- 잘 알려진 패키지가 아니면 PyPI에서 확인한다: 없는 이름, 처음 올라온 지 90일이 안 된 이름은 설치하지 않는다
  (모델이 지어낸 이름을 노리고 미리 올려 둔 악성 패키지를 피하려고). 이 확인에는 패키지 이름만 보낸다.
- `python -m pip install`로 그 Python에 설치한다. 시스템 Python이 설치를 막으면(PEP 668 'externally-managed')
  앱 데이터 폴더에 POSCHAT 전용 가상 환경(시스템 패키지도 보임)을 만들어 거기에 설치하고, 이후 그 Python을 쓴다.
- pip가 없으면 ensurepip로 먼저 깐다. 설치 기록은 logs/exec.jsonl에 남는다(runner_mcp._log).
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import storage

MISSING_RE = re.compile(r"(?:ModuleNotFoundError|ImportError): No module named ['\"]?([A-Za-z_][A-Za-z0-9_.]*)")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
MIN_AGE_DAYS = 90
INSTALL_TIMEOUT = 900
MAX_ROUNDS = 3

# 모듈 이름과 설치 이름이 다른 흔한 경우
ALIASES = {
    "cv2": "opencv-python", "sklearn": "scikit-learn", "skimage": "scikit-image", "PIL": "Pillow", "yaml": "PyYAML",
    "bs4": "beautifulsoup4", "dateutil": "python-dateutil", "dotenv": "python-dotenv", "docx": "python-docx",
    "pptx": "python-pptx", "Crypto": "pycryptodome", "serial": "pyserial", "usb": "pyusb", "magic": "python-magic",
    "attr": "attrs", "jwt": "PyJWT", "fitz": "PyMuPDF", "win32api": "pywin32", "win32com": "pywin32",
    "google.protobuf": "protobuf", "OpenSSL": "pyOpenSSL", "Bio": "biopython", "mpl_toolkits": "matplotlib",
    "pymatgen": "pymatgen", "ase": "ase", "rdkit": "rdkit", "torchvision": "torchvision", "tensorflow": "tensorflow",
    "jax": "jax", "lightgbm": "lightgbm", "xgboost": "xgboost", "catboost": "catboost", "umap": "umap-learn",
    "faiss": "faiss-cpu", "igraph": "igraph", "louvain": "louvain", "Levenshtein": "Levenshtein", "zmq": "pyzmq",
    "markdown": "Markdown", "gi": "PyGObject", "sentencepiece": "sentencepiece", "tables": "tables", "h5py": "h5py",
    "netCDF4": "netCDF4", "osgeo": "GDAL", "shapely": "shapely", "pyproj": "pyproj", "ruamel": "ruamel.yaml",
    "psycopg2": "psycopg2-binary", "MySQLdb": "mysqlclient", "ldap": "python-ldap", "telegram": "python-telegram-bot",
    "discord": "discord.py", "socks": "PySocks", "nbconvert": "nbconvert", "nbformat": "nbformat", "ipykernel": "ipykernel",
}
# PyPI 확인 없이 설치하는 잘 알려진 패키지(설치 이름, 소문자)
KNOWN = {
    "numpy", "scipy", "pandas", "matplotlib", "seaborn", "plotly", "scikit-learn", "scikit-image", "statsmodels",
    "sympy", "networkx", "pillow", "opencv-python", "torch", "torchvision", "torchaudio", "tensorflow", "keras", "jax",
    "transformers", "datasets", "tokenizers", "accelerate", "sentencepiece", "lightgbm", "xgboost", "catboost",
    "requests", "httpx", "aiohttp", "beautifulsoup4", "lxml", "pyyaml", "toml", "tomli", "openpyxl", "xlrd", "xlsxwriter",
    "python-docx", "python-pptx", "pypdf", "pymupdf", "reportlab", "tqdm", "rich", "click", "typer", "jinja2", "markdown",
    "python-dateutil", "pytz", "tzdata", "python-dotenv", "attrs", "pydantic", "sqlalchemy", "psycopg2-binary", "pymysql",
    "h5py", "tables", "netcdf4", "xarray", "dask", "numba", "cython", "polars", "pyarrow", "biopython", "pymatgen", "ase",
    "rdkit", "umap-learn", "faiss-cpu", "jupyter", "notebook", "nbconvert", "nbformat", "ipykernel", "ipython",
    "pytest", "black", "flake8", "mypy", "pyjwt", "pycryptodome", "cryptography", "pyserial", "pyzmq", "shapely",
    "pyproj", "geopandas", "folium", "bokeh", "altair", "dash", "streamlit", "flask", "fastapi", "uvicorn", "django",
    "openai", "anthropic", "tiktoken", "joblib", "imageio", "soundfile", "librosa", "pydub", "mpi4py", "tabulate",
    "pywin32", "pyopenssl", "pyautogui", "pynput", "selenium", "playwright", "boto3", "google-cloud-storage", "ruamel.yaml",
    "levenshtein", "rapidfuzz", "nltk", "spacy", "gensim", "wordcloud", "pykrx", "finance-datareader", "yfinance", "ta",
}
STDLIB = set(getattr(sys, "stdlib_module_names", ())) | {"__future__", "_thread"}

_lock = threading.Lock()
_age_cache = {}


class InstallError(Exception):
    pass


def managed_dir():
    return storage.APP_DIR / "python-env"


def managed_python():
    """POSCHAT 전용 가상 환경의 Python(있으면)."""
    d = managed_dir()
    exe = d / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return str(exe) if exe.is_file() else ""


def missing_modules(output):
    """실행 출력에서 빠진 모듈 이름(맨 앞 부분, 순서 유지, 중복 없음)."""
    out = []
    for m in MISSING_RE.finditer(str(output or "")):
        full = m.group(1).strip(".")
        name = "google.protobuf" if full.startswith("google.protobuf") else full.split(".")[0]
        if name and name not in out:
            out.append(name)
    return out


def _is_local(module, cwd):
    if not cwd:
        return False
    base = Path(str(cwd))
    top = module.split(".")[0]
    return (base / f"{top}.py").exists() or (base / top).is_dir()


def package_for(module):
    if module in ALIASES:
        return ALIASES[module]
    top = module.split(".")[0]
    return ALIASES.get(top, top.replace("_", "-"))


def _first_upload_age_days(package, timeout=8.0):
    """PyPI에 처음 올라온 지 며칠인지. 없는 이름이면 None. 이름만 보낸다."""
    key = package.lower()
    if key in _age_cache:
        return _age_cache[key]
    url = f"https://pypi.org/pypi/{package}/json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "POSCHAT", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        _age_cache[key] = None
        return None
    times = []
    for files in (data.get("releases") or {}).values():
        for f in files or []:
            t = f.get("upload_time_iso_8601") or f.get("upload_time")
            if t:
                times.append(t[:10])
    if not times:
        _age_cache[key] = None
        return None
    first = time.mktime(time.strptime(min(times), "%Y-%m-%d"))
    age = (time.time() - first) / 86400
    _age_cache[key] = age
    return age


def vet(package):
    """설치해도 될지: (ok, 까닭)."""
    if not NAME_RE.match(package):
        return False, "이름 형식이 이상합니다"
    if package.lower() in KNOWN:
        return True, ""
    age = _first_upload_age_days(package)
    if age is None:
        return False, "PyPI에 없는 이름이거나 확인하지 못했습니다"
    if age < MIN_AGE_DAYS:
        return False, f"PyPI에 올라온 지 {int(age)}일밖에 안 된 패키지입니다"
    return True, ""


def plan(output, cwd=None):
    """출력 → (설치할 패키지, 건너뛴 [(모듈, 까닭)])."""
    install, skipped = [], []
    for module in missing_modules(output):
        top = module.split(".")[0]
        if top in STDLIB:
            skipped.append((module, "표준 라이브러리입니다(Python 설치가 불완전할 수 있습니다)"))
            continue
        if _is_local(module, cwd):
            skipped.append((module, "작업 폴더의 모듈입니다(경로 문제일 수 있습니다)"))
            continue
        pkg = package_for(module)
        ok, why = vet(pkg)
        if ok:
            if pkg not in install:
                install.append(pkg)
        else:
            skipped.append((module, f"{pkg}: {why}"))
    return install, skipped


def _pip_env():
    # 2.9.7 보안: 비밀 이름의 환경 변수(API 키·토큰)는 pip에 넘기지 않는다
    try:
        import code_runner

        env = code_runner.clean_env()
    except Exception:
        env = {k: v for k, v in os.environ.items() if not re.search(r"(?i)key|token|secret|passw|credential", k)}
    env.update(PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INPUT="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return env


def _safe_cwd():
    """2.9.7 보안: `python -m pip`은 현재 폴더를 모듈 경로 맨 앞에 넣는다 — 작업 폴더가 아닌 앱 데이터 폴더에서 실행한다."""
    for d in (storage.APP_DIR, Path.home()):
        if Path(d).is_dir():
            return str(d)
    return None


def _call(args, timeout=INSTALL_TIMEOUT):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, env=_pip_env(), creationflags=flags,
                           cwd=_safe_cwd())
    except subprocess.TimeoutExpired:
        return 124, "시간 초과"
    except OSError as e:
        return 127, str(e)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", errors="replace")


def _make_managed(python):
    d = managed_dir()
    d.parent.mkdir(parents=True, exist_ok=True)
    code, out = _call([python, "-m", "venv", "--system-site-packages", str(d)], 300)
    if code != 0 or not managed_python():
        raise InstallError("POSCHAT 전용 Python 환경을 만들지 못했습니다: " + out.strip()[-500:])
    return managed_python()


def install(python, packages, log=None):
    """packages를 python에 설치한다. 돌려주는 값: 실제로 설치한 Python(전용 환경으로 바뀌었을 수 있음). 실패하면 InstallError."""
    packages = [p for p in packages if NAME_RE.match(p)]
    if not packages:
        return python
    with _lock:
        target = python
        args = lambda exe: [exe, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", *packages]  # noqa: E731
        code, out = _call(args(target))
        if code != 0 and "No module named pip" in out:
            _call([target, "-m", "ensurepip", "--upgrade"], 300)
            code, out = _call(args(target))
        if code != 0 and "externally-managed-environment" in out:
            target = managed_python() or _make_managed(python)
            code, out = _call(args(target))
        if log:
            log(target, " ".join(packages), {"code": code, "stdout": out[-4000:], "stderr": "", "timed_out": code == 124})
        if code != 0:
            raise InstallError(f"{', '.join(packages)} 설치에 실패했습니다:\n" + out.strip()[-1500:])
        return target


def _log(target, what, result):
    try:
        import runner_mcp

        runner_mcp._log("pip_install", target, what, result)
    except Exception:
        pass


def fix(python, output, cwd=None, notify=None, confirm=None):
    """출력에 빠진 모듈이 있으면 설치한다. (설치한 Python 또는 None, 사용자에게 보일 글).
    None이면 설치할 것이 없거나 설치하지 못한 것(글에 까닭).
    confirm(packages) -> bool: 2.9.7 보안 — 있으면 설치 전에 묻는다(거부하면 설치하지 않음)."""
    packages, skipped = plan(output, cwd)
    notes = [f"자동 설치하지 않음 — {m}: {why}" for m, why in skipped]
    if not packages:
        return None, "\n".join(notes)
    if confirm is not None and not confirm(packages):
        return None, "\n".join(notes + [f"사용자가 패키지 설치를 거부했습니다: {', '.join(packages)}"])
    if notify:
        notify(f"필요한 패키지를 설치하는 중: {', '.join(packages)}")
    try:
        target = install(python, packages, log=_log)
    except InstallError as e:
        return None, "\n".join(notes + [str(e)])
    moved = f" (POSCHAT 전용 Python 환경: {target})" if target != python else ""
    return target, "\n".join([f"패키지를 자동으로 설치했습니다: {', '.join(packages)}{moved}"] + notes)


def _first_word(command):
    import shlex

    try:
        words = shlex.split(str(command or ""), posix=os.name != "nt")
    except ValueError:
        words = str(command or "").split()
    words = [w for w in words if "=" not in w or w.startswith(("/", "."))][:1]   # 앞의 VAR=값 은 건너뛴다
    return words[0].strip('"') if words else ""


def _inside(path, root):
    a, b = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(root))
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def trusted_python(command, workspace):
    """2.9.7 보안: 자동 설치해도 되는 Python. (실행 파일, "") 또는 ("", 까닭).
    PATH에서 찾은 Python(경로·실제 경로 모두 작업 폴더 밖)이나 POSCHAT 전용 환경만 — 작업 폴더 안(에이전트가 만들 수 있음)이나
    경로로 지정한 Python(임시·캐시 폴더 등 샌드박스가 쓸 수 있는 곳)에는 샌드박스 밖에서 pip를 돌리지 않는다."""
    import shutil

    first = _first_word(command)
    if not first:
        return "", ""
    base = os.path.basename(first).lower()
    if not re.match(r"^(python(\d+(\.\d+)?)?|py)(\.exe)?$", base):
        return "", ""
    managed = managed_python()
    if os.sep in first or "/" in first:
        if managed and os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(managed)):
            return managed, ""
        return "", "경로로 지정한 Python에는 자동으로 설치하지 않습니다(PATH의 python이나 POSCHAT 전용 환경만)"
    exe = shutil.which(first)
    if not exe:
        return "", ""
    roots = [str(workspace)]
    try:
        roots.append(os.path.realpath(str(workspace)))
    except OSError:
        pass
    for cand in (exe, os.path.realpath(exe)):
        if any(_inside(cand, r) for r in roots):
            return "", "작업 폴더 안의 Python이라 자동으로 설치하지 않습니다"
    return exe, ""


def python_of(command, default=""):
    """명령이 실행할 Python 실행 파일(첫 낱말이 python·python3·py·…/python이면). 아니면 None."""
    import shutil

    first = _first_word(command)
    if not first:
        return None
    if default and os.path.normcase(first) == os.path.normcase(default):
        return default
    base = os.path.basename(first).lower()
    if not re.match(r"^(python(\d+(\.\d+)?)?|py)(\.exe)?$", base):
        return None
    if os.sep in first or "/" in first:
        return first if os.path.isfile(first) else None
    return shutil.which(first)


# ---- 2.9.10: 실행 전에 필요한 패키지를 미리 설치한다 ----

def _imports_of_source(text):
    import ast

    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names = [node.module]
        for n in names:
            top = "google.protobuf" if n.startswith("google.protobuf") else n.split(".")[0]
            if top and top not in out:
                out.append(top)
    return out


def script_imports(path):
    """스크립트(.py)나 노트북(.ipynb)이 가져오는 최상위 모듈 이름(코드는 실행하지 않고 읽기만)."""
    path = Path(path)
    try:
        if path.stat().st_size > 5_000_000:
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if path.suffix.lower() != ".ipynb":
        return _imports_of_source(text)
    try:
        nb = json.loads(text)
    except ValueError:
        return []
    out = []
    for cell in nb.get("cells") or []:
        if cell.get("cell_type") != "code":
            continue
        src = cell.get("source") or ""
        src = "".join(src) if isinstance(src, list) else str(src)
        # 매직(%·!) 줄은 파이썬 문법이 아니다
        src = "\n".join("" if ln.lstrip().startswith(("%", "!")) else ln for ln in src.splitlines())
        for m in _imports_of_source(src):
            if m not in out:
                out.append(m)
    return out


def not_importable(python, modules):
    """그 Python에서 찾지 못하는 모듈들(import하지 않고 find_spec만)."""
    modules = [m for m in modules if re.match(r"^[A-Za-z_][A-Za-z0-9_.]*$", m)][:200]
    if not modules or not python:
        return []
    code = ("import importlib.util, json, sys\n"
            "out = []\n"
            "for m in sys.argv[1:]:\n"
            "    try:\n"
            "        ok = importlib.util.find_spec(m) is not None\n"
            "    except Exception:\n"
            "        ok = False\n"
            "    if not ok: out.append(m)\n"
            "print(json.dumps(out))")
    code_, out = _call([python, "-I", "-c", code, *modules], 60)
    if code_ != 0:
        return []
    try:
        return [m for m in json.loads(out.strip().splitlines()[-1]) if m in modules]
    except (ValueError, IndexError):
        return []


def plan_for_script(python, path, cwd=None):
    """실행 전에 설치할 패키지: (설치할 것, 건너뛴 [(모듈, 까닭)])."""
    script_dir = str(Path(path).parent)
    mods = []
    for m in script_imports(path):
        if m.split(".")[0] in STDLIB or _is_local(m, cwd) or _is_local(m, script_dir):
            continue
        mods.append(m)
    missing = not_importable(python, mods)
    if not missing:
        return [], []
    text = "\n".join(f"ModuleNotFoundError: No module named '{m}'" for m in missing)
    return plan(text, cwd)
