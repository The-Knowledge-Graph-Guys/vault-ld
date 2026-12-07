#!/usr/bin/env python3
"""
test_identity.py — Pinning (SPEC §4.5): a note's identity stored as its `id`.

Pins the behaviour of the reference tools around stored identity:
  - `vault_to_rdf.py --pin` writes each unpinned note's minted IRI as `id`,
    refuses a note whose minted IRI another note already identifies, and is
    idempotent,
  - a pinned note keeps its IRI through a rename, and its new file name
    travels as vld:path in both layers, so the roundtrip restores it,
  - `rdf_to_vault.py` pins the notes it creates (opt out with --no-pin) and
    leaves the pinning state of a note it updates in place alone.

Uses only the standard library (unittest), like the security suite.

Usage:
    make test
    python -m unittest discover -s scripts -p "test_*.py"
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
EXAMPLE = SCRIPTS.parent / "Vault-LD Example"
sys.path.insert(0, str(SCRIPTS))

from vault_to_rdf import parse_frontmatter  # noqa: E402

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
VLD_PATH = "https://github.com/The-Knowledge-Graph-Guys/vault-ld#path"


def run_tool(script: str, *args, cwd: Path) -> subprocess.CompletedProcess:
    r = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *map(str, args)],
        cwd=cwd, capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        raise AssertionError(f"{script} failed:\n{r.stdout}{r.stderr}")
    return r


class TmpDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)

    def example_copy(self) -> Path:
        vault = self.tmp / "vault"
        shutil.copytree(EXAMPLE, vault)
        return vault

    def export(self, vault: Path, out: str, *flags: str) -> subprocess.CompletedProcess:
        return run_tool("vault_to_rdf.py", vault, "--out-dir", self.tmp / out, *flags,
                        cwd=self.tmp)

    def ttl(self, out: str, layer: str) -> str:
        return (self.tmp / out / f"{layer}.ttl").read_text(encoding="utf-8")


class TestPin(TmpDirTest):
    def test_pins_every_unpinned_note_with_its_minted_iri(self):
        vault = self.example_copy()
        r = self.export(vault, "out", "--pin")
        self.assertIn("pinned 10 note(s)", r.stdout)  # Chickpeas.md ships pinned
        self.assertEqual(parse_frontmatter(vault / "Recipes" / "hummus.md")["id"],
                         "https://example.org/hummus")
        self.assertEqual(
            parse_frontmatter(vault / "Ontologies/Culinary/Classes/Recipe.md")["id"],
            "https://example.org/culinary#Recipe")

    def test_pinning_changes_no_triple(self):
        vault = self.example_copy()
        self.export(vault, "before", "--source")
        self.export(vault, "after", "--source", "--pin")
        r = run_tool("compare_builds.py", self.tmp / "before", self.tmp / "after",
                     cwd=self.tmp)
        self.assertIn("roundtrip OK", r.stdout)

    def test_pin_is_idempotent(self):
        vault = self.example_copy()
        self.export(vault, "out", "--pin")
        snapshot = {p: p.read_bytes() for p in vault.rglob("*.md")}
        r = self.export(vault, "out", "--pin")
        self.assertIn("pinned 0 note(s)", r.stdout)
        self.assertEqual(snapshot, {p: p.read_bytes() for p in vault.rglob("*.md")})

    def test_refuses_a_minted_iri_another_note_identifies(self):
        vault = self.example_copy()
        dish = vault / "Recipes" / "Chickpeas.md"
        dish.write_text('---\ntype: "[[Recipe]]"\nlabel: Roasted chickpeas\n---\n',
                        encoding="utf-8")
        r = self.export(vault, "out", "--pin")
        self.assertIn("not pinned: Recipes/Chickpeas.md", r.stderr)
        self.assertNotIn("id", parse_frontmatter(dish))

    def test_refuses_both_unpinned_notes_that_share_a_minted_iri(self):
        vault = self.example_copy()
        for folder in ("A", "B"):
            (vault / folder).mkdir()
            (vault / folder / "Twin.md").write_text(
                '---\ntype: "[[Ingredient]]"\n---\n', encoding="utf-8")
        r = self.export(vault, "out", "--pin")
        for folder in ("A", "B"):
            self.assertIn(f"not pinned: {folder}/Twin.md", r.stderr)
            self.assertNotIn("id", parse_frontmatter(vault / folder / "Twin.md"))


class TestRenamePinned(TmpDirTest):
    def test_renamed_instance_keeps_its_iri(self):
        vault = self.example_copy()
        self.export(vault, "out", "--pin")
        (vault / "Recipes" / "hummus.md").rename(vault / "Recipes" / "Hummus bi tahini.md")
        self.export(vault, "renamed", "--source")
        data = self.ttl("renamed", "data")
        self.assertIn("data:hummus a cul:Recipe", data)
        self.assertIn('vld:path "Recipes/Hummus bi tahini.md"', data)
        self.assertNotIn("Hummus%20bi%20tahini", data)

    def test_renamed_schema_note_round_trips_its_file_name(self):
        vault = self.example_copy()
        self.export(vault, "out", "--pin")
        props = vault / "Ontologies" / "Culinary" / "Properties"
        (props / "prepTimeMinutes.md").rename(props / "cookingTime.md")
        self.export(vault, "build", "--source")
        schema = self.ttl("build", "schema")
        self.assertIn('vld:path "Properties/cookingTime.md"', schema)

        rehydrated = self.tmp / "rehydrated"
        run_tool("rdf_to_vault.py", rehydrated, self.tmp / "build" / "schema.ttl",
                 self.tmp / "build" / "data.ttl", "--context", vault / "context.jsonld",
                 cwd=self.tmp)
        note = rehydrated / "Ontologies" / "Culinary" / "Properties" / "cookingTime.md"
        self.assertTrue(note.exists(), "the renamed file name did not survive ingest")
        self.assertEqual(parse_frontmatter(note)["id"],
                         "https://example.org/culinary#prepTimeMinutes")
        self.export(rehydrated, "rebuild", "--source")
        r = run_tool("compare_builds.py", self.tmp / "build", self.tmp / "rebuild",
                     cwd=self.tmp)
        self.assertIn("roundtrip OK", r.stdout)


class TestIngestPins(TmpDirTest):
    CONTEXT = {"@context": {"@base": "https://example.org/", "type": "@type",
                            "id": "@id",
                            "label": "http://www.w3.org/2000/01/rdf-schema#label"}}

    def ingest(self, vault: Path, *flags: str) -> None:
        rdf = self.tmp / "in.nt"
        rdf.write_text(
            f'<https://example.org/widget> <{RDF_TYPE}> <https://example.org/Thing> .\n'
            f'<https://example.org/widget> <http://www.w3.org/2000/01/rdf-schema#label> "Widget" .\n',
            encoding="utf-8")
        run_tool("rdf_to_vault.py", vault, rdf, *flags, cwd=self.tmp)

    def fresh_vault(self) -> Path:
        vault = self.tmp / "vault"
        vault.mkdir()
        (vault / "context.jsonld").write_text(json.dumps(self.CONTEXT), encoding="utf-8")
        return vault

    def test_created_note_is_pinned(self):
        vault = self.fresh_vault()
        self.ingest(vault)
        self.assertEqual(parse_frontmatter(vault / "widget.md")["id"],
                         "https://example.org/widget")

    def test_no_pin_writes_no_id_the_file_name_mints(self):
        vault = self.fresh_vault()
        self.ingest(vault, "--no-pin")
        self.assertNotIn("id", parse_frontmatter(vault / "widget.md"))

    def test_note_updated_in_place_keeps_its_pinning_state(self):
        vault = self.fresh_vault()
        note = vault / "widget.md"
        original = "---\ntype: https://example.org/Thing\nlabel: Widget\n---\nbody\n"
        note.write_text(original, encoding="utf-8")
        self.ingest(vault)
        self.assertEqual(note.read_text(encoding="utf-8"), original,
                         "an unpinned note updated in place gained an id")


if __name__ == "__main__":
    unittest.main()
