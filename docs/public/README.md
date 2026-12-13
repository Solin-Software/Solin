# Public guide and FAQ

The website publishes one Markdown file per document and Solin locale. Edit
the [guide](guide/en.md) or the [FAQ](faq/en.md) alongside the app change it
describes. When a translation is missing, the site shows the English version
from the same release if available. The site determines which languages it
offers.

Keep the page metadata and use a `#` title, `##` sections, and `###` subsections.
Preserve the IDs in heading comments such as `<!-- #getting-started -->` when
editing or translating a heading. The site and the app use them for links
to individual sections.

Write regular Markdown before the optional styled blocks. See
[Download and Install](guide/en.md#download-and-install) and
[Initial Setup](guide/en.md#initial-setup) for the steps, callout, actions, and
figures syntax. The site fills in `{{linux_requirements}}` and
`{{ui_language_count}}` from its shared compatibility and language data.

Keep screenshots in the document's `assets/` folder. Link to them with a relative
path and share the same file across locales when the screenshot applies.

When a stable Solin release becomes Latest on GitHub, the release workflow
triggers the site build. The site loads the Markdown and images from that
release tag. To request another deploy, run **Publish public documentation**
from `main` in GitHub Actions.
