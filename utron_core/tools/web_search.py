"""Búsqueda web e investigación: DuckDuckGo (sin clave) o Tavily/Brave si hay clave, y extracción limpia de páginas."""
from __future__ import annotations

import os
import re

import httpx

from . import tool

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ULTRON/1.0"


def _ddg(query: str, n: int) -> list[dict]:
    try:
        from ddgs import DDGS  # paquete actual
    except ImportError:
        from duckduckgo_search import DDGS  # nombre antiguo
    # si no hay resultados (pasa con consultas muy concretas, p. ej. con la fecha exacta), se reintenta más general
    tries = [(query, "es-es")]
    short = _simplify(query)
    if short and short != query:
        tries.append((short, "es-es"))
    tries.append((short or query, "wt-wt"))
    for q, region in tries:
        try:
            with DDGS() as d:
                res = [{"title": r.get("title"), "url": r.get("href"), "snippet": r.get("body")}
                       for r in d.text(q, max_results=n, region=region)]
        except Exception:      # DDGSException «No results found», límites de los buscadores…
            res = []
        if res:
            return res
    return {"resultados": [], "aviso": "La búsqueda no devolvió resultados. Prueba con menos palabras (sin fechas) "
                                      "o lee directamente la web de un medio con fetch_page."}


_DATE_RX = re.compile(r"\b(?:\d{1,2}\s+(?:de\s+)?)?(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|"
                      r"setiembre|octubre|noviembre|diciembre)(?:\s+(?:de\s+)?\d{4})?\b|\b(?:19|20)\d{2}\b", re.I)


def _simplify(query: str) -> str:
    """Quita fechas y años de la consulta (los buscadores suelen fallar con ellos)."""
    return re.sub(r"\s{2,}", " ", _DATE_RX.sub(" ", query)).strip()


def _tavily(query: str, n: int) -> list[dict]:
    r = httpx.post("https://api.tavily.com/search", json={"api_key": os.environ["TAVILY_API_KEY"], "query": query, "max_results": n}, timeout=20)
    r.raise_for_status()
    return [{"title": x["title"], "url": x["url"], "snippet": x.get("content", "")[:400]} for x in r.json().get("results", [])]


def _brave(query: str, n: int) -> list[dict]:
    r = httpx.get("https://api.search.brave.com/res/v1/web/search", params={"q": query, "count": n},
                  headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"], "Accept": "application/json"}, timeout=20)
    r.raise_for_status()
    return [{"title": x["title"], "url": x["url"], "snippet": re.sub("<[^>]+>", "", x.get("description", ""))} for x in r.json().get("web", {}).get("results", [])]


@tool("web_search", "Busca en internet en tiempo real. Devuelve títulos, URLs y fragmentos. Úsala para datos actuales o que no conozcas con certeza.",
      {"query": {"type": "string"}, "max_results": {"type": "integer", "description": "1-10, por defecto 6."}}, ["query"],
      describe=lambda a: f"web_search(\"{a.get('query','')[:80]}\")")
def web_search(query: str, max_results: int = 6):
    n = max(1, min(10, max_results))
    if os.getenv("TAVILY_API_KEY"):
        return _tavily(query, n)
    if os.getenv("BRAVE_API_KEY"):
        return _brave(query, n)
    return _ddg(query, n)


@tool("fetch_page", "Descarga una página web y devuelve su texto principal limpio (documentación, artículos).",
      {"url": {"type": "string"}, "max_chars": {"type": "integer", "description": "Por defecto 12000."}}, ["url"],
      describe=lambda a: f"Leyendo {a.get('url','')[:100]}")
def fetch_page(url: str, max_chars: int = 12000):
    r = httpx.get(url, headers={"User-Agent": UA}, follow_redirects=True, timeout=25)
    r.raise_for_status()
    html = r.text
    text = None
    try:
        import trafilatura
        text = trafilatura.extract(html, include_links=False, include_tables=True, favor_recall=True)
    except ImportError:
        pass
    if not text:
        html = re.sub(r"(?is)<(script|style|nav|footer|header|noscript|svg)[^>]*>.*?</\1>", " ", html)
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"&nbsp;", " ", text)
        text = re.sub(r"\s{2,}", "\n", text)
    return {"url": str(r.url), "content": text.strip()[:max_chars]}
