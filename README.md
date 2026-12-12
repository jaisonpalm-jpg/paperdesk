# Agent Desk (paper)

Live BTC prices from Alpaca's crypto data, simulated money, one agent, a code-only risk gate.
No account or key needed. No real orders can be placed: there is no broker code.

## Run (Codespaces or any Python 3.9+)

    python3 desk.py

In Codespaces, open the Ports tab and tap port 8000. Keep the port Private.

## The screen

Three palettes (Slate, Dusk, Mist), remembered in each browser. Works on desktop and phone.
Skeptic and Manager are placeholders until the agent team is built.
"Vs holding BTC" compares the desk with just holding Bitcoin since tracking began.

## Watchlist

Watch only: it cannot place or copy an order.

- Congress filings via the free Bargo API (personal use; keep the "Data via Bargo" link; do not republish the data).
  Refreshes daily. A free key set as BARGO_API_KEY allows refreshes every 3 hours.
- Trader wallets: public Hyperliquid fills for any address you add.
- Official news: Federal Reserve and SEC feeds. Analyze uses your AI model (LLM_ variables), 20 a day at most.
  If the SEC feed is refused, set WATCH_USER_AGENT to your name and email, which the SEC asks automated readers to send.
- Copy test: needs free Alpaca paper keys for stock prices. Add APCA_API_KEY_ID and APCA_API_SECRET_KEY as
  Codespaces secrets (never paste them into a chat or a file), then restart. Only price data is requested.
  It judges purchases only, ignores sales and position size, may treat an options filing as a stock buy,
  and starts with a small sample that grows as the app keeps running.
- Not yet included: executive-branch filings, fund 13F reports, wallet copy testing.

## Deploy on Railway

1. In Railway: New Project, Deploy from GitHub repo, pick `paperdesk`. It builds from the Dockerfile.
2. Add a Volume to the service and mount it at `/data`. Without it the paper account resets on every deploy.
3. Service Variables: `APP_PASSWORD` (12+ characters; use a long one, it is the only lock),
   plus `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` (paper keys only) if you want the copy test.
   Optional: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`.
4. Settings, Networking, Generate Domain. Open it, sign in, then use your browser's
   "Add to Home Screen" / "Install app".
5. Keep it to one instance: the app keeps its state in a local file.

The app refuses to listen on the network without `APP_PASSWORD`. Sessions last 30 days; open `/logout` to sign out.
Five wrong passwords from one address lock sign-in for 10 minutes. Changing the password signs everyone out.

## Exit rules

Checked in code at each price check (about every 15 seconds; longer while an AI agent is thinking),
and still active when agents are halted. Gains are after the assumed fees.

- Stop-loss: sell all at -1.5%.
- Take profit: once up 0.8%, sell all when price drops 0.3% from its high.
- No new buys for an hour after either one.

Change the numbers at the top of desk.py. A fast drop or a stopped app can mean a worse exit than shown.

## Test

    python3 -m unittest

## Use an AI model as the agent (optional)

Set these (Codespaces secrets work well) for any OpenAI-compatible chat API, then restart:

    LLM_BASE_URL   LLM_API_KEY   LLM_MODEL

It is asked once per 15-minute candle, so model costs apply. Without them a simple rules agent runs.

## Limits

- Fills are simulated at the current bid/ask with an assumed 0.25% fee. Real fills would differ.
- The desk only runs while the program runs; a sleeping Codespace stops it.
- Long only. To reset, stop the app and delete desk.db.

## Agent team

Nine cards, all built and wired in. Each bot only advises; the code risk gate and exit rules decide what goes through.

| Bot | Default | Does |
|---|---|---|
| Chart and Setup Analyst | on | reads the 15-minute closes |
| Skeptic and Research Reviewer | on | argues against the trade |
| Desk Lead | on | weighs the notes, makes the call |
| Risk gate | always on | plain code, cannot be switched off |
| Market Scout, News and Catalyst Analyst | off | extra notes before the chart read |
| AI risk adviser | off | can flag a concern, never approve or block |
| Paper Journal, Day Trading Coach | off | once a day, no effect on trading |

A bot that is off makes no model calls and costs nothing. Turn bots on, and give each its own model name, from the cards in the app. With no model connected, or the Desk Lead off, the rules agent trades.

Spend cap: set it in the app (default $10 a month, or `TEAM_MONTHLY_CAP`). Cost is estimated from token counts using `LLM_PRICE_IN` and `LLM_PRICE_OUT` (dollars per million tokens, default 1 and 4), so set them to your model's real prices. At the cap the bots pause; the Watchlist Analyze button has its own 20-a-day limit and is not counted.

## Crypto and Stocks desks

Two separate desks, each with its own paper balance ($100,000), exposure limits, daily loss stop, positions and journal. Switch with the Crypto / Stocks buttons at the top; the symbol buttons below them switch the chart.

- Default symbols: BTC/USD and ETH/USD on the Crypto desk, SPY and QQQ on the Stocks desk. Change them with the `SYMBOLS` variable, e.g. `BTC/USD,ETH/USD,SPY,QQQ`. Bitcoin is always on the Crypto desk.
- Crypto trades around the clock. Stocks only trade 9:30 to 4:00 New York time on weekdays; outside that, orders are blocked and exit rules wait. Holidays are not listed, but a stale price blocks orders then.
- Stock prices need the free Alpaca paper keys (`APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`) and use the free IEX feed, which covers part of the market. Without keys the Stocks desk just shows "Needs your Alpaca paper keys".
- Limits per desk: at most 25% of the balance in one symbol, 50% in total, $5,000 a buy. Assumed cost per fill is 0.25% for crypto and 0.05% for stocks.
- Halt stops both desks. The agent team and the spend cap are shared. More symbols means more model calls and more cost.

## Settings

The Settings page (menu at the top, or the tab bar on a phone) holds the AI spend cap and the risk limits: largest buy, most in one market, most in all markets, daily loss stop, stop-loss, take-profit trigger and pullback, and the pause after an exit. Each has hard bounds, applies to both desks, and survives restarts. Reset to defaults puts them back. Markets are added and removed there too (up to 6 per desk; stocks go to the Stocks desk, pairs like SOL/USD to the Crypto desk; each desk's first market is its benchmark and a market you hold can't be removed). Markets picked in the app are saved and win over the `SYMBOLS` variable, which only sets the starting list. The model key and address stay on the server.

## Connecting OpenRouter

Set these on the server: `LLM_BASE_URL=https://openrouter.ai/api/v1`, `LLM_API_KEY` (your key, set in the host's dashboard only) and `LLM_MODEL` (the default model). Give one bot a different model with `LLM_MODEL_<ROLE>`, for example `LLM_MODEL_LEAD` or `LLM_MODEL_SKEPTIC`; a model picked in the app's Agents list beats both. With OpenRouter the app asks for each call's real cost, so the spend cap counts real dollars; `LLM_PRICE_IN` and `LLM_PRICE_OUT` only matter for providers that don't report cost. `LLM_REASONING_EFFORT` (low, medium, high, or off) and `LLM_MAX_TOKENS` (default 1200) tune models that think before answering.
