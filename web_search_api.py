# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.2: 모델 회사의 공식 웹 검색으로 찾기(사용자 제보: 웹 검색이 자주 실패).

키 없이 쓰는 DuckDuckGo는 자동 요청을 막을 때가 많다(HTTP 202). 사용자가 넣어 둔 본인 키가 있으면
그 회사의 공식 검색 기능을 대신 쓴다. 추가 설정은 없다.
- Anthropic: Messages API의 web_search 서버 도구(검색 1회당 약 $0.01 + 토큰, 가장 싼 Haiku 5.5로 부른다)
- OpenAI: Responses API의 web_search 도구(gpt-5-mini)
보내는 것은 검색어뿐이다(대화 내용은 보내지 않는다). 결과는 web_research.search와 같은 [{"title","url","snippet"}].
"""
import os

ANTHROPIC_SEARCH_MODEL = "claude-haiku-5-5"
ANTHROPIC_SEARCH_TOOL = {"type": "web_search_20260318", "name": "web_search", "max_uses": 1}
# 위 도구를 받지 않는 계정·플랫폼(HTTP 400)이면 기본 버전으로 한 번 더
ANTHROPIC_SEARCH_TOOL_BASIC = {"type": "web_search_20250305", "name": "web_search", "max_uses": 1}
OPENAI_SEARCH_MODEL = "gpt-5-mini"
TIMEOUT = 60
PROMPT = ("Search the web once for the query below, then list the most relevant results, one short line each "
          "(no commentary).\n\nQuery: {query}")


class SearchApiError(Exception):
    pass


def available_keys(config=None):
    """[(회사, 키)] 사용자가 넣어 둔 본인 키. 지금 고른 API 방식의 회사를 앞에 둔다."""
    if config is None:
        import storage
        config = storage.load_config()
    keys = []
    anthropic = (config.get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    openai = (config.get("openai_api_key") or os.environ.get("OPENAI_API_KEY") or "").strip()
    if anthropic:
        keys.append(("anthropic", anthropic))
    if openai:
        keys.append(("openai", openai))
    if config.get("api_mode") == "openai":
        keys.sort(key=lambda k: k[0] != "openai")
    return keys


def search(query, limit=8, config=None):
    errors = []
    for provider, key in available_keys(config):
        try:
            found = (_anthropic if provider == "anthropic" else _openai)(query, key)
        except SearchApiError as e:
            errors.append(str(e))
            continue
        if found:
            return found[:limit]
    if errors:
        raise SearchApiError("; ".join(errors))
    return []


# ---- Anthropic ----

def _anthropic(query, key):
    try:
        return _anthropic_once(query, key, ANTHROPIC_SEARCH_TOOL)
    except SearchApiError as e:
        if "HTTP 400" not in str(e):
            raise
    return _anthropic_once(query, key, ANTHROPIC_SEARCH_TOOL_BASIC)


def _anthropic_once(query, key, tool):
    import api

    params = {"model": ANTHROPIC_SEARCH_MODEL, "max_tokens": 2048, "tools": [tool],
              "output_config": {"effort": "low"},
              "messages": [{"role": "user", "content": PROMPT.format(query=query)}]}
    sdk = api._anthropic_sdk()
    try:
        if sdk is not None:
            client = sdk.Anthropic(api_key=key, base_url=api.ANTHROPIC_BASE_URL, timeout=TIMEOUT, max_retries=1)
            try:
                data = client.messages.create(**params).to_dict()
            except sdk.APIStatusError as e:
                raise SearchApiError(f"Claude 웹 검색 오류(HTTP {e.status_code})") from e
            except sdk.APIConnectionError as e:
                raise SearchApiError("Claude 웹 검색에 연결하지 못했습니다") from e
        else:
            r = api._send("POST", f"{api.ANTHROPIC_BASE_URL}/v1/messages",
                          api._anthropic_headers(key, **{"Content-Type": "application/json"}), params, TIMEOUT)
            if r.status_code != 200:
                raise SearchApiError(f"Claude 웹 검색 오류(HTTP {r.status_code})")
            data = r.json()
    except api.ApiError as e:
        raise SearchApiError(f"Claude 웹 검색 실패: {e}") from e
    return parse_anthropic(data)


def parse_anthropic(data):
    """Messages 응답 → 결과. 검색 결과 블록(제목·주소)에 본문 인용(cited_text)을 요약으로 붙인다."""
    content = data.get("content") or []
    cited = {}
    for block in content:
        if block.get("type") == "text":
            for c in block.get("citations") or []:
                url, text = c.get("url"), " ".join(str(c.get("cited_text") or "").split())
                if url and text and url not in cited:
                    cited[url] = text[:300]
    out, seen = [], set()
    for block in content:
        if block.get("type") != "web_search_tool_result" or not isinstance(block.get("content"), list):
            continue   # 오류면 content가 목록이 아니라 객체다
        for r in block["content"]:
            url = r.get("url") or ""
            if r.get("type") == "web_search_result" and url.startswith(("http://", "https://")) and url not in seen:
                seen.add(url)
                out.append({"title": r.get("title") or url, "url": url, "snippet": cited.get(url, "")})
    return out


# ---- OpenAI ----

def _openai(query, key):
    import api

    payload = {"model": OPENAI_SEARCH_MODEL, "input": PROMPT.format(query=query), "store": False,
               "tools": [{"type": "web_search"}], "include": ["web_search_call.action.sources"],
               "reasoning": {"effort": "low"}}
    try:
        r = api._send("POST", f"{api.OPENAI_BASE_URL}/responses",
                      api._openai_headers(key, **{"Content-Type": "application/json"}), payload, TIMEOUT)
    except api.ApiError as e:
        raise SearchApiError(f"OpenAI 웹 검색 실패: {e}") from e
    if r.status_code != 200:
        raise SearchApiError(f"OpenAI 웹 검색 오류(HTTP {r.status_code})")
    return parse_openai(r.json())


def parse_openai(data):
    """Responses 응답 → 결과. 답의 인용(url_citation)을 먼저, 검색이 본 출처(sources)를 뒤에."""
    out, seen = [], set()

    def add(url, title="", snippet=""):
        if isinstance(url, str) and url.startswith(("http://", "https://")) and url not in seen:
            seen.add(url)
            out.append({"title": title or url, "url": url, "snippet": snippet})

    sources = []
    for item in data.get("output") or []:
        if item.get("type") == "message":
            for part in item.get("content") or []:
                text = part.get("text") or ""
                for a in part.get("annotations") or []:
                    if a.get("type") == "url_citation":
                        s, e = a.get("start_index"), a.get("end_index")
                        snippet = text[s:e] if isinstance(s, int) and isinstance(e, int) else ""
                        add(a.get("url"), a.get("title") or "", " ".join(snippet.split())[:300])
        elif item.get("type") == "web_search_call":
            sources += [s.get("url") for s in ((item.get("action") or {}).get("sources") or []) if isinstance(s, dict)]
    for url in sources:
        add(url)
    return out
