# Kraken Spot Trading

The Kraken integration for REST and WebSocket market data (https://docs.kraken.com/exchange/api-reference/overview)

## Features

- Easy to use, requires only key-secret pair to setup
- Handle all transport work, just call required action
- Popular protocols supported, REST and WebSocket onboard

## Installation

```bash
npm install @kraken/kraken-spot-trading
```

## Rest client

```js
const { RestClient } = require('@kraken/kraken-spot-trading')
const defaultClient = new RestClient()
const authenticatedClient = new RestClient(apiKey, apiSecret, options)
```

Arguments for RestClient are optional. For private actions you need to generate apiKey and apiSecret pair from UI terminal.

- `apiKey` _string_ - Api key for specific account.
- `apiSecret` _string_ - Api secret for specific account.
- `options` _object_ - Additional settings for client.

Available client options described below, they all are optional:

- `apiLimit` _integer_ - Rate limit value for apiKey. Default is 300.
  Client will check requests count and prevent from spam the server. You can ask to increase this limit.
- `timeout` _integer_ - Request timeout in milliseconds. Default is 30000.
- `rejectUnauthorized` _boolean_ - This option useful when you test demo env. Default is true.
- `host` _string_ - Can be changed to test your bot on demo environment. Default is 'https://api.kraken.com'
- `apiUrlPublic` _string_ - Use a concrete url for public API calls. This option overrides `host` value. Default is 'https://api.kraken.com/0/public'
- `apiUrl` _string_ - Use a concrete url for private API calls. This option overrides `host` value. Default is 'https://api.kraken.com/0/private'


### Public actions

To make a public request use `async callPublic(action, params)` method.
This method return `Promise` which resolves with server response.
If some error was occurred then method rejects with status code and error description.

For more details check the [Kraken API reference](https://docs.kraken.com/exchange/api-reference/overview).

```js
const { RestClient } = require('@kraken/kraken-spot-trading')

const client = new RestClient()

try {
  const res = await client.callPublic('get_ticker')
  console.log(res)
} catch (err) {
  console.log(err)
}
```

```js
{ error: 'Bad Request', statusCode: 400 }
{ error: 'Unexpected error', statusCode: 500 }
```

### Private actions

To make private api calls use `async callPrivate(action, params)`. It's similar to public method but requires `apiKey` and `apiSecret` arguments to client initialization. Each private request is signed with `HMAC sha256` so if key is incorrect or signature is wrong client will return rejected promise with error like this `{ error: 'Authorization Failed', statusCode: 401 }`

```js
const { RestClient } = require('@kraken/kraken-spot-trading')

const key = '_account_api_key_'
const secret = '_account_api_secret_'
const action = 'get_my_orders'
const params = {
  pair: 'BTC-USD'
}

const client = new RestClient(key, secret)

try {
  const res = await client.callPrivate(action, params)
  console.log(res)
} catch (err) {
  console.error(err)
}
```

Success response example:

```js
{ ok: 'ok', data: { ... } }
```

## WebSocket client

```js
const { WebsocketClient } = require('@kraken/kraken-spot-trading')
const ws = new WebsocketClient(apiKey, apiSecret, options)
```

To init the WebsocketClient you must pass `apiKey` and `apiSecret` arguments. You can generate them in UI terminal.

- `apiKey` _string_ - Api key for specific account.
- `apiSecret` _string_ - Api secret for specific account.
- `options` _object_ - Additional settings for client.

Available client options described below, they all are optional:

- `wsReplyTimeout` _integer_ - Request timeout in milliseconds. Default is 30000.
- `rejectUnauthorized` _boolean_ - This option useful when you test demo env. Default is true.
- `host` _string_ - Can be changed to test your bot on demo environment. Default is 'wss://ws.kraken.com/v2'
- `apiUrlPublic` _string_ - Use a concrete url for public WS calls. This option overrides `host` value. Default is 'wss://ws.kraken.com/v2'
- `apiUrl` _string_ - Use a concrete url for private WS calls. This option overrides `host` value. Default is 'wss://ws-auth.kraken.com/v2'


### Call Private actions
To send request to the server you need to connect and auth first. Everything is under the hood and all you need is call `async ws.connect()` method. After that you can invoke `async ws.callPrivate(action, params)` method which returns `Promise` with server response.
If some error was occurred then method rejects with status code and error description.

```js
  const { WebsocketClient } = require('@kraken/kraken-spot-trading')
  const ws = new WebsocketClient(apiKey, apiSecret, options)

  await ws.connect() // connect and auth on the server

  const res = await ws.callPrivate(action, params)
  console.log('result:', res)

  ws.disconnect() // close connection
```

### Subscribe to updates
The WebsocketClient allows you to receive updates. The following types of updates are available: `account_update`, `executionReport`, `order_book_increment`, `tradeUpdate`, etc. You can get more details about them in [documentation](https://docs.kraken.com/exchange/api-reference/spot-websocket).

```js
const { WebsocketClient } = require('@kraken/kraken-spot-trading')
const ws = new WebsocketClient(apiKey, apiSecret)

try {
  await ws.connect()

  ws.subscribe('executionReport', msg => {
    console.log('executionReport:', msg)
  })

  ws.subscribe('account_update', msg => {
    console.log('account_update:', msg)
  })
} catch (err) {
  console.error(err)
}
```

## Python signal bot (`signal_bot_v1`)

The repository also includes a Python BTC/USDT market monitor in `signal_bot_v1/` with simulation (default) and explicitly confirmed real-trading modes. Both modes read public Kraken and Binance market data and open a desktop position dashboard. Real mode can submit Kraken Spot market orders; see [`signal_bot_v1/README.md`](signal_bot_v1/README.md) for setup, permissions, safeguards, configuration, and operating details.

### Python files

- `VERSION.json` — Project version manifest with separate API client, trading strategy, simulation, and real-trading component versions/statuses, plus the derived overall version.
- `main.py` — Application entry point. Loads the selected INI configuration (`--config`), selects simulation or confirmed real trading (`--mode`), wires both market-data sources and strategy, processes trades, and checkpoints state on shutdown.
- `position_dashboard.py` — Desktop dashboard for live prices, open positions, closed trades, and P/L statistics.
- `kraken_feed.py` — Connects to Kraken's public V2 WebSocket, subscribes to public trades, and parses snapshot and live trade messages.
- `kraken_account.py` — Signs Kraken private requests for balance reads, market-order submission, and order-status reconciliation.
- `binance_technicals.py` — Fetches public Binance klines, excludes the open candle, calculates RSI/SMA/MACD votes, and supplies the technical score to the strategy.
- `config.py` — Defines the bot configuration, reads `config.ini`, validates settings, and resolves the state and log paths.
- `config.ini` — Default markets, indicator and strategy parameters, Binance refresh interval, virtual balance and trade amount, estimated fee, reconnect and heartbeat intervals, and output locations.
- `indicators.py` — Calculates short/long simple moving averages, RSI, and momentum from observed trade prices.
- `strategy.py` — Combines the local SMA crossover/RSI/momentum signal with the Binance technical score to produce BUY, SELL, or HOLD decisions.
- `simulation.py` — Applies simulated BUY/SELL decisions to the local virtual balance and multiple independent positions, including USDT-sized entries, fee-adjusted take-profit and stop-loss exits, position-entry limits, and realized P/L. It has no exchange connection.
- `live_trading.py` — Executes confirmed Kraken market orders, tracks only bot-opened positions, and reconciles pending orders.
- `price_history.py` — Maintains bounded price/trade history, filters duplicate or invalid trades, and restores/export samples for persistence.
- `state.py` — Loads and saves the local simulation state as JSON.
- `statistics.py` — Summarizes the virtual portfolio, including mark-to-market equity and closed-trade results.
- `telemetry.py` — Writes console and daily text logs, plus the append-only CSV of signals.
- `models.py` — Defines data structures shared by the feed, indicator calculations, and strategy.
- `__init__.py` — Marks the directory as a Python package.
- `requirements.txt` — Lists the Python dependency required by the bot.

From inside `signal_bot_v1`, run `py main.py` or `py main.py --mode simulation` for simulation (the default), or `py main.py --mode real` for real trading. Use `--config <path>` to select another INI file and `--help` to list the arguments. Real mode requires API credentials and typing `REAL` at startup. See [`signal_bot_v1/README.md`](signal_bot_v1/README.md) for setup, safeguards, strategy, and configuration details.

### Component versioning

`VERSION.json` tracks the API client, trading strategy, simulation mode, and real-trading mode independently. The overall version follows the highest semantic version among implemented components; currently that is the API client's `2.0.1`. When changing a component version, update its entry and recalculate `overall.version` using the documented rule.