---
name: solin-translation
description: Translate or review Solin desktop Qt catalogs, check JW terminology, or add an interface locale. Use for TS catalog changes, plural forms and glossary maintenance. Skip changes limited to language switching behavior, media language codes or release notes.
---

# Translate Solin

1. Read the [translation workflow](../../../docs/README.md#translation). Identify the target locale in the [interface registry](../../../src/solin/core/languages.py) and the TS language attribute. For example, `qml_pt.ts` targets `pt_BR` and `qml_fil.ts` is Tagalog. The media language is independent.
2. Read the source message, Qt context, translator comments and callers. Check where the text appears and what action it describes. Look for the same meaning in the [existing catalogs](../../../src/solin/ui/i18n/). Keep established product names, transliterating them only where the script requires it, and use natural phrasing consistent with nearby controls.
3. For meeting and publication terms, look up the English key under the target locale or its language in the [JW glossary](../../../docs/translations/jw_glossary.json). Use an exact regional entry when available. Check the meaning before reusing a language-wide entry. For ambiguous or missing terms, consult the [official terminology guide](https://www.jw.org/en/global-communications/terminology-guide/) in the target language or the corresponding publication on jw.org. Flag unresolved conflicts. Keep glossary edits limited to verified, reusable terms.
4. Translate complete messages. Adapt grammar, capitalization and word order to the sentence and locale. Preserve placeholders, formatting, keyboard mnemonics, URLs and identifiers. Supply every required plural form. `{count}` messages in the web apps have only `one` and `other`, so phrase `other` neutrally in languages with more forms. Avoid assembling sentences from translated fragments.
5. Follow the linked workflow to regenerate and check the catalogs. Inspect the diff for unrelated changes and dropped messages. Review long labels, substitutions and plurals in context. Test observable behavior without hard-coding translated sentences.
