# giveaway
## Tests

Browser tests in `tests/` check the claim flow, the owner view and the item list, using a fake clock and fake claims data (they never touch the real sheet).

```
pip install pytest playwright && playwright install chromium
python -m pytest tests -q
```

Run them before pushing changes to `index.html`.
