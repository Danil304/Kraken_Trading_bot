# CEX.IO BTC/USDT Signal Bot — V1

A read-only Python market monitor and local paper-trading simulator. It consumes public BTC/USDT data from CEX.IO and Binance, can optionally verify CEX.IO account access and display Spot Trading balances, combines local and Binance technical signals, records decisions, and maintains a persistent virtual portfolio.

Component versions and the derived overall project version are recorded in the repository-root [`VERSION.json`](../VERSION.json). The API client version remains independently maintained in the root `package.json`.

> **Safety boundary:** When API credentials are provided, V1 makes a read-only private API request at startup and at each periodic status report to retrieve Spot Trading balances. Those real balances are informational only; the virtual portfolio still uses `[simulation].initial_balance`. BUY and SELL only update the local simulation. The bot does not submit, cancel, or modify exchange orders and does not move funds.

## Current CEX.IO API used

The implementation was checked against the current [CEX.IO Spot Trading API documentation](https://trade.cex.io/docs/) (documentation showed last updated 2026-06-23) and the public WebSocket was queried read-only during development.

- Connect to `wss://trade.cex.io/api/spot/ws-public` (public TLS WebSocket; no credentials).
- Send `get_pairs_info` and check that `BTC-USDT` is currently listed before subscribing. This dynamic check prevents silently monitoring an unsupported market. The public API returned BTC/USDT in its pair list during development verification.
- Request one public `get_ticker` response on connect/reconnect to display the latest `last` price immediately, even if the trade stream has not emitted a new trade yet. This one-off ticker is informational and is not inserted into indicator history.
- Send `trade_subscribe` with `{ "pair": "BTC-USDT" }`.
- After subscribing, explicitly request `get_trade_history` and seed local history from its recent-trades response, then process live `tradeUpdate` events. The history request is separate from the `trade_subscribe` acknowledgement. Prices are public trade execution prices; historical rows warm indicators only and do not create simulated trades.
- Send the documented `{"e":"ping"}` message every 8 seconds to stay within the public WebSocket's 10-second client-message requirement.

For CEX.IO market data, the bot uses the public WebSocket. If `CEX_API_KEY` and `CEX_API_SECRET` are set, it makes an authenticated read-only REST call to `get_my_account_status_v3` at startup and again at each periodic status report to retrieve current balances. Balances are printed to the console and included in the per-run session log. The API key only needs the CEX.IO **Read** permission; do not grant Trade or funds permissions for this simulator. The secret is read from the process environment, never written to configuration or simulation state. If neither variable is set, account verification is skipped and public-data-only simulation continues. If only one variable is set or account verification fails, startup reports the error rather than silently treating the account as verified. Binance technical scoring uses its separate public REST klines endpoint below, also without authentication. Either exchange can change market availability or API behavior.

Binance public market data is also used for technical scoring. The bot requests 200 klines from `https://data-api.binance.vision/api/v3/klines` (default BTCUSDT, 1h) every five minutes, excludes the currently open candle, and calculates RSI(14), SMA(20/50), and MACD(12/26/9). This is read-only public data and uses no Binance credentials.

## Requirements and run on Windows

Requires Python 3.9 or newer and an internet connection.

1. Open PowerShell in this folder.
2. (Recommended) Create and activate a virtual environment: `py -m venv .venv` then `.venv\\Scripts\\Activate.ps1`.
3. Install dependencies: `py -m pip install -r requirements.txt`.
4. Review `config.ini`.
5. Run `py main.py` for public-data-only simulation. To include a read-only CEX.IO account check, create an API key with **Read** permission only, then set the credentials in PowerShell before starting the bot:

   ```powershell
   $env:CEX_API_KEY = Read-Host "CEX.IO API key"
   $secureSecret = Read-Host "CEX.IO API secret" -AsSecureString
   $env:CEX_API_SECRET = [System.Net.NetworkCredential]::new("", $secureSecret).Password
   py main.py
   Remove-Item Env:CEX_API_KEY, Env:CEX_API_SECRET
   ```

   Leave both variables unset to run the previous public-data-only simulation. Never share or commit API credentials.
6. Stop with Ctrl+C. Local state is checkpointed and saved on shutdown.

No credentials or `.env` file are required for public-data-only simulation.

## Strategy

- The local signal is +1 for BUY, -1 for SELL, and 0 for HOLD. A local BUY/SELL is produced by the SMA crossover with the existing RSI and momentum confirmations.
- Binance casts three equally weighted votes: RSI (<30 bullish, >70 bearish), price/SMA trend (close > SMA20 > SMA50 bullish; inverse bearish), and MACD versus its signal line. The Binance score is the average of those votes, ranging from -1 to +1.
- The combined score is 50% local and 50% Binance. A score meeting the configured BUY threshold can open another simulated position if a slot is available. If Binance data is unavailable, the strategy holds rather than trading on a partial score.
- Each simulated buy targets a gross BTC notional equal to `position_fraction` (25% by default) of current virtual wallet equity, converted at the fresh CEX.IO trade price. Estimated entry fees are charged separately from available virtual cash. If available cash cannot fund the full target plus fee, the position is limited to what the cash balance can fund and the log reports the reduction. Since sizing uses current equity, accumulated profits or losses change future position sizes. The bot permits up to `max_open_positions` lots and opens at most one lot per completed Binance candle; with the configured `1h` interval this limits new entries to one per completed hour.
- Each lot is sold independently when its estimated net return reaches its own `take_profit_pct` or `stop_loss_pct` limit, after accounting for the configured fee estimate on both entry and exit. The default `fee_rate = 0.0025` means 0.25% per side: a 50 USDT buy or sell has an estimated 0.125 USDT fee. Bearish indicator SELL signals alone do not close positions before either risk limit; without a fresh CEX.IO trade price, neither threshold is evaluated. Profit targets and stop-losses are not guaranteed execution prices.
- Binance determines technical direction, but simulated entry/exit prices still come from the live CEX.IO trade feed.
- RSI is calculated from simple average gains/losses over its configured period. SMA/RSI/momentum use individual exchange trade prints, not fixed-interval candles. Therefore, trade activity affects sample spacing; signals are for evaluation, not a promise of performance.
- The simulator deducts estimated entry/exit fees and closes the whole virtual position at the target. No slippage is modeled.

## Configuration

Edit `config.ini`:

- `[market] pair`: defaults to `BTC-USDT` (exchange format; displayed as BTC/USDT).
- `[strategy]`: short/long SMA, RSI period and thresholds, momentum lookback, and combined-score BUY/SELL thresholds (both default to 0.25; lower magnitude makes score signals easier to trigger).
- `[binance]`: public-data symbol (must match `[market] pair` without its hyphen), candle interval, and refresh interval.
- `[simulation]`: initial virtual USDT balance, equity fraction per position, maximum concurrent positions, estimated fee rate, and net take-profit/stop-loss percentages.
- `[application]`: reconnect and heartbeat intervals, 20-minute status-report interval, retained price history, state and log locations.

The current defaults start with 200.20 virtual USDT, target a gross notional of 25% of current equity per position, allow up to four simulated positions, use an estimated 0.25% fee on each buy and sell, target 1% net profit, and limit estimated net loss to 3% per position (after configured fees). For a 50 USDT trade, the fee estimate is 0.125 USDT on entry and another 0.125 USDT on exit. At 200.20 USDT equity, the target notional is 50.05 USDT and the estimated entry fee is additional; if the remaining cash cannot cover the full notional plus fee, the order size is reduced to the affordable amount and logged. Profits increase the target size for future entries and losses decrease it. This is a paper-trading balance only. When upgrading an older saved simulation with a lower configured starting balance, the bot adds the increase to virtual cash and updates the starting balance by the same amount, preserving previous P/L; any existing open position and closed trades are retained. The previous single-position state format is migrated automatically. The bot has no automatic 10-hour runtime limit and continues until stopped (Ctrl+C). To intentionally reset a future simulation, stop the bot and remove `data/simulation_state.json`; that discards local simulation state/history but does not affect CEX.IO.

BUY and SELL score thresholds are independently configurable as `buy_score_threshold` and `sell_score_threshold` under `[strategy]`, each in the range `(0, 1]`. The checked-in configuration uses values below the previous fixed `0.50`, so mixed or partial signals can meet the score threshold more readily. This does not guarantee more trades. A strategy SELL signal still does not close open positions by itself: the simulator continues to exit each lot only at its configured take-profit or stop-loss level.

## Output and restart behavior

- Console and daily text logs: `logs/trading_bot_YYYY-MM-DD.log`.
- Per-run session log: `logs/trading_bot_session_YYYYMMDD_HHMMSS_microseconds.log`. Each run records the same live status and trade messages shown on screen, including periodic indicator readiness, latest market analyses, simulated wallet/equity/P&L, and—when configured—read-only CEX.IO balances refreshed at each status report. A balance-refresh failure is reported; old balances are not presented as current. Session logs can contain real account balances; protect them accordingly.
- A status report is written to the console and log every 20 minutes by default. It reports how many unique CEX.IO price samples are still needed for local indicators, the latest available CEX.IO/Binance information, and simulated cash, mark-to-market equity, P/L, open position, and trade performance. A final simulation summary is also written on shutdown. Set `[application].status_interval_minutes` to change the report interval.
- Status reports include CEX.IO WebSocket diagnostics: connection state/attempts, frame and event counts, time since the last frame/live update, parsed/invalid/wrong-pair trade updates, ignored/malformed messages, history rows, and locally rejected duplicate/out-of-order trades. The ticker diagnostic is the age of the last ticker fetched at connection startup/reconnect; it is not a continuously refreshed ticker. These lines help distinguish a quiet exchange feed from messages that arrive but cannot be used. If requesting help, share those two `CEX.IO ... diagnostics` lines and nearby connection errors; do not share credentials or full logs containing private account balances.
- Append-only CSV: `logs/signals.csv` with `timestamp,price,signal,reason,position,simulated_pnl` (timestamps are UTC). Each processed live trade update is recorded, including HOLD evaluations.
- Persistent local state: `data/simulation_state.json`. It stores only virtual balances, independent open positions, the last completed Binance candle used for an entry, closed virtual trades, recent prices, and trade IDs for duplicate filtering. API credentials and exchange account balances are not saved.
- A 200-trade public history snapshot warms indicators after startup/reconnect. Snapshot trades seed history but do not generate simulated trades. Historical samples and local portfolio survive normal restarts.
- CEX.IO public WebSocket disconnects are retried automatically every configured interval. Invalid messages are skipped and logged.

Current balance in the results is mark-to-market (virtual cash plus the open BTC position valued at the latest observed trade); available balance is virtual cash. Trade P/L and both exit thresholds account for configured simulated fees. Fees are estimates; the feed uses last trade prices and does not model slippage, so exit thresholds are not guaranteed execution prices or real-world outcomes.
