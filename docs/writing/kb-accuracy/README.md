# Knowledge-base accuracy article

`../knowledge-base-accuracy.html` is generated. Edit `article.template.html`, then rebuild:

```bash
python3 docs/writing/kb-accuracy/build.py
```

`build.py` holds the study's aggregates (verdicts per age band, error types, accuracy by kind of claim, by writer, by citation and by "last checked" date) and draws every chart as inline SVG or HTML. The template refers to them as `{{fig:NAME}}`.

The sampled claims and the verifiers' verdicts quote colleagues, clients and private messages, so they are not in this repository. Only the aggregates the article states are here.
