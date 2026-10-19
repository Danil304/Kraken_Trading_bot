import requests

url = "https://www.investing.com/indices/investing.com-btc-usd-technical"

headers = {
    "User-Agent": "Mozilla/5.0"
}

response = requests.get(url, headers=headers, timeout=20)

print("HTTP status:", response.status_code)
print("Page length:", len(response.text))
print("Contains RSI:", "RSI" in response.text)
print("Contains MACD:", "MACD" in response.text)

with open("investing_page.html", "w", encoding="utf-8") as f:
    f.write(response.text)