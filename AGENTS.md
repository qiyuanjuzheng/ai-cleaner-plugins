# AI Cleaner community plugins

When adding or changing a plugin icon, bundle only the corresponding product’s official logo and confirm that it can be redistributed with the pack. Record the source in `SOURCES.md`. If no authorized official logo is available, omit the logo files so AI Cleaner displays its built-in generic plugin icon.

## Rules-bot tracker

The rules bot ([`_watch/README.md`](_watch/README.md)) keeps one permanent tracker issue in `qiyuanjuzheng/ai-cleaner` titled "[rules-bot] AI Client Rule Changes — Pending Review". Work it by section, and verify every path against source code, official docs, or a real install before shipping it:

- **需要在本仓库修改内置规则** — built-in clients; fix in `clients/<id>/manifest.json` in the main repository, not here.
- **在 `ai-cleaner-plugins` 修改 community pack** — edit `plugins/<id>/manifest.json` here.
- **去 `ai-cleaner-plugins` 追加 extension pack** / **新建 client pack** — new packs here; run `python3 scripts/validate-client-pack.py plugins/` before opening the PR.

Merging is what retires an item: a merged pack that declares the queued package name or cask token removes the item on the next run, without anyone ticking the box. Ticking a box means "declined" and the candidate is not proposed again.
