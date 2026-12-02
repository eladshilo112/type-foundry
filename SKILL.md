---
name: type-foundry
description: Measure Hebrew typography in a web page or PDF, match an open font and build a self-hosted font kit with family-specific licence checks.
---

Use this skill when a user needs Hebrew font identification, evidence-backed font matching, or a distributable Hebrew web and print kit. Use Python 3.10 or later and run commands from the skill folder. See README.md for a complete Hebrew example.

1. Measure the reference from a permitted live page with `python scripts/tf.py probe-web URL --out measurement`, or from a PDF with `inspect-pdf FILE --out measurement`. Use `resolve "Family Name"` to review known licensing information. An unidentified font or a font seen on a website is not permission to redistribute it.
2. Synchronise candidate open fonts with `bank-sync` and compare measured styles using `match-spec measurement/type-spec.json`. For a crop, compare the same words at the same rendered size. Review confidence and inspect the result visually.
3. Adapt `example/workshop.json` to pick roles, real weights and a numeric face. Run `build-kit CONFIG --out DIRECTORY`, then `check-kit DIRECTORY`. The manifest links each family to its licence file and checksum. Legacy kits use an unambiguous family reference from the original type guide.
4. Open the specimen on desktop and phone. Check mixed-direction text, actual font coverage, digits and ₪. Inspect rendering before recommending a family. Rendered similarity and file integrity are separate from legal rights.
5. Run `python scripts/tf.py --help` for measurement, matching, font-library and kit commands. The public edition starts with an empty custom font library. Forge only from an open base with its notices preserved.
