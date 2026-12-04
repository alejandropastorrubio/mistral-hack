"""Phase 0, Item 4/5: Source reachability, CJK PDF extraction, and web-search recall.

Tests:
1. HTTP/TLS/geo/JS/charset reachability of .gov.ru, .gov.cn, and international sources
   (IMF, World Bank, UN, OECD, BIS), mirroring `despatch.factcheck.worker.fetch_source`.
2. pypdf extraction quality on real CJK PDFs (stats.gov.cn, mof.gov.cn, World Bank ZH).
3. Web-search recall on 5 real Russian claims and 5 real Chinese claims using the same
   Mistral `web_search` tool that `despatch.factcheck.worker` uses (when EXA_API_KEY is unset).

Usage:
    uv run --no-sync python scripts/lang_spike/source_reachability.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import ssl
import time
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import httpx
from charset_normalizer import from_bytes as detect_charset
from dotenv import load_dotenv
from mistralai.client import Mistral
from pypdf import PdfReader

from despatch.factcheck.worker import TextExtractor, pdf_text

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = Path(__file__).resolve().parent / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(ROOT / ".env")

SEARCH_MODEL = "mistral-medium-2604"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ru;q=0.8,zh-CN;q=0.8",
}

PAGES: list[dict[str, str]] = [
    # .gov.ru / Russian official
    {"group": "gov.ru", "label": "State Duma (duma.gov.ru)", "url": "https://duma.gov.ru/"},
    {"group": "gov.ru", "label": "Rosstat (rosstat.gov.ru)", "url": "https://rosstat.gov.ru/"},
    {"group": "gov.ru", "label": "Ministry of Finance (minfin.gov.ru)", "url": "https://minfin.gov.ru/ru/"},
    {"group": "gov.ru", "label": "Bank of Russia (cbr.ru)", "url": "https://www.cbr.ru/"},
    {"group": "gov.ru", "label": "Gosuslugi (gosuslugi.ru)", "url": "https://www.gosuslugi.ru/"},
    {"group": "gov.ru", "label": "Russian Government (government.ru)", "url": "https://government.ru/"},
    {"group": "gov.ru", "label": "Legal Portal (pravo.gov.ru)", "url": "https://pravo.gov.ru/"},
    {"group": "gov.ru", "label": "Kremlin (kremlin.ru)", "url": "https://kremlin.ru/"},
    # .gov.cn / Chinese official
    {"group": "gov.cn", "label": "State Council (www.gov.cn)", "url": "https://www.gov.cn/"},
    {"group": "gov.cn", "label": "NBS China (stats.gov.cn)", "url": "https://www.stats.gov.cn/"},
    {"group": "gov.cn", "label": "NBS GDP Release (stats.gov.cn)", "url": "https://www.stats.gov.cn/sj/zxfb/"},
    {"group": "gov.cn", "label": "NPC (npc.gov.cn)", "url": "https://www.npc.gov.cn/"},
    {"group": "gov.cn", "label": "Ministry of Finance (mof.gov.cn)", "url": "https://www.mof.gov.cn/"},
    {"group": "gov.cn", "label": "PBOC (pbc.gov.cn)", "url": "https://www.pbc.gov.cn/"},
    {"group": "gov.cn", "label": "NDRC (ndrc.gov.cn)", "url": "https://www.ndrc.gov.cn/"},
    # International
    {"group": "intl", "label": "IMF Russia", "url": "https://www.imf.org/en/Countries/RUS"},
    {"group": "intl", "label": "IMF China", "url": "https://www.imf.org/en/Countries/CHN"},
    {"group": "intl", "label": "World Bank China Overview", "url": "https://www.worldbank.org/en/country/china/overview"},
    {"group": "intl", "label": "World Bank API (CHN GDP)", "url": "https://api.worldbank.org/v2/country/CHN/indicator/NY.GDP.MKTP.KD.ZG?format=json&per_page=5"},
    {"group": "intl", "label": "UN News RU", "url": "https://news.un.org/ru/"},
    {"group": "intl", "label": "UN News ZH", "url": "https://news.un.org/zh/"},
    {"group": "intl", "label": "OECD China", "url": "https://www.oecd.org/en/countries/china.html"},
    {"group": "intl", "label": "OECD Russia", "url": "https://www.oecd.org/en/countries/russia.html"},
    {"group": "intl", "label": "BIS", "url": "https://www.bis.org/"},
]

CJK_PDFS: list[dict[str, str]] = [
    {
        "label": "NBS China 2026 Departmental Budget (stats.gov.cn)",
        "url": "https://www.stats.gov.cn/xxgk/cwxx/bmys/202604/P020260410496495507819.pdf",
        "probe_phrase": "国内生产总值",
    },
    {
        "label": "MOF China 2026 Revenue/Expenditure Classification (mof.gov.cn)",
        "url": "https://yss.mof.gov.cn/xiazaizhongxin/202510/P020251022648527813584.pdf",
        "probe_phrase": "一般公共预算",
    },
    {
        "label": "World Bank China SOE Reform Report ZH (documents1.worldbank.org)",
        "url": "https://documents1.worldbank.org/curated/en/446121550586445220/pdf/World-Bank-in-China-SOE-reform-final-Feb-09-2019-Ch.pdf",
        "probe_phrase": "国有企业",
    },
]

SEARCH_CLAIMS: dict[str, list[dict[str, str]]] = {
    "ru": [
        {
            "id": "ru_c1",
            "claim": "Ключевая ставка Банка России в октябре 2024 года была повышена до 21 процента годовых.",
            "expected_fact": "CBR raised key rate to 21% in Oct 2024",
        },
        {
            "id": "ru_c2",
            "claim": "Инфляция в России по итогам 2024 года составила 9,52 процента по данным Росстата.",
            "expected_fact": "2024 Russian CPI inflation ~9.52%",
        },
        {
            "id": "ru_c3",
            "claim": "Рост ВВП России в 2024 году превысил 4 процента.",
            "expected_fact": "Russia 2024 GDP growth ~4.1-4.3%",
        },
        {
            "id": "ru_c4",
            "claim": "С 2025 года в России введена пятиступенчатая прогрессивная шкала НДФЛ со ставками от 13 до 22 процентов.",
            "expected_fact": "2025 Russian personal income tax 5-tier 13%-22%",
        },
        {
            "id": "ru_c5",
            "claim": "Минимальный размер оплаты труда (МРОТ) в России с 1 января 2025 года установлен на уровне 22 440 рублей.",
            "expected_fact": "Russia 2025 minimum wage MROT 22,440 RUB",
        },
    ],
    "zh": [
        {
            "id": "zh_c1",
            "claim": "2024年中国国内生产总值首次突破134万亿元，同比增长5.0%。",
            "expected_fact": "China 2024 GDP 134.9 trillion RMB, +5.0%",
        },
        {
            "id": "zh_c2",
            "claim": "2025年中国政府工作报告将赤字率拟按4%左右安排，比上年提高1个百分点。",
            "expected_fact": "China 2025 fiscal deficit ratio target ~4%",
        },
        {
            "id": "zh_c3",
            "claim": "2024年全国居民人均可支配收入达到41314元，比上年实际增长5.1%。",
            "expected_fact": "China 2024 per capita disposable income 41,314 RMB, real +5.1%",
        },
        {
            "id": "zh_c4",
            "claim": "中国从2025年1月1日起实施渐进式延迟法定退休年龄改革，用15年时间逐步将男职工法定退休年龄延迟至63周岁。",
            "expected_fact": "China gradual retirement age reform from Jan 2025, men 60->63 over 15 years",
        },
        {
            "id": "zh_c5",
            "claim": "2024年中国新能源汽车年产量首次突破1000万辆。",
            "expected_fact": "China 2024 NEV production surpassed 10 million (12.89M)",
        },
    ],
}

INTL_DOMAINS = (
    "imf.org", "worldbank.org", "un.org", "oecd.org", "bis.org", "who.int",
    "reuters.com", "bbc.com", "ft.com", "bloomberg.com", "apnews.com",
    "wikipedia.org", "tradingeconomics.com", "statista.com", "ceicdata.com",
)
RU_OFFICIAL_DOMAINS = (
    "gov.ru", "cbr.ru", "kremlin.ru", "government.ru", "nalog.ru", "interfax.ru",
    "tass.ru", "rbc.ru", "kommersant.ru", "vedomosti.ru",
)
CN_OFFICIAL_DOMAINS = (
    "gov.cn", "stats.gov.cn", "npc.gov.cn", "mof.gov.cn", "pbc.gov.cn",
    "xinhuanet.com", "news.cn", "people.com.cn", "cctv.com", "chinadaily.com.cn",
)


def _extract_html_text(html: str) -> str:
    parser = TextExtractor()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())


def _is_js_challenge(raw_html: str, extracted: str) -> bool:
    low = raw_html.lower()
    if len(extracted) < 200:
        if any(k in low for k in ("<script", "cloudflare", "challenge", "just a moment", "ddos-guard", "qrator", "jschl", "document.cookie", "window.location")):
            return True
    if any(k in extracted.lower() for k in ("just a moment", "enable javascript", "checking your browser", "ddos-guard", "please wait while your request is being verified")):
        return True
    return False


async def test_page(client: httpx.AsyncClient, entry: dict[str, str]) -> dict:
    url = entry["url"]
    t0 = time.perf_counter()
    res_info: dict = {
        "group": entry["group"],
        "label": entry["label"],
        "url": url,
        "status": None,
        "final_url": None,
        "elapsed_s": None,
        "error_type": None,
        "error": None,
        "tls_error": False,
        "tls_mintsifry_suspected": False,
        "geo_blocked_or_waf": False,
        "js_only": False,
        "declared_encoding": None,
        "detected_encoding": None,
        "charset_mismatch": False,
        "raw_bytes": 0,
        "extracted_chars": 0,
        "worker_would_accept": False,
        "sample": "",
    }
    try:
        r = await client.get(url, follow_redirects=True, timeout=15)
        res_info["elapsed_s"] = round(time.perf_counter() - t0, 2)
        res_info["status"] = r.status_code
        res_info["final_url"] = str(r.url)
        res_info["raw_bytes"] = len(r.content)
        res_info["declared_encoding"] = r.encoding
        best = detect_charset(r.content).best()
        res_info["detected_encoding"] = best.encoding if best else None
        if r.status_code in (403, 451, 429, 503):
            res_info["geo_blocked_or_waf"] = True

        ct = (r.headers.get("content-type") or "").lower()
        # Decode as worker.py:209 does
        worker_text = r.content.decode(r.encoding or "utf-8", errors="replace")
        # Decode using detected encoding
        proper_text = str(best) if best else worker_text
        if best and r.encoding and best.encoding.replace("-", "").lower() != (r.encoding or "").replace("-", "").lower():
            # Check if worker decoding produced replacement chars or mojibake
            if "\ufffd" in worker_text or (best.encoding.lower() in ("cp1251", "windows-1251", "gb18030", "gbk", "gb2312")):
                res_info["charset_mismatch"] = True

        if "json" in ct:
            extracted = " ".join(proper_text.split())
        else:
            extracted = _extract_html_text(proper_text)
            res_info["js_only"] = _is_js_challenge(proper_text, extracted)

        res_info["extracted_chars"] = len(extracted)
        res_info["sample"] = extracted[:180]
        res_info["worker_would_accept"] = (
            r.status_code == 200
            and ("text/html" in ct or "text/plain" in ct)
            and len(_extract_html_text(worker_text)) >= 200
            and not res_info["js_only"]
        )
    except Exception as exc:
        res_info["elapsed_s"] = round(time.perf_counter() - t0, 2)
        res_info["error_type"] = type(exc).__name__
        res_info["error"] = str(exc)[:300]
        err_low = str(exc).lower()
        if isinstance(exc, (ssl.SSLError, httpx.ConnectError)) and (
            "ssl" in err_low or "certificate" in err_low or "tls" in err_low
        ):
            res_info["tls_error"] = True
            if "unable to get local issuer" in err_low or "self-signed" in err_low or "certificate verify failed" in err_low:
                res_info["tls_mintsifry_suspected"] = True
        elif isinstance(exc, (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ConnectError)):
            res_info["geo_blocked_or_waf"] = True

    # If TLS failed on a .ru domain, inspect the server cert issuer without verification
    # purely for diagnostic logging (never bypassing verification in production!).
    if res_info["tls_error"]:
        try:
            host = urlparse(url).hostname
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, 443, ssl=ctx), timeout=8)
            ssl_obj = writer.get_extra_info("ssl_object")
            der = ssl_obj.getpeercert(binary_form=True)
            writer.close()
            await writer.wait_closed()
            from cryptography import x509
            cert = x509.load_der_x509_certificate(der)
            issuer = cert.issuer.rfc4514_string()
            res_info["cert_issuer"] = issuer
            if any(k in issuer.lower() for k in ("russian trusted", "mincifry", "mintsifry", "минкомсвязь", "минцифры", "sub ca")):
                res_info["tls_mintsifry_suspected"] = True
        except Exception as diag_exc:
            res_info["cert_issuer_diag_error"] = str(diag_exc)[:150]

    return res_info


async def test_cjk_pdf(client: httpx.AsyncClient, entry: dict[str, str]) -> dict:
    url = entry["url"]
    probe = entry["probe_phrase"]
    t0 = time.perf_counter()
    info: dict = {
        "label": entry["label"],
        "url": url,
        "probe_phrase": probe,
        "status": None,
        "elapsed_s": None,
        "bytes": 0,
        "pages": 0,
        "extracted_chars": 0,
        "cjk_chars": 0,
        "cjk_ratio": 0.0,
        "cjk_space_inserted_ratio": 0.0,
        "replacement_chars": 0,
        "probe_exact_match": False,
        "probe_nospace_match": False,
        "sample": "",
        "error": None,
    }
    try:
        r = await client.get(url, follow_redirects=True, timeout=25)
        info["elapsed_s"] = round(time.perf_counter() - t0, 2)
        info["status"] = r.status_code
        r.raise_for_status()
        info["bytes"] = len(r.content)
        reader = PdfReader(BytesIO(r.content))
        info["pages"] = len(reader.pages)
        # Extract up to first 25 pages if huge, plus test full worker pdf_text if <= 50 pages
        if len(reader.pages) <= 50:
            text = pdf_text(r.content)
        else:
            text = " ".join((p.extract_text() or "") for p in reader.pages[:25])
        norm = " ".join(text.split())
        info["extracted_chars"] = len(norm)
        cjk_all = re.findall(r"[\u4e00-\u9fff]", norm)
        info["cjk_chars"] = len(cjk_all)
        info["cjk_ratio"] = round(len(cjk_all) / max(1, len(norm)), 3)
        # Measure how often pypdf inserts spaces between adjacent CJK characters
        spaced_cjk = re.findall(r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]", norm)
        info["cjk_space_inserted_ratio"] = round(len(spaced_cjk) / max(1, len(cjk_all)), 3)
        info["replacement_chars"] = norm.count("\ufffd")
        info["probe_exact_match"] = probe in norm
        info["probe_nospace_match"] = probe in re.sub(r"\s+", "", norm)
        info["sample"] = norm[:250]
    except Exception as exc:
        info["elapsed_s"] = round(time.perf_counter() - t0, 2)
        info["error"] = f"{type(exc).__name__}: {str(exc)[:250]}"
    return info


def _classify_domain(url: str, lang: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for d in INTL_DOMAINS:
        if host == d or host.endswith("." + d):
            return "intl"
    doms = RU_OFFICIAL_DOMAINS if lang == "ru" else CN_OFFICIAL_DOMAINS
    for d in doms:
        if host == d or host.endswith("." + d):
            return "domestic_official_or_major"
    return "other"


async def test_web_search(mistral: Mistral) -> dict:
    out: dict = {"model": SEARCH_MODEL, "engine": "mistral_web_search", "ru": [], "zh": [], "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}
    for lang, claims in SEARCH_CLAIMS.items():
        for item in claims:
            t0 = time.perf_counter()
            if lang == "ru":
                prompt = (
                    "Найди первичные официальные и международные источники (Росстат, ЦБ РФ, Минфин, МВФ, Всемирный банк, ООН, ОЭСР) "
                    "для проверки следующего утверждения. Укажи точные цифры и даты. Утверждение: " + item["claim"]
                )
            else:
                prompt = (
                    "请查找权威官方或国际机构来源（国家统计局、财政部、中国人民银行、全国人大、IMF、世界银行、OECD、联合国）"
                    "以核查以下陈述，保留准确数据和日期。陈述：" + item["claim"]
                )
            rec: dict = {
                "id": item["id"],
                "claim": item["claim"],
                "expected_fact": item["expected_fact"],
                "elapsed_s": None,
                "urls": [],
                "intl_count": 0,
                "domestic_count": 0,
                "other_count": 0,
                "answer_excerpt": "",
                "error": None,
            }
            try:
                resp = await mistral.beta.conversations.start_async(
                    model=SEARCH_MODEL,
                    inputs=prompt,
                    tools=[{"type": "web_search"}],
                    completion_args={"temperature": 0.0},
                    timeout_ms=45000,
                )
                rec["elapsed_s"] = round(time.perf_counter() - t0, 2)
                dumped = resp.model_dump(mode="json")
                usage = dumped.get("usage") or {}
                out["usage"]["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
                out["usage"]["completion_tokens"] += int(usage.get("completion_tokens") or 0)
                out["usage"]["total_tokens"] += int(usage.get("total_tokens") or 0)

                seen_urls = set()
                for output in dumped.get("outputs", []):
                    otype = output.get("type")
                    if otype == "tool.execution" and output.get("name") in {"web_search", "web_search_premium"}:
                        try:
                            data = json.loads((output.get("info") or {}).get("result") or "{}")
                        except (TypeError, ValueError):
                            data = {}
                        if isinstance(data, dict):
                            for entry in data.values():
                                if isinstance(entry, dict) and entry.get("url"):
                                    u = entry["url"]
                                    if u not in seen_urls:
                                        seen_urls.add(u)
                                        cat = _classify_domain(u, lang)
                                        rec["urls"].append({
                                            "url": u,
                                            "title": str(entry.get("title") or "")[:140],
                                            "category": cat,
                                        })
                    elif otype == "message.output":
                        content = output.get("content")
                        if isinstance(content, str):
                            rec["answer_excerpt"] += content
                        elif isinstance(content, list):
                            for ch in content:
                                if isinstance(ch, dict):
                                    if ch.get("type") == "text":
                                        rec["answer_excerpt"] += str(ch.get("text") or "")
                                    elif ch.get("type") == "tool_reference" and ch.get("url"):
                                        u = ch["url"]
                                        if u not in seen_urls:
                                            seen_urls.add(u)
                                            cat = _classify_domain(u, lang)
                                            rec["urls"].append({
                                                "url": u,
                                                "title": str(ch.get("title") or "")[:140],
                                                "category": cat,
                                            })
                rec["answer_excerpt"] = " ".join(rec["answer_excerpt"].split())[:350]
                rec["intl_count"] = sum(1 for x in rec["urls"] if x["category"] == "intl")
                rec["domestic_count"] = sum(1 for x in rec["urls"] if x["category"] == "domestic_official_or_major")
                rec["other_count"] = sum(1 for x in rec["urls"] if x["category"] == "other")
                rec["has_primary_or_intl"] = (rec["intl_count"] + rec["domestic_count"]) > 0
            except Exception as exc:
                rec["elapsed_s"] = round(time.perf_counter() - t0, 2)
                rec["error"] = f"{type(exc).__name__}: {str(exc)[:250]}"
            out[lang].append(rec)
    return out


async def main():
    async with httpx.AsyncClient(headers=HEADERS) as client:
        print("Testing HTTP/TLS/JS/charset reachability for 24 pages...")
        page_results = await asyncio.gather(*(test_page(client, p) for p in PAGES))
        print("Testing pypdf on 3 CJK PDFs...")
        pdf_results = await asyncio.gather(*(test_cjk_pdf(client, p) for p in CJK_PDFS))

    print("Testing Mistral web_search recall on 5 ru + 5 zh claims...")
    mistral = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
    search_res = await test_web_search(mistral)

    payload = {
        "pages": page_results,
        "cjk_pdfs": pdf_results,
        "web_search": search_res,
    }
    out_path = RESULTS_DIR / "source_reachability.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    print(f"Saved {out_path}")

    print("\n=== PAGE REACHABILITY SUMMARY ===")
    for p in page_results:
        flags = []
        if p["tls_error"]:
            flags.append("TLS_ERR" + ("(MinTsifry)" if p["tls_mintsifry_suspected"] else ""))
        if p["geo_blocked_or_waf"]:
            flags.append("GEO/WAF")
        if p["js_only"]:
            flags.append("JS_ONLY")
        if p["charset_mismatch"]:
            flags.append(f"CHARSET({p['declared_encoding']}->{p['detected_encoding']})")
        flag_str = ",".join(flags) or "OK"
        print(f"[{p['group']:6s}] {p['label']:36s} | st={str(p['status']):4s} | chars={p['extracted_chars']:6d} | worker_ok={str(p['worker_would_accept']):5s} | {flag_str}")
        if p.get("cert_issuer"):
            print(f"         cert_issuer: {p['cert_issuer']}")
        if p.get("error"):
            print(f"         err: {p['error'][:120]}")

    print("\n=== CJK PDF EXTRACTION SUMMARY ===")
    for d in pdf_results:
        print(f"{d['label']}: status={d['status']} pages={d['pages']} chars={d['extracted_chars']} cjk={d['cjk_chars']} ({d['cjk_ratio']:.0%}) spaced_cjk={d['cjk_space_inserted_ratio']:.1%} exact={d['probe_exact_match']} nospace={d['probe_nospace_match']} err={d['error']}")

    print("\n=== WEB SEARCH RECALL SUMMARY ===")
    for lang in ("ru", "zh"):
        items = search_res[lang]
        ok = sum(1 for x in items if x.get("has_primary_or_intl"))
        intl_ok = sum(1 for x in items if x.get("intl_count", 0) > 0)
        dom_ok = sum(1 for x in items if x.get("domestic_count", 0) > 0)
        print(f"{lang.upper()}: primary_or_intl={ok}/{len(items)} (intl={intl_ok}/{len(items)}, domestic={dom_ok}/{len(items)})")
        for x in items:
            print(f"  {x['id']}: {len(x['urls'])} urls (intl={x['intl_count']}, dom={x['domestic_count']}, oth={x['other_count']}) in {x['elapsed_s']}s | err={x['error']}")
    print("Search usage:", search_res["usage"])


if __name__ == "__main__":
    asyncio.run(main())
