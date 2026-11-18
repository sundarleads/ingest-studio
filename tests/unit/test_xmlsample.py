"""The XML sample reader of the Map screen (spec/03-screens.md, Map; test case L15)."""

from __future__ import annotations

from ingest_studio.detect.xmlsample import HEAD_CHARS, HEAD_LINES, MAX_ROWS, xml_head, xml_sample

DOC = (
    b'<?xml version="1.0"?>\n<stations xmlns:g="urn:geo">\n'
    + b"".join(
        f'<station id="{i}" g:lat="1.{i}"><code>ST{i:02d}</code><name> Station  {i} </name></station>\n'.encode()
        for i in range(1, 9)
    )
    + b"</stations>\n"
)


def test_rows_attributes_and_namespaces():
    columns, rows, note = xml_sample(DOC, "UTF-8", "station")
    assert note == ""
    assert columns == ["_id", "_lat", "code", "name"]
    assert len(rows) == MAX_ROWS
    assert rows[0] == ["1", "1.1", "ST01", "Station 1"]


def test_cut_file_keeps_the_rows_before_the_cut():
    cut = DOC[: DOC.index(b'<station id="3"') + 20]
    columns, rows, note = xml_sample(cut, "UTF-8", "station")
    assert note == "" and len(rows) == 2 and columns[0] == "_id"


def test_document_type_and_entities_are_refused():
    bomb = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "xxxx">]><a><r>&x;</r></a>'
    assert xml_sample(bomb, "UTF-8", "r")[:2] == ([], [])
    assert "document type" in xml_sample(bomb, "UTF-8", "r")[2]
    late = b"<a>" + b"<r>1</r>" * 1000 + b'<!ENTITY y "z">'
    assert xml_sample(late, "UTF-8", "r")[1] == []


def test_wrong_row_element_empty_tag_and_other_encodings():
    assert "No element <row>" in xml_sample(DOC, "UTF-8", "row")[2]
    assert "Type the row element" in xml_sample(DOC, "UTF-8", "")[2]
    assert "UTF-8 files only" in xml_sample(DOC, "UTF-16", "station")[2]


def test_not_xml_gives_a_note_and_no_error():
    assert xml_sample(b"\x00\xff not xml at all", "UTF-8", "r")[1] == []


def test_head_is_short():
    long = b"\n".join(b"<line>" + b"x" * 500 + b"</line>" for _ in range(50))
    head = xml_head(long)
    assert len(head) <= HEAD_CHARS and head.count("\n") < HEAD_LINES
    assert xml_head(b"\xff\xfe<a/>")  # bad bytes are replaced, not an error


def test_row_element_with_a_prefix():
    doc = b'<a:list xmlns:a="urn:x"><a:row><a:id>1</a:id></a:row><a:row><a:id>2</a:id></a:row></a:list>'
    columns, rows, note = xml_sample(doc, "UTF-8", "a:row")
    assert note == "" and columns == ["id"] and rows == [["1"], ["2"]]
