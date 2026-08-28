<!--
SCDIF Toolkit — Copyright (c) 2026 Vikram Kulkarni
SPDX-License-Identifier: MIT
Licensed under the MIT License. See LICENSE.txt in the project root.
-->

# These are tools I'm developing to help work on SCDIF data

Many years ago I was given a very small sample SCDIF dataset. I'm finally getting around to using that dataset, along with the publicly available documentation, to develop these tools. Since the dataset is small and not mine to distribute, I've written a script that generates arbitrary SCDIF data and a parallel tool that validates it.

The sample did contain inconsistencies when compared with the specification — and working through those turned out to shape the whole toolkit. Real exports differ from the published standard, and they differ from each other. So rather than hard-coding one layout, the record layout now lives in a **profile**, and a vendor's departures from the standard are described in a small overlay file.

## Requirements

**Python 3.11 or newer**, and nothing else — no `pip install`, no virtualenv. The
floor is `tomllib`, the standard library's TOML reader, added in 3.11; that is
what lets the profiles below be TOML with no dependency. Run any script on an
older Python and it will tell you so plainly instead of failing on an import.

## Folder: [profiles](profiles)

The sample SCDIF dataset I received didn't conform to the public SCDIF specifications - see the next section for the spec. I've also come across versions of the SCDIF specifications with minor differences. To account for this, the code supports **profiles**. The SCDIF specification version 4 dated 11/1/2016 is implemented in profile j10-v4.toml. The code assumes it to be the default profiles. You can implement modifications by creating dialect profiles that the code overlays on top of j10-v4.toml.

A profile describes one dialect of SCDIF: its record types, the ordered fields of each, and what every field means. Every field declares a **role** — `pk`, `ref`, `staff`, `code`, `path`, `date`, `enum`, `flag`, `text`… — so rules are expressed as "the field named *Household ID*" rather than "field 18 of 2A". Insert or remove a column and nothing else has to change.

| File | What it is |
|---|---|
| [`j10-v4.toml`](profiles/j10-v4.toml) | The published SAA standard, transcribed from the PDF below. 41 record types, 325 fields. The default. |
| [`example-dialect.toml`](profiles/example-dialect.toml) | A worked example of a vendor dialect. Everything in it is invented — it exists to show every overlay operation in one place. |
| [`scdif_profile.py`](profiles/scdif_profile.py) | Loads and merges profiles. Imported by the other scripts; not run directly. |
| [`check_profile.py`](profiles/check_profile.py) | Verifies a profile against the published PDF, the skill docs, itself, and a real export. |
| [`build_skill.py`](profiles/build_skill.py) | Generates an AI skill's field reference **for your dialect**. |
| [`test_profiles.py`](profiles/test_profiles.py) | Tests for profile inheritance. |

An overlay declares only its differences:

```toml
extends = "j10-v4"
name    = "vendor-x"

[[record.1F.add_field]]        # add, anchored by name
name = "File Name"
after = "Text"
role = "text"

[[remove_field]]               # omit a field everywhere it appears
name = "Address line 4"
from = "*"
```

Removing a field that something else references — a `ref` target, a discriminator, a constraint member — is refused when the profile loads, rather than producing a schema that quietly doesn't hold together.

If you've been handed an export from your own vendor, the intended loop is: validate it against `j10-v4`, paste the TOML snippets the report gives you into an overlay, confirm each one, and re-run until only real defects remain. Then `build_skill.py --profile yours` gives you documentation that matches what you actually received.

## Folder: [SCDIF Documentation](scdif_documentation)

[**J-10+Senate+CSS+Data+Interchange+Format+(SCDIF)+v5.pdf**](scdif_documentation/J-10%2BSenate%2BCSS%2BData%2BInterchange%2BFormat%2B(SCDIF)%2Bv5.pdf) is a publicly available description of SCDIF. You can view the original at this [SAM.gov link](https://sam.gov/workspace/contract/opp/f0421f2e6b984e6da373556b3ef562f0/view). Note that despite the "v5" in the filename, every page of that document is footered **Version 4 11/1/2016** — the v5 is a posting label, not a document version.

[**scdif-explorer.html**](scdif_documentation/scdif-explorer.html) is a tool to explore the data structures in the SCDIF spec. Download the file and open it in a browser.

<img src="https://github.com/vkulkarn/SCDIF-Tools/blob/main/scdif_documentation/images/scdif_explorer_1.png" width=200 title="A screenshot of the initial screen when you launch SCDIF Explorer." alt="A screenshot of the initial screen when you launch SCDIF Explorer.">\
A screenshot of the initial screen when you launch SCDIF Explorer.


<img src="https://github.com/vkulkarn/SCDIF-Tools/blob/main/scdif_documentation/images/scdif_explorer_2.png" width=200 title="A screenshot of the 1A Person Data record details." alt="A screenshot of the 1A Person Data record details.">\
A screenshot of the 1A Person Data record details.

### AI Skills

This is a skill developed with Claude. I provide it in two formats — a skill folder and a single skill markdown file. I've only done cursory testing with other AI systems.

[**scdif**](scdif_documentation/scdif/) is the folder version of the skill.
[**scdif-skill-bundle.md**](scdif_documentation/scdif-skill-bundle.md) and [**scdif-skill-bundle.html**](scdif_documentation/scdif-skill-bundle.html) are a single-file markdown version and an HTML version for easier human reading.

The skill documents the **published standard**. Two of its files are generated from `profiles/j10-v4.toml`, so they cannot drift from it: `reference/record-types.md` (the field reference) and `reference/profile-notes.md` (which dialect the skill describes, and how dialects differ in general).

One thing worth knowing if you're parsing this data: the format's encoding requirement **changed between revisions**. Older revisions call records "variable length ASCII"; the published spec calls for "8-bit character encoding that preserves accented characters" — because a constituent may be named *Núñez* or *Lindström*. The spec never names an encoding and there's no field in which a producer could declare one, so it has to be established out of band. Assume `cp1252` unless told otherwise, and never assume `ISO-8859-1` (every byte is valid Latin-1, so corruption decodes into silent garbage instead of raising). There's more in `reference/serialization.md`.

## Folder: [Synthetic Data](synthetic_data)

See [the README in that folder](synthetic_data/README.md) for the detail. In short:

- [`generate.py`](synthetic_data/generate.py) builds a referentially-valid SCDIF dataset at any scale, for any profile. Names span many traditions and include accented forms; addresses cover 55 states and territories including overseas military mail; dates fall inside a real Congress window.
- [`validate.py`](synthetic_data/validate.py) checks any export against a profile and writes a report describing each finding with file:line evidence, the rule it breaks, and a suggested fix — plus a TOML snippet where the finding is a vendor difference rather than a defect.

[synthetic_data.zip](synthetic_data/synthetic_data.zip) contains a generated dataset if you'd rather not run anything.

```bash
python3 synthetic_data/generate.py 500
python3 synthetic_data/validate.py
python3 synthetic_data/generate.py 500 --profile example-dialect
```

## A caveat

I built this against one small sample and the public specification. It has not been tested against a broad range of real exports, and the profile for any vendor other than the standard is something you'd need to write yourself. If you do, `check_profile.py` and the validator's overlay snippets are there to make that tractable — and I'd be glad to hear how it goes.
