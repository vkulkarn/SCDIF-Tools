#!/usr/bin/env python3
# Copyright (c) 2026 Vikram Kulkarni
"""Verify an SCDIF profile against the sources it was transcribed from.

Four independent gates:

  1  PDF        field counts and names match the published standard
  2  SKILL      names agree with reference/record-types.md, modulo a declared
                allowlist of legitimate differences
  3  SELF       internal consistency: refs resolve, names unique, roles known
  4  SAMPLE     a real export parses under the profile except for known
                deviations

Gates 1 and 4 are skipped (not failed) when their source is absent, so the
script still works in the public repo where the sample export is not shipped.

Usage:
    python3 profiles/check_profile.py [profiles/j10-v4.toml] [--gates 1,2,3,4]
    python3 profiles/check_profile.py --report-to /tmp/profile-check.txt

Exit code is 1 if any gate fails, else 0.

Requires Python 3.11 or newer (for the standard library's tomllib); no other dependencies.
"""
import glob
import os
import re
import subprocess
import sys
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from scdif_profile import ProfileError, load, validate  # noqa: E402

DEFAULT_PROFILE = os.path.join(ROOT, "profiles/j10-v4.toml")
SKILL_MD = os.path.join(ROOT, "scdif_documentation/scdif/reference/record-types.md")
SAMPLE_DIR = os.path.join(ROOT, "sample_scdif_data/data")
def _find_spec_pdf():
    """Locate the PUBLISHED standard, in order of how specific the answer is.

    The glob is deliberately narrow. This repo may also contain a customized
    copy of J-10 under a different name, and checking the profile against the
    wrong document would report a page of confident nonsense -- so match only
    the SAM.gov filename, and skip the gate rather than guess.
    """
    if os.environ.get("SCDIF_SPEC_PDF"):
        return os.environ["SCDIF_SPEC_PDF"]
    local = sorted(glob.glob(os.path.join(ROOT, "scdif_documentation", "J-10+*.pdf")))
    if local:
        return local[0]                       # a checkout that ships the PDF
    return os.path.expanduser(                # the author's private layout
        "~/Projects/public_scdif_documentation/scdif_documentation/"
        "J-10+Senate+CSS+Data+Interchange+Format+(SCDIF)+v5.pdf")

# Override with --pdf or SCDIF_SPEC_PDF. The gate skips rather than fails when
# the PDF cannot be found, so a fresh checkout still runs the other three.
PUBLIC_PDF = _find_spec_pdf()

# The normative record tables live on pages 1-26. Pages 27-28 carry a DECOY 1A
# table under "Sample documentation for addition of a custom field" that omits
# Organization Name, renumbers everything after it and appends Gender -- at the
# same 16-field count, so an unanchored parse verifies against the wrong table.
PDF_FIRST_PAGE, PDF_LAST_PAGE = 1, 26

# Gate 2 no longer needs an allowlist: record-types.md is GENERATED from the
# profile by tools/build_skill.py, so any difference means the file is stale
# rather than that the two sources legitimately disagree. That is a stronger
# check than the old "these differences are expected" list, which had to be
# maintained by hand and would rot.

# Gate 4: rows in the real sample export that are WIDER than the published
# standard. Every one is a dialect extension -- the same set carried by the
# tn-sample-spec overlay -- not a profile bug.
SAMPLE_KNOWN = {
    "1F": "dialect extension: trailing File Name field",
    "2A": "dialect extension: undocumented 21st field (Subject)",
    "2C": "dialect extension: trailing File Name field",
    "3E": "dialect extension: trailing Role field",
    "3F": "dialect extension: trailing File Name field",
    "6B": "dialect extension: trailing Field Label field",
}
SAMPLE_KNOWN_CODE_TYPES = {"WORK_CAT"}
# Record types the sample export carries that the published standard does not.
# They belong to the tn-sample-spec dialect, so seeing them under j10-v4 is
# expected rather than a profile bug.
SAMPLE_DIALECT_RECORDS = {"1G", "1H", "3G"}


class Report:
    def __init__(self):
        self.lines = []
        self.failed = set()
        self.skipped = set()

    def head(self, text):
        self.lines.append("")
        self.lines.append(text)
        self.lines.append("-" * len(text))

    def ok(self, text):
        self.lines.append("  ok    %s" % text)

    def bad(self, gate, text):
        self.failed.add(gate)
        self.lines.append("  FAIL  %s" % text)

    def note(self, text):
        self.lines.append("        %s" % text)

    def skip(self, gate, text):
        self.skipped.add(gate)
        self.lines.append("  skip  %s" % text)


def norm(s):
    """Normalise for comparison only -- never for storage.

    Collapses typographic quotes and runs of whitespace so that a curly
    apostrophe in the PDF matches a straight one in the TOML.
    """
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


def loose(s):
    """Aggressive normalisation for gate 2 only.

    The profile stores names verbatim from the PDF while the skill docs were
    written with tidied casing and punctuation ("Person Phone or email Type"
    vs "...or Email Type", "(Not used)" vs "Not used"). Those differences are
    intentional, so gate 2 compares on letters and digits alone.
    """
    # Strip punctuation first, then collapse whitespace -- doing it the other
    # way leaves a double space where a comma was ("Email , or" vs "Email, or").
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", norm(s).lower())).strip()


# --------------------------------------------------------------- load profile
def load_profile(path):
    """Resolve the profile (following `extends`) without validating.

    Validation is deliberately deferred so that coherence problems surface as
    gate 3 findings alongside everything else, rather than as a traceback.
    """
    return load(path, check=False)


def records(profile):
    return profile.get("record", {})


# ------------------------------------------------------------------- gate 1
def parse_pdf(path):
    """Extract {record: [field names]} from the published standard."""
    out = subprocess.run(
        ["pdftotext", "-layout", "-f", str(PDF_FIRST_PAGE),
         "-l", str(PDF_LAST_PAGE), path, "-"],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError("pdftotext failed: %s" % out.stderr.strip())

    recs, cur = {}, None
    # Column geometry of the current table. Field names wrap onto continuation
    # lines, and so do descriptions -- the only reliable way to tell them apart
    # is the column the text starts in. A continuation belongs to the NAME only
    # if it falls inside [name_col, desc_col).
    #
    # Take the geometry from the "Field / Field Name / Comments" header rather
    # than from each row: pdftotext reconstructs columns from a proportional
    # font, so a row whose description opens with a curly quote can sit one
    # character right of its neighbours, which is enough to drag the first
    # letter of a description into the name.
    name_col = desc_col = None
    wrapping = False

    for line in out.stdout.splitlines():
        stripped = line.strip()

        m = re.match(r"^([0-9][A-Z]) Record\b", stripped)
        if m:
            # "3L Record -- ... Workflow Type Code = CASE" are illustrative
            # sample tables at the end, not record definitions.
            cur = None if re.search(r"Workflow Type", stripped) else m.group(1)
            if cur:
                recs.setdefault(cur, [])
            wrapping = False
            continue
        if not cur:
            continue

        # Table header -- fixes the column geometry for everything that follows,
        # and reappears after every page break.
        hdr = re.match(r"^(\s*)Field(\s+)Field Name(\s+)Comments", line)
        if hdr:
            name_col = len(hdr.group(1)) + len("Field") + len(hdr.group(2))
            desc_col = name_col + len("Field Name") + len(hdr.group(3))
            wrapping = False
            continue

        # A blank line ends any wrapped name -- without this, the centred
        # category heading that follows a table ("Household Data") gets
        # absorbed into the last field name.
        if not stripped:
            wrapping = False
            continue

        # A numbered row: "  1       Record Type      "1A" - indicates ..."
        row = re.match(r"^\s{0,3}(\d{1,2})\s{2,}(\S.*?)(?:\s{2,}|$)", line)
        if row and int(row.group(1)) == len(recs[cur]) + 1:
            recs[cur].append(row.group(2).strip())
            wrapping = True
            continue

        # Continuation: keep only what lies in the field-name column.
        if wrapping and recs[cur] and name_col is not None:
            if line[:name_col].strip():          # spilled left of the name column
                wrapping = False
                continue
            frag = line[name_col:desc_col].strip()
            if frag:
                recs[cur][-1] += " " + frag
            else:
                wrapping = False                 # description-only continuation
    return recs


def gate_pdf(profile, rep):
    if not os.path.exists(PUBLIC_PDF):
        rep.skip(1, "public PDF not found at %s" % PUBLIC_PDF)
        return
    try:
        pdf = parse_pdf(PUBLIC_PDF)
    except (RuntimeError, FileNotFoundError) as exc:
        rep.skip(1, "could not extract PDF (%s)" % exc)
        return

    prof = records(profile)
    missing = sorted(set(pdf) - set(prof))
    extra = sorted(set(prof) - set(pdf))
    if missing:
        rep.bad(1, "records in the PDF but not the profile: %s" % ", ".join(missing))
    if extra:
        rep.bad(1, "records in the profile but not the PDF: %s" % ", ".join(extra))

    bad = 0
    for code in sorted(set(pdf) & set(prof)):
        want = [norm(n) for n in pdf[code]]
        # The spec's verbatim text lives in `name` normally, but in `label`
        # where the name had to be suffixed for uniqueness (7I "Not used") or
        # cleaned for display ("Status*"). Accept a match on either.
        got = [{norm(f["name"]), norm(f.get("label", f["name"]))}
               for f in prof[code]["fields"]]
        if len(want) == len(got) and all(w in g for w, g in zip(want, got)):
            continue
        bad += 1
        if len(want) != len(got):
            rep.bad(1, "%s field count: PDF %d, profile %d" % (code, len(want), len(got)))
        else:
            rep.bad(1, "%s field names differ" % code)
        for i in range(max(len(want), len(got))):
            w = want[i] if i < len(want) else "(absent)"
            g = " | ".join(sorted(got[i])) if i < len(got) else "(absent)"
            if i >= len(got) or i >= len(want) or w not in got[i]:
                rep.note("f%-3d PDF=%-38r profile=%s" % (i + 1, w, g))
    if not bad and not missing and not extra:
        rep.ok("all %d records match the published standard" % len(pdf))


# ------------------------------------------------------------------- gate 2
def parse_skill(path):
    """Extract {record: [field names]} from record-types.md HTML tables."""
    text = open(path, encoding="utf-8").read()
    recs, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^###\s+([0-9][A-Z])\s+—", line)
        if m:
            cur = m.group(1)
            recs.setdefault(cur, [])
            continue
        if not cur:
            continue
        # <tr><td>3</td><td>Person Code Type</td><td>...</td></tr>
        cells = re.findall(r"<td>(.*?)</td>", line, flags=re.S)
        if len(cells) >= 2 and re.fullmatch(r"\d+|—", cells[0].strip()):
            name = re.sub(r"<[^>]+>", "", cells[1])
            name = (name.replace("&amp;", "&").replace("&lt;", "<")
                        .replace("&gt;", ">").replace("`", "").strip())
            recs[cur].append(name)
    return recs


def gate_skill(profile, rep):
    """record-types.md must be in sync with the profile it is generated from."""
    if not os.path.exists(SKILL_MD):
        rep.skip(2, "record-types.md not found")
        return
    skill = parse_skill(SKILL_MD)
    prof = records(profile)

    only_skill = sorted(set(skill) - set(prof))
    only_prof = sorted(set(prof) - set(skill))
    if only_skill:
        rep.bad(2, "record-types.md documents records the profile does not define: %s "
                   "-- regenerate with tools/build_skill.py" % ", ".join(only_skill))
    if only_prof:
        rep.bad(2, "the profile defines records record-types.md is missing: %s "
                   "-- regenerate with tools/build_skill.py" % ", ".join(only_prof))

    bad = 0
    for code in sorted(set(skill) & set(prof)):
        want = [loose(f.get("label", f["name"])) for f in prof[code]["fields"]]
        got = [loose(n) for n in skill[code]]
        if want != got:
            bad += 1
            rep.bad(2, "%s: record-types.md is out of sync with the profile "
                       "(%d fields vs %d)" % (code, len(got), len(want)))
            for k in range(max(len(want), len(got))):
                w = want[k] if k < len(want) else "(absent)"
                g = got[k] if k < len(got) else "(absent)"
                if w != g:
                    rep.note("f%-3d profile=%-32r skill=%r" % (k + 1, w, g))
    if not bad and not only_skill and not only_prof:
        rep.ok("record-types.md is in sync with the profile (%d records)" % len(prof))


# ------------------------------------------------------------------- gate 3
def gate_self(profile, rep):
    """Delegate to scdif_profile.validate() -- the same coherence check that
    runs at load time, so a profile can never pass this gate yet fail to load
    (or vice versa)."""
    errors = validate(profile)
    for e in errors:
        rep.bad(3, e)
    if not errors:
        prof = records(profile)
        pks = sum(1 for r in prof.values()
                  for f in r["fields"] if f.get("role") == "pk")
        rep.ok("%d records internally consistent (%d pks, %d value tables)"
               % (len(prof), pks, len(profile.get("value_table", {}))))



# ------------------------------------------------------------------- gate 4
def gate_sample(profile, rep):
    if profile.get("illustrative"):
        rep.skip(4, "illustrative profile; it describes no real export")
        return
    if not os.path.isdir(SAMPLE_DIR):
        rep.skip(4, "sample export not present (expected in the private repo only)")
        return
    prof = records(profile)
    surprises = 0

    for fn in sorted(os.listdir(SAMPLE_DIR)):
        m = re.fullmatch(r"out_([0-9][a-zA-Z])\.dat", fn)
        if not m:
            continue
        code = m.group(1).upper()
        raw = open(os.path.join(SAMPLE_DIR, fn), "rb").read()
        if not raw.strip():
            continue
        rows = [r for r in raw.split(b"\r\n") if r.strip()]
        if not rows:
            rows = [r for r in raw.split(b"\n") if r.strip()]
        widths = {r.count(b"\t") + 1 for r in rows}

        if code not in prof:
            if code not in SAMPLE_DIALECT_RECORDS:
                surprises += 1
                rep.bad(4, "%s: present in the sample but not in the profile" % code)
            else:
                rep.note("%s: dialect extension, absent from the base profile (expected)"
                         % code)
            continue

        want = len(prof[code]["fields"])
        # Rows NARROWER than the profile are trailing-field trimming, a
        # well-known real-world quirk that says nothing about the schema.
        # Only rows WIDER than the profile indicate a field the profile
        # does not know about.
        over = sorted(w for w in widths if w > want)
        under = sorted(w for w in widths if w < want)
        if over:
            if code in SAMPLE_KNOWN:
                rep.note("%s: width %s vs profile %d -- known, %s"
                         % (code, over, want, SAMPLE_KNOWN[code]))
            else:
                surprises += 1
                rep.bad(4, "%s: sample has %s fields, profile defines %d"
                        % (code, over, want))
        if under:
            rep.note("%s: width %s below profile %d -- trailing fields trimmed"
                     % (code, under, want))

    # 8A code types
    p8 = os.path.join(SAMPLE_DIR, "out_8a.dat")
    if os.path.exists(p8):
        declared = set(profile.get("code_types", {}).get("values", []))
        seen = set()
        text8 = open(p8, encoding="cp1252", errors="replace").read()
        for line in text8.splitlines():
            parts = line.split("\t")
            if len(parts) > 1 and parts[1]:
                seen.add(parts[1])
        undeclared = seen - declared
        if undeclared - SAMPLE_KNOWN_CODE_TYPES:
            surprises += 1
            rep.bad(4, "8A: undeclared code types %s"
                    % ", ".join(sorted(undeclared - SAMPLE_KNOWN_CODE_TYPES)))
        elif undeclared:
            rep.note("8A: undeclared code types %s -- known vendor extension"
                     % ", ".join(sorted(undeclared)))

    if not surprises:
        rep.ok("sample export shows only the known deviations")


# ---------------------------------------------------------------------- main
def main():
    argv = sys.argv[1:]
    report_to = None
    if "--report-to" in argv:
        i = argv.index("--report-to")
        report_to = argv[i + 1]
        del argv[i:i + 2]
    global PUBLIC_PDF
    if "--pdf" in argv:
        i = argv.index("--pdf"); PUBLIC_PDF = argv[i + 1]; del argv[i:i + 2]
    gates = {1, 2, 3, 4}
    if "--gates" in argv:
        i = argv.index("--gates")
        gates = {int(g) for g in argv[i + 1].split(",")}
        del argv[i:i + 2]
    path = argv[0] if argv else DEFAULT_PROFILE

    try:
        profile = load_profile(path)
    except ProfileError as exc:
        print("profile: %s\n\nFAILED to load:\n  %s" % (path, exc))
        return 1

    rep = Report()
    lineage = profile.get("_lineage") or []
    rep.lines.append("profile: %s  (%s, %s)%s"
                     % (os.path.relpath(path, ROOT), profile.get("name"),
                        profile.get("spec_version"),
                        "  extends " + " <- ".join(lineage) if lineage else ""))

    # Gates 1 and 2 compare against the published standard, so they only apply
    # to the base profile. An overlay is SUPPOSED to differ from the PDF -- that
    # is the entire point of it.
    base_only = not lineage
    if 1 in gates:
        rep.head("gate 1 - published PDF")
        if base_only:
            gate_pdf(profile, rep)
        else:
            rep.skip(1, "overlay profile; the published standard is checked "
                        "against its base")
    if 2 in gates:
        rep.head("gate 2 - skill reference docs")
        if base_only:
            gate_skill(profile, rep)
        else:
            rep.skip(2, "overlay profile; skill docs are checked against the base")
    if 3 in gates:
        rep.head("gate 3 - internal consistency")
        gate_self(profile, rep)
    if 4 in gates:
        rep.head("gate 4 - real sample export")
        gate_sample(profile, rep)

    rep.lines.append("")
    if rep.failed:
        rep.lines.append("RESULT: FAILED gate(s) %s"
                         % ", ".join(str(g) for g in sorted(rep.failed)))
    else:
        extra = (" (skipped %s)" % ", ".join(str(g) for g in sorted(rep.skipped))
                 if rep.skipped else "")
        rep.lines.append("RESULT: all gates passed%s" % extra)

    text = "\n".join(rep.lines)
    print(text)
    if report_to:
        with open(report_to, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
