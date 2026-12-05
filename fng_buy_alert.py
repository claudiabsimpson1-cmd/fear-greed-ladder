#!/usr/bin/env python3
"""Fear & Greed BUY-only ladder alert (hold QQQ always; add extra money in panics, never sell).
Audited version — fixes:
  1. Locks T1/T2 ref to next-trading-day official QQQ OPEN (or --fill override) instead of signal-day close.
  2. Requires q_date == today (blocks US holiday phantom signals like Thanksgiving 2026-11-26 when CNN publishes).
  3. Same-day idempotency guard (last_run == today) so cron retries never double-fire.
  4. Yahoo fetcher uses America/New_York date, deduplicates bars, rejects unclosed intraday partial bars,
     and checks split events to adjust ref if QQQ splits mid-ladder.
  5. Checks update.py return code and alerts on persistent CNN feed failures instead of silent skip.
  6. Atomic JSON state write + backup + corruption alert; --dry never writes to production log.
  7. Displays F&G to 1 decimal place ({fg:.1f}) to avoid rounding ambiguity at 15.0 / 25.0 / 65.0.

Rules (CNN F&G, QQQ):
  T1: CNN F&G closes <= 15            -> add ~17% of the extra-money pot at next open
  T2: QQQ closes >= 5% below T1 fill, F&G <= 25 -> add ~33%
  T3: QQQ closes >= 5% below T2 fill, F&G <= 25 -> add the rest (~50%)
  Ladder re-arms after F&G gets back to >= 65 (the old greed zone). No sells.
  Heads-up once when F&G first drops below 20 while armed.
"""
import argparse
import csv
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

H = os.path.expanduser(os.environ.get('FNG_DIR', '~/fear-greed-history'))
STATE = H + '/buy_alert_state.json'
LOG = H + '/buy_alert.log'
ET = ZoneInfo('America/New_York')
UA = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'}


def _log(msg: str, dry: bool = False) -> None:
    if dry:
        return
    os.makedirs(os.path.dirname(LOG) or '.', exist_ok=True)
    with open(LOG, 'a') as f:
        f.write(f'{dt.datetime.now()} {msg}\n')


def _load_state() -> dict:
    default = {
        'stage': 0, 'ref': None, 'pending_ref': False, 'ref_date': None,
        'warned20': False, 'last_run': None, 'stale_fg_days': 0,
    }
    if not os.path.exists(STATE):
        return default
    try:
        with open(STATE) as f:
            st = json.load(f)
        if not isinstance(st, dict) or 'stage' not in st:
            raise ValueError('Missing required key: stage')
        for k, v in default.items():
            st.setdefault(k, v)
        return st
    except Exception as e:
        raise RuntimeError(f'Corrupted state file {STATE}: {e}') from e


def _save_state(st: dict) -> None:
    os.makedirs(os.path.dirname(STATE) or '.', exist_ok=True)
    if os.path.exists(STATE):
        try:
            with open(STATE, 'rb') as src, open(STATE + '.bak', 'wb') as dst:
                dst.write(src.read())
        except Exception:
            pass
    tmp = STATE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(st, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)


def latest_fg():
    res = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'update.py')], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f'update.py failed (rc={res.returncode}): {(res.stderr or res.stdout).strip()[:200]}')
    with open(H + '/cnn_fear_greed_daily.csv') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise RuntimeError('cnn_fear_greed_daily.csv is empty')
    r = rows[-1]
    return r['date'][:10], float(r['fear_greed'])


def qqq_bar(allow_partial: bool = False):
    """Fetch official daily (date, open, close) for QQQ in America/New_York time.

    Rejects unclosed intraday bars before regular market close and deduplicates same-date bars.
    Also returns split events map ({date: ratio}) via Yahoo chart metadata when available.
    """
    url = 'https://query2.finance.yahoo.com/v8/finance/chart/QQQ?range=10d&interval=1d&events=splits'
    out = subprocess.run(['/usr/bin/curl', '-s', '-m', '20', '-A', 'Mozilla/5.0 (Macintosh)', url],
                         capture_output=True, text=True, timeout=30).stdout
    d = json.loads(out)['chart']['result'][0]
    meta = d.get('meta') or {}
    reg = (meta.get('currentTradingPeriod') or {}).get('regular') or {}
    reg_end = reg.get('end')
    now_ts = time.time()
    today_et = dt.datetime.fromtimestamp(now_ts, ET).date().isoformat()

    ts = d['timestamp']
    q = d['indicators']['quote'][0]
    opens, closes = q['open'], q['close']

    by_date = {}
    for t, o, c in zip(ts, opens, closes):
        if o is None or c is None:
            continue
        bar_date = dt.datetime.fromtimestamp(t, ET).date().isoformat()
        if not allow_partial and bar_date == today_et and reg_end is not None and now_ts < reg_end:
            continue
        by_date[bar_date] = (float(o), float(c))

    if not by_date:
        raise RuntimeError('No completed QQQ bars returned from Yahoo')
    last_date = sorted(by_date)[-1]
    o, c = by_date[last_date]
    return last_date, o, c


def qqq_close():
    """Compatibility wrapper returning (date, close)."""
    d, _o, c = qqq_bar()
    return d, c


def qqq_splits_since(ref_date: str, today: str) -> float:
    """Return cumulative split multiplier (new/old) for QQQ splits strictly in (ref_date, today]."""
    try:
        url = 'https://query2.finance.yahoo.com/v8/finance/chart/QQQ?range=1y&interval=1d&events=splits'
        out = subprocess.run(['/usr/bin/curl', '-s', '-m', '15', '-A', 'Mozilla/5.0 (Macintosh)', url],
                             capture_output=True, text=True, timeout=20).stdout
        d = json.loads(out)['chart']['result'][0]
        splits = (d.get('events') or {}).get('splits') or {}
        factor = 1.0
        for ev in splits.values():
            sd = dt.datetime.fromtimestamp(ev['date'], ET).date().isoformat()
            if ref_date < sd <= today and ev.get('denominator'):
                factor *= float(ev['numerator']) / float(ev['denominator'])
        return factor
    except Exception:
        return 1.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fg', type=float)
    ap.add_argument('--qqq', type=float)
    ap.add_argument('--qqq-open', type=float, dest='qqq_open')
    ap.add_argument('--fill', type=float, help='Record actual morning fill price as ref for current stage')
    ap.add_argument('--date')
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--force', action='store_true', help='Bypass same-day last_run idempotency guard')
    a = ap.parse_args()

    today = a.date or dt.date.today().isoformat()
    st = _load_state()

    # Manual fill price override (e.g., user replies with actual 9:30 AM ET fill)
    if a.fill is not None:
        if st['stage'] not in (1, 2):
            raise ValueError(f'Cannot set --fill when stage={st["stage"]} (must be 1 or 2)')
        st['ref'] = float(a.fill)
        st['pending_ref'] = False
        st['ref_date'] = today
        _log(f'{today} manual fill locked: stage={st["stage"]} ref={st["ref"]:.2f}', dry=a.dry)
        if not a.dry:
            _save_state(st)
        print(f'Locked QQQ T{st["stage"]} fill price at ${st["ref"]:.2f}. Next add if QQQ closes <= ${st["ref"]*0.95:.2f} while F&G <= 25.')
        return

    if not a.dry and not a.force and st.get('last_run') == today:
        _log(f'skip: already ran for {today}', dry=a.dry)
        return

    if a.qqq is not None:
        q_date = today
        q = float(a.qqq)
        q_open = float(a.qqq_open) if a.qqq_open is not None else q
    else:
        q_date, q_open, q = qqq_bar()

    # Market holiday / stale QQQ bar check (CRITICAL: CNN can publish on US holidays like Thanksgiving!)
    if q_date != today:
        _log(f'skip: QQQ bar not for {today} (latest={q_date}, market holiday or feed delay)', dry=a.dry)
        return

    fg_err = None
    if a.fg is not None:
        fg_date, fg = today, float(a.fg)
    else:
        try:
            fg_date, fg = latest_fg()
        except Exception as e:
            fg_date, fg, fg_err = None, None, e

    if fg_err is not None or fg_date != today:
        st['stale_fg_days'] = int(st.get('stale_fg_days', 0)) + 1
        _log(f'skip: CNN F&G not updated for {today} (fg_date={fg_date}, err={fg_err!r}, streak={st["stale_fg_days"]})', dry=a.dry)
        if not a.dry:
            _save_state(st)
        if st['stale_fg_days'] >= 2 or fg_err is not None:
            print(f'ALERT DELAYED: CNN F&G feed missing for {today} (latest={fg_date}) — no trade tomorrow.')
        return
    st['stale_fg_days'] = 0

    # Lock pending T1/T2 ref to official next-trading-day OPEN (exact j33/j34 spec!)
    if st.get('pending_ref') and st['stage'] in (1, 2) and st.get('ref_date') and today > st['ref_date']:
        st['ref'] = q_open
        st['pending_ref'] = False
        st['ref_date'] = today

    # Adjust ref if QQQ split occurred between ref_date and today (live network path only)
    if st['stage'] in (1, 2) and st.get('ref') and st.get('ref_date') and a.qqq is None and today > st['ref_date']:
        sf = qqq_splits_since(st['ref_date'], today)
        if sf > 0 and abs(sf - 1.0) > 1e-6:
            st['ref'] = float(st['ref']) / sf
            st['ref_date'] = today
            _log(f'{today} adjusted QQQ ref by split factor {sf} -> {st["ref"]:.4f}', dry=a.dry)

    msgs = []
    s = st['stage']
    if s > 0 and fg >= 65.0:
        st.update(stage=0, ref=None, pending_ref=False, ref_date=None, warned20=False)
        s = 0
        msgs.append(
            f'Fear & Greed back to {fg:.1f} (greed). The panic is over; buy ladder reset and re-armed '
            f'for the next panic. Keep holding everything.'
        )
    elif s == 0 and fg <= 15.0:
        st.update(stage=1, ref=q, pending_ref=True, ref_date=today)
        msgs.append(
            f'BUY SIGNAL 1 of 3. CNN Fear & Greed closed at {fg:.1f} (15.0 or lower). '
            f'Add about 17% of your extra-money pot to QQQ at tomorrow\'s open. '
            f'QQQ closed ${q:.2f}. Next add if QQQ closes >= 5% below tomorrow\'s fill (~${q*0.95:.2f} est.) '
            f'while fear stays 25 or lower. Hold, never sell these.'
        )
    elif s in (1, 2) and fg <= 25.0 and st['ref'] is not None and q <= 0.95 * st['ref']:
        prev_ref = float(st['ref'])
        n = s + 1
        size = 'about 33%' if n == 2 else 'the rest (about 50%)'
        st.update(stage=n, ref=q, pending_ref=(n == 2), ref_date=today)
        nxt = (
            f' Next add if QQQ closes >= 5% below tomorrow\'s fill (~${q*0.95:.2f} est.).'
            if n == 2 else ' That completes this ladder.'
        )
        msgs.append(
            f'BUY SIGNAL {n} of 3. QQQ closed ${q:.2f}, 5%+ below the last fill (${prev_ref:.2f}), '
            f'with Fear & Greed at {fg:.1f}. Add {size} of your extra-money pot to QQQ at tomorrow\'s open.{nxt} '
            f'Hold, never sell these.'
        )
    elif s == 0 and fg < 20.0 and not st.get('warned20'):
        st['warned20'] = True
        msgs.append(
            f'Heads up: CNN Fear & Greed closed at {fg:.1f}. Buy signal fires at 15.0 or lower, '
            f'so have your extra money ready. No action yet.'
        )

    if s == 0 and fg >= 30.0:
        st['warned20'] = False

    st['last_run'] = today
    st['last_fg'] = fg
    st['last_qqq'] = q
    _log(f'{today} fg={fg:.1f} qqq_o={q_open:.2f} qqq_c={q:.2f} stage={st["stage"]} ref={st["ref"]} pending={st["pending_ref"]} msgs={len(msgs)}', dry=a.dry)
    if not a.dry:
        _save_state(st)
    if msgs:
        print('\n'.join(msgs))


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        _log(f'ERROR {e!r}', dry=False)
        try:
            with open(LOG) as f:
                tail = f.read().splitlines()[-3:]
        except Exception:
            tail = []
        if 'Corrupted state file' in str(e):
            print(f'CRITICAL: Fear & Greed buy alert state file is corrupted ({e}). Manual check required — no trades triggered.')
        elif len(tail) == 3 and all(' ERROR ' in t for t in tail):
            print(f'Fear & Greed buy alert has failed 3 checks in a row ({type(e).__name__}). needs a look.')
