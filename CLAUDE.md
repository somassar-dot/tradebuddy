# Tradebuddy

Einzelaktien-Analyst: Fundamentalanalyse + Charttechnik → Urteil, Trade-Plan, HTML-Report.

- Hauptworkflow: Skill `.claude/skills/tradebuddy/SKILL.md`, Slash-Befehle `/analyse TICKER`, `/watchlist T1 T2`.
- Datenquelle: Alpha-Vantage-Connector (Free: 25 Abrufe/Tag, 1/s, **nacheinander** aufrufen,
  `return_full_data=true`). Qualitatives: WebSearch; Weiterrecherche: Perplexity-Connector.
- Engine: `python3 -m tradebuddy {fetch|ingest|analyze}` – nur pandas + numpy.
- Zusatz-Skills `trader-*` (MIT, Jake Schincariol): unverändert in `vendor/trader-skill/`, nach
  `.claude/skills/` kopiert mit `scripts/sync_trader_skill.sh` (`--update` holt den neuesten Stand).
  Nicht direkt in `.claude/skills/trader-*` editieren. Benötigt `SEC_USER_AGENT="Name email"`.
  Orders nur über `/trader-broker` mit ausdrücklichem Ja des Nutzers; Daten in `trader/` (gitignored).
- Tests: `python3 tests/test_engine.py` und `(cd vendor/trader-skill && python3 -m unittest discover -s tests)`.
- Sprache der Reports: Deutsch. Zahlenformat deutsch. Immer Disclaimer „Keine Anlageberatung“.
- Nie Zahlen erfinden; Datenlücken offen benennen.
