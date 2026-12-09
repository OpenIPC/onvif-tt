"""The analytics cases' own helpers: what they send and what they accept."""

from __future__ import annotations

import base64

import pytest
from lxml import etree

from onvif_tt.cases import analytics as a
from onvif_tt.runtime.raw_soap import SoapFaultError

TT = "http://www.onvif.org/ver10/schema"
TAN = "http://www.onvif.org/ver20/analytics/wsdl"


def test_a_token_with_markup_is_sent_as_text():
    tok = 'a<b&c"d'
    sent = etree.tostring(a._token_el(tok))
    assert etree.fromstring(sent).text == tok


def test_qnames_compare_by_namespace_not_prefix():
    doc = etree.fromstring(
        f'<r xmlns:tt="{TT}" xmlns:o="{TT}" xmlns:x="urn:other">'
        f'<e Type="tt:CellMotionDetector"/><e Type="o:CellMotionDetector"/>'
        f'<e Type="x:CellMotionDetector"/></r>')
    q = [a._qname(e, e.get("Type")) for e in doc]
    assert q[0] == q[1] == f"{{{TT}}}CellMotionDetector"
    assert q[2] != q[0]


def test_a_request_copy_keeps_a_prefix_used_only_in_a_value():
    doc = etree.fromstring(
        f'<w xmlns:v="urn:vendor" xmlns:tan="{TAN}" xmlns:tt="{TT}">'
        f'<tan:Rule Name="r" Type="v:Thing"><tt:Parameters/></tan:Rule></w>')
    c = a._request_copy(doc[0], "Rule")
    back = etree.fromstring(etree.tostring(c))
    assert a._qname(back, back.get("Type")) == "{urn:vendor}Thing"
    empty = a._request_copy(doc[0], "Rule", empty_parameters=True)
    assert [x.tag for x in empty] == [f"{{{TT}}}Parameters"]
    assert len(empty[0]) == 0


@pytest.mark.parametrize("v,want", [("true", True), ("1", True),
                                    ("false", False), (None, False)])
def test_xml_bool(v, want):
    assert a._xml_bool(v) is want


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_cells_round_trip():
    bits = [1, 0] * 198
    packed = a._packbits(a._pack_bits(bits))
    assert a._unpack_cells(_b64(packed), 396) == bits


@pytest.mark.parametrize("raw,why", [
    (bytes([49]) + b"\xff" * 10, "literal"),       # run says 50, has 10
    (bytes([0x100 - 49]), "repeat"),               # repeat with no byte
    (bytes([0x100 - 50, 0xff]), "past"),           # 51 bytes for a 50-byte grid
    (bytes([0x100 - 48, 0xff]), "decodes to"),     # 49 bytes, one short
])
def test_malformed_cells_are_refused(raw, why):
    with pytest.raises(AssertionError, match=why):
        a._unpack_cells(_b64(raw), 396)


def test_not_implemented_reads_the_whole_subcode_chain():
    nested = SoapFaultError("s:Receiver", "ter:Action", "r",
                            ("ter:Action", "ter:ActionNotSupported"))
    other = SoapFaultError("s:Sender", "ter:InvalidArgVal", "r",
                           ("ter:InvalidArgVal", "ter:RuleNotExistent"))
    assert a._not_implemented(nested)
    assert not a._not_implemented(other)


def test_items_keep_repeats():
    el = etree.fromstring(
        f'<r xmlns:tt="{TT}"><tt:Parameters>'
        f'<tt:SimpleItem Name="A" Value="1"/><tt:SimpleItem Name="A" Value="2"/>'
        f'</tt:Parameters></r>')
    assert a._items(el)[0] == [("A", "1"), ("A", "2")]
    with pytest.raises(AssertionError, match="appears 2 times"):
        a._simple(el, "A")
