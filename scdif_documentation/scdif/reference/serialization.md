<!--
SCDIF Toolkit — Copyright (c) 2026 Vikram Kulkarni
SPDX-License-Identifier: MIT
Licensed under the MIT License. See LICENSE.txt in the project root.
-->

# SCDIF Serialization (Conceptual Note)

This is a **logical-level** description of how SCDIF records are laid out as text,
so you can correctly interpret a raw line if you ever see one. It is **not** a
parsing tutorial and does **not** describe any particular export's file set.

## How records are laid out

- **One record = one line.** Each record is a variable-length line terminated by
  **CRLF** (carriage return + line feed). One record per line.
- **Fields are TAB-separated.** Within a record, fields are delimited by **TAB**
  characters, in the order documented in `record-types.md` (field 1, 2, 3, …).
- **The first field is always the 2-byte Record Type** (`1A`, `3L`, `7H`, …),
  which tells you which record layout applies to the rest of the line.
- **Skip stray lines.** Real exports may contain blank lines or other non-record
  lines (e.g. separator lines) between records. A reader should **skip any line
  whose first field is not a valid 2-byte record type** rather than treating it as
  data.
- **Field count via trailing TABs (with a caveat).** The spec requires records to
  be padded with extra trailing TABs so that every record of a type has the same
  number of fields. **In practice, real exports often trim trailing empty fields**,
  so records of the same type may vary in width. Therefore: do **not** rely on a
  fixed field count — read fields by position, and treat any missing trailing
  fields as NULL / not provided.

## Character encoding

The requirement **changed between revisions of the format**, and reading the
wrong one will corrupt constituent names.

<table>
<thead>
<tr><th>Source</th><th>Wording</th></tr>
</thead>
<tbody>
<tr><td>Older Word revisions</td><td>records are "variable length <strong>ASCII</strong>"</td></tr>
<tr><td>Published SAM.gov PDF</td><td>records "should utilize <strong>8-bit character encoding that preserves accented characters</strong>"</td></tr>
</tbody>
</table>


Follow the second. The move off 7-bit is deliberate: ASCII cannot represent a
constituent named *Núñez*, *Sepúlveda* or *Lindström*, and silently substituting
`?` for those characters is a data-integrity failure, not a display nit.

Three consequences when reading a real export:

- **The encoding is not declared anywhere in the data.** The spec never names one,
  and SCDIF has no field in which a producer could state it. You must establish it
  out of band — from the vendor's conversion documentation, or by inspection.
- **Assume `cp1252` (Windows-1252) unless told otherwise.** It is the most
  defensible reading of "8-bit" — single-byte, Western European accents plus the
  euro sign — and the one Windows-based CSS vendors emit in practice.
- **`UTF-8` is a legitimate alternative** and the only choice that covers a
  multilingual constituency (Vietnamese, Polish, Turkish, Arabic, CJK). It is
  multi-byte, so it arguably isn't "8-bit" in the sense the 2016 document meant,
  and a reader assuming single-byte will mojibake the text. **Record framing
  survives either way** — no UTF-8 multi-byte sequence ever contains TAB, CR or
  LF, so splitting bytes on those delimiters stays correct even under a wrong
  guess. Note also that the 32K record cap is a *byte* cap.

> **Do not assume `ISO-8859-1`.** Every possible byte is a valid Latin-1
> character, so a corrupted file decodes "successfully" into garbage instead of
> raising. `cp1252` leaves five bytes undefined and `UTF-8` is self-validating;
> both surface corruption that Latin-1 hides.

> A file that begins with a **byte-order mark** is malformed for this format:
> the BOM lands inside field 1 of the first record, so its Record Type is no
> longer a bare 2-byte code.

## Reserved characters and how data is escaped

- A field value never contains a raw **TAB** or **CRLF** (the producer guarantees
  this).
- Any CRLF (line break) that was part of the original field data — e.g. inside a
  freeform note — is replaced with a **PIPE (`|`)**. So in Text fields
  (`1D, 2D, 3D, 5D, 6E, 7E, 7M`), a `|` represents an original newline.

## Empty vs. NULL

- An **empty field** (nothing between two TABs) represents **NULL / "not
  provided"**. This is how all the "NULL if…" conditions in the field tables and
  in `relationships.md` are expressed on the wire.

## Size limit

- Fields may be any length, but **no record may exceed 32K**.

## Attachments are external

- Document/attachment fields hold a **relative file path** (e.g.
  `..\documents\formletters\175959.doc`); the actual files travel alongside the
  data with their directory structure (including virtual directories) and correct
  file extensions preserved. See `additional-requirements.md`.

## What this note deliberately omits

- The names of the `.dat` (or other) files in any specific export, and which
  record types appear in which file.
- How records of different types are grouped or ordered across files.
- Any step-by-step "how to split/parse a line" procedure or code.
