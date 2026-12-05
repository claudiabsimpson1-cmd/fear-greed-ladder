# Fear & Greed Buy Ladder

A small, data-tested rule for adding extra money to an index fund (QQQ) only when the market is in real panic, plus a daily alert that tells you when a rule fires.

The idea: hold the index all the time, never sell, and keep a side pot of cash for panics. "Entries are easy: buy when it's really destroyed, buy more when it's more destroyed."

## The rule
| Step | Trigger | Add |
|---|---|---|
| T1 | CNN Fear & Greed closes at 15 or lower | ~17% of the side pot at the next open |
| T2 | QQQ closes 5%+ below the T1 fill and F&G is still 25 or lower | ~33% |
| T3 | QQQ closes 5%+ below the T2 fill and F&G is still 25 or lower | the rest (~50%) |

The ladder re-arms after Fear & Greed gets back to 65+. No sells, no stops, no margin.

## Data
- Daily CNN Fear & Greed history from 2011: a public archive (2011 to mid-2020) joined to CNN's own data feed (mid-2020 on). The two sources match on 1,600+ overlapping days.
- `update.py` appends new days from CNN's public chart feed.
- QQQ daily bars from Yahoo Finance.

The historical CSV is not included here (it comes from CNN); run `update.py` to build your own.

## What the alert script handles
- Uses the next official open as the fill price, not the signal-day close.
- Skips US market holidays when CNN still publishes a value.
- Never fires twice on the same day, even if the job is retried.
- Rejects partial (still-open) price bars and adjusts for splits mid-ladder.
- Writes its state file safely and warns if it gets corrupted or the data feed breaks.

## Run
```
FNG_DIR=~/fear-greed-history python3 fng_buy_alert.py --dry
```
Schedule it once a day after the US close. The script prints the alert text; send it wherever you like (email, iMessage, Telegram).

## Not financial advice
A backtest is not a promise. This is a personal research tool, shared as-is.
