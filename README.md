# portfolio-watch-data

Market data for the Family Portfolio Watch page, pulled from Yahoo Finance by a GitHub Actions job.

- **Prices and daily change:** every 15 minutes on weekdays, about 8 AM to 5 PM Eastern.
- **Analyst price targets (average, low, high) and Buy/Hold/Sell counts:** once a day before the open.
- **Output:** `market.json` on the `data` branch, rebuilt each run (the branch keeps only the latest copy).

Nothing personal is stored here: holdings stay in the page's browser storage.

To add a stock that isn't on the page's main list, put its ticker in `extra_tickers.txt`.
To run it by hand: **Actions → Refresh market data → Run workflow**.

Data comes from Yahoo Finance's public endpoints through the unofficial
[yfinance](https://github.com/ranaroussi/yfinance) library, for personal use only. Yahoo can change or
block access without notice; if a run fails, the page keeps showing the last good data.
