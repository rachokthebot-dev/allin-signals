# All-In signals

Does the All-In podcast spot market moves early? This project transcribes every weekly episode,
extracts the market calls the hosts and guests make, scores each call using only what was known on
the day, runs paper portfolios on the highest-scored calls, and benchmarks everything against the S&P 500.

**Site:** https://rachokthebot-dev.github.io/allin-signals/

- **Portfolios:** two paper portfolios vs the S&P 500, *started a year ago* and *start today* (last episode's
  calls), with every call marked on the chart and ranked by how much it moved the result
- **Weekly decisions:** one page per episode: the calls, their ratings, what each portfolio did and why
- **Quotes:** notable lines from the last year, filterable by speaker
- **Methodology:** the full method, the strict out-of-sample test, and a comparison of local AI models with Claude
- Technical: evidence report (all assumption tests) and the extraction-bias audit

> Paper trading only, not investment advice. Episodes are public; this repo publishes short attributed
> quotes for reference, never transcripts or audio.

## How it works

1. **Transcribe**: Whisper large-v3-turbo (MLX) plus pyannote speaker separation, locally.
2. **Extract**: Claude reads each transcript and returns structured calls (speaker, direction, theme or
   ticker, horizon, conviction, the other hosts' reaction), plus takeaways, quotes and topics. It never
   sees the date or title and never judges outcomes.
3. **Score on the day**: each call's score uses the speaker's track record in that category from calls that had
   already matured, then contrarianism, conviction, specificity, reaction and stake (`score.py`). Prices
   judge the calls; the model doesn't.
4. **Tiers**: Act (top 20% of 2024 training-window scores) opens a paper position; Watch; Ignore.
5. **Paper portfolios** (`portfolio.py`): entry at Monday's open, exit at the stated horizon (6 months
   by default). Rules:
   - **Reversal:** an opposite call by the same speaker, or one that clears the bar, closes the position.
   - **Reaffirmation:** the same speaker repeating the view extends the position.
   - **Stop:** falling behind SPY by more than 2× the 3-month volatility relative to SPY closes it.
   - **Limits:** long ≤ 10% and short ≤ 5% per position, ≤ 15 open. Every skipped Act call is logged with a reason.
6. **Two portfolios, built as SPY core + tilts**: each is 100% SPY plus every open call as an over- or
   underweight vs SPY. So a book beats SPY exactly when the calls add value. *Started a year ago* is
   replayed week by week from Dec 1, 2025; *Start today* holds the latest episode's calls from the next
   Monday's open. The same positions held alone (rest in cash) are shown as "without SPY core" for comparison.
   Whole-market, rates and dollar calls are bets against cash, so they change total exposure instead
   (a bullish market call lifts SPY above 100%). The dashboard shows the live split: SPY core, long
   calls, short calls, net exposure.

## Is there an edge? (strict Gate B, pre-registered)

The rules were hashed and emailed before the test ran (`allin preregister`; the log, including two
process slips, is in the evidence report). On 2025 held-out calls:

| Check | Result | Bar |
|---|---|---|
| Top-tier calls vs benchmark | +9.2%/yr, 71% hit, n=21, p=0.13 | > +5%/yr, > 55%, p < 0.05 |
| vs 1,000 random-direction placebo portfolios | beats 84% | beat 95% |
| After QQQ/SMH/momentum exposure | +9.9%/yr, p=0.14 | > 0, p < 0.05 |

**FAIL.** The direction is positive but 21 calls can't be told apart from luck. The weekly output runs in
**ideas-only** mode. A monthly forward test (`allin monitor`) re-checks calls made after the freeze and
switches modes by rule.

## Running it

```bash
uv sync
uv run allin sync              # pull the RSS feed
uv run allin transcribe recent # audio -> speaker-labelled transcript
uv run allin extract recent    # Claude extraction (headless Claude Code)
uv run allin score             # realized + on-the-day scores
uv run allin gate              # strict Gate B (needs `allin preregister` first)
uv run allin alert             # on release: process the new episode, email + iMessage
uv run allin site --publish    # rebuild docs/ and push
uv run pytest                  # 46 tests
```

Local-only files (gitignored): `data/` (database, audio, transcripts) and `config/local.yaml`
(alert recipients).

## License

MIT for the code. Podcast content belongs to its creators; quotes appear for commentary and reference.
