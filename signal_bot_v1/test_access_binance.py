
import requests
import pandas as pd

url = "https://data-api.binance.vision/api/v3/klines"

params = {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "limit": 200
}

response = requests.get(url, params=params, timeout=20)
response.raise_for_status()

columns = [
    "time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "trades",
    "taker_buy_volume", "taker_buy_quote", "ignore"
]

df = pd.DataFrame(response.json(), columns=columns)
df["close"] = pd.to_numeric(df["close"])

# RSI (14)
delta = df["close"].diff()
gain = delta.clip(lower=0)
loss = -delta.clip(upper=0)

avg_gain = gain.ewm(
    alpha=1/14, min_periods=14, adjust=False
).mean()
avg_loss = loss.ewm(
    alpha=1/14, min_periods=14, adjust=False
).mean()

rs = avg_gain / avg_loss
df["RSI"] = 100 - (100 / (1 + rs))

# Moving averages
df["SMA20"] = df["close"].rolling(20).mean()
df["SMA50"] = df["close"].rolling(50).mean()

# MACD (12, 26, 9)
ema12 = df["close"].ewm(span=12, adjust=False).mean()
ema26 = df["close"].ewm(span=26, adjust=False).mean()
df["MACD"] = ema12 - ema26
df["MACD_signal"] = df["MACD"].ewm(
    span=9, adjust=False
).mean()

last = df.iloc[-1]

print("\nBTC/USDT TECHNICAL ANALYSIS")
print("-" * 35)
print(f"Price:       ${last['close']:,.2f}")
print(f"RSI (14):    {last['RSI']:.2f}")
print(f"SMA (20):    ${last['SMA20']:,.2f}")
print(f"SMA (50):    ${last['SMA50']:,.2f}")
print(f"MACD:        {last['MACD']:.2f}")
print(f"MACD signal: {last['MACD_signal']:.2f}")

if last["RSI"] < 30:
    print("RSI signal:  Oversold")
elif last["RSI"] > 70:
    print("RSI signal:  Overbought")
else:
    print("RSI signal:  Neutral")

if last["MACD"] > last["MACD_signal"]:
    print("MACD signal: Bullish")
else:
    print("MACD signal: Bearish")

if last["close"] > last["SMA20"] > last["SMA50"]:
    print("Trend:       Bullish")
elif last["close"] < last["SMA20"] < last["SMA50"]:
    print("Trend:       Bearish")
else:
    print("Trend:       Mixed")
