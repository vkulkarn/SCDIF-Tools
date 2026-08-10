#!/usr/bin/env python3
# Copyright (c) 2026 Vikram Kulkarni
"""Tests for profile inheritance: adding, removing and overriding fields.

Run:  python3 profiles/test_profiles.py

Requires Python 3.11 or newer (for the standard library's tomllib); no other dependencies.
"""
import copy
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "profiles"))

from scdif_profile import ProfileError, load, resolve, validate  # noqa: E402


def names(profile, code):
    return [f["name"] for f in profile["record"][code]["fields"]]


class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = load("j10-v4")

    def base_copy(self):
        return copy.deepcopy(self.base)

    # ------------------------------------------------------------- baseline
    def test_base_loads_and_validates(self):
        self.assertEqual(self.base["name"], "j10-v4")
        self.assertEqual(len(self.base["record"]), 41)
        self.assertEqual(validate(self.base), [])

    def test_base_carries_its_source_url(self):
        self.assertTrue(self.base["source_url"].startswith("https://sam.gov/"))

    # --------------------------------------------------------------- adding
    def test_add_field_after_anchor(self):
        merged = resolve(self.base_copy(), {
            "name": "vendor-add",
            "record": {"1F": {"add_field": [
                {"name": "File Name", "after": "Text", "role": "text"}]}},
        })
        self.assertEqual(names(merged, "1F")[-1], "File Name")
        self.assertEqual(len(names(merged, "1F")), 8)
        self.assertEqual(validate(merged), [])

    def test_add_field_rejects_duplicate_name(self):
        with self.assertRaisesRegex(ProfileError, "already has a field"):
            resolve(self.base_copy(), {"record": {"1F": {"add_field": [
                {"name": "Text", "after": "User ID", "role": "text"}]}}})

    def test_add_field_rejects_unknown_anchor(self):
        with self.assertRaisesRegex(ProfileError, "no field named"):
            resolve(self.base_copy(), {"record": {"1F": {"add_field": [
                {"name": "X", "after": "Nope", "role": "text"}]}}})

    # ------------------------------------------------------------- removing
    def test_remove_address_line_4_everywhere(self):
        """The motivating case: a vendor that never carries Address line 4."""
        before = {c: names(self.base, c) for c in ("1B", "7A", "7I")}
        for code in before:
            self.assertIn("Address line 4", before[code])

        merged = resolve(self.base_copy(), {
            "name": "vendor-no-addr4",
            "remove_field": [{"name": "Address line 4", "from": "*"}],
        })

        for code, was in before.items():
            now = names(merged, code)
            self.assertNotIn("Address line 4", now)
            self.assertEqual(len(now), len(was) - 1)
            # the surrounding order is untouched
            self.assertEqual(now, [n for n in was if n != "Address line 4"])
        self.assertEqual(validate(merged), [])

    def test_remove_field_from_named_records_only(self):
        merged = resolve(self.base_copy(), {
            "remove_field": [{"name": "Address line 4", "from": ["1B"]}]})
        self.assertNotIn("Address line 4", names(merged, "1B"))
        self.assertIn("Address line 4", names(merged, "7A"))

    def test_remove_field_per_record_form(self):
        merged = resolve(self.base_copy(), {
            "record": {"1B": {"remove_field": [{"name": "Precinct"}]}}})
        self.assertNotIn("Precinct", names(merged, "1B"))

    def test_remove_absent_field_is_an_error(self):
        with self.assertRaisesRegex(ProfileError, "not present"):
            resolve(self.base_copy(), {
                "record": {"1B": {"remove_field": [{"name": "Nonexistent"}]}}})

    def test_remove_absent_field_allowed_when_optional(self):
        merged = resolve(self.base_copy(), {
            "record": {"1B": {"remove_field": [
                {"name": "Nonexistent", "optional": True}]}}})
        self.assertEqual(len(names(merged, "1B")), len(names(self.base, "1B")))

    # ------------------------------------------- removal safety net
    def test_removing_a_referenced_pk_is_caught(self):
        """Dropping 5A.Household ID must not silently orphan the refs to it."""
        merged = resolve(self.base_copy(), {
            "record": {"5A": {"remove_field": [{"name": "Household ID"}]}}})
        errors = validate(merged)
        self.assertTrue(any("5A.Household ID" in e for e in errors), errors)
        self.assertTrue(any(e.startswith("2A.Household ID") for e in errors), errors)

    def test_removing_a_constraint_member_is_caught(self):
        merged = resolve(self.base_copy(), {
            "record": {"2C": {"remove_field": [
                {"name": "Communication Document ID"}]}}})
        errors = validate(merged)
        self.assertTrue(any("constraint" in e and "xor" in e for e in errors), errors)

    def test_removing_a_discriminator_is_caught(self):
        merged = resolve(self.base_copy(), {
            "record": {"7C": {"remove_field": [{"name": "Participant Type"}]}}})
        errors = validate(merged)
        self.assertTrue(any("discriminator" in e for e in errors), errors)

    def test_removing_a_parent_record_is_caught(self):
        merged = resolve(self.base_copy(), {"remove_record": [{"code": "7H"}]})
        errors = validate(merged)
        self.assertTrue(any("parent '7H'" in e or '7H' in e for e in errors), errors)

    def test_harmless_removal_produces_no_errors(self):
        """Contrast with the above: Address line 4 is referenced by nothing."""
        merged = resolve(self.base_copy(), {
            "remove_field": [{"name": "Address line 4", "from": "*"}]})
        self.assertEqual(validate(merged), [])

    # ------------------------------------------------------------ overriding
    def test_override_field_narrows_an_enum(self):
        merged = resolve(self.base_copy(), {
            "record": {"2A": {"override_field": [
                {"name": "Status*", "closed": True,
                 "values": ["OPEN", "CLOSED"], "value_table": None}]}}})
        status = next(f for f in merged["record"]["2A"]["fields"]
                      if f["name"] == "Status*")
        self.assertTrue(status["closed"])
        self.assertEqual(status["values"], ["OPEN", "CLOSED"])

    def test_override_role_change_drops_stale_role_keys(self):
        merged = resolve(self.base_copy(), {
            "record": {"7A": {"override_field": [
                {"name": "Contact", "role": "text"}]}}})
        contact = next(f for f in merged["record"]["7A"]["fields"]
                       if f["name"] == "Contact")
        self.assertEqual(contact["role"], "text")
        self.assertNotIn("to", contact)   # the stale ref target is gone
        self.assertEqual(validate(merged), [])

    # ---------------------------------------------------------- new records
    def test_new_record(self):
        merged = resolve(self.base_copy(), {
            "record": {"1G": {"new": True, "parent": "1A", "per_parent": "0..1",
                              "fields": [
                                  {"name": "Record Type", "role": "literal",
                                   "value": "1G"},
                                  {"name": "Constituent ID", "role": "ref",
                                   "to": "1A.Person ID"}]}}})
        self.assertIn("1G", merged["record"])
        self.assertEqual(validate(merged), [])

    def test_new_record_rejected_when_it_already_exists(self):
        with self.assertRaisesRegex(ProfileError, "already exists"):
            resolve(self.base_copy(), {"record": {"1A": {"new": True,
                                                         "fields": []}}})

    def test_editing_an_undefined_record_is_an_error(self):
        with self.assertRaisesRegex(ProfileError, "add new = true"):
            resolve(self.base_copy(), {"record": {"9Z": {"add_field": [
                {"name": "X", "role": "text"}]}}})

    # ------------------------------------------------------------- plumbing
    def test_serialization_is_merged_not_replaced(self):
        merged = resolve(self.base_copy(), {
            "serialization": {"charset": "utf-8"}})
        self.assertEqual(merged["serialization"]["charset"], "utf-8")
        self.assertEqual(merged["serialization"]["delimiter"], "\t")

    def test_desc_tables_merge_rather_than_replace(self):
        """Regression: an overlay's [desc] used to wipe the base's entirely.

        tn-sample-spec documents ~30 added fields. Before the fix, loading it
        replaced j10-v4's 300+ field descriptions with just those, and the
        generated skill came out with empty Meaning cells everywhere.
        """
        merged = resolve(self.base_copy(), {
            "desc": {"1A": {"Person ID": "overridden"},
                     "9Z": {"_mult": "new record"}}})
        self.assertEqual(merged["desc"]["1A"]["Person ID"], "overridden")
        # Siblings survive. (Not every field has prose — "Last Name" and other
        # self-explanatory ones are deliberately blank — so assert on one that does.)
        self.assertIn("Deceased Flag", merged["desc"]["1A"])
        self.assertGreater(len(merged["desc"]["1A"]), 10)
        self.assertIn("1B", merged["desc"])                     # other records survive
        self.assertEqual(merged["desc"]["9Z"]["_mult"], "new record")

    def test_an_overlay_keeps_the_base_prose(self):
        """Uses example-dialect so this holds in any checkout, public included."""
        ex = load("example-dialect")
        self.assertGreaterEqual(len(ex.get("desc", {})), len(self.base.get("desc", {})))
        self.assertIn("Must match the associated 1A.", ex["desc"]["1D"].values())

    def test_categories_merge_too(self):
        merged = resolve(self.base_copy(), {"category": {"1": {"intro": "changed"}}})
        self.assertEqual(merged["category"]["1"]["intro"], "changed")
        self.assertIn("name", merged["category"]["1"])          # sibling key survives
        self.assertIn("2", merged["category"])                  # other categories survive

    def test_code_types_can_be_extended(self):
        merged = resolve(self.base_copy(), {
            "code_types": {"add": ["WORK_CAT"]}})
        self.assertIn("WORK_CAT", merged["code_types"]["values"])
        self.assertIn("STAFF", merged["code_types"]["values"])

    def test_unknown_profile_name(self):
        with self.assertRaisesRegex(ProfileError, "not found"):
            load("no-such-profile")


class CharsetTests(unittest.TestCase):
    """serialization.charset is vetted at load time, not at first write."""

    @classmethod
    def setUpClass(cls):
        cls.base = load("j10-v4")

    def with_charset(self, cs, **extra):
        p = copy.deepcopy(self.base)
        p["serialization"]["charset"] = cs
        p["serialization"].update(extra)
        return validate(p)

    def test_default_is_cp1252_and_valid(self):
        self.assertEqual(self.base["serialization"]["charset"], "cp1252")
        self.assertEqual(validate(self.base), [])

    def test_utf8_is_allowed(self):
        self.assertEqual(self.with_charset("utf-8"), [])

    def test_other_single_byte_options_are_allowed(self):
        for cs in ("iso-8859-15", "cp850", "mac-roman", "cp1250"):
            self.assertEqual(self.with_charset(cs), [], cs)

    def test_unknown_codec_is_rejected(self):
        errs = self.with_charset("cp9999")
        self.assertTrue(any("not a known codec" in e for e in errs), errs)

    def test_bom_encodings_are_rejected(self):
        for cs in ("utf-8-sig", "utf-16", "utf-32", "utf_16_le"):
            errs = self.with_charset(cs)
            self.assertTrue(any("byte-order mark" in e for e in errs), (cs, errs))

    def test_latin1_is_rejected_because_it_cannot_fail(self):
        for cs in ("iso-8859-1", "latin-1", "latin_1"):
            errs = self.with_charset(cs)
            self.assertTrue(any("every possible byte" in e for e in errs), (cs, errs))

    def test_bad_on_unmappable_is_rejected(self):
        errs = self.with_charset("cp1252", on_unmappable="ignore")
        self.assertTrue(any("on_unmappable" in e for e in errs), errs)

    def test_delimiter_must_be_encodable(self):
        p = copy.deepcopy(self.base)
        p["serialization"]["charset"] = "ascii"
        p["serialization"]["delimiter"] = "→"
        errs = validate(p)
        self.assertTrue(any("delimiter" in e for e in errs), errs)

    def test_non_string_charset_is_rejected(self):
        errs = self.with_charset(1252)
        self.assertTrue(any("must be a string" in e for e in errs), errs)

    def test_overlay_can_switch_to_utf8(self):
        merged = resolve(copy.deepcopy(self.base),
                         {"name": "vendor-utf8", "serialization": {"charset": "utf-8"}})
        self.assertEqual(merged["serialization"]["charset"], "utf-8")
        self.assertEqual(merged["serialization"]["delimiter"], "\t")   # rest preserved
        self.assertEqual(validate(merged), [])


class ShippedOverlayTests(unittest.TestCase):
    """The two sample overlays, and the three-level chain they form.

    These profiles are derived from material that is not redistributable, so
    they exist only in the private repo. Skip rather than fail where they are
    absent -- the public repo ships j10-v4 and example-dialect instead.
    """

    @classmethod
    def setUpClass(cls):
        for name in ("tn-sample-spec", "tn-sample-export"):
            if not os.path.exists(os.path.join(ROOT, "profiles", name + ".toml")):
                raise unittest.SkipTest("%s not present (public checkout)" % name)
        cls.base = load("j10-v4")
        cls.spec = load("tn-sample-spec")
        cls.export = load("tn-sample-export")

    def test_spec_adds_three_record_types(self):
        self.assertEqual(len(self.base["record"]), 41)
        self.assertEqual(len(self.spec["record"]), 44)
        for code in ("1G", "1H", "3G"):
            self.assertIn(code, self.spec["record"])
            self.assertNotIn(code, self.base["record"])

    def test_spec_adds_a_file_name_to_every_attachment_record(self):
        for code, name in (("1F", "File name"), ("2C", "File Name"),
                           ("3F", "File Name"), ("5C", "File Name"),
                           ("6D", "File Name"), ("7D", "File Name"),
                           ("7L", "File Name")):
            self.assertNotIn(name, names(self.base, code), code)
            self.assertIn(name, names(self.spec, code), code)
        # 1F's lowercase "name" is the source's inconsistency, preserved.
        self.assertIn("File name", names(self.spec, "1F"))
        self.assertNotIn("File Name", names(self.spec, "1F"))

    def test_chain_is_three_deep(self):
        self.assertEqual(self.export["_lineage"], ["j10-v4", "tn-sample-spec"])

    def test_export_adds_the_undocumented_subject_field(self):
        self.assertEqual(len(names(self.base, "2A")), 20)
        self.assertEqual(len(names(self.spec, "2A")), 20)
        self.assertEqual(len(names(self.export, "2A")), 21)
        self.assertEqual(names(self.export, "2A")[-1], "Subject")

    def test_export_removes_a_field_the_spec_document_defines(self):
        """6D's file-name column was never implemented in the export."""
        self.assertIn("File Name", names(self.spec, "6D"))
        self.assertNotIn("File Name", names(self.export, "6D"))
        self.assertEqual(len(names(self.export, "6D")), 7)   # back to the standard width
        self.assertEqual(validate(self.export), [])

    def test_export_declares_the_vendor_code_type(self):
        self.assertNotIn("WORK_CAT", self.base["code_types"]["values"])
        self.assertIn("WORK_CAT", self.export["code_types"]["values"])
        self.assertIn("STAFF", self.export["code_types"]["values"])

    def test_overlays_do_not_mutate_the_base(self):
        """Each load must be independent; resolve() deep-copies."""
        self.assertEqual(len(self.base["record"]), 41)
        self.assertNotIn("File name", names(self.base, "1F"))
        self.assertEqual(len(names(self.base, "2A")), 20)

    def test_every_shipped_profile_is_coherent(self):
        for p in (self.base, self.spec, self.export):
            self.assertEqual(validate(p), [], p["name"])


class ExampleDialectTests(unittest.TestCase):
    """The illustrative overlay shipped for people writing their first profile."""

    def test_example_dialect_resolves_and_validates(self):
        p = load("example-dialect")
        self.assertEqual(p["_lineage"], ["j10-v4"])
        self.assertEqual(validate(p), [])

    def test_it_demonstrates_each_operation(self):
        base, ex = load("j10-v4"), load("example-dialect")
        def names(p, c): return [f["name"] for f in p["record"][c]["fields"]]
        # add
        self.assertNotIn("File Name", names(base, "1F"))
        self.assertIn("File Name", names(ex, "1F"))
        # remove, everywhere it occurred
        for c in ("1B", "7A", "7I"):
            self.assertIn("Address line 4", names(base, c))
            self.assertNotIn("Address line 4", names(ex, c))
        # a whole new record
        self.assertNotIn("1Z", base["record"])
        self.assertIn("1Z", ex["record"])
        # an extra code type
        self.assertIn("LOCAL", ex["code_types"]["values"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
