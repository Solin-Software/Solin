# Public guide and FAQ

The website publishes one Markdown file per document and site locale. Edit
the [guide](guide/en.md) or the [FAQ](faq/en.md) alongside the app change it
describes. When a translation is missing, the site shows the English version
from the same release if available. The site determines which languages it
offers.

Keep the page metadata and use a `#` title, `##` sections, and `###` subsections.
Preserve the IDs in heading comments such as `<!-- #getting-started -->` when
editing or translating a heading. The site and the app use them for links
to individual sections.

Use plain text for the page lead and section summaries. Within a subsection,
write Markdown before the optional styled blocks. See the first two sections of
the [English guide](guide/en.md) for actions, callouts and figures, and the
linked folder instructions for numbered steps. The site fills in
`{{linux_requirements}}` from its compatibility data.

Capture the current app with disposable profiles and sample data. Exclude
credentials, invitation links and personal information. Store lossless WebP
screenshots in the document's `assets/` folder and use relative links with
descriptive alt text. Capture the interface in English and reuse the same
screenshots in every locale. Translate the captions and alt text, keeping sample
names consistent with the screenshots.

When a stable Solin release becomes Latest on GitHub, the release workflow
triggers the site build. The site loads the Markdown and images from that
release tag. To request another deploy, run **Publish public documentation**
from `main` in GitHub Actions.
