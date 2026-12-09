#!/usr/bin/env python3
"""Täglicher Insider-Report: SEC Form 4, US-Kongress (PTR), ARK-Tagestrades, Berkshire und ARK (13F).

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
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET

ATOM = {"a": "http://www.w3.org/2005/Atom"}
FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&count=100&start={start}&output=atom"
PTR = ".claude/skills/trader-pelosi/ptr.py"
F13 = ".claude/skills/trader-copycat/edgar13f.py"
INVESTORS = {"1067983": "Berkshire Hathaway (Warren Buffett / Greg Abel)", "1697748": "ARK Invest (Cathie Wood)"}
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


def run_json(args: list[str], timeout: int = 300):
    env = dict(os.environ)
    if "SEC_USER_AGENT" not in env:
        env["SEC_USER_AGENT"] = user_agent()
    out = subprocess.run([sys.executable, *args, "--json"], capture_output=True, text=True, timeout=timeout, env=env)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip()[-300:])
    return json.loads(out.stdout)


def congress_section(days: int, watch: set[str], top: int) -> str:
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    L = [f"## US-Kongress (STOCK Act, gemeldet seit {dt.date.fromisoformat(since).strftime('%d.%m.')})", ""]
    try:
        pel = run_json([PTR, "index", "--member", "pelosi", "--limit", "1"])
        filings = run_json([PTR, "index", "--since", since, "--limit", "500"])
    except Exception as ex:  # noqa: BLE001
        return "\n".join(L + [f"Kongress-Daten nicht abrufbar: {ex}", ""])
    buys, sells, tmp = [], [], tempfile.mkdtemp()
    for f in filings:
        try:
            d = run_json([PTR, "fetch", f["doc_id"], "--filed", f["filed"], "--pdf-dir", tmp], timeout=120)
        except Exception:  # noqa: BLE001
            continue
        for r in d.get("rows", []):
            row = (f["name"].replace("Hon. ", ""), f.get("district", ""), r)
            (buys if str(r.get("type", "")).startswith("P") else sells).append(row)
    recent = (dt.date.today() - dt.timedelta(days=90)).isoformat()
    stock = lambda x: x[2].get("ticker") and x[2].get("asset_type", "ST") in ("ST", "") and str(x[2].get("date", "")) >= recent  # noqa: E731
    who = {"self": "selbst", "spouse": "Ehepartner", "joint": "gemeinsam", "dependent": "Kind"}
    L += ["**Käufe (Aktien)**", "", "| Abgeordneter | Aktie | Wer | Handelstag | Betrag |", "|---|---|---|---|---|"]
    sb = sorted(filter(stock, buys), key=lambda x: (str(x[2].get("date", "")), x[2].get("amount_high") or 0), reverse=True)
    for name, dist, r in sb[:top]:
        mark = " 👁" if r["ticker"] in watch else ""
        L.append(f"| {name} ({dist}) | **{r['ticker']}**{mark} {str(r.get('asset',''))[:30]} | {who.get(r.get('owner_name') or 'self', r.get('owner_name'))} | {dt.date.fromisoformat(r['date']).strftime('%d.%m.%y') if r.get('date') else ''} | {r.get('amount','')} |")
    if not sb:
        L.append("| – | keine Aktienkäufe gemeldet | | | |")
    agg: dict = {}
    for name, _, r in filter(stock, sells):
        k = (r["ticker"], name.split()[-1])
        agg[k] = agg.get(k, 0) + (r.get("amount_high") or 0)
    ss = sorted(agg.items(), key=lambda kv: -kv[1])
    if ss:
        L += ["", "**Größte Verkäufe (Aktien, Obergrenze der Spannen summiert):** " + ", ".join(
            f"{t}{' 👁' if t in watch else ''} ({n}, bis {format(v, ',.0f').replace(',', '.')} $)" for (t, n), v in ss[:top])]
    hits = sorted({r["ticker"] for _, _, r in filter(stock, buys + sells) if r["ticker"] in watch})
    L += ["", f"Watchlist-Treffer: {', '.join(hits) if hits else 'keine'}. 👁 = Watchlist."]
    if pel:
        p = pel[0]
        L.append(f"Nancy Pelosi: letzte Meldung vom {dt.date.fromisoformat(p['filed']).strftime('%d.%m.%Y')} ([PDF]({p['url']}))"
                 + (" – **neu in diesem Zeitraum**" if p["filed"] >= since else ", seitdem nichts Neues."))
    L += ["Meldungen erfolgen bis zu 45 Tage nach dem Trade, Beträge nur als Spannen. Senat nicht enthalten.", ""]
    return "\n".join(L)


def investors_section(top: int, watch: set[str]) -> str:
    L = ["## Große Investoren (13F, quartalsweise)", ""]
    for cik, label in INVESTORS.items():
        try:
            d = run_json([F13, "diff", cik, "--combine"])
        except Exception as ex:  # noqa: BLE001
            L += [f"**{label}:** nicht abrufbar ({ex})", ""]
            continue
        m, ch = d["meta"], d["changes"]
        fresh = (dt.date.today() - dt.date.fromisoformat(m["filed"])).days <= 7
        L.append(f"**{label}** – Quartal bis {dt.date.fromisoformat(m['period']).strftime('%d.%m.%Y')}, "
                 f"gemeldet {dt.date.fromisoformat(m['filed']).strftime('%d.%m.%Y')}" + (" – **NEU**" if fresh else ""))
        def pick(status, key):
            xs = [c for c in ch if c["status"] == status and c.get("ticker")
                  and max(c.get("value_after") or 0, c.get("value_before") or 0) >= 1e6]
            return sorted(xs, key=key)[:top]
        val = lambda c: -(c.get("value_after") or c.get("value_before") or 0)  # noqa: E731
        fmt = lambda c: f"{c['ticker']}{' 👁' if c['ticker'] in watch else ''}"  # noqa: E731
        new, add = pick("NEW", val), pick("ADDED", val)
        trim, out = pick("TRIMMED", val), pick("SOLD OUT", val)
        if new: L.append("- Neu: " + ", ".join(fmt(c) for c in new))
        if add: L.append("- Aufgestockt: " + ", ".join(f"{fmt(c)} (+{c['change_pct']:.0f} %)" if c.get("change_pct") else fmt(c) for c in add))
        if trim: L.append("- Reduziert: " + ", ".join(f"{fmt(c)} ({c['change_pct']:.0f} %)" if c.get("change_pct") else fmt(c) for c in trim))
        if out: L.append("- Komplett verkauft: " + ", ".join(fmt(c) for c in out))
        L.append("")
    L += ["13F zeigt Bestände zum Quartalsende, gemeldet bis 45 Tage später. Nächste Meldungen bis Mitte Februar.", ""]
    return "\n".join(L)


ARK_FUNDS = ["ARKK", "ARKQ", "ARKW", "ARKG", "ARKF", "ARKX"]


def ark_section(watch: set[str]) -> str:
    """Tägliche ARK-Trades über arkfunds.io (wertet ARKs tägliche Handelsmeldungen aus)."""
    L = ["## ARK Invest – tägliche Trades (Cathie Wood)", ""]
    agg: dict = {}
    day = None
    for fund in ARK_FUNDS:
        try:
            req = urllib.request.Request(f"https://arkfunds.io/api/v2/etf/trades?symbol={fund}",
                                         headers={"User-Agent": "Mozilla/5.0 (Tradebuddy)"})
            data = json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception as ex:  # noqa: BLE001
            L.append(f"{fund}: nicht abrufbar ({ex})")
            continue
        for t in data.get("trades", []):
            day = max(day or "", t.get("date", ""))
            k = (t.get("ticker") or t.get("company", "?"), t.get("direction", "?"))
            a = agg.setdefault(k, {"company": t.get("company", ""), "shares": 0, "pct": 0.0, "funds": []})
            a["shares"] += t.get("shares") or 0
            a["pct"] = max(a["pct"], t.get("etf_percent") or 0)
            a["funds"].append(fund)
    if not agg:
        return "\n".join(L + ["Keine ARK-Trades abrufbar.", ""])
    L.append(f"Handelstag {dt.date.fromisoformat(day).strftime('%d.%m.%Y')} · alle Fonds ({', '.join(ARK_FUNDS)})")
    for direction, label in (("Buy", "Käufe"), ("Sell", "Verkäufe")):
        xs = sorted(((k[0], v) for k, v in agg.items() if k[1] == direction), key=lambda kv: -kv[1]["pct"])
        L += ["", f"**{label}:** " + (", ".join(
            f"{t}{' 👁' if t in watch else ''} ({format(int(v['shares']), ',').replace(',', '.')} Stk., {'/'.join(v['funds'])}, {format(v['pct'], '.2f').replace('.', ',')} % des ETF)"
            for t, v in xs) or "keine")]
    L += ["", "Gewicht = Anteil am jeweiligen ETF; ARK handelt oft täglich in kleinen Tranchen. Quelle: arkfunds.io (ARK-Handelsmeldungen).", ""]
    return "\n".join(L)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Täglicher Insider-Report aus SEC Form 4")
    ap.add_argument("--since", help="ab Meldedatum YYYY-MM-DD (Standard: letzter Werktag)")
    ap.add_argument("--watchlist", default=DEFAULT_WATCH, help="Ticker, kommagetrennt")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--out", help="Markdown-Datei schreiben")
    ap.add_argument("--json", help="Rohdaten als JSON schreiben")
    ap.add_argument("--congress-days", type=int, default=7, help="Kongress-Meldungen der letzten N Tage (0 = aus)")
    ap.add_argument("--no-investors", action="store_true", help="Abschnitt Berkshire/ARK (13F) weglassen")
    ap.add_argument("--no-ark", action="store_true", help="tägliche ARK-Trades weglassen")
    a = ap.parse_args(argv)
    since = a.since or last_business_day(dt.date.today()).isoformat()
    sec = Sec(user_agent())
    filings = collect(sec, since)
    rows = parse(sec, filings)
    watch = {t.strip().upper() for t in a.watchlist.split(",") if t.strip()}
    md = report(rows, since, watch, len(filings), a.top)
    extra = []
    if a.congress_days > 0:
        extra.append(congress_section(a.congress_days, watch, a.top))
    if not a.no_ark:
        extra.append(ark_section(watch))
    if not a.no_investors:
        extra.append(investors_section(10, watch))
    if extra:
        tail = "Quelle: SEC EDGAR, aktuelle Form-4-Meldungen. Keine Anlageberatung."
        md = md.replace(tail, "\n".join(extra) + "\nQuellen: SEC EDGAR (Form 4, 13F), US House Clerk (PTR), arkfunds.io (ARK). Keine Anlageberatung.")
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
