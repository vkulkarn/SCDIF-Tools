#!/usr/bin/env python3
# SCDIF Toolkit — Copyright (c) 2026 Vikram Kulkarni
# SPDX-License-Identifier: MIT
# Licensed under the MIT License. See LICENSE.txt in the project root.
"""
SCDIF dataset validator.

Reads a folder of SCDIF .dat files, checks them against a PROFILE, prints a
summary, and -- if it finds problems -- writes `validation_report.md` next to
the data folder describing each issue with its location, the rule it breaks,
evidence, and a suggested fix, so you can hand it to Claude.

Every rule here is derived from the profile's field ROLES rather than from
hardcoded column numbers, so a vendor who inserts or drops a field does not
invalidate unrelated checks. Where the data deviates from the profile, the
report includes a ready-to-paste TOML overlay snippet.

Usage:
    python3 validate.py [DATA_DIR] [--profile NAME] [--report-to PATH]

DATA_DIR defaults to the `data/` folder beside this script.
    python3 synthetic_data/validate.py ../sample_scdif_data/data -p j10-v4

--report-to writes the report somewhere other than beside the data, which
matters for datasets you must not modify.

Exit code is 1 if any ERROR-level issues are found, else 0.

Requires Python 3.11 or newer (for the standard library's tomllib); no other dependencies.
"""
import os, re, sys, glob, difflib, datetime, collections

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "profiles"))
from scdif_profile import load as load_profile, ProfileError

# ----------------------------------------------------------- findings
class Finding:
    def __init__(s, sev, fid, title, detail, rule, examples, count, fix, ask, snippet=None):
        s.sev=sev; s.fid=fid; s.title=title; s.detail=detail; s.rule=rule
        s.examples=examples; s.count=count; s.fix=fix; s.ask=ask; s.snippet=snippet
findings=[]
def report(sev, fid, title, detail, rule, examples, count, fix, ask, snippet=None):
    findings.append(Finding(sev,fid,title,detail,rule,examples,count,fix,ask,snippet))

def fname(code):
    return "out_%s.dat" % (code if code == '8A' else code.lower())

# ----------------------------------------------------------- profile index
class Index:
    """Everything the checks need, derived once from the profile's roles.

    This replaces the six index-keyed constant tables the validator used to
    carry. Because each entry is found by role rather than written down by
    column number, moving a field in a profile moves every rule with it.
    """
    def __init__(self, profile):
        self.profile = profile
        self.records = profile["record"]
        self.ser = profile.get("serialization", {})
        self.charset = self.ser.get("charset", "cp1252")
        self.max_record = self.ser.get("max_record", 32768)
        self.code_types = set(profile.get("code_types", {}).get("values", []))

        self.width = {}          # code -> documented field count
        self.pos = {}            # code -> {field name: index}
        self.field = {}          # code -> [field dicts]
        self.pk = {}             # code -> (idx, name, qualifier idx or None)
        self.refs = []           # (code, idx, name, target_code, target_field, qual_idx, nullable, severity)
        self.polyrefs = []       # (code, idx, name, disc_idx, {disc value: target})
        self.staff = []          # (code, idx, name)
        self.codes = []          # (code, idx, name, fixed_type, type_from_idx)
        self.paths = []          # (code, idx, name)
        self.dates = []; self.times = []; self.flags = []; self.enums = []

        for code, rec in self.records.items():
            fields = rec["fields"]
            self.field[code] = fields
            self.width[code] = len(fields)
            self.pos[code] = {f["name"]: i for i, f in enumerate(fields)}
            for i, f in enumerate(fields):
                name, role = f["name"], f.get("role")
                qual = self.pos[code].get(f.get("qualified_by")) if f.get("qualified_by") else None
                if role == "pk":
                    self.pk[code] = (i, name, qual)
                elif role == "ref":
                    if "targets" in f:
                        disc = self.pos[code].get(f.get("discriminator"))
                        self.polyrefs.append((code, i, name, disc, f["targets"]))
                    else:
                        tcode, tfield = f["to"].split(".", 1)
                        self.refs.append((code, i, name, tcode, tfield, qual,
                                          f.get("nullable", False),
                                          f.get("severity", "error")))
                elif role == "staff":
                    self.staff.append((code, i, name))
                elif role == "code":
                    self.codes.append((code, i, name, f.get("code_type"),
                                       self.pos[code].get(f.get("code_type_from"))))
                elif role == "path":
                    self.paths.append((code, i, name))
                elif role == "date":
                    self.dates.append((code, i, name))
                elif role == "time":
                    self.times.append((code, i, name))
                elif role == "flag":
                    self.flags.append((code, i, name))
                elif role == "enum":
                    self.enums.append((code, i, name, f.get("values") or [],
                                       f.get("closed", False)))

    def key_values(self, recs, code):
        """The set of primary-key values for a record type, composite-aware."""
        if code not in self.pk:
            return set()
        i, _, qual = self.pk[code]
        out = set()
        for _, f in recs.get(code, []):
            if len(f) > i and f[i] != '':
                if qual is not None:
                    out.add((f[qual] if len(f) > qual else '', f[i]))
                else:
                    out.add(f[i])
        return out


# ----------------------------------------------------------- load
def code_from_file(fn):
    m = re.match(r'out_(.+)\.dat$', os.path.basename(fn))
    return m.group(1).upper() if m else None

def load(data_dir, idx):
    recs = collections.defaultdict(list)
    widths = collections.defaultdict(collections.Counter)
    strays = collections.defaultdict(list)
    crlf_issue=[]; oversize=[]; unknown=[]; decoded={}
    files = sorted(glob.glob(os.path.join(data_dir, 'out_*.dat')))
    for fp in files:
        code = code_from_file(fp)
        data = open(fp, 'rb').read()
        decoded[os.path.basename(fp)] = data
        if re.search(rb'(?<!\r)\n', data):
            crlf_issue.append(os.path.basename(fp))
        if code not in idx.width:
            unknown.append(os.path.basename(fp)); continue
        parts = data.split(b'\r\n')
        for i, seg in enumerate(parts):
            if seg == b'':
                if i != len(parts) - 1: strays[code].append((i+1, '(blank line)'))
                continue
            if len(seg) > idx.max_record: oversize.append((os.path.basename(fp), i+1, len(seg)))
            try:
                text = seg.decode(idx.charset)
            except UnicodeDecodeError:
                text = seg.decode('latin-1')      # keep going; the charset check reports it
            fields = text.split('\t')
            if fields[0] != code:
                strays[code].append((i+1, text[:80] if fields[0] not in idx.width
                                     else '[%s row inside %s file] %s' % (fields[0], code, text[:60])))
                continue
            recs[code].append((i+1, fields))
            widths[code][len(fields)] += 1
    return recs, widths, strays, crlf_issue, oversize, unknown, files, decoded


# ----------------------------------------------------------- checks
def looks_path(v): return v.startswith('..') or '\\' in v or '/' in v
def resolve(data_dir, p): return os.path.normpath(os.path.join(data_dir, p.replace('\\','/')))

def check_charset(decoded, idx):
    """The charset is a property of the WHOLE dataset, so evidence pools across
    every file. One file that disagrees with the rest is a malformed export, not
    a second setting."""
    declared = idx.charset
    high = {fn: sum(1 for b in raw if b > 127) for fn, raw in decoded.items()}
    total_high = sum(high.values())
    if total_high == 0:
        return   # pure 7-bit: valid under every candidate, so nothing to conclude

    fails_declared, ok_utf8, has_multibyte = [], [], []
    for fn, raw in decoded.items():
        if not high[fn]:
            continue
        try:
            raw.decode(declared)
        except UnicodeDecodeError:
            fails_declared.append(fn)
        try:
            raw.decode('utf-8')
            ok_utf8.append(fn)
            if re.search(rb'[\xc2-\xf4][\x80-\xbf]', raw):
                has_multibyte.append(fn)
        except UnicodeDecodeError:
            pass

    if fails_declared:
        report('ERROR', 'charset-decode', 'Data does not decode as the declared charset',
               '%d file(s) contain byte sequences that are not valid %s. The declared encoding is '
               'either wrong for this export, or the data is corrupt.' % (len(fails_declared), declared),
               'The format requires 8-bit encoding that preserves accented characters. SCDIF has no '
               'field in which the producer can declare which one, so it must be established out of band.',
               [(fn, 0, '%d bytes above 0x7F, not valid %s' % (high[fn], declared)) for fn in fails_declared[:6]],
               len(fails_declared),
               'Confirm the encoding with the vendor. If it is UTF-8, set it in a profile overlay.',
               'What character encoding is this export actually in?',
               snippet='[serialization]\ncharset = "utf-8"   # confirm with the vendor first')
        return

    single_byte = declared.lower().replace('_','-') not in ('utf-8', 'utf8')
    if single_byte and has_multibyte and len(ok_utf8) == len([f for f in high if high[f]]):
        report('WARNING', 'charset-likely-utf8', 'Data looks like UTF-8, not %s' % declared,
               'Every file with non-ASCII bytes decodes cleanly as UTF-8, and %d of them contain valid '
               'multi-byte sequences. Such sequences essentially never arise by accident in single-byte '
               'text, so this export is very likely UTF-8 even though the profile declares %s. Reading it '
               'as %s would silently mangle accented names rather than failing.'
               % (len(has_multibyte), declared, declared),
               'The encoding applies to the whole dataset and is not declared anywhere in the data.',
               [(fn, 0, '%d bytes above 0x7F, valid UTF-8 multi-byte' % high[fn]) for fn in has_multibyte[:6]],
               len(has_multibyte),
               'Confirm with the vendor, then set the charset in an overlay profile.',
               'Is this export UTF-8 rather than %s?' % declared,
               snippet='[serialization]\ncharset = "utf-8"')


def check_formats(recs, idx, swapped_rows):
    """Roles make date/time/flag/enum checkable; the old validator could not do
    any of this because it had no per-field type information."""
    bad_dates=[]; bad_times=[]
    for code, i, name in idx.dates:
        for ln, f in recs.get(code, []):
            v = f[i] if len(f) > i else ''
            if v and not (re.fullmatch(r'\d{8}', v) and _valid_date(v)):
                bad_dates.append((fname(code), ln, '%s.%s = %r' % (code, name, v)))
    for code, i, name in idx.times:
        for ln, f in recs.get(code, []):
            v = f[i] if len(f) > i else ''
            if v and not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d:[0-5]\d', v):
                bad_times.append((fname(code), ln, '%s.%s = %r' % (code, name, v)))
    if bad_dates:
        report('ERROR', 'date-format', 'Dates not in YYYYMMDD format',
               '%d date field(s) are not a valid YYYYMMDD value.' % len(bad_dates),
               'All date values are provided in YYYYMMDD format.',
               bad_dates[:8], len(bad_dates),
               'Reformat the offending values, or confirm the field is not really a date.',
               'Why are these date fields malformed?')
    if bad_times:
        report('ERROR', 'time-format', 'Times not in HH:MM:SS format',
               '%d time field(s) are not a valid 24-hour HH:MM:SS value.' % len(bad_times),
               'All time values are provided in HH:MM:SS, 24-hour.',
               bad_times[:8], len(bad_times),
               'Reformat the offending values.', 'Why are these time fields malformed?')

    for code, i, name in idx.flags:
        vals = collections.Counter(f[i] for ln, f in recs.get(code, []) if len(f) > i and f[i] not in ('', 'Y'))
        if vals:
            report('WARNING', 'flag-%s-%d' % (code, i), '%s.%s uses values other than "Y"' % (code, name),
                   'Flag fields hold "Y" or NULL. This one also holds: %s.'
                   % ', '.join('%r (x%d)' % (v, n) for v, n in vals.most_common(5)),
                   'A flag field is "Y" when the condition holds, and NULL otherwise.',
                   [(fname(code), ln, '%s = %r' % (name, f[i]))
                    for ln, f in recs.get(code, []) if len(f) > i and f[i] not in ('', 'Y')][:5],
                   sum(vals.values()),
                   'Map the extra values onto Y/NULL, or treat the field as an enum for this vendor.',
                   'What do the non-Y values in %s.%s mean?' % (code, name))

    for code, i, name, values, closed in idx.enums:
        if not values:
            continue
        # 8A's Code Type has a dedicated finding that carries a better snippet;
        # reporting it here too would just say the same thing twice.
        if (code, name) == ('8A', 'Code Type'):
            continue
        rows = [(ln, f) for ln, f in recs.get(code, [])
                if len(f) > i and f[i] != '' and (code, ln) not in swapped_rows]
        seen = collections.Counter(f[i] for ln, f in rows)
        folded = {v.casefold(): v for v in values}
        # A value that matches apart from case is a casing deviation, not an
        # unknown value -- worth saying, not worth failing a run over.
        miscased = {v: n for v, n in seen.items()
                    if v not in values and v.casefold() in folded}
        extra = {v: n for v, n in seen.items()
                 if v not in values and v.casefold() not in folded}
        if miscased:
            report('NOTE', 'enumcase-%s-%d' % (code, i),
                   '%s.%s differs only in letter case' % (code, name),
                   'Value(s) match a documented one apart from case: %s.'
                   % ', '.join('%r vs %r (x%d)' % (v, folded[v.casefold()], n)
                               for v, n in sorted(miscased.items())),
                   'Documented value sets are written in a fixed case.',
                   [(fname(code), ln, '%s = %r' % (name, f[i]))
                    for ln, f in rows if f[i] in miscased][:5],
                   sum(miscased.values()),
                   'Compare these values case-insensitively on import.',
                   'Is the casing of %s.%s significant for this vendor?' % (code, name))
        if not extra:
            continue
        sev = 'ERROR' if closed else 'NOTE'
        snip = None
        if not closed:
            snip = ('[[record.%s.override_field]]\nname = "%s"\nvalues = [%s]'
                    % (code, name, ", ".join('"%s"' % v for v in list(values) + sorted(extra))))
        report(sev, 'enum-%s-%d' % (code, i),
               '%s.%s carries %s values' % (code, name, 'undocumented' if closed else 'additional'),
               '%d value(s) not in the profile\'s list: %s.'
               % (len(extra), ', '.join('%r (x%d)' % (v, n) for v, n in sorted(extra.items(), key=lambda kv: -kv[1])[:8])),
               ('This value set is closed — only the documented values are valid.' if closed else
                'This value set is open: the vendor may add values but must document them.'),
               [(fname(code), ln, '%s = %r' % (name, f[i]))
                for ln, f in recs.get(code, []) if len(f) > i and f[i] in extra][:5],
               sum(extra.values()),
               ('Correct the values, or confirm the set is extensible for this vendor.' if closed else
                'Record the vendor\'s values in an overlay so they stop being reported.'),
               'What do these %s.%s values mean?' % (code, name),
               snippet=snip)


def _valid_date(v):
    try:
        datetime.date(int(v[:4]), int(v[4:6]), int(v[6:8])); return True
    except ValueError:
        return False


def check_constraints(recs, idx):
    for code, rec in idx.records.items():
        rows = recs.get(code, [])
        if not rows:
            continue
        pos = idx.pos[code]
        for con in rec.get("constraint", []):
            kind = con.get("type")
            if kind == "xor":
                a, b = [pos[n] for n in con["fields"]]
                both = [(ln, f) for ln, f in rows
                        if len(f) > max(a, b) and f[a] != '' and f[b] != '']
                if both:
                    report('WARNING', 'xor-%s' % code,
                           '%s populates %s and %s together' % (code, *con["fields"]),
                           '%d record(s) fill both fields, but exactly one should be populated.' % len(both),
                           'An attachment names either a library Document ID or a path, never both.',
                           [(fname(code), ln, '%s=%r  %s=%r' % (con["fields"][0], f[a], con["fields"][1], f[b]))
                            for ln, f in both[:5]], len(both),
                           'Decide which side is authoritative and clear the other.',
                           'Which of the two %s fields should win when both are set?' % code)
            elif kind == "required_if_null":
                s = pos[con["field"]]
                deps = [pos[n] for n in con["when_null"]]
                miss = [(ln, f) for ln, f in rows
                        if len(f) > max([s] + deps)
                        and f[s] == '' and all(f[d] == '' for d in deps)]
                if miss:
                    report('WARNING', 'reqnull-%s' % code,
                           '%s rows have neither %s nor %s' % (code, con["field"], '/'.join(con["when_null"])),
                           '%d record(s) leave the sequence number empty while Date and Time are also '
                           'empty, so the rows cannot be ordered.' % len(miss),
                           'A sequence number is required when Date and Time are NULL.',
                           [(fname(code), ln, 'all of %s empty' % ', '.join([con["field"]] + con["when_null"]))
                            for ln, f in miss[:5]], len(miss),
                           'Populate the sequence number, or the date/time pair.',
                           'How should these %s rows be ordered?' % code)
            elif kind == "equals_parent":
                pcode, pfield = con["parent_field"].split(".", 1)
                if pcode not in idx.pk or pcode not in recs:
                    continue
                pk_i = idx.pk[pcode][0]
                pf_i = idx.pos[pcode][pfield]
                parent_val = {f[pk_i]: f[pf_i] for _, f in recs[pcode]
                              if len(f) > max(pk_i, pf_i)}
                # the child's link to that parent
                link = next((i for c, i, n, tc, tf, q, nul, sev in idx.refs
                             if c == code and tc == pcode), None)
                if link is None:
                    continue
                own = pos[con["field"]]
                bad = [(ln, f) for ln, f in rows
                       if len(f) > max(own, link) and f[link] in parent_val
                       and f[own] != '' and f[own] != parent_val[f[link]]]
                if bad:
                    report('ERROR', 'eqparent-%s' % code,
                           '%s.%s does not match its %s' % (code, con["field"], pcode),
                           '%d record(s) carry a %s that differs from the one on the %s they belong to.'
                           % (len(bad), con["field"], pcode),
                           'The child\'s %s must equal the %s recorded on its %s.'
                           % (con["field"], pfield, pcode),
                           [(fname(code), ln, '%s=%r but %s has %r'
                             % (con["field"], f[own], pcode, parent_val[f[link]])) for ln, f in bad[:5]],
                           len(bad),
                           'Correct the child rows, or confirm which side is authoritative.',
                           'Which %s is right when %s and %s disagree?' % (con["field"], code, pcode))
            elif kind == "requires_related":
                w = pos[con["when_field"]]
                m = pos[con["matching"]]
                other = con["requires"]
                if other not in idx.records:
                    continue
                o_pos = idx.pos[other].get(con["matching"])
                if o_pos is None:
                    continue
                have = {f[o_pos] for _, f in recs.get(other, []) if len(f) > o_pos}
                bad = [(ln, f) for ln, f in rows
                       if len(f) > max(w, m) and f[w] == con["when_value"] and f[m] not in have]
                if bad:
                    report('ERROR', 'requires-%s-%s' % (code, other),
                           '%s says %s=%s but no %s record exists'
                           % (code, con["when_field"], con["when_value"], other),
                           '%d record(s) claim a household mailing but no %s row defines its members.'
                           % (len(bad), other),
                           'When %s is "%s" there must also be %s records.'
                           % (con["when_field"], con["when_value"], other),
                           [(fname(code), ln, '%s=%r with no %s' % (con["matching"], f[m], other))
                            for ln, f in bad[:5]], len(bad),
                           'Supply the missing %s rows, or clear the flag.' % other,
                           'Why is %s flagged without matching %s rows?' % (code, other))


# ----------------------------------------------------------- main
def parse_args():
    argv = sys.argv[1:]
    prof, report_to = "j10-v4", None
    for flag, setter in (("--profile", "prof"), ("-p", "prof"), ("--report-to", "report_to")):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 >= len(argv):
                sys.exit("%s needs a value" % flag)
            if setter == "prof": prof = argv[i+1]
            else: report_to = argv[i+1]
            del argv[i:i+2]
    data_dir = argv[0] if argv else os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
    return os.path.abspath(data_dir), prof, report_to


def main():
    data_dir, prof_name, report_to = parse_args()
    if not os.path.isdir(data_dir):
        sys.exit("Data folder not found: %s" % data_dir)
    try:
        profile = load_profile(prof_name)
    except ProfileError as exc:
        sys.exit("Could not load profile %r:\n  %s" % (prof_name, exc))
    idx = Index(profile)
    root = os.path.dirname(data_dir)

    recs, widths, strays, crlf_issue, oversize, unknown, files, decoded = load(data_dir, idx)
    total = sum(len(v) for v in recs.values())

    # ---- console: dataset summary ----
    print("=" * 64)
    print("SCDIF VALIDATION  ·  %s" % data_dir)
    print("profile: %s (%s) · charset %s" % (profile.get("name"), profile.get("spec_version"), idx.charset))
    print("=" * 64)
    print("files: %d   records: %d" % (len(files), total))
    print("\n %-4s %8s  %-9s %s" % ("type", "count", "fields", "(profile)"))
    for code in sorted(recs):
        ws = widths[code]; lo, hi = min(ws), max(ws)
        rng = "%d" % lo if lo == hi else "%d-%d" % (lo, hi)
        print(" %-4s %8d  %-9s %d" % (code, len(recs[code]), rng, idx.width[code]))

    # ---- structural ----
    if unknown:
        snip = "\n\n".join('[record.%s]\nnew = true\n# fields = [ ... ]   # describe the %s layout'
                           % (code_from_file(f), code_from_file(f)) for f in unknown[:3])
        report('WARNING', 'unknown-files', 'Record types not in this profile',
               'These files do not map to a record type the %s profile defines.' % profile.get("name"),
               'Record Type is a 2-byte code; file names are out_<code>.dat.',
               [(f, 0, f) for f in unknown], len(unknown),
               'If these are legitimate vendor tables, declare them in an overlay profile.',
               'Are these expected record types for this vendor?', snippet=snip)
    if crlf_issue:
        report('WARNING', 'crlf', 'Lines not terminated with CRLF',
               'One or more files contain LF line endings without a preceding CR.',
               'Each record must end with carriage-return line-feed (CRLF).',
               [(f, 0, f) for f in crlf_issue], len(crlf_issue),
               'Normalize line endings to CRLF (\\r\\n).',
               'Which files have wrong line endings and is it safe to normalize them?')
    if oversize:
        report('ERROR', 'oversize', 'Records exceed the %dK limit' % (idx.max_record // 1024),
               'Records longer than %d bytes were found.' % idx.max_record,
               'No record may be longer than %d bytes.' % idx.max_record,
               [(f, ln, '%d bytes' % b) for f, ln, b in oversize[:6]], len(oversize),
               'Investigate the oversized records; likely an unescaped delimiter merged rows.',
               'Why are these records oversized?')
    stray_ex = []; stray_n = 0
    for code, lst in strays.items():
        stray_n += len(lst)
        for ln, t in lst[:3]: stray_ex.append((fname(code), ln, t))
    if stray_n:
        report('ERROR', 'stray-lines', 'Stray / non-record lines',
               "Lines that are blank or whose first field is not the file's record type. A reader "
               "expecting one record per line will misparse these.",
               'Every line is one record terminated by CRLF; the first field is the 2-byte Record Type.',
               stray_ex[:8], stray_n,
               'Remove blank/separator lines; investigate any rows of the wrong record type.',
               'Which lines are stray and can they be removed?')

    check_charset(decoded, idx)

    # ---- field counts, with a paste-able overlay for extras ----
    for code in sorted(recs):
        ws = widths[code]; lo, hi = min(ws), max(ws); doc = idx.width[code]
        if hi > doc:
            last = idx.field[code][-1]["name"]
            snip = "\n".join(
                '[[record.%s.add_field]]\nname  = "Undocumented %d"\nafter = "%s"\nrole  = "text"   # confirm\n'
                % (code, n, last if n == doc + 1 else "Undocumented %d" % (n - 1))
                for n in range(doc + 1, hi + 1))
            report('WARNING', 'extra-fields-%s' % code, '%s has more fields than the profile' % code,
                   '%s records carry %d fields but %s documents %d. The extra trailing field(s) are '
                   'undocumented here.' % (code, hi, profile.get("name"), doc),
                   'Each record type has a fixed field list, defined by the active profile.',
                   [(fname(code), ln, "%d fields (profile %d) | tail: %r" % (len(f), doc, f[doc:]))
                    for ln, f in recs[code] if len(f) > doc][:5],
                   sum(1 for _, f in recs[code] if len(f) > doc),
                   'Identify what the extra field holds and declare it in an overlay profile.',
                   'What does the extra trailing field in %s contain?' % code, snippet=snip)
        elif lo != hi:
            report('WARNING', 'varwidth-%s' % code, '%s records vary in field count' % code,
                   '%s records range from %d to %d fields (profile %d) — trailing empty fields appear '
                   'to be trimmed rather than padded.' % (code, lo, hi, doc),
                   'Records should be padded with trailing TABs to a uniform field count.',
                   [(fname(code), ln, "%d fields" % len(f)) for ln, f in recs[code] if len(f) != doc][:5],
                   sum(1 for _, f in recs[code] if len(f) != doc),
                   'Read fields by name via the profile and treat missing trailing fields as NULL.',
                   'Is the trailing-field trimming in %s a problem for your importer?' % code)

    # ---- duplicate keys (composite-aware) ----
    for code, (i, name, qual) in sorted(idx.pk.items()):
        seen = collections.Counter()
        for _, f in recs.get(code, []):
            if len(f) > i and f[i] != '':
                seen[(f[qual], f[i]) if qual is not None and len(f) > qual else f[i]] += 1
        dups = {k: v for k, v in seen.items() if v > 1}
        if dups:
            keyname = name if qual is None else "%s + %s" % (idx.field[code][qual]["name"], name)
            ex = [(fname(code), ln, "%s = %s" % (keyname, f[i])) for ln, f in recs[code]
                  if len(f) > i and ((f[qual], f[i]) if qual is not None and len(f) > qual else f[i]) in dups]
            report('ERROR', 'dup-%s' % code, 'Duplicate %s in %s' % (keyname, code),
                   '%d key value(s) appear on more than one %s record, but %s must be unique.'
                   % (len(dups), code, keyname),
                   '%s is the unique identifier for %s.' % (keyname, code),
                   ex[:8], sum(dups.values()),
                   'De-duplicate or re-key the affected records; check which row is authoritative.',
                   'Which %s row is correct for the duplicated %s?' % (code, keyname))

    swapped_rows = set()   # (code, lineno) whose swappable pair is transposed
    # ---- referential integrity, straight off the roles ----
    keyset = {c: idx.key_values(recs, c) for c in idx.pk}
    staffset = {f[idx.pos['8A']['Code']] for _, f in recs.get('8A', [])
                if len(f) > idx.pos['8A']['Code'] and f[idx.pos['8A']['Code Type']] == 'STAFF'} \
               if '8A' in idx.pos else set()
    a8types = collections.defaultdict(set)
    if '8A' in idx.pos:
        ct, cv = idx.pos['8A']['Code Type'], idx.pos['8A']['Code']
        for _, f in recs.get('8A', []):
            if len(f) > max(ct, cv): a8types[f[ct]].add(f[cv])

    for code, i, name, tcode, tfield, qual, nullable, severity in idx.refs:
        if not recs.get(code) or tcode not in keyset or not recs.get(tcode):
            continue
        pset = keyset[tcode]
        orphans = []
        for ln, f in recs[code]:
            if len(f) <= i or f[i] == '':
                continue
            probe = (f[qual], f[i]) if qual is not None and len(f) > qual else f[i]
            if probe not in pset:
                orphans.append((ln, f[i]))
        if orphans:
            report('ERROR' if severity == 'error' else 'WARNING',
                   'fk-%s-%d-%s' % (code, i, tcode),
                   '%s.%s references a missing %s' % (code, name, tcode),
                   '%d %s record(s) reference a %s that does not exist.' % (len(orphans), code, tcode),
                   "A child record's %s must match an existing %s record.%s"
                   % (name, tcode, '' if severity == 'error' else ' (The spec says "should" here, not "must".)'),
                   [(fname(code), ln, "%s = %s  (no %s record)" % (name, v, tcode)) for ln, v in orphans[:6]],
                   len(orphans),
                   'Either the referenced %s rows are missing from the export, or the IDs use a '
                   'different key space.' % tcode,
                   'Why do these %s references not resolve to a %s record?' % (name, tcode))

    # ---- polymorphic references (7C / 7K Participant ID) ----
    for code, i, name, disc, targets in idx.polyrefs:
        if not recs.get(code) or disc is None:
            continue
        orphans = []
        for ln, f in recs[code]:
            if len(f) <= max(i, disc) or f[i] == '':
                continue
            target = targets.get(f[disc])
            if target is None:
                continue
            tcode, tfield = target.split(".", 1)
            pool = staffset if (tcode == '8A') else keyset.get(tcode, set())
            if f[i] not in pool:
                orphans.append((ln, f[disc], f[i], tcode))
        if orphans:
            report('ERROR', 'polyfk-%s' % code, '%s.%s does not resolve' % (code, name),
                   '%d record(s) carry a %s that does not exist in the table its %s selects.'
                   % (len(orphans), name, idx.field[code][disc]["name"]),
                   '%s is polymorphic: %s.' % (name, ', '.join('%s → %s' % (k, v) for k, v in targets.items())),
                   [(fname(code), ln, '%s=%s %s=%s (no %s)' % (idx.field[code][disc]["name"], d, name, v, t))
                    for ln, d, v, t in orphans[:6]], len(orphans),
                   'Check the discriminator is right, or add the missing target rows.',
                   'Why do these %s.%s values not resolve?' % (code, name))

    # ---- staff user IDs ----
    staff_orphans = []
    for code, i, name in idx.staff:
        for ln, f in recs.get(code, []):
            if len(f) > i and f[i] != '' and f[i] not in staffset:
                staff_orphans.append((fname(code), ln, "%s.%s = %s" % (code, name, f[i])))
    if staff_orphans:
        report('ERROR', 'fk-staff', 'Staff User IDs missing from 8A',
               '%d User ID reference(s) have no matching 8A STAFF record.' % len(staff_orphans),
               'Every staff User ID must have an 8A record with Code Type = STAFF.',
               staff_orphans[:8], len(staff_orphans),
               'Add the missing 8A STAFF rows, or correct the User IDs.',
               'Which staff are referenced but undefined in 8A?')

    # ---- swappable column pairs (6C Code Type / Code) ----
    # Runs before the enum and code checks: a transposed row would otherwise be
    # reported three times over (swapped columns, unknown code type, unresolved
    # code) when it is really one defect.
    for code, rec in idx.records.items():
        for con in rec.get("constraint", []):
            if con.get("type") != "swappable" or not recs.get(code):
                continue
            a, b = [idx.pos[code][n] for n in con["fields"]]
            known = set(a8types.keys()) | idx.code_types
            swapped = [(ln, f) for ln, f in recs[code]
                       if len(f) > max(a, b) and f[a] not in known and f[b] in known]
            swapped_rows.update((code, ln) for ln, _ in swapped)
            if swapped:
                report('WARNING', 'swap-%s' % code,
                       '%s %s and %s columns look swapped' % (code, *con["fields"]),
                       '%d record(s) hold a non-Code-Type value where %s belongs, while %s *is* a known '
                       'Code Type — the columns appear reversed.'
                       % (len(swapped), con["fields"][0], con["fields"][1]),
                       '%s documented order: %s then %s.' % (code, *con["fields"]),
                       [(fname(code), ln, "%s=%s  %s=%s" % (con["fields"][0], f[a], con["fields"][1], f[b]))
                        for ln, f in swapped[:6]], len(swapped),
                       'Detect which column holds a known Code Type rather than trusting position.',
                       "Are %s's columns reversed, and should I swap them?" % code)

    # ---- codes -> 8A ----
    code_orphans = []
    for code, i, name, fixed, type_from in idx.codes:
        for ln, f in recs.get(code, []):
            if len(f) <= i or f[i] == '' or (code, ln) in swapped_rows:
                continue   # a transposed row is one defect, reported once, by the swap check
            ctype = fixed if fixed else (f[type_from] if type_from is not None and len(f) > type_from else '')
            pool = a8types.get(ctype, set())
            if not pool and not fixed:
                pool = set().union(*a8types.values()) if a8types else set()
            if f[i] not in pool:
                code_orphans.append((fname(code), ln, "%s.%s = %s (type %s)" % (code, name, f[i], ctype or '?')))
    if code_orphans:
        report('ERROR', 'fk-codes', 'Codes missing from 8A',
               '%d code reference(s) are not defined in the 8A code table.' % len(code_orphans),
               'Every code must have a matching 8A record of the appropriate Code Type.',
               code_orphans[:8], len(code_orphans),
               'Add the missing 8A rows, or correct the codes.',
               'Which codes are used but undefined in 8A?')

    # ---- undocumented 8A code types ----
    undoc = sorted(set(a8types) - idx.code_types)
    if undoc:
        ctp = idx.pos.get('8A', {}).get('Code Type')
        report('WARNING', 'code-types', 'Undocumented 8A code types',
               'The 8A code table uses code type(s) the profile does not declare: %s.' % ', '.join(undoc),
               'Code Type values are a documented set for the published standard.',
               [("out_8A.dat", ln, "Code Type = %s" % f[ctp]) for ln, f in recs.get('8A', [])
                if ctp is not None and len(f) > ctp and f[ctp] in undoc][:6],
               sum(1 for _, f in recs.get('8A', []) if ctp is not None and len(f) > ctp and f[ctp] in undoc),
               "Declare the vendor's extra code types in an overlay profile.",
               'What does the %s code type mean and how should I handle it?' % undoc[0],
               snippet='[code_types]\nadd = [%s]' % ", ".join('"%s"' % u for u in undoc))

    check_formats(recs, idx, swapped_rows)
    check_constraints(recs, idx)

    # ---- document paths ----
    unresolved = []; checked = 0
    for code, i, name in idx.paths:
        for ln, f in recs.get(code, []):
            if len(f) > i and f[i] != '' and looks_path(f[i]):
                checked += 1
                if not os.path.exists(resolve(data_dir, f[i])):
                    unresolved.append((fname(code), ln, f[i]))
    if unresolved:
        seg_fix = collections.Counter(); seg_example = {}
        rename_sugg = collections.Counter()
        docs_dir = os.path.join(root, 'documents')
        actual_subs = os.listdir(docs_dir) if os.path.isdir(docs_dir) else []
        for _, _, p in unresolved:
            segs = p.replace('\\', '/').split('/')
            for j, s in enumerate(segs):
                if s in ('..', 'documents') or s == '':
                    continue
                cand = '/'.join(segs[:j] + segs[j+1:])
                if os.path.exists(resolve(data_dir, cand)):
                    seg_fix[s] += 1; seg_example.setdefault(s, (p, cand))
            if 'documents' in segs:
                k = segs.index('documents')
                if k + 1 < len(segs):
                    cm = difflib.get_close_matches(segs[k+1], actual_subs, n=1, cutoff=0.7)
                    if cm and cm[0] != segs[k+1]: rename_sugg[(segs[k+1], cm[0])] += 1
        fix_lines = []
        for seg, cnt in seg_fix.most_common(3):
            ex = seg_example[seg]
            fix_lines.append('Removing the `%s` path segment resolves %d of them (e.g. `%s` → `%s`).'
                             % (seg, cnt, ex[0], ex[1]))
        for (bad, good), cnt in rename_sugg.most_common(3):
            fix_lines.append('Folder name `%s` in paths likely should be `%s` (on-disk folder); affects %d.'
                             % (bad, good, cnt))
        report('ERROR', 'paths', 'Document paths do not resolve',
               ('%d of %d document path reference(s) do not resolve to a file on disk.' % (len(unresolved), checked))
               + ('  These look systematic (a repeated, fixable pattern):\n  - ' + '\n  - '.join(fix_lines)
                  if fix_lines else ''),
               'Document/attachment path fields must point to a file delivered alongside the data.',
               unresolved[:8], len(unresolved),
               (fix_lines[0] if fix_lines else 'Locate the files or correct the path roots.'),
               'These document paths are broken in a repeatable way — can you confirm the fix and apply it?')

    # ---- console: findings ----
    errs = [f for f in findings if f.sev == 'ERROR']
    warns = [f for f in findings if f.sev == 'WARNING']
    notes = [f for f in findings if f.sev == 'NOTE']
    print("\n" + "-" * 64)
    if not findings:
        print("RESULT: clean — no issues found.")
        rp = report_to or os.path.join(root, 'validation_report.md')
        if not report_to and os.path.exists(rp):
            os.remove(rp)
        return 0
    print("RESULT: %d ERROR(s), %d WARNING(s), %d NOTE(s)" % (len(errs), len(warns), len(notes)))
    for f in findings:
        print("  [%-7s] %s  (x%d)" % (f.sev, f.title, f.count))
    md = write_md(root, data_dir, recs, total, findings, profile, report_to)
    print("\nWrote report: %s" % md)
    print("Hand it to Claude:  'Read %s, then look at the data and help me fix these issues.'"
          % os.path.relpath(md))
    return 1 if errs else 0


def write_md(root, data_dir, recs, total, findings, profile, report_to=None):
    path = report_to or os.path.join(root,'validation_report.md')
    errs=[f for f in findings if f.sev=='ERROR']; warns=[f for f in findings if f.sev=='WARNING']
    notes=[f for f in findings if f.sev=='NOTE']
    L=[]
    L.append("# SCDIF Data Validation Report\n")
    L.append("> Generated %s by `validate.py`. This report is written for an AI assistant "
             "(e.g. Claude) to read alongside the data so it can help diagnose and fix the issues below.\n"
             % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    L.append("**Dataset:** `%s`  \n**Profile:** `%s` (%s), charset `%s`  \n**Records:** %d across %d record "
             "types  \n**Result:** %d error(s), %d warning(s), %d note(s)\n"
             % (data_dir, profile.get("name"), profile.get("spec_version"),
                profile.get("serialization", {}).get("charset", "?"),
                total, len(recs), len(errs), len(warns), len(notes)))
    L.append("## How to use this report\n")
    L.append("Each finding lists **where** it occurs (file and line numbers), the **SCDIF rule** it relates to, "
             "**evidence** (sample offending rows), and a **suggested fix**. To work through them: open the cited "
             "`.dat` files at the given lines, confirm the issue, and apply the suggested correction — many are "
             "systematic and fixable in one pass.\n")
    L.append("Severities: **ERROR** breaks a stated rule and fails the run; **WARNING** is a deviation worth "
             "confirming; **NOTE** is informational — usually a vendor extension that is legitimate once "
             "declared.\n")
    L.append("Findings that represent a *vendor difference* rather than a defect carry a **profile overlay** "
             "snippet. Paste it into a profile that `extends = \"%s\"`, and the toolkit will treat that shape as "
             "correct from then on instead of reporting it every run. Field layouts come from the active profile "
             "(`profiles/%s.toml`).\n" % (profile.get("name"), profile.get("name")))
    def esc(x): return str(x).replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
    L.append("## Findings summary\n")
    L.append("<table>")
    L.append("<thead><tr><th>#</th><th>Severity</th><th>Issue</th><th>Count</th></tr></thead>")
    L.append("<tbody>")
    for i,f in enumerate(findings,1):
        L.append("<tr><td>%d</td><td>%s</td><td>%s</td><td>%d</td></tr>" % (i,f.sev,esc(f.title),f.count))
    L.append("</tbody>")
    L.append("</table>\n")
    for i,f in enumerate(findings,1):
        L.append("## %d. [%s] %s\n" % (i,f.sev,f.title))
        L.append("**What:** %s\n" % f.detail)
        L.append("**Rule:** %s\n" % f.rule)
        L.append("**Occurrences:** %d\n" % f.count)
        if f.examples:
            L.append("**Evidence:**\n")
            L.append("```")
            for fn,ln,txt in f.examples:
                L.append(("%s:%d  %s" % (fn,ln,txt)) if ln else ("%s  %s" % (fn,txt)))
            L.append("```\n")
        L.append("**Suggested fix:** %s\n" % f.fix)
        if f.snippet:
            L.append("**Profile overlay — paste into an overlay to accept this as the vendor's shape:**\n")
            L.append("```toml")
            L.append(f.snippet)
            L.append("```\n")
        L.append("**Ask Claude:** \"%s\"\n" % f.ask)
        L.append("---\n")
    open(path,'w',encoding='utf-8').write("\n".join(L))
    return path

if __name__=='__main__':
    sys.exit(main())
