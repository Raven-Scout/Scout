# Mistake-log article

`../mistake-log-analysis.html` is generated. Edit `article.template.html`, then rebuild:

```bash
python3 docs/writing/mistake-log/build.py
```

`build.py` holds the published aggregates (counts per cause, per period and per month, fix outcomes, silent-failure durations) and draws every chart as inline SVG or HTML. The template refers to them as `{{fig:NAME}}`.

The underlying log contains names of colleagues and clients, so it is not in this repository. Only the aggregates the article states are here. The per-period cause counts in the top chart are derived: they are the unique whole numbers that reproduce the published totals per cause and the rounded shares per period.
