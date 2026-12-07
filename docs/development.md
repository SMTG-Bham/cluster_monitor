# Development

[← README](../README.md) · [中文](zh/development.md)

Read [DESIGN.md](DESIGN.md) before sending a pull request: how the dashboard is built and the rules it keeps
(read-only, never handles secrets, ssh only when asked, everything optional is a toggle, plugins for anything
code-specific, minimal dependencies).

- A new program to check → a plugin: [plugins/README.md](../plugins/README.md).
- A new scheduler (PBS …) → a `schedulers/base.py:Scheduler` subclass: [How it works](how-it-works.md#schedulers-slurm--sge).
- Every UI string goes into both `I18N.zh` and `I18N.en` in `templates/index.html`; backend messages use `L(zh, en)`.

## Tests

```bash
python -m unittest discover -s tests -t .
```

No ssh and nothing of yours is touched: a fake Slurm cluster (`tests/fakecluster.py`) answers the refresh commands, and
the config and data live in a temporary folder (`HPCDASH_CONFIG` / `HPCDASH_DATA_DIR`). Covered: the whole refresh path
(parallel, parsing, ranking, worst-case axis, waitlog, cache, a failing cluster), the web and 8786 interfaces (gzip / ETag,
folder details, TSV conventions, reports), every built-in plugin on sample job folders run through a real shell, the carbon
formula, SQLite vs files storage, `configedit`, the stdlib-only rule, (with `node`) the page's JavaScript syntax and
that every UI string exists in both languages, and (with Chrome and `websocket-client`) clicks in a real headless
browser: the top filters, the search box and the phone layout. Add a test with each change.

## Icons and screenshots

`python tools/make_icons.py` regenerates the 急 icons in `static/` (needs Pillow and a kaishu font).

`python tools/readme_shots.py` regenerates the README screenshots in `docs/img/` from demo data (needs Chrome and
websocket-client).
