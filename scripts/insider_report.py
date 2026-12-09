#!/usr/bin/env python3
"""Täglicher Insider-Report aus SEC Form 4 (nur Standardbibliothek).

Liest die aktuellen Form-4-Meldungen von SEC EDGAR seit einem Datum, wertet jede
Transaktion aus und schreibt einen Markdown-Report: Käufe am offenen Markt (Code P),
größte Verkäufe (Code S) mit Hinweis auf 10b5-1-Pläne, Treffer auf der Watchlist.

  python3 scripts/insider_report.py                       # seit dem letzten Werktag
  python3 scripts/insider_report.py --since 2026-12-08 --watchlist NVDA,PANW
  python3 scripts/insider_report.py --out reports/insider/heute.md --json rohdaten.json

SEC verlangt eine Absenderkennung: Umgebungsvariable SEC_USER_AGENT
("Name email") oder "sec_user_agent" in trader/config.json.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

ATOM = {"a": "http://www.w3.org/2005/Atom"}
FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&count=100&start={start}&output=atom"
DEFAULT_WATCH = "NVDA,PANW,META,MSFT,AMZN,AVGO,TSM,ANET,AMD,AAPL,GOOGL,CRWD"


def user_agent() -> str:
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua:
        try:
            with open("trader/config.json", encoding="utf-8") as fh:
                ua = json.load(fh).get("sec_user_agent", "").strip()
        except (OSError, ValueError):
            pass
    if "@" not in ua:
        sys.exit("SEC_USER_AGENT fehlt (Name und E-Mail), siehe Kopf dieser Datei.")
    return ua


def last_business_day(today: dt.date) -> dt.date:
    d = today - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


class Sec:
    def __init__(self, ua: str):
        self.ua = ua

    def get(self, url: str) -> bytes:
        for attempt in range(3):
            time.sleep(0.15)  # SEC: höchstens 10 Anfragen pro Sekunde
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept-Encoding": "identity"})
                return urllib.request.urlopen(req, timeout=30).read()
            except Exception:  # noqa: BLE001
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
        raise RuntimeError("unreachable")


def collect(sec: Sec, since: str) -> dict:
    filings = {}
    for start in range(0, 4000, 100):
        feed = ET.fromstring(sec.get(FEED.format(start=start)))
        entries = feed.findall("a:entry", ATOM)
        if not entries:
            break
        oldest = None
        for e in entries:
            updated = e.find("a:updated", ATOM).text
            oldest = updated[:10]
            if e.find("a:category", ATOM).get("term") != "4" or oldest < since:
                continue
            href = e.find("a:link", ATOM).get("href")
            m = re.search(r"/(\d{18})/", href)
            if m:
                filings.setdefault(m.group(1), (href, updated))
        if oldest and oldest < since:
            break
    return filings


def parse(sec: Sec, filings: dict) -> list[dict]:
    rows = []
    for acc, (href, updated) in filings.items():
        base = href.rsplit("/", 1)[0]
        try:
            idx = json.loads(sec.get(base + "/index.json"))
            xmls = [i["name"] for i in idx["directory"]["item"] if i["name"].endswith(".xml")]
            if not xmls:
                continue
            doc = ET.fromstring(sec.get(base + "/" + xmls[0]))
        except Exception as ex:  # noqa: BLE001
            print(f"übersprungen {acc}: {ex}", file=sys.stderr)
            continue
        txt = lambda p: (doc.findtext(p) or "").strip()  # noqa: E731
        rel = doc.find("reportingOwner/reportingOwnerRelationship")
        title = ""
        if rel is not None:
            title = (rel.findtext("officerTitle") or "").strip()
            if not title and (rel.findtext("isDirector") or "").strip() in ("1", "true"):
                title = "Director"
            if not title and (rel.findtext("isTenPercentOwner") or "").strip() in ("1", "true"):
                title = "Großaktionär >10 %"
        plan = (doc.findtext(".//aff10b5One") or "").strip() in ("1", "true")
        for tx in doc.findall("nonDerivativeTable/nonDerivativeTransaction"):
            try:
                shares = float(tx.findtext("transactionAmounts/transactionShares/value"))
                price = float(tx.findtext("transactionAmounts/transactionPricePerShare/value") or 0)
            except (TypeError, ValueError):
                continue
            rows.append({
                "acc": acc, "url": href, "filed": updated[:16], "issuer": txt("issuer/issuerName"),
                "symbol": txt("issuer/issuerTradingSymbol").upper(), "owner": txt("reportingOwner/reportingOwnerId/rptOwnerName"),
                "title": title, "code": (tx.findtext("transactionCoding/transactionCode") or "").strip(),
                "date": (tx.findtext("transactionDate/value") or "")[:10], "shares": shares, "price": price,
                "value": shares * price, "plan_10b5_1": plan,
            })
    return rows


def group(rows: list[dict], code: str) -> list[tuple]:
    g: dict = collections.defaultdict(lambda: {"value": 0.0, "owners": [], "dates": set(), "plan": False, "url": ""})
    for r in rows:
        if r["code"] != code or r["value"] <= 0:
            continue
        a = g[(r["symbol"] or "–", r["issuer"])]
        a["value"] += r["value"]
        who = f'{r["owner"]} ({r["title"] or "Insider"})'
        if who not in a["owners"]:
            a["owners"].append(who)
        a["dates"].add(r["date"])
        a["plan"] = a["plan"] or r["plan_10b5_1"]
        a["url"] = a["url"] or r["url"]
    return sorted(g.items(), key=lambda kv: -kv[1]["value"])


def fmt_money(v: float) -> str:
    return f"{v / 1e6:,.2f} Mio $".replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_dates(ds: set) -> str:
    return ", ".join(dt.date.fromisoformat(d).strftime("%d.%m.") for d in sorted(ds) if d)


def report(rows: list[dict], since: str, watch: set[str], n_filings: int, top: int) -> str:
    now = dt.datetime.now(dt.timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    buys, sells = group(rows, "P"), group(rows, "S")
    big_role = re.compile(r"chief executive|\bceo\b|(?<!vice )president|chief financial|\bcfo\b|\bchair|founder", re.I)
    L = [f"# Insider-Report (SEC Form 4) seit {dt.date.fromisoformat(since).strftime('%d.%m.%Y')}",
         f"Stand {now} · {n_filings} Meldungen · {len(rows)} Transaktionen · "
         f"{sum(1 for r in rows if r['code'] == 'P')} Käufe, {sum(1 for r in rows if r['code'] == 'S')} Verkäufe",
         "", "## Käufe am offenen Markt", "", "| Aktie | Unternehmen | Volumen | Insider | Handelstag |", "|---|---|---|---|---|"]
    for (sym, iss), a in buys[:top]:
        flag = " ⭐" if any(big_role.search(o) for o in a["owners"]) else ""
        L.append(f'| **{sym}**{flag} | {iss[:40]} | {fmt_money(a["value"])} | {"; ".join(a["owners"][:2])} | {fmt_dates(a["dates"])} |')
    if not buys:
        L.append("| – | keine Käufe im Zeitraum | | | |")
    L += ["", "⭐ = Kauf durch CEO, CFO, Präsident, Chair oder Gründer (stärkstes Signal).", "",
          "## Größte Verkäufe", "", "| Aktie | Unternehmen | Volumen | Insider | 10b5-1-Plan |", "|---|---|---|---|---|"]
    for (sym, iss), a in sells[:top]:
        L.append(f'| **{sym}** | {iss[:40]} | {fmt_money(a["value"])} | {"; ".join(a["owners"][:2])} | {"ja" if a["plan"] else "nein"} |')
    L += ["", "10b5-1 = vorab festgelegter Verkaufsplan, wenig aussagekräftig. Erkennung vereinfacht.", "",
          "## Watchlist", ""]
    hits = [r for r in rows if r["symbol"] in watch and r["code"] in ("P", "S")]
    if hits:
        for (sym, iss), a in group(hits, "P") + group(hits, "S"):
            kind = "Kauf" if any(r["code"] == "P" and r["symbol"] == sym for r in hits) else "Verkauf"
            L.append(f'- **{sym}** ({kind}): {fmt_money(a["value"])} · {"; ".join(a["owners"][:3])} · [Meldung]({a["url"]})')
    else:
        L.append(f"Keine Insider-Käufe oder -Verkäufe bei: {', '.join(sorted(watch))}.")
    L += ["", "Quelle: SEC EDGAR, aktuelle Form-4-Meldungen. Keine Anlageberatung."]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Täglicher Insider-Report aus SEC Form 4")
    ap.add_argument("--since", help="ab Meldedatum YYYY-MM-DD (Standard: letzter Werktag)")
    ap.add_argument("--watchlist", default=DEFAULT_WATCH, help="Ticker, kommagetrennt")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--out", help="Markdown-Datei schreiben")
    ap.add_argument("--json", help="Rohdaten als JSON schreiben")
    a = ap.parse_args(argv)
    since = a.since or last_business_day(dt.date.today()).isoformat()
    sec = Sec(user_agent())
    filings = collect(sec, since)
    rows = parse(sec, filings)
    md = report(rows, since, {t.strip().upper() for t in a.watchlist.split(",") if t.strip()}, len(filings), a.top)
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(md + "\n")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(rows, fh)
    print(md)


if __name__ == "__main__":
    main()
