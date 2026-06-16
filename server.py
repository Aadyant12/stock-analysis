#!/usr/bin/env python3
"""Local proxy server for Yahoo Finance API (avoids CORS issues)."""

import http.server
import http.cookiejar
import json
import re
import ssl
import time
import urllib.request
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from email.utils import parsedate_to_datetime

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

PORT = int(os.environ.get("PORT", 8888))
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
YAHOO_QUOTE = "https://query1.finance.yahoo.com/v7/finance/quote"

_crumb = None
_cookie_jar = None

def _get_crumb_and_cookies():
    global _crumb, _cookie_jar
    if _crumb and _cookie_jar:
        return _crumb, _cookie_jar
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=SSL_CTX),
    )
    opener.addheaders = [("User-Agent", "Mozilla/5.0")]
    try:
        opener.open("https://fc.yahoo.com", timeout=10)
    except urllib.error.HTTPError:
        pass
    req = urllib.request.Request("https://query2.finance.yahoo.com/v1/test/getcrumb")
    resp = opener.open(req, timeout=10)
    _crumb = resp.read().decode()
    _cookie_jar = jar
    return _crumb, _cookie_jar

def _fetch_quote_with_crumb(symbols):
    crumb, jar = _get_crumb_and_cookies()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=SSL_CTX),
    )
    opener.addheaders = [("User-Agent", "Mozilla/5.0")]
    url = f"{YAHOO_QUOTE}?symbols={symbols}&crumb={urllib.parse.quote(crumb)}"
    resp = opener.open(url, timeout=10)
    return json.loads(resp.read())

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

def _http_get(url, headers=None):
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=10, context=SSL_CTX) as resp:
        return resp.read()

def _fetch_yahoo_news(sym):
    items = []
    try:
        url = f"https://query2.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(sym, safe='')}&quotesCount=0&newsCount=5&listsCount=0"
        data = json.loads(_http_get(url))
        for item in data.get("news", []):
            thumb = None
            resolutions = (item.get("thumbnail") or {}).get("resolutions") or []
            if resolutions:
                thumb = resolutions[0].get("url")
            items.append({
                "title": item.get("title", ""),
                "url": item.get("link", ""),
                "source": item.get("publisher", ""),
                "time": item.get("providerPublishTime", 0),
                "tickers": item.get("relatedTickers", []),
                "thumbnail": thumb,
                "feed": "yahoo",
            })
    except Exception:
        pass
    return items

def _fetch_finviz_news(sym):
    items = []
    try:
        url = f"https://finviz.com/quote.ashx?t={urllib.parse.quote(sym, safe='')}"
        page = _http_get(url, {"Accept-Encoding": "identity"}).decode("utf-8", errors="replace")
        rows = re.findall(
            r'<td[^>]*width="130"[^>]*>(.*?)</td>\s*<td[^>]*>.*?class="tab-link-news"[^>]*href="([^"]+)"[^>]*>\s*(.*?)\s*</a>',
            page, re.DOTALL
        )
        for date_str, link, title in rows[:8]:
            items.append({
                "title": title.strip(),
                "url": link,
                "source": "Finviz",
                "timeLabel": date_str.strip(),
                "tickers": [sym],
                "thumbnail": None,
                "feed": "finviz",
            })
    except Exception:
        pass
    return items

def _fetch_google_news(sym):
    items = []
    try:
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(sym + ' stock', safe='')}&hl=en-US&gl=US&ceid=US:en"
        xml = _http_get(url).decode("utf-8", errors="replace")
        entries = re.findall(
            r'<item>.*?<title>(.*?)</title>.*?<link>(.*?)</link>.*?<pubDate>(.*?)</pubDate>.*?<source[^>]*>(.*?)</source>',
            xml, re.DOTALL
        )
        for title, link, pub_date, source in entries[:5]:
            try:
                ts = int(parsedate_to_datetime(pub_date).timestamp())
            except Exception:
                ts = 0
            items.append({
                "title": title.strip(),
                "url": link.strip(),
                "source": source.strip(),
                "time": ts,
                "tickers": [sym],
                "thumbnail": None,
                "feed": "google",
            })
    except Exception:
        pass
    return items

def _fetch_stocktwits(sym):
    items = []
    try:
        url = f"https://api.stocktwits.com/api/2/streams/symbol/{urllib.parse.quote(sym, safe='')}.json"
        data = json.loads(_http_get(url))
        for msg in data.get("messages", [])[:10]:
            sentiment = ((msg.get("entities") or {}).get("sentiment") or {}).get("basic")
            items.append({
                "body": msg.get("body", ""),
                "user": msg.get("user", {}).get("username", ""),
                "avatar": msg.get("user", {}).get("avatar_url", ""),
                "time": msg.get("created_at", ""),
                "sentiment": sentiment,
                "tickers": [sym],
                "url": f"https://stocktwits.com/{msg.get('user', {}).get('username', '')}/message/{msg.get('id', '')}",
                "feed": "stocktwits",
            })
    except Exception:
        pass
    return items


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/summary"):
            self._proxy_summary()
        elif self.path.startswith("/api/news"):
            self._proxy_news()
        elif self.path.startswith("/api/search"):
            self._proxy_search()
        elif self.path.startswith("/api/quote"):
            self._proxy_quote()
        elif self.path.startswith("/api/chart/"):
            self._proxy_chart()
        else:
            super().do_GET()

    def _proxy_summary(self):
        qs = self.path.split("?", 1)[1] if "?" in self.path else ""
        params = urllib.parse.parse_qs(qs)
        symbol = params.get("symbol", [""])[0].strip()
        period = params.get("period", ["day"])[0]

        if not symbol:
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": "symbol required"}).encode())
            return

        # Fetch actual price data for the period
        range_map = {"day": "1d", "week": "5d", "month": "1mo", "year": "1y"}
        chart_range = range_map.get(period, "1d")
        price_info = ""
        try:
            chart_url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol, safe='')}?interval=1d&range={chart_range}"
            chart_data = json.loads(_http_get(chart_url))
            result = chart_data["chart"]["result"][0]
            meta = result["meta"]
            closes = [c for c in result["indicators"]["quote"][0]["close"] if c is not None]
            current = meta.get("regularMarketPrice", closes[-1] if closes else 0)
            if period == "day":
                start = meta.get("chartPreviousClose", closes[0] if closes else current)
            else:
                start = closes[0] if closes else current
            change = current - start
            pct = (change / start * 100) if start else 0
            direction = "up" if change >= 0 else "down"
            price_info = f"{symbol} is currently at ${current:.2f}. Over the past {period}, it has moved {direction} by ${abs(change):.2f} ({abs(pct):.1f}%), from ${start:.2f} to ${current:.2f}."
        except Exception:
            price_info = f"Price data unavailable for {symbol}."

        articles = []
        for fn in (_fetch_yahoo_news, _fetch_finviz_news, _fetch_google_news):
            try:
                articles.extend(fn(symbol))
            except Exception:
                pass

        headlines = []
        seen = set()
        for a in articles:
            title = a.get("title", "").strip()
            key = title.lower()[:50]
            if key and key not in seen:
                seen.add(key)
                source = a.get("source", "")
                headlines.append(f"- {title} ({source})")
        headlines = headlines[:20]

        prompt = f"""You are a stock market analyst. Based on the price data and news headlines below for {symbol}, provide a concise 3-4 sentence summary explaining why this stock has moved the way it has over the past {period}. The price data is factual — do not contradict it.

{price_info}

Recent headlines:
{chr(10).join(headlines) if headlines else 'No recent headlines found.'}

Summary:"""

        try:
            payload = json.dumps({
                "model": "mistral",
                "prompt": prompt,
                "stream": True,
                "options": {"temperature": 0.3, "num_predict": 200}
            }).encode()
            req = urllib.request.Request(
                f"{OLLAMA_URL}/api/generate",
                data=payload,
                headers={"Content-Type": "application/json", "ngrok-skip-browser-warning": "1"},
                method="POST"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            with urllib.request.urlopen(req, timeout=120) as resp:
                for line in resp:
                    chunk = json.loads(line)
                    token = chunk.get("response", "")
                    if token:
                        self.wfile.write(f"data: {json.dumps({'token': token})}\n\n".encode())
                        self.wfile.flush()
                    if chunk.get("done"):
                        break
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception as e:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(f"data: {json.dumps({'error': str(e)})}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    def _proxy_news(self):
        qs = self.path.split("?", 1)[1] if "?" in self.path else ""
        params = urllib.parse.parse_qs(qs)
        symbols = [s.strip() for s in params.get("symbols", [""])[0].split(",") if s.strip()]
        source_filter = params.get("source", ["all"])[0]

        fetchers = []
        if source_filter in ("all", "yahoo"):
            fetchers.append(("yahoo", _fetch_yahoo_news))
        if source_filter in ("all", "finviz"):
            fetchers.append(("finviz", _fetch_finviz_news))
        if source_filter in ("all", "google"):
            fetchers.append(("google", _fetch_google_news))
        if source_filter in ("all", "stocktwits"):
            fetchers.append(("stocktwits", _fetch_stocktwits))

        per_ticker = {sym: [] for sym in symbols}
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = {}
            for sym in symbols:
                for name, fn in fetchers:
                    fut = pool.submit(fn, sym)
                    futures[fut] = sym
            for fut in as_completed(futures):
                sym = futures[fut]
                try:
                    per_ticker[sym].extend(fut.result())
                except Exception:
                    pass

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(per_ticker).encode())

    def _proxy_search(self):
        qs = self.path.split("?", 1)[1] if "?" in self.path else ""
        params = urllib.parse.parse_qs(qs)
        query = params.get("q", [""])[0]
        encoded = urllib.parse.quote(query, safe="")
        url = f"https://query2.finance.yahoo.com/v1/finance/search?q={encoded}&quotesCount=8&newsCount=0&listsCount=0"
        self._proxy(url)

    def _proxy_quote(self):
        qs = self.path.split("?", 1)[1] if "?" in self.path else ""
        params = urllib.parse.parse_qs(qs)
        symbols = params.get("symbols", [""])[0]
        try:
            global _crumb, _cookie_jar
            data = _fetch_quote_with_crumb(symbols)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())
            return
        except Exception:
            _crumb = None
            _cookie_jar = None
            try:
                data = _fetch_quote_with_crumb(symbols)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())
                return
            except Exception as e:
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode())
                return

    def _proxy_chart(self):
        rest = self.path[len("/api/chart/"):]
        url = f"{YAHOO_CHART}{rest}"
        self._proxy(url)

    def _proxy(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=10, context=SSL_CTX) as resp:
                data = resp.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
        except urllib.error.HTTPError as e:
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())
        except Exception as e:
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())

    def log_message(self, format, *args):
        print(f"  {args[0]}")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

import subprocess
def _ensure_ollama():
    try:
        urllib.request.urlopen(f"{OLLAMA_URL}/api/version", timeout=2)
        print(f"  Ollama reachable at {OLLAMA_URL}")
        return
    except Exception:
        pass
    if "localhost" not in OLLAMA_URL and "127.0.0.1" not in OLLAMA_URL:
        print(f"  Warning: remote Ollama at {OLLAMA_URL} is not reachable. AI summaries will fail.")
        return
    ollama_bin = "/Applications/Ollama.app/Contents/Resources/ollama"
    if not os.path.exists(ollama_bin):
        print("  Warning: Ollama not installed. AI summaries will be unavailable.")
        return
    print("  Starting Ollama...")
    subprocess.Popen(
        [ollama_bin, "serve"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    for _ in range(15):
        time.sleep(1)
        try:
            urllib.request.urlopen(f"{OLLAMA_URL}/api/version", timeout=2)
            print("  Ollama started.")
            return
        except Exception:
            pass
    print("  Warning: could not start Ollama.")

_ensure_ollama()
print(f"\n  Stock Dashboard running at http://localhost:{PORT}\n")
import socketserver
class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
ThreadedHTTPServer(("", PORT), Handler).serve_forever()
