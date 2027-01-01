# Product captures

Pictures of CLIO that the docs show. Each is on a page: a test fails when one is not. They are
untouched browser captures of real sessions, and hold no private data, account or transcript. How to
take one is in [the site's README](../../../README.md#refresh-product-captures). Two sets have notes:

## Child tab navigation (2026-10-13)

docs-child-tab.png is an untouched full WorkspacePage browser capture against the test-only HTTP fixture. Ordinary activation opens the child in the workspace tab system; Shift-click and Shift+Enter select the central conversation. No live agent/model run is represented. Source captures, geometry receipts and authoring evidence: D:/Libraries/Videos/clio_recordings/2026-10-13-child-tab-navigation/.

## Credential vault and cross-machine sign-ins

The `vault/` images belong to [Sign-ins and other machines](../../content/docs/docs/credentials.mdx)
and [Choose a model](../../content/docs/docs/connect-a-model.mdx). They are untouched
dark-mode browser captures from an isolated Windows stack (`clio-agent` `a135c068b`,
`gact-tui` `1e729737e` / `356627646`) backed by Windows Credential Manager (`security-file-fallback.png` captured at `gact-tui` `356627646` with keyring disabled), showing the production
Settings panels and Share dialog at 1440 x 900 and 390 x 844. Multi-node Slurm reading
and live GitHub-App forced-renewal fan-out were verified separately on Ares (`gh api user`
before and after rotation).

| File | Viewport | What it shows |
| --- | --- | --- |
| `vault/security-active-share.png` | 1440 x 900 | Settings, Security: Windows Credential Manager active store, Ares Working with Anthropic and GitHub expanded, and Migrate saved credentials. |
| `vault/security-active-share-phone.png` | 390 x 844 | The same Settings, Security view on a phone. |
| `vault/security-file-fallback.png` | 1440 x 900 | Settings, Security when no OS keyring is available: Active store flagged Unencrypted file, the Sign-ins are saved in an unencrypted file warning, and Use an encrypted vault. |
| `vault/providers.png` | 1440 x 900 | Settings, Providers: vault storage badges, On other machines behavior labels, and per-provider sharing switches. |
| `vault/data-sources.png` | 1440 x 900 | Settings, Data sources: signed-in accounts above On other machines. |
| `vault/share-dialog.png` | 1440 x 900 | Share sign-ins with a machine dialog: Ares selected, Anthropic and GitHub checked, neutral Renews through this computer, and Share sign-ins. |
| `vault/share-dialog-phone.png` | 390 x 844 | The same Share dialog sheet on a phone. |
| `vault/share-renew-tooltip.png` | 1440 x 900 | The info tooltip on Renews through this computer explaining how rotating sign-ins renew. |
| `vault/needs-this-computer.png` | 1440 x 900 | Ares Working alongside Cloud Host showing amber Needs this computer after an unreachable GitHub renewal push. |
| `vault/needs-this-computer-phone.png` | 390 x 844 | The same Working and Needs this computer rows on single lines at 390 px. |
| `vault/after-takeback.png` | 1440 x 900 | After Take back: Ares moved to Ended under ended sharing records, and unreachable Cloud Host marked Taking back. |
