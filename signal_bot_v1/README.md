# Kraken BTC/USDT Signal Bot — V1

A Python BTC/USDT market monitor with local paper-trading and optional real Kraken Spot trading modes. Both modes consume the same public Kraken and Binance prices and combine local and Binance technical signals. Simulation is the default; real mode requires a command-line selection, Kraken API credentials, and typed confirmation.

Component versions and the derived overall project version are recorded in the repository-root [`VERSION.json`](../VERSION.json). The API client version remains independently maintained in the root `package.json`.

> **Live-trading warning:** `--mode real` submits market orders to Kraken using real funds. The bot tracks only positions it opened and saved locally. Take-profit and stop-loss exits are monitored by this running process using live prices; they are not exchange-hosted protective orders and will not execute while the bot is stopped or disconnected. Market fills, fees, and losses can differ from estimates. Use only a key with Query Funds, Query Open/Closed Orders, and Create/Modify Orders permissions; never grant withdrawal permissions.

## Current Kraken API used

The implementation was checked against the current [Kraken Spot Trading API documentation](https://docs.kraken.com/exchange/) (documentation showed last updated 2026-06-23) and the public WebSocket was queried read-only during development.

- Connect to `wss://ws.kraken.com/v2` (Kraken public Spot WebSocket V2; no credentials).
- Subscribe to the V2 `trade` channel for `BTC/USDT` with snapshots enabled.
- Seed indicator history through Kraken's public `/0/public/Trades` REST endpoint, then process live V2 trade update messages.
- Send a V2 `ping` method every configured heartbeat interval to keep the connection active.

For Kraken market data, both modes use the public V2 WebSocket. In simulation mode, credentials are optional and are used only for a read-only balance check. Real mode reads available balances, submits Kraken market orders, and queries order status; its API key needs Query Funds, Query Open/Closed Orders, and Create/Modify Orders permissions. The secret is read from the process environment, never written to configuration or state. If neither variable is set, public-data-only simulation continues. If only one variable is set or a required account check fails, startup reports an error. Binance technical scoring uses its separate public REST klines endpoint below, also without authentication. Either exchange can change market availability or API behavior.

Binance public market data is also used for technical scoring. The bot requests 200 klines from `https://data-api.binance.vision/api/v3/klines` (default BTCUSDT, 1h) every five minutes, excludes the currently open candle, and calculates RSI(14), SMA(20/50), and MACD(12/26/9). This is read-only public data and uses no Binance credentials.

## Requirements and run on Windows

Requires Python 3.9 or newer and an internet connection.

1. Open PowerShell in this folder.
2. (Recommended) Create and activate a virtual environment: `py -m venv .venv` then `.\.venv\Scripts\Activate.ps1`.
3. Install dependencies: `py -m pip install -r requirements.txt`.
4. Review `config.ini`.
5. Run simulation (default) or select real trading explicitly:

   ```powershell
   py main.py --mode simulation
   py main.py --mode real
   py main.py --help
   ```

   `--mode` accepts `simulation` (the default) or `real`; `--config <path>` selects an alternate INI file. Run `py main.py --help` for the CLI options. Real mode prompts you to type `REAL` before it starts. Set both Kraken credentials in PowerShell first; the API key needs Query Funds, Query open and closed orders, and Create/Modify Orders permissions. Do not grant withdrawal permissions:

   ```powershell
   $env:KRAKEN_API_KEY = Read-Host "Kraken API key"
   $secureSecret = Read-Host "Kraken API secret" -AsSecureString
   $env:KRAKEN_API_SECRET = [System.Net.NetworkCredential]::new("", $secureSecret).Password
   py main.py --mode real
   Remove-Item Env:KRAKEN_API_KEY, Env:KRAKEN_API_SECRET
   ```

   Leave both variables unset for public-data-only simulation. Never share or commit API credentials.
6. Stop with Ctrl+C. Local state is checkpointed and saved on shutdown.

No credentials or `.env` file are required for simulation; it always reads current public market prices.

The bot opens a desktop position dashboard on startup. It shows the latest Kraken price and connection status, open positions with size, entry/current price, open time, and estimated unrealized P/L, plus closed-trade history and summary statistics (wins, losses, win rate, total P/L, best and worst trade). The dashboard refreshes every 200 ms and includes a wrapping counter as a liveness indicator. In simulation, P/L is virtual; in real mode, open-position P/L uses the configured estimated exit fee. Closing the dashboard stops the bot; in real mode, a confirmation warns that open exchange positions remain open and will no longer be monitored by the bot.

## Strategy

- The local signal is +1 for BUY, -1 for SELL, and 0 for HOLD. A local BUY/SELL is produced by the SMA crossover with the existing RSI and momentum confirmations.
- Binance casts three equally weighted votes: RSI (<30 bullish, >70 bearish), price/SMA trend (close > SMA20 > SMA50 bullish; inverse bearish), and MACD versus its signal line. The Binance score is the average of those votes, ranging from -1 to +1.
- The combined score is 50% local and 50% Binance. A score meeting the configured BUY threshold can request another position in either mode if an entry is allowed. If Binance data is unavailable, the strategy holds rather than trading on a partial score.
- Each simulated buy targets a gross BTC notional equal to `position_fraction` (25% by default) of current virtual wallet equity, converted at the fresh Kraken trade price. Estimated entry fees are charged separately from available virtual cash. If available cash cannot fund the full target plus fee, the position is limited to what the cash balance can fund and the log reports the reduction. Since sizing uses current equity, accumulated profits or losses change future position sizes. The bot permits up to `max_open_positions` lots and opens at most one lot per completed Binance candle; with the configured `1h` interval this limits new entries to one per completed hour. It will not add another position when three tracked positions have negative estimated net returns, and an entry when at least three positions are already open is allowed only if all of them have positive estimated net returns. This entry rule applies to both simulation and real trading and does not force-close positions that later turn negative.
- Each position is selected for exit independently when its estimated net return reaches its own `take_profit_pct` or `stop_loss_pct` limit, after accounting for the configured fee estimate on both entry and exit. Simulation closes each selected position at the observed Kraken trade price; real mode may combine multiple selected positions into one market sell order, and partial fills can leave a position open. The default `fee_rate = 0.0025` means 0.25% per side: a 50 USDT buy or sell has an estimated 0.125 USDT fee. Bearish indicator SELL signals alone do not close positions before either risk limit; without a fresh Kraken trade price, neither threshold is evaluated. Profit targets and stop-losses are not guaranteed execution prices.
- Binance determines technical direction, but simulated entry/exit prices still come from the live Kraken trade feed.
- RSI is calculated from simple average gains/losses over its configured period. SMA/RSI/momentum use individual exchange trade prints, not fixed-interval candles. Therefore, trade activity affects sample spacing; signals are for evaluation, not a promise of performance.
- The simulator deducts estimated entry/exit fees and closes each triggered virtual position in full at the observed Kraken trade price. This price can differ from the configured threshold, and no slippage is modeled.

## Strategy limitations

1. **No historical backtest is included.** Simulation mode applies the strategy to the live Kraken trade stream; it does not replay historical data or establish that the configured strategy is profitable.
2. **There is no hard downtrend or indicator-readiness entry gate.** The combined score can meet the BUY threshold when local indicators are neutral or when the Binance trend vote is bearish but other votes offset it. The score thresholds operate on a small set of discrete score values.
3. **Exits are fixed, not trailing.** The checked-in target is +1% and stop is -2% estimated net return per position. There is no break-even or trailing stop to retain unrealized gains, and strategy SELL signals alone do not close positions.
4. **Position limits do not impose a portfolio-wide risk budget.** The bot can add up to four BTC positions, one per completed Binance candle; each simulated entry targets 25% of virtual equity. The losing-position rule only restricts new entries based on current returns—it does not close positions that later turn negative or cap total portfolio drawdown.
5. **Signal horizons and execution assumptions differ.** Local indicators use trade-count windows, while Binance uses completed hourly candles by default and reuses the latest analysis between refreshes without a maximum-age check. Simulation estimates fees but not spread, slippage, or market impact; real market-order fills can differ, and exits are not monitored while the bot is disconnected or stopped.

## Configuration

Edit `config.ini`:

- `[market] pair`: defaults to `BTC-USDT` (exchange format; displayed as BTC/USDT).
- `[strategy]`: short/long SMA, RSI period and thresholds, momentum lookback, and combined-score BUY/SELL thresholds. The loader falls back to 0.25 for either score threshold if omitted; the checked-in `config.ini` sets BUY to 0.11 and SELL to 0.20. Lower magnitudes make score signals easier to trigger.
- `[binance]`: public-data symbol (must match `[market] pair` without its hyphen), candle interval, and refresh interval.
- `[simulation]`: initial virtual USDT balance, equity fraction per position, maximum concurrent positions, estimated fee rate, and net take-profit/stop-loss percentages.
- `[real_trading]`: minimum and maximum USDT notional per live position. A live entry targets `position_fraction` of the currently available quote balance, bounded by these values and available funds. `max_open_positions` also caps tracked live positions.
- `[application]`: reconnect and heartbeat intervals, 20-minute status-report interval, retained price history, state and log locations.

The checked-in live position bounds are 10-100 USDT per position. Real positions and pending orders are recorded separately in `data/live_trading_state.json`; simulation positions remain in `data/simulation_state.json`. If an order's result is uncertain, the bot keeps it pending and will not submit another until Kraken reports its status. It tracks only positions opened by this bot and does not automatically manage BTC you already held or bought elsewhere.

The current defaults start with 200.20 virtual USDT, target a gross notional of 25% of current equity per position, allow up to four tracked positions, use an estimated 0.25% fee on each buy and sell, target 1% net profit, and limit estimated net loss to 2% per position (after configured fees). For a 50 USDT trade, the fee estimate is 0.125 USDT on entry and another 0.125 USDT on exit. At 200.20 USDT equity, the target notional is 50.05 USDT and the estimated entry fee is additional; if the remaining cash cannot cover the full notional plus fee, the order size is reduced to the affordable amount and logged. Profits increase the target size for future entries and losses decrease it. This is a paper-trading balance only. When upgrading a saved simulation with a higher configured starting balance, the bot adds the increase to virtual cash and updates the starting balance by the same amount, preserving prior P/L; any existing open positions and closed trades are retained. The previous single-position state format is migrated automatically. The bot has no automatic 10-hour runtime limit and continues until stopped (Ctrl+C). To intentionally reset a future simulation, stop the bot and remove `data/simulation_state.json`; that discards local simulation state/history but does not affect Kraken.

BUY and SELL score thresholds are independently configurable as `buy_score_threshold` and `sell_score_threshold` under `[strategy]`, each in the range `(0, 1]`. The checked-in configuration uses 0.11 for BUY and 0.20 for SELL, both below the previous fixed `0.50`, so mixed or partial signals can meet the score threshold more readily. This does not guarantee more trades. A strategy SELL signal still does not close open positions by itself: simulation and live trading exit each position only at its configured take-profit or stop-loss level.

## Output and restart behavior

- Console and daily text logs: `logs/trading_bot_YYYY-MM-DD.log`.
- Per-run session log: `logs/trading_bot_session_YYYYMMDD_HHMMSS_microseconds.log`. Each run records the status and trade messages shown on screen, including periodic indicator readiness, latest market analyses, and mode-appropriate wallet/position information. In simulation this includes virtual cash, equity, and P/L; in real mode it includes available quote funds and tracked positions. Kraken balances are refreshed at each status report when account credentials are configured. A balance-refresh failure is reported; old balances are not presented as current. Session logs can contain real account balances; protect them accordingly.
- A status report is written to the console and log every 20 minutes by default. It reports how many unique Kraken price samples are still needed for local indicators and the latest available Kraken/Binance information. In simulation it also reports virtual cash, mark-to-market equity, P/L, open positions, and trade performance; in real mode it reports available quote funds and tracked positions. A final simulation summary is also written on shutdown. Set `[application].status_interval_minutes` to change the report interval.
- Status reports include Kraken WebSocket diagnostics: connection state/attempts, frame and event counts, time since the last frame/live update, parsed/invalid/wrong-pair trade updates, ignored/malformed messages, history rows, and locally rejected duplicate/out-of-order trades. The ticker diagnostic is the age of the last ticker fetched at connection startup/reconnect; it is not a continuously refreshed ticker. These lines help distinguish a quiet exchange feed from messages that arrive but cannot be used. If requesting help, share those two `Kraken ... diagnostics` lines and nearby connection errors; do not share credentials or full logs containing private account balances.
- Append-only CSV: `logs/signals.csv` with `timestamp,price,signal,reason,position,simulated_pnl` (timestamps are UTC). Each processed live trade update is recorded, including HOLD evaluations.
- Persistent local state: `data/simulation_state.json`. It stores only virtual balances, independent open positions, the last completed Binance candle used for an entry, closed virtual trades, recent prices, and trade IDs for duplicate filtering. API credentials and exchange account balances are not saved.
- A public REST history snapshot warms indicators after startup/reconnect. Snapshot trades seed history but do not generate simulated trades. Historical samples and local portfolio survive normal restarts.
- Kraken public WebSocket disconnects are retried automatically every configured interval. Invalid messages are skipped and logged.

Simulation results show mark-to-market current balance (virtual cash plus all open BTC positions valued at the latest observed trade); available balance is virtual cash. Simulated trade P/L and both exit thresholds account for the configured estimated entry and exit fees. In real mode, estimated open-position returns use the actual recorded entry cost and configured estimated exit fee; realized P/L uses Kraken-reported fills and fees. Fee and exit-price estimates are not guarantees, and the feed uses last-trade prices without modeling slippage.
