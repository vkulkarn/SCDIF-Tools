# Copyright (c) 2026 Vikram Kulkarni
"""Load, resolve and validate SCDIF profiles.

A profile describes one dialect of the SCDIF interchange format: its record
types, the ordered fields of each, and a *role* per field saying what the value
means (a key, a reference, a date, a code, a file path...). Roles are what let
the rest of the toolkit stop caring about field positions.

A profile is either a BASE (self-contained, e.g. the published standard) or an
OVERLAY that declares `extends` and lists only its differences. Overlays may
add fields, remove fields, change fields in place, and add or drop whole record
types -- vendors both extend the standard and omit parts of it.

    from scdif_profile import load
    profile = load("j10-v4")
    profile = load("profiles/vendor-x.toml")

Loading resolves the inheritance chain and validates the result, so a profile
that merges into something incoherent fails loudly at load time rather than
producing subtly wrong data later.

Why cp1252 is the default charset
---------------------------------
The format's encoding requirement changed between revisions. The older Word
sources say records are "variable length **ASCII**"; the published SAM.gov PDF
says they "should utilize **8-bit character encoding that preserves accented
characters**". That second wording is what a constituent named Núñez or
Sepúlveda needs, and 7-bit ASCII cannot deliver it.

The spec never names an encoding, and SCDIF has no field in which a producer
could declare one, so the choice falls to the profile. `cp1252` is the default
because it is the most defensible reading of "8-bit": a single-byte encoding
covering Western European accented characters, and the one Windows-based CSS
vendors actually emit. It also leaves five bytes undefined, so some corrupted
input raises rather than decoding into silent garbage.

`utf-8` is a supported alternative and the only option that covers a genuinely
multilingual constituency. Its limitations are real, though: it is multi-byte,
so it is arguably not "8-bit" in the sense a 2016 document meant; a receiving
system that assumes single-byte will mojibake the text (though not misframe the
records -- no UTF-8 multi-byte sequence ever contains TAB, CR or LF); and since
nothing is unencodable, `on_unmappable = "error"` becomes inert, moving the risk
from a loud local failure to a quiet remote one. Set it per vendor, knowingly.

Avoid `iso-8859-1`: every byte is valid Latin-1, so corruption is undetectable.
BOM-writing and multi-byte-code-unit encodings are rejected outright.

Pure standard library; requires Python 3.11+ for tomllib.
"""
import codecs
import copy
import os
import sys

# Checked here because every script in the toolkit imports this module, so one
# guard covers all of them -- and because it has to run BEFORE tomllib is
# imported, or the user just gets "No module named 'tomllib'" instead.
if sys.version_info < (3, 11):
    raise SystemExit(
        "The SCDIF toolkit needs Python 3.11 or newer (this is %d.%d).\n"
        "Profiles are TOML, and tomllib joined the standard library in 3.11 -- "
        "which is what lets this toolkit run with no pip install at all."
        % sys.version_info[:2])

import tomllib  # noqa: E402  (must follow the version guard above)

__all__ = ["load", "resolve", "validate", "ProfileError", "ROLES"]

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PROFILE_DIR = HERE          # this module lives in the profiles directory

ROLES = {"literal", "pk", "ref", "staff", "code", "path", "vpath", "date",
         "time", "enum", "flag", "int", "id", "text", "unused"}

# Keys inside [record.XX] that are merge instructions rather than record data.
_OPS = {"add_field", "remove_field", "override_field", "new", "replace", "fields"}

_MAX_DEPTH = 10


class ProfileError(Exception):
    """A profile could not be loaded, merged, or validated."""


# --------------------------------------------------------------------- load
def _read(path):
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError:
        raise ProfileError("no such profile: %s" % path) from None
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError("%s is not valid TOML: %s" % (path, exc)) from None


def _find(name_or_path, search):
    if os.path.sep in name_or_path or name_or_path.endswith(".toml"):
        if os.path.exists(name_or_path):
            return name_or_path
    for d in search:
        cand = os.path.join(d, name_or_path + ".toml")
        if os.path.exists(cand):
            return cand
    raise ProfileError(
        "profile %r not found (looked in %s)" % (name_or_path, ", ".join(search)))


def load(name_or_path, search=None, check=True):
    """Load a profile by name or path, resolve `extends`, and validate it."""
    search = search or [PROFILE_DIR]
    chain, seen, cur = [], set(), name_or_path
    for _ in range(_MAX_DEPTH):
        path = _find(cur, search)
        real = os.path.realpath(path)
        if real in seen:
            raise ProfileError("circular extends involving %s" % path)
        seen.add(real)
        doc = _read(path)
        doc.setdefault("_path", path)
        chain.append(doc)
        parent = doc.get("extends")
        if not parent:
            break
        cur = parent
    else:
        raise ProfileError("extends chain deeper than %d profiles" % _MAX_DEPTH)

    if chain[-1].get("extends"):
        raise ProfileError("extends chain did not terminate in a base profile")

    profile = chain[-1]
    for overlay in reversed(chain[:-1]):
        profile = resolve(profile, overlay)

    if check:
        errors = validate(profile)
        if errors:
            raise ProfileError(
                "profile %r is not coherent after merging:\n  - %s"
                % (profile.get("name", name_or_path), "\n  - ".join(errors)))
    return profile


# -------------------------------------------------------------------- merge
def _field_index(fields, name, where):
    for i, f in enumerate(fields):
        if f["name"] == name:
            return i
    raise ProfileError(
        "%s: no field named %r (has: %s)"
        % (where, name, ", ".join(f["name"] for f in fields)))


def _insert_at(fields, spec, where):
    """Resolve an add_field anchor to an insertion index."""
    anchors = [k for k in ("after", "before", "at") if k in spec]
    if len(anchors) > 1:
        raise ProfileError("%s: add_field %r gives more than one of after/before/at"
                           % (where, spec.get("name")))
    if "after" in spec:
        return _field_index(fields, spec["after"], where) + 1
    if "before" in spec:
        return _field_index(fields, spec["before"], where)
    if "at" in spec:
        pos = spec["at"]                      # 1-based, like the spec's field numbers
        if not 1 <= pos <= len(fields) + 1:
            raise ProfileError("%s: add_field %r at position %d is out of range"
                               % (where, spec.get("name"), pos))
        return pos - 1
    return len(fields)                        # default: append


def _drop_field(record, code, name, optional=False):
    fields = record["fields"]
    for i, f in enumerate(fields):
        if f["name"] == name:
            del fields[i]
            return True
    if optional:
        return False
    raise ProfileError(
        "record %s: cannot remove field %r -- it is not present. Set "
        "optional = true if the field may legitimately be absent already."
        % (code, name))


def resolve(base, overlay):
    """Apply one overlay to a base profile and return the merged result."""
    out = copy.deepcopy(base)
    out.pop("extends", None)

    # Tables that merge rather than replace. Everything else is a scalar the
    # overlay simply overrides. `desc` and `category` matter here: an overlay
    # that documents three added fields must not wipe the base's prose for the
    # other 300 -- which is exactly what a wholesale replace would do.
    MERGED = ("record", "value_table", "serialization", "code_types",
              "desc", "category", "extends", "remove_field", "remove_record", "_path")
    for key, val in overlay.items():
        if key in MERGED:
            continue
        out[key] = val

    for key in ("desc", "category"):
        if key not in overlay:
            continue
        dst = out.setdefault(key, {})
        for outer, inner in overlay[key].items():
            if isinstance(inner, dict) and isinstance(dst.get(outer), dict):
                dst[outer] = {**dst[outer], **inner}
            else:
                dst[outer] = inner
    out["_path"] = overlay.get("_path", base.get("_path"))
    out.setdefault("_lineage", []).append(base.get("name"))

    if "serialization" in overlay:
        out.setdefault("serialization", {}).update(overlay["serialization"])

    if "value_table" in overlay:
        out.setdefault("value_table", {}).update(overlay["value_table"])

    if "code_types" in overlay:
        ct = out.setdefault("code_types", {})
        spec = overlay["code_types"]
        if "values" in spec:
            ct["values"] = list(spec["values"])
        for extra in spec.get("add", []):
            if extra not in ct.setdefault("values", []):
                ct["values"].append(extra)
        for gone in spec.get("remove", []):
            if gone in ct.get("values", []):
                ct["values"].remove(gone)
        if "closed" in spec:
            ct["closed"] = spec["closed"]

    records = out.setdefault("record", {})

    # Whole-record removal, e.g. a vendor that exports no schedule data.
    for spec in overlay.get("remove_record", []):
        code = spec["code"]
        if code in records:
            del records[code]
        elif not spec.get("optional"):
            raise ProfileError("cannot remove record %s -- not in the base profile" % code)

    # Cross-record field removal: one declaration, many records. This is the
    # common vendor case -- "we don't carry Address line 4 anywhere".
    for spec in overlay.get("remove_field", []):
        name = spec["name"]
        targets = spec.get("from", "*")
        if targets == "*":
            codes = [c for c, r in records.items()
                     if any(f["name"] == name for f in r["fields"])]
            if not codes and not spec.get("optional"):
                raise ProfileError(
                    "remove_field %r with from = \"*\" matched no record" % name)
        else:
            codes = list(targets)
        for code in codes:
            if code not in records:
                if spec.get("optional"):
                    continue
                raise ProfileError("remove_field %r: no record %s" % (name, code))
            _drop_field(records[code], code, name, spec.get("optional", False))

    for code, spec in overlay.get("record", {}).items():
        if spec.get("new"):
            if code in records:
                raise ProfileError(
                    "record %s is declared new but already exists in the base" % code)
            rec = {k: v for k, v in spec.items() if k not in _OPS}
            rec["fields"] = copy.deepcopy(spec.get("fields", []))
            records[code] = rec
            continue

        if code not in records:
            raise ProfileError(
                "record %s is not in the base profile; add new = true to define it"
                % code)
        rec = records[code]

        if spec.get("replace"):
            rec["fields"] = copy.deepcopy(spec["fields"])

        for key, val in spec.items():
            if key not in _OPS:
                rec[key] = val

        where = "record %s" % code
        for gone in spec.get("remove_field", []):
            _drop_field(rec, code, gone["name"], gone.get("optional", False))

        for change in spec.get("override_field", []):
            idx = _field_index(rec["fields"], change["name"], where)
            merged = dict(rec["fields"][idx])
            merged.update({k: v for k, v in change.items() if k != "name"})
            # An override may retarget or retype a field; dropping the stale
            # keys of the previous role keeps the result coherent.
            if change.get("role") and change["role"] != rec["fields"][idx].get("role"):
                for stale in ("to", "targets", "discriminator", "values",
                              "value_table", "code_type", "code_type_from", "pattern"):
                    if stale not in change:
                        merged.pop(stale, None)
            rec["fields"][idx] = merged

        for add in spec.get("add_field", []):
            field = {k: v for k, v in add.items()
                     if k not in ("after", "before", "at")}
            idx = _insert_at(rec["fields"], add, where)
            if any(f["name"] == field["name"] for f in rec["fields"]):
                raise ProfileError(
                    "%s already has a field named %r" % (where, field["name"]))
            rec["fields"].insert(idx, field)

    return out


# ----------------------------------------------------------------- validate
# Encodings that would corrupt the first record. A byte-order mark is prepended
# to the file, so field 1 of record 1 stops being a bare 2-byte record type --
# "1A" arrives as "﻿1A" and every downstream check fails confusingly.
_BOM_CODECS = {
    "utf-8-sig", "utf_8_sig", "utf-16", "utf_16", "utf-32", "utf_32",
    "utf-16-le", "utf-16-be", "utf_16_le", "utf_16_be",
    "utf-32-le", "utf-32-be", "utf_32_le", "utf_32_be", "unicode",
}
# Every byte 0x00-0xFF is a valid Latin-1 character, so a corrupted file decodes
# "successfully" into garbage instead of raising. cp1252 leaves five bytes
# undefined and therefore catches some corruption; utf-8 is self-validating.
_UNVALIDATING = {"iso-8859-1", "iso8859-1", "latin-1", "latin_1", "latin1", "8859", "cp819"}


def _check_serialization(profile, errors):
    ser = profile.get("serialization", {})
    charset = ser.get("charset")
    if charset is None:
        return
    if not isinstance(charset, str):
        errors.append("serialization.charset must be a string, got %r" % (charset,))
        return

    key = charset.strip().lower().replace("_", "-")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        errors.append("serialization.charset %r is not a known codec -- check the "
                      "spelling (cp1252, utf-8, iso-8859-15, ...)" % charset)
        return

    if key in _BOM_CODECS or info.name in {"utf-8-sig", "utf-16", "utf-32"}:
        errors.append(
            "serialization.charset %r writes a byte-order mark or uses multi-byte "
            "code units, either of which breaks SCDIF framing: the BOM lands inside "
            "field 1 of the first record, and NUL bytes inside UTF-16/32 destroy the "
            "TAB/CRLF layout. Use 'utf-8' if you need full Unicode." % charset)

    if key in _UNVALIDATING:
        errors.append(
            "serialization.charset %r accepts every possible byte, so corrupted input "
            "decodes into silent garbage rather than raising. Prefer 'cp1252', which "
            "covers the same characters plus the euro sign and leaves five bytes "
            "undefined, or 'utf-8', which is self-validating." % charset)

    on_unmappable = ser.get("on_unmappable")
    if on_unmappable is not None and on_unmappable not in ("error", "replace"):
        errors.append("serialization.on_unmappable must be \"error\" or \"replace\", "
                      "got %r" % (on_unmappable,))

    for key_name in ("delimiter", "newline"):
        val = ser.get(key_name)
        if val is None:
            continue
        try:
            val.encode(charset)
        except UnicodeEncodeError:
            errors.append("serialization.%s %r cannot be encoded as %s"
                          % (key_name, val, charset))


def validate(profile):
    """Return a list of coherence problems; empty means the profile is sound.

    This is the check that makes removal safe. Dropping a field that something
    else points at -- a ref target, a discriminator, a constraint member -- is
    caught here rather than surfacing later as mysterious validator output. It
    also vets the serialization block, so a typo'd codec name or a BOM-writing
    encoding fails at load time instead of at the first write.
    """
    errors = []
    _check_serialization(profile, errors)
    records = profile.get("record", {})
    if not records:
        errors.append("profile defines no records")
        return errors

    pks = set()
    for code, rec in records.items():
        for f in rec.get("fields", []):
            if f.get("role") == "pk":
                pks.add("%s.%s" % (code, f["name"]))

    code_types = set(profile.get("code_types", {}).get("values", []))
    tables = set(profile.get("value_table", {}))

    for code, rec in sorted(records.items()):
        fields = rec.get("fields", [])
        if not fields:
            errors.append("%s: no fields" % code)
            continue
        names = [f.get("name") for f in fields]

        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            errors.append("%s: duplicate field names %s -- roles reference fields "
                          "by name, so they must be unique within a record"
                          % (code, dupes))

        parent = rec.get("parent")
        if parent and parent not in records:
            errors.append("%s: parent %r is not a record (was it removed?)"
                          % (code, parent))

        for f in fields:
            where = "%s.%s" % (code, f.get("name"))
            role = f.get("role")
            if role not in ROLES:
                errors.append("%s: unknown role %r" % (where, role))

            targets = []
            if role == "ref":
                if "to" in f:
                    targets.append(f["to"])
                elif "targets" in f:
                    targets.extend(f["targets"].values())
                    disc = f.get("discriminator")
                    if disc not in names:
                        errors.append("%s: discriminator %r is not a field of %s "
                                      "(was it removed?)" % (where, disc, code))
                else:
                    errors.append("%s: ref declares neither 'to' nor 'targets'" % where)
            for t in targets:
                if t not in pks:
                    errors.append("%s: ref target %r does not name a pk "
                                  "(was the target field or record removed?)"
                                  % (where, t))

            qual = f.get("qualified_by")
            if qual is not None and qual not in names:
                errors.append("%s: qualified_by %r is not a field of %s"
                              % (where, qual, code))

            if role == "code":
                ct = f.get("code_type")
                if ct is not None and ct not in code_types:
                    errors.append("%s: code_type %r is not a declared code type"
                                  % (where, ct))
                cf = f.get("code_type_from")
                if cf is not None and cf not in names:
                    errors.append("%s: code_type_from %r is not a field of %s"
                                  % (where, cf, code))

            vt = f.get("value_table")
            if vt is not None and vt not in tables:
                errors.append("%s: value_table %r is not defined" % (where, vt))

        for con in rec.get("constraint", []):
            kind = con.get("type", "?")
            refs = list(con.get("fields", [])) + list(con.get("when_null", []))
            if "field" in con:
                refs.append(con["field"])
            if "when_field" in con:
                refs.append(con["when_field"])
            for n in refs:
                if n not in names:
                    errors.append("%s constraint %r references field %r, which is "
                                  "not present (was it removed? drop the constraint "
                                  "in the same overlay)" % (code, kind, n))
            need = con.get("requires")
            if need is not None and need not in records:
                errors.append("%s constraint %r requires record %s, which is not "
                              "defined" % (code, kind, need))

    return errors
