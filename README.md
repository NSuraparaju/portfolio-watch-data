# portfolio-watch-data

Market data for the Portfolio Watch pages, pulled from Yahoo Finance by a GitHub Actions job.

- **Prices and daily change:** every 15 minutes on weekdays, about 8 AM to 5 PM Eastern.
- **Analyst price targets, Buy/Hold/Sell counts, earnings dates, the lower-priced-ideas screen and the
  economic calendar:** once a day before the open.
- **News headlines** for your stocks and the market: every run.
- **Output:** `market.json` and `news.json` on the `data` branch, rebuilt each run (the branch keeps only the latest copy).

Nothing personal is stored here: holdings stay in the Portfolio Watch page.

**To track a new stock,** add its ticker to `my_tickers.txt` (one per line; crypto as `DOGE-USD`).
It gets prices, analyst data, news and earnings dates from the next run.
To run it by hand: **Actions → Refresh market data → Run workflow**.

Data comes from Yahoo Finance's public endpoints through the unofficial
[yfinance](https://github.com/ranaroussi/yfinance) library, for personal use only. Yahoo can change or
block access without notice; if a run fails, the pages keep showing the last good data.
