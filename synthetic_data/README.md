<!--
SCDIF Toolkit — Copyright (c) 2026 Vikram Kulkarni
SPDX-License-Identifier: MIT
Licensed under the MIT License. See LICENSE.txt in the project root.
-->

# SCDIF Synthetic Data & Validation Tools

## Requirements

**Python 3.11 or newer**, and nothing else. The floor is `tomllib` — the standard
library's TOML reader, added in 3.11 — which is what lets the profiles be TOML
without a `pip install`. The scripts check the version at startup and say so
plainly rather than failing on an import.

The two scripts:

<table>
<thead>
<tr><th>File</th><th>Purpose</th></tr>
</thead>
<tbody>
<tr><td><a href="generate.py"><code>generate.py</code></a></td><td>Generate a clean, referentially-valid synthetic SCDIF dataset at any scale.</td></tr>
<tr><td><a href="validate.py"><code>validate.py</code></a></td><td>Validate any SCDIF dataset, print a report, and (on issues) write a Claude-ready <code>validation_report.md</code>.</td></tr>
</tbody>
</table>


All three relate to the SCDIF data model documented in the skill at
`../scdif_documentation/scdif/` (start with `SKILL.md`).

---

## Profiles — coping with vendor variation

Vendors ship slightly different SCDIF, and their variants drift over time. The
record layout therefore lives in **TOML profiles** under `../profiles/` rather
than in the scripts:

<table>
<thead>
<tr><th>Profile</th><th>What it describes</th></tr>
</thead>
<tbody>
<tr><td><code>j10-v4</code></td><td><strong>Default.</strong> The published SAA standard, 41 record types.</td></tr>
<tr><td><code>tn-sample-spec</code></td><td>A customized copy of J-10 — adds <code>1G</code>, <code>1H</code>, <code>3G</code> and several fields.</td></tr>
<tr><td><code>tn-sample-export</code></td><td>What the matching sample export actually contains, which differs again.</td></tr>
</tbody>
</table>


Every field declares a **role** — `pk`, `ref`, `staff`, `code`, `path`, `date`,
`enum`, `flag`, `text`, … — so rules are expressed as "the field named
*Household ID*" rather than "field 18 of 2A". Inserting or removing a column
no longer disturbs anything else.

> **Note:** `tn-sample-spec` and `tn-sample-export` describe the private sample dataset this toolkit was originally built against. Because that sample is not the author's to distribute, those two profiles live in a private companion repository and are not part of this public checkout — the test suite and `check_profile.py` skip the gates that need them. Everything else here runs without them.

A vendor profile declares only its differences:

```toml
extends = "j10-v4"
name    = "vendor-x"

[[record.1F.add_field]]              # add, anchored by name
name = "File Name"
after = "Text"
role = "text"

[[remove_field]]                     # omit a field everywhere it appears
name = "Address line 4"
from = "*"
```

Removing a field that something else references — a `ref` target, a
discriminator, a constraint member — is rejected at load time rather than
failing obscurely later. Adding one costs no generator code: `generate.py`
fills any field it does not recognise from that field's role.

---

## `generate.py` — synthetic data generator

Creates a complete SCDIF export: all record types, their satellite records, the
`8A` code table, and real document files — all referentially consistent.

### Usage

```bash
# Interactive: prompts for the number of people
python3 generate.py

# Non-interactive: pass the people count as an argument
python3 generate.py 2000

# Generate a vendor dialect instead of the published standard
python3 generate.py 2000 --profile tn-sample-export

# Pin the date window instead of deriving it from today
python3 generate.py 2000 --through-congress 118
```

It asks (or takes as an argument) **how many people (`1A`) records** to create.
**Minimum is 100.** Everything else scales in the same proportion as the original
500-person specification:

<table>
<thead>
<tr><th>Quantity</th><th>Rule</th><th>At 500 people</th></tr>
</thead>
<tbody>
<tr><td>People (<code>1A</code>)</td><td>your input (min 100)</td><td>500</td></tr>
<tr><td>Communications (<code>2A</code>) per person</td><td>12–18</td><td>~7,500 total</td></tr>
<tr><td>Workflows (<code>3A</code>) per person</td><td>2–5</td><td>~1,750 total</td></tr>
<tr><td>Households (<code>5A</code>)</td><td>people ÷ 10</td><td>50</td></tr>
<tr><td>Doc-library items (<code>6A</code>)</td><td>people ÷ 10</td><td>50</td></tr>
<tr><td>Events (<code>7A</code>)</td><td>people ÷ 10</td><td>50</td></tr>
<tr><td>Recurring series (<code>7H</code>)</td><td>people ÷ 50</td><td>10</td></tr>
</tbody>
</table>


Rough size: **~96 records and ~8 document files per person** (e.g. 2,000 people →
~190k records, ~16k files), generated in a few seconds. The run is **seeded**, so
the same count and profile always produce a **byte-identical** dataset, document
files included. (The seed's output changed when the generator moved to profiles,
so datasets from before that are not reproducible with the current script.)

### Output

Written beside the script (any previous output is cleared first, so changing scale
never leaves stale files):

```
synthetic_data/
├── data/                     # one TAB-delimited, CRLF file per record type
│   ├── out_1a.dat … out_7n.dat
│   └── out_8A.dat
└── documents/                # real files referenced by path in the data
    ├── formletters/          # 6A form-letter library (.docx)
    ├── objects/              # incoming docs & attachments (.pdf/.txt/.docx)
    ├── imail/                # incoming email (.txt)
    ├── indivletters/         # individual outgoing letters (.docx)
    └── fomletter_ima/        # form-letter images/attachments
```

### What it guarantees

- Every record padded to the **active profile's** field count; records end with
  **CRLF**, written in the profile's `charset` (default `cp1252`, which the
  standard requires so accented characters survive). A character the charset
  cannot represent **stops the run** instead of being silently replaced.
- **Referential integrity:** every Person / Communication / Workflow / Household /
  Document / Event / Recurrence ID resolves; every staff `User ID` and every code
  resolves to an `8A` record; `3L` Workflow Type matches its `3A`.
- Document path references all point to files that exist on disk.
- **Dates fall inside a Congress window** — from the start of the 111th
  Congress to the end of the Congress before the current one. A Congress
  convenes 3 January and expires 2 January two years later, so in the 119th
  Congress the window is `2009-01-03` to `2025-01-02`. Birth dates and voter
  registration dates deliberately sit outside it. `--through-congress N` pins
  the window, which matters for reproducibility: otherwise the dates shift
  every two years as a new Congress convenes, even though the RNG is seeded.
- **Sample values span many naming traditions** and include accented forms
  (`José Sepúlveda`, `Björn Lindström`, `Amélie Þórsson`), so roughly half of
  all person records exercise the non-ASCII path. Addresses cover 55 states and
  territories, including overseas military mail (`APO`/`FPO`/`DPO` with `AA`,
  `AE`, `AP` region codes and unit/box lines, which carry no county or
  congressional district).
- Accents are limited to what the profile's charset can hold — cp1252 for the
  published standard — and a **startup guard names any pool value that cannot
  be encoded**, rather than letting the strict writer fail mid-run. Traditions
  whose diacritics fall outside cp1252 appear in romanised form.

### Why cp1252 is the default

The format's requirement changed between revisions. The older Word sources call
records "variable length **ASCII**"; the published SAM.gov PDF calls for "8-bit
character encoding that **preserves accented characters**". The move off 7-bit
is deliberate — ASCII cannot represent a constituent named *Núñez* or
*Sepúlveda*, and substituting `?` is a data-integrity failure rather than a
display nit.

The spec never names an encoding, and SCDIF has no field in which a producer
could declare one, so the choice lives in the profile. `cp1252` is the most
defensible reading of "8-bit": single-byte, Western European accents plus the
euro sign, and what Windows-based CSS vendors actually emit. It also leaves five
bytes undefined, so some corrupted input raises instead of decoding into
garbage.

**`utf-8` is supported**, and is the only option covering a genuinely
multilingual constituency — Vietnamese, Polish, Turkish, Arabic, CJK:

```toml
extends = "j10-v4"
name    = "vendor-x"
[serialization]
charset = "utf-8"
```

Its limitations are worth knowing before you choose it:

<table>
<thead>
<tr><th>Limitation</th><th>Detail</th></tr>
</thead>
<tbody>
<tr><td>Arguably not "8-bit"</td><td>Multi-byte, so it may not be what a 2016 document meant by the phrase.</td></tr>
<tr><td>Receiver may mojibake it</td><td>The format has nowhere to declare the encoding, so a receiver assuming single-byte renders <code>José</code> as <code>JosÃ©</code>. <strong>Framing still survives</strong> — no UTF-8 multi-byte sequence contains TAB, CR or LF, so byte-level splitting stays correct.</td></tr>
<tr><td>32K cap fills faster</td><td>The record limit is a byte limit; non-Latin text consumes more of it.</td></tr>
<tr><td>Disables a safety net</td><td>Nothing is unencodable, so <code>on_unmappable = "error"</code> goes inert — the risk moves from a loud local failure to a quiet remote one.</td></tr>
</tbody>
</table>


Two encodings the loader **rejects outright**: `iso-8859-1` (every byte is
valid, so corruption is undetectable — use `cp1252`, which covers the same
characters), and anything writing a byte-order mark or using multi-byte code
units (`utf-8-sig`, `utf-16`, `utf-32`), because the BOM lands inside field 1 of
the first record and NUL bytes destroy the TAB/CRLF framing. A typo'd codec name
is caught at load time too.
- Some people are intentionally **not** in any household (as requested).
- Document files are copies of one in-memory template per type, whose content is
  literally `Test document <ext>` — reused under many file names.

### Customizing

Distributions and pools live as constants near the top of `generate.py`
(name lists, code pools, workflow types, per-person ranges). Edit and re-run.

**Field layout is not in the script** — it comes from the profile. To add a
column, add it to a profile with a role; the generator will populate it without
any change here. Give the field a `sample = [...]` list if you want realistic
values rather than generated placeholders.

---

## `validate.py` — dataset validator & diagnostic reporter

Checks any SCDIF dataset against the documented format and reports problems —
including the real-world quirks catalogued during skill development.

### Usage

```bash
# Validate the generated synthetic data (default)
python3 validate.py

# Validate any other SCDIF export by pointing at its data folder
python3 validate.py ../sample_scdif_data/data

# Check it against a vendor dialect rather than the published standard
python3 validate.py ../sample_scdif_data/data --profile tn-sample-export

# Write the report somewhere else — required for data you must not modify
python3 validate.py ../sample_scdif_data/data --report-to /tmp/report.md
```

`DATA_DIR` defaults to the `data/` folder beside the script. The matching
`documents/` folder is expected as its sibling (for path-resolution checks).

### Output

1. **Console:** a per-record-type summary (counts, observed vs documented field
   widths) and a result line: `clean` or `N ERROR(s), M WARNING(s)`.
2. **`validation_report.md`** — written next to the data folder **only when issues
   are found** (a stale report is removed when the data is clean). It is structured
   for an AI assistant: each finding includes severity, what/why, the SCDIF rule,
   **file:line evidence**, a suggested fix, and a ready-to-paste prompt for Claude.

**Severities:** **ERROR** breaks a stated rule; **WARNING** is a deviation worth
confirming; **NOTE** is informational, usually a legitimate vendor extension.

**Exit code:** `1` if any ERROR-level issues are found, otherwise `0` (useful in
CI). Warnings and notes do not fail the run.

### Findings carry profile overlays

Where a finding is a *vendor difference* rather than a defect, the report
includes a ready-to-paste TOML snippet. Add it to a profile that
`extends = "j10-v4"` and the toolkit treats that shape as correct from then on,
instead of reporting it every run:

```toml
[[record.2A.add_field]]
name  = "Undocumented 21"
after = "Salutation"
role  = "text"   # confirm
```

This is the intended loop for characterising an unfamiliar export: validate
against `j10-v4`, paste the snippets into an overlay, confirm each one, re-run
until only genuine defects remain.

### What it checks

Every rule comes from the **active profile's field roles**, not from hardcoded
column numbers, so a vendor who inserts or drops a field does not invalidate
unrelated checks.

- **Structure:** stray/blank/non-record lines, wrong record type inside a file,
  non-CRLF line endings, records over the profile's size limit, record types the
  profile does not define.
- **Character encoding:** every file is decoded with the profile's charset.
  Because the encoding is a property of the *whole dataset*, evidence pools
  across all files — if they all decode as UTF-8 and contain valid multi-byte
  sequences, the report says so, since such sequences essentially never occur by
  accident in single-byte text.
- **Field counts:** records wider than the profile (undocumented trailing
  fields) and varying widths (trailing-field trimming).
- **Keys:** duplicate primary keys, including **composite** ones — `1B` is keyed
  on (Person ID, Address ID) and `8A` on (Code Type, Code).
- **Referential integrity:** every `ref` role, including **polymorphic** ones
  (`7C`/`7K` Participant ID resolves to `1A` or `8A` depending on its sibling
  Participant Type), staff `User ID`s, and codes against the right `8A` type.
  References the spec words as *should* rather than *must* are reported as
  warnings.
- **Value formats:** dates are real `YYYYMMDD` values, times are valid
  `HH:MM:SS`, flags hold `Y` or NULL, and enum fields draw from their documented
  set — closed sets fail, open sets are noted, and a value differing only in
  letter case is called out as such rather than treated as unknown.
- **Record constraints:** mutually exclusive field pairs (an attachment names a
  library Document ID *or* a path, never both), sequence numbers required when
  Date and Time are absent, `3L` Workflow Type matching its `3A`, and household
  flags requiring matching `5B` rows.
- **Field-order anomalies:** the `6C` Code Type / Code transposition, detected
  once rather than also being reported as an unknown code type and an
  unresolved code.
- **Code tables:** code types the profile does not declare.
- **Document paths:** unresolved references, **with systematic-pattern
  detection** — e.g. *"removing the `BlobExport` path segment resolves 11 of
  12,"* or a folder-name typo (`formletter_ima` vs on-disk `fomletter_ima`).

### Working through a report with Claude

```bash
python3 validate.py ../some_export/data        # writes ../some_export/validation_report.md
```

Then ask Claude:

> Read `some_export/validation_report.md`, then look at the data and help me fix these issues.

Each finding's **"Ask Claude"** line is a starting prompt for that specific issue.

---

## Typical workflow

```bash
# 1. Generate a dataset
python3 generate.py 1000

# 2. Validate it (synthetic data should be clean)
python3 validate.py

# 3. Validate a real export to surface its issues
python3 validate.py ../sample_scdif_data/data
#    -> writes ../sample_scdif_data/validation_report.md if problems are found
```

> Note: running `validate.py` against a dataset writes its report **next to that
> dataset's `data/` folder**. Avoid pointing it at a read-only/reference dataset you
> must not modify, or move the report afterward.
