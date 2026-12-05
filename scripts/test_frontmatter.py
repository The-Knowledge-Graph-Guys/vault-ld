#!/usr/bin/env python3
"""
test_frontmatter.py — Behavioural regression tests for the reference tools.

Where test_security.py pins the trust model, this file pins how frontmatter
is read as YAML-LD (SPEC §1, §4): edge cases a vault author can hit by
accident and that must not change the graph silently.

Covered:
  - an empty frontmatter value (YAML null) yields no triple, never the
    string "None" (issue #24): plain, datatype-coerced and @id-coerced terms,
    and null list items;
  - an empty `type:` / `id:` is treated as absent, with a warning (a null
    @type/@id is an error in JSON-LD); an empty alias never shadows a filled
    keyword; an author-written `[]` keeps its existing behaviour;
  - ingest reads identity with the same rule, and writes a preserved empty
    key back as an empty key, not as "None".

Usage:
    make test
    python -m unittest discover -s scripts -p "test_*.py"
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from rdflib import Graph, Literal, Namespace
from rdflib.namespace import RDF

SCRIPTS = Path(__file__).resolve().parent
EX = Namespace("https://example.org/")
SDO = Namespace("https://schema.org/")


def run_tool(script: str, *args: str | Path, cwd: Path) -> subprocess.CompletedProcess:
    """Run a reference tool in a fresh process, the way a user runs it."""
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *map(str, args)],
        cwd=cwd, capture_output=True, text=True, timeout=120,
    )


class TestEmptyValues(unittest.TestCase):
    """Issue #24: a bare `key:` is YAML null and must yield no triple."""

    CONTEXT = {
        "@context": {
            "@base": "https://example.org/",
            "type": "@type",
            "id": "@id",
            "xsd": "http://www.w3.org/2001/XMLSchema#",
            "sdo": "https://schema.org/",
            "published": {"@id": "sdo:datePublished", "@type": "xsd:date"},
            "about": {"@id": "sdo:about", "@type": "@id"},
            "note": "sdo:description",
        }
    }

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name).resolve()
        self.vault = self.tmp / "vault"
        self.vault.mkdir()
        (self.vault / "context.jsonld").write_text(
            json.dumps(self.CONTEXT), encoding="utf-8")

    def note(self, rel: str, frontmatter: str) -> Path:
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\n{frontmatter}---\n", encoding="utf-8")
        return path

    def export(self) -> tuple[Graph, str]:
        r = run_tool("vault_to_rdf.py", self.vault, "--out-dir", self.tmp / "out",
                     cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        g = Graph()
        g.parse(self.tmp / "out" / "data.ttl", format="turtle")
        return g, r.stderr

    def ingest(self, ntriples: str) -> None:
        rdf = self.tmp / "in.nt"
        rdf.write_text(ntriples, encoding="utf-8")
        r = run_tool("rdf_to_vault.py", self.vault, rdf, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # ---- export

    def test_empty_values_emit_no_triples(self):
        # the reproduction from issue #24: datatype, @id and plain terms
        self.note("Pancakes.md", "type: sdo:Recipe\npublished:\nabout:\nnote:\n")
        g, _ = self.export()
        self.assertEqual(set(g), {(EX.Pancakes, RDF.type, SDO.Recipe)})

    def test_null_spellings_and_list_items(self):
        self.note("Pancakes.md", "type: sdo:Recipe\n")
        self.note("Waffles.md", 'type: [ sdo:Recipe, null ]\n'
                                'about: [ "[[Pancakes]]", ~ ]\nnote: null\n')
        g, _ = self.export()
        self.assertEqual(set(g), {
            (EX.Pancakes, RDF.type, SDO.Recipe),
            (EX.Waffles, RDF.type, SDO.Recipe),
            (EX.Waffles, SDO.about, EX.Pancakes),
        })

    def test_empty_id_is_absent_and_warned(self):
        # before the fix the subject became <base>None, and two such notes
        # collided on it
        self.note("Recipes/Waffles.md", "id:\ntype: sdo:Recipe\nnote: ok\n")
        self.note("Recipes/Crepes.md", "id:\ntype: sdo:Recipe\n")
        g, stderr = self.export()
        self.assertEqual(set(g), {
            (EX.Waffles, RDF.type, SDO.Recipe),
            (EX.Waffles, SDO.description, Literal("ok")),
            (EX.Crepes, RDF.type, SDO.Recipe),
        })
        self.assertIn("Waffles.md: empty 'id' treated as absent", stderr)
        self.assertIn("Crepes.md: empty 'id' treated as absent", stderr)

    def test_empty_type_is_absent_and_warned(self):
        # no @type, no participation (SPEC §4.4.1) — but never silently
        self.note("Untyped.md", "type:\nid:\nnote: free text\n")
        self.note("NullList.md", 'type: [ null ]\n"@type":\n')
        g, stderr = self.export()
        self.assertEqual(len(g), 0)
        self.assertIn("Untyped.md: empty 'type' treated as absent", stderr)
        self.assertIn("NullList.md: empty 'type' treated as absent", stderr)
        # one warning per note: nothing about identity for a note that is
        # not exported, and no repeat for the second spelling of the keyword
        self.assertNotIn("Untyped.md: empty 'id'", stderr)
        self.assertNotIn("NullList.md: empty '@type'", stderr)

    def test_empty_alias_does_not_shadow_keyword(self):
        self.note("Pancakes.md", '"@type": sdo:Recipe\ntype:\n')
        g, stderr = self.export()
        self.assertEqual(set(g), {(EX.Pancakes, RDF.type, SDO.Recipe)})
        self.assertNotIn("empty 'type'", stderr)

    def test_author_empty_list_unchanged(self):
        # `[]` is not null: a note with `type: []` still participates, as it
        # did before the fix, and an empty list value still yields nothing
        self.note("Draft.md", "type: []\nabout: []\nnote: x\n")
        g, _ = self.export()
        self.assertEqual(set(g), {(EX.Draft, SDO.description, Literal("x"))})

    # ---- ingest

    def test_ingest_index_ignores_empty_id(self):
        # ingest must find the existing note by its minted IRI and update it
        # in place, not index it as <base>None and write a duplicate
        self.note("Recipes/Waffles.md", "id:\ntype: sdo:Recipe\n")
        self.ingest(f"<{EX.Waffles}> <{RDF.type}> <{SDO.Recipe}> .\n")
        notes = sorted(p.relative_to(self.vault).as_posix()
                       for p in self.vault.rglob("*.md"))
        self.assertEqual(notes, ["Recipes/Waffles.md"])

    def test_ingest_keeps_empty_key_empty(self):
        # a preserved Markdown-face key (tags) is written back as an empty
        # key; before, it became the string "None"
        path = self.note("Waffles.md", "type: sdo:Recipe\ntags:\n")
        self.ingest(f"<{EX.Waffles}> <{RDF.type}> <{SDO.Recipe}> .\n"
                    f'<{EX.Waffles}> <{SDO.description}> "hi" .\n')
        text = path.read_text(encoding="utf-8")
        fm = yaml.safe_load(text.split("---", 2)[1])
        self.assertIn("tags", fm)
        self.assertIsNone(fm["tags"])
        self.assertEqual(fm["note"], "hi")


if __name__ == "__main__":
    unittest.main()
