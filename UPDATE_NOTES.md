# Hannah update: insights, "why it changed", rows behind every number, real profit

Copy everything in this folder on top of your project (same layout as your repo root). Say yes to replace.

- `main.py`, `tools_api.py`, `hannah_routes.py`: replaced
- `hannah_insights.py`, `test_insights_rows_why.py`, `test_profit.py`: new
- `src/App.jsx`, `src/api.js`, `src/index.css`: replaced
- `BACKEND.md`: replaces the earlier one
- `demo/`: `messy_sales.csv` (a drop, an oversized value, duplicates, blanks) and `sales_cost.csv` (has Sales and Cost, so Profit is calculated)

No new Python packages. **Stop uvicorn (Ctrl+C) and start it again**: `uvicorn main:app --reload --host 0.0.0.0 --port 8000`. Then refresh the page.

Check the backend is the new one: open http://localhost:8000/datasets/ds_sample/insights . You should see JSON. "Not Found" means the old backend is still running.

Profit: Hannah uses a profit column if there is one. Otherwise she calculates Sales/Revenue minus Cost, or (unit price minus unit cost) times quantity, but only when it is unambiguous. She never guesses.
