"""Analytics service tests — capabilities, supported-rules enumeration,
modules listing, rules and modules read back and modified.

The Analytics service exposes the device's onboard video-analytics
modules: motion-region detectors, line crossing, tampering, face
detection, etc. Covered here: the read-only enumeration side, the
GetServices consistency check, GetRules (6-1-3), and -- behind
``requires_writes`` -- ModifyRules (6-1-6) and ModifyAnalyticsModules
(4-1-7). Creating and deleting rules and modules (1-1-3, 4-1-5/-6,
6-1-4/-5) is still not covered.

The enumeration tests alone never asked whether the device *answers* the
operations its capabilities promise: a device could advertise
``RuleSupport`` and fault every rule call as unimplemented, and every
test here still passed (OpenIPC/majestic#446). LOCAL-ANALYTICS-CAPABILITY-OPS
closes that hole without writing anything.

A pure-video camera without analytics will not advertise the service,
so all these tests SKIP cleanly on devices that don't expose it.
"""

from __future__ import annotations

import pytest

from ..registry import register
from ..runtime.dut import DUT


_ANALYTICS_NS = "http://www.onvif.org/ver20/analytics/wsdl"


# ---------------------------------------------------------------------------
# Service capabilities + GetServices consistency
# ---------------------------------------------------------------------------

@register("ANALYTICS-3-1-2", profiles={"T", "M"}, mandatory=True,
          requires_services={"devicemgmt", "analytics"})
def test_analytics_service_capabilities(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-3-1-2 — service capabilities."""
    caps = dut.analytics.GetServiceCapabilities()
    assert caps is not None, "GetServiceCapabilities returned None"
    # Two top-level booleans the spec marks mandatory.
    for f in ("RuleSupport", "AnalyticsModuleSupport"):
        assert getattr(caps, f, None) in (True, False), (
            f"GetServiceCapabilities.{f} is not a bool"
        )


@register("ANALYTICS-3-1-1", profiles={"T", "M"}, mandatory=True,
          requires_services={"devicemgmt", "analytics"})
def test_analytics_get_services_consistency(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-3-1-1 — GetServices(true) must
    include the analytics service with populated Capabilities.
    """
    services = dut.devicemgmt.GetServices(True) or []
    analytics = [s for s in services if s.Namespace == _ANALYTICS_NS]
    assert analytics, "Analytics service missing from GetServices"
    a = analytics[0]
    assert a.XAddr, "Analytics service XAddr empty"
    assert getattr(a, "Capabilities", None) is not None, (
        "GetServices(True) did not include Capabilities for analytics"
    )


# ---------------------------------------------------------------------------
# Rule + module enumeration — read-only
# ---------------------------------------------------------------------------

def _first_analytics_config_token(dut: DUT) -> str:
    """Find a VideoAnalyticsConfiguration token via the Media service.
    Skip cleanly if none exists.
    """
    try:
        configs = dut.media.GetVideoAnalyticsConfigurations() or []
    except Exception as exc:
        pytest.skip(f"GetVideoAnalyticsConfigurations failed: {exc}")
    if not configs:
        pytest.skip("DUT has no VideoAnalyticsConfigurations")
    return configs[0].token


@register("ANALYTICS-1-1-1", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"})
def test_analytics_get_supported_rules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-1-1-1 — GET SUPPORTED RULES.

    Returns the list of rule types the device implements (motion
    detector, line crossing, …). Each entry must carry a non-empty
    Name and Type qname.

    python-onvif-zeep's bundled analytics.wsdl is missing the
    GetSupportedRules operation, so we send a raw SOAP 1.2 envelope
    and parse the response with lxml. Device-side conformance is
    fully exercised — we just go around zeep's parsed proxy.
    """
    from ..runtime.raw_soap import raw_soap_call, ANALYTICS_NS, TT_NS

    token = _first_analytics_config_token(dut)
    body = (
        f'<tan:GetSupportedRules xmlns:tan="{ANALYTICS_NS}">'
        f'<tan:ConfigurationToken>{token}</tan:ConfigurationToken>'
        f'</tan:GetSupportedRules>'
    ).encode()
    resp_body = raw_soap_call(dut, "analytics", body)

    # RuleDescription elements live under SupportedRules in the
    # analytics namespace, but the elements themselves are in tt:
    # (they're typed by tt:ConfigDescription). Iterate by local
    # name to stay namespace-tolerant.
    rules = list(resp_body.iter(f"{{{TT_NS}}}RuleDescription"))
    # Empty list is legal — device exposes the op but ships no rule
    # types. Nothing to assert in that case.
    for r in rules:
        name = r.get("Name")
        typ = r.get("Type")
        assert name, (
            "RuleDescription element on the wire is missing the Name "
            "attribute (analytics.wsdl requires it)"
        )
        assert typ, (
            "RuleDescription element on the wire is missing the Type "
            "attribute (analytics.wsdl requires it)"
        )


@register("ANALYTICS-4-1-1", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"})
def test_analytics_get_supported_modules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-4-1-1 — GET SUPPORTED ANALYTICS
    MODULES.
    """
    from ..runtime.client_compat import (
        call_or_skip_on_missing_op, name_type_from_envelope,
    )
    token = _first_analytics_config_token(dut)
    modules = call_or_skip_on_missing_op(
        dut.analytics, "GetSupportedAnalyticsModules", token,
    )
    desc = getattr(modules, "AnalyticsModuleDescription", None) or []
    structured = [(getattr(m, "Name", None), getattr(m, "Type", None))
                  for m in desc]
    # AnalyticsModuleDescription extends ConfigDescription; the Name and
    # Type attributes come from the base type and zeep can drop them if
    # the derived-type wiring isn't in its registry. Fall back to the
    # raw envelope when that happens.
    if structured and not any(n and t for n, t in structured):
        structured = name_type_from_envelope(
            dut.last_response or "", "AnalyticsModuleDescription",
        )
    for name, typ in structured:
        assert name, "AnalyticsModuleDescription missing Name (parsed + raw)"
        assert typ, "AnalyticsModuleDescription missing Type (parsed + raw)"


@register("ANALYTICS-4-1-3", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"})
def test_analytics_get_modules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-4-1-3 — GET ANALYTICS MODULES.

    Returns the currently-installed modules (vs supported types).
    Empty list is OK.
    """
    token = _first_analytics_config_token(dut)
    modules = dut.analytics.GetAnalyticsModules(token)
    items = getattr(modules, "AnalyticsModule", None) or []
    for m in items:
        assert getattr(m, "Name", None), "analytics module missing Name"
        assert getattr(m, "Type", None), "analytics module missing Type"


@register("ANALYTICS-4-1-4", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"})
def test_analytics_get_supported_metadata(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-4-1-4 — GET SUPPORTED METADATA.

    Returns the metadata fields the analytics engine can emit. The
    parameter ``Type`` is optional; omitting it requests metadata for
    every module type the device supports.

    python-onvif-zeep's bundled analytics.wsdl omits GetSupportedMetadata,
    so we POST the SOAP 1.2 envelope ourselves and assert structure
    on the parsed response.
    """
    from ..runtime.raw_soap import raw_soap_call, ANALYTICS_NS, TT_NS

    body = f'<tan:GetSupportedMetadata xmlns:tan="{ANALYTICS_NS}"/>'.encode()
    resp_body = raw_soap_call(dut, "analytics", body)

    response = resp_body.find(f"{{{ANALYTICS_NS}}}GetSupportedMetadataResponse")
    assert response is not None, (
        "Response body does not contain a GetSupportedMetadataResponse "
        "element in the analytics namespace"
    )
    # Each AnalyticsModule entry is typed by tt:MetadataInfo. The list
    # can legally be empty (device has no modules configured), but
    # every entry that does appear must carry a Type attribute per
    # MetadataInfo's XSD definition.
    modules = list(response.iter(f"{{{ANALYTICS_NS}}}AnalyticsModule"))
    for m in modules:
        typ = m.get("Type")
        assert typ, (
            "AnalyticsModule entry in GetSupportedMetadataResponse "
            "is missing the Type attribute"
        )


# ---------------------------------------------------------------------------
# Rules and modules: read back, modify, and what the capabilities promise
# ---------------------------------------------------------------------------
#
# All of these go through raw SOAP rather than zeep, for the reason 1-1-1
# gives: what matters is the device's wire answer, and the rule and module
# payloads are xs:any-heavy enough that zeep's parsed view drops the parts
# the procedures compare (SimpleItem/ElementItem names and values).

# Fault subcodes that mean "this operation does not exist here" rather than
# "your arguments were wrong". UnknownAction is not an ONVIF subcode at all,
# but a device answering it is saying the same thing.
_NOT_IMPLEMENTED = ("actionnotsupported", "unknownaction", "methodnotsupported")


def _ana(dut: DUT, op: str, inner: str = ""):
    from ..runtime.raw_soap import raw_soap_call, ANALYTICS_NS
    body = f'<tan:{op} xmlns:tan="{ANALYTICS_NS}" xmlns:tt="http://www.onvif.org/ver10/schema">{inner}</tan:{op}>'
    return raw_soap_call(dut, "analytics", body.encode())


def _token_xml(token: str) -> str:
    return f"<tan:ConfigurationToken>{token}</tan:ConfigurationToken>"


def _analytics_caps(dut: DUT) -> dict[str, bool]:
    """tan:Capabilities attributes as booleans; absent means false."""
    from ..runtime.raw_soap import ANALYTICS_NS
    body = _ana(dut, "GetServiceCapabilities")
    caps = body.find(f".//{{{ANALYTICS_NS}}}Capabilities")
    assert caps is not None, "GetServiceCapabilitiesResponse has no tan:Capabilities"
    return {k: v.strip().lower() in ("true", "1") for k, v in caps.attrib.items()}


def _items(el) -> tuple[dict[str, str], list[str]]:
    """(SimpleItem Name -> Value, [ElementItem Name]) under a Parameters node."""
    from ..runtime.raw_soap import TT_NS
    simple: dict[str, str] = {}
    elements: list[str] = []
    params = el.find(f"{{{TT_NS}}}Parameters")
    if params is None:
        return simple, elements
    for si in params.findall(f"{{{TT_NS}}}SimpleItem"):
        simple[si.get("Name")] = si.get("Value")
    for ei in params.findall(f"{{{TT_NS}}}ElementItem"):
        elements.append(ei.get("Name"))
    return simple, elements


def _descriptions(body, tag: str) -> dict[str, tuple[set[str], set[str], bool]]:
    """Name -> (SimpleItemDescription names, ElementItemDescription names, fixed)."""
    from ..runtime.raw_soap import TT_NS
    out = {}
    for d in body.iter(f"{{{TT_NS}}}{tag}"):
        params = d.find(f"{{{TT_NS}}}Parameters")
        simple = set()
        elems = set()
        if params is not None:
            simple = {x.get("Name") for x in params.findall(f"{{{TT_NS}}}SimpleItemDescription")}
            elems = {x.get("Name") for x in params.findall(f"{{{TT_NS}}}ElementItemDescription")}
        out[d.get("Name")] = (simple, elems, (d.get("fixed") or "").lower() == "true")
    return out


def _rules(dut: DUT, token: str):
    from ..runtime.raw_soap import ANALYTICS_NS
    body = _ana(dut, "GetRules", _token_xml(token))
    resp = body.find(f"{{{ANALYTICS_NS}}}GetRulesResponse")
    assert resp is not None, "No tan:GetRulesResponse in the GetRules answer"
    return resp.findall(f"{{{ANALYTICS_NS}}}Rule")


def _modules(dut: DUT, token: str):
    from ..runtime.raw_soap import ANALYTICS_NS
    body = _ana(dut, "GetAnalyticsModules", _token_xml(token))
    resp = body.find(f"{{{ANALYTICS_NS}}}GetAnalyticsModulesResponse")
    assert resp is not None, "No tan:GetAnalyticsModulesResponse"
    return resp.findall(f"{{{ANALYTICS_NS}}}AnalyticsModule")


def _check_against_descriptions(kind: str, el, desc) -> None:
    name, typ = el.get("Name"), el.get("Type")
    assert typ in desc, (
        f"{kind} {name!r} has Type {typ!r}, which is not the Name of any "
        f"description the device returned ({sorted(desc)})"
    )
    simple, elements = _items(el)
    d_simple, d_elems, _ = desc[typ]
    extra = sorted(set(simple) - d_simple)
    assert not extra, f"{kind} {name!r} carries SimpleItems {extra} its description does not declare"
    extra = sorted(set(elements) - d_elems)
    assert not extra, f"{kind} {name!r} carries ElementItems {extra} its description does not declare"


def _strip_ns_copy(el, new_tag: str):
    """Deep copy of a tt:Config element under a new (request) tag."""
    import copy
    c = copy.deepcopy(el)
    c.tag = new_tag
    return c


def _modify(dut: DUT, op: str, token: str, child_tag: str, elements) -> None:
    from lxml import etree
    from ..runtime.raw_soap import ANALYTICS_NS
    parts = [_token_xml(token)]
    for e in elements:
        c = _strip_ns_copy(e, f"{{{ANALYTICS_NS}}}{child_tag}")
        parts.append(etree.tostring(c).decode())
    _ana(dut, op, "".join(parts))


def _require_caps(dut: DUT, *flags: str) -> dict[str, bool]:
    caps = _analytics_caps(dut)
    for f in flags:
        if not caps.get(f):
            pytest.skip(f"DUT does not advertise {f}")
    return caps


@register("ANALYTICS-6-1-3", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"})
def test_analytics_get_rules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-6-1-3 — GET RULES.

    Every rule's Type must be a supported rule, every fixed rule must be
    present, and a rule may only carry the parameters its description
    declares. The spec lists the configurations through Media2 (Annex A.1);
    the Media (ver10) list is the same set and is what every other case
    here uses.
    """
    _require_caps(dut, "RuleSupport")
    token = _first_analytics_config_token(dut)
    supported = _descriptions(
        _ana(dut, "GetSupportedRules", _token_xml(token)), "RuleDescription")
    rules = _rules(dut, token)
    for r in rules:
        _check_against_descriptions("Rule", r, supported)
    present = {r.get("Type") for r in rules}
    for name, (_, _, fixed) in supported.items():
        if fixed:
            assert name in present, (
                f"Rule type {name!r} is described as fixed, but GetRules "
                f"returns no rule of that type"
            )


@register("ANALYTICS-6-1-6", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"},
          requires_writes=True)
def test_analytics_modify_rules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-6-1-6 — MODIFY RULES.

    The existing rule is sent back as read; the device must accept it and
    show the same rule, with the same parameter values, through both
    GetRules and the analytics configuration. Only the "existing rule"
    branch of the procedure: creating a rule to modify is not covered.
    """
    _require_caps(dut, "RuleSupport", "RuleOptionsSupported")
    token = _first_analytics_config_token(dut)
    supported = _descriptions(
        _ana(dut, "GetSupportedRules", _token_xml(token)), "RuleDescription")
    rules = _rules(dut, token)
    if not rules:
        pytest.skip("DUT has no existing rule to modify")
    rule1 = rules[0]
    _modify(dut, "ModifyRules", token, "Rule", [rule1])
    after = {r.get("Name"): r for r in _rules(dut, token)}
    assert rule1.get("Name") in after, "Modified rule vanished from GetRules"
    mod1 = after[rule1.get("Name")]
    _check_against_descriptions("Rule", mod1, supported)
    _compare_with_configuration(dut, token, "RuleEngineConfiguration", "Rule", mod1)


@register("ANALYTICS-4-1-7", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"},
          requires_writes=True)
def test_analytics_modify_modules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-4-1-7 — MODIFY ANALYTICS MODULES.

    As 6-1-6, for an analytics module.
    """
    _require_caps(dut, "AnalyticsModuleSupport", "AnalyticsModuleOptionsSupported")
    token = _first_analytics_config_token(dut)
    supported = _descriptions(
        _ana(dut, "GetSupportedAnalyticsModules", _token_xml(token)),
        "AnalyticsModuleDescription")
    modules = _modules(dut, token)
    if not modules:
        pytest.skip("DUT has no existing analytics module to modify")
    m1 = modules[0]
    _modify(dut, "ModifyAnalyticsModules", token, "AnalyticsModule", [m1])
    after = {m.get("Name"): m for m in _modules(dut, token)}
    assert m1.get("Name") in after, "Modified module vanished from GetAnalyticsModules"
    mod1 = after[m1.get("Name")]
    _check_against_descriptions("AnalyticsModule", mod1, supported)
    _compare_with_configuration(
        dut, token, "AnalyticsEngineConfiguration", "AnalyticsModule", mod1)


def _compare_with_configuration(dut: DUT, token: str, section: str,
                                tag: str, expected) -> None:
    """The configuration's copy of a rule/module must match the service's."""
    from ..runtime.raw_soap import raw_soap_call, TT_NS
    media_ns = "http://www.onvif.org/ver10/media/wsdl"
    body = raw_soap_call(dut, "media", (
        f'<trt:GetVideoAnalyticsConfiguration xmlns:trt="{media_ns}">'
        f'<trt:ConfigurationToken>{token}</trt:ConfigurationToken>'
        f'</trt:GetVideoAnalyticsConfiguration>').encode())
    cfg = body.find(f".//{{{media_ns}}}Configuration")
    assert cfg is not None, "GetVideoAnalyticsConfiguration returned no Configuration"
    assert cfg.get("token") == token, "Configuration token differs from the one asked for"
    sec = cfg.find(f"{{{TT_NS}}}{section}")
    assert sec is not None, f"Configuration has no {section}"
    found = [e for e in sec.findall(f"{{{TT_NS}}}{tag}")
             if e.get("Name") == expected.get("Name") and e.get("Type") == expected.get("Type")]
    assert found, (f"{section} has no {tag} named {expected.get('Name')!r} "
                   f"of type {expected.get('Type')!r}")
    s_exp, e_exp = _items(expected)
    s_got, e_got = _items(found[0])
    assert s_got == s_exp, (
        f"{tag} {expected.get('Name')!r}: configuration's SimpleItems {s_got} "
        f"differ from the analytics service's {s_exp}")
    assert sorted(e_got) == sorted(e_exp), (
        f"{tag} {expected.get('Name')!r}: configuration's ElementItems {e_got} "
        f"differ from the analytics service's {e_exp}")


@register("LOCAL-ANALYTICS-CAPABILITY-OPS", profiles={"T", "M"}, mandatory=True,
          requires_services={"devicemgmt", "media", "analytics"},
          tags={"local"})
def test_analytics_capabilities_have_operations(dut: DUT, spec) -> None:
    """Every operation a true Analytics capability promises must exist.

    RuleSupport promises the rule interface, AnalyticsModuleSupport the
    module interface, and the two Options flags their Get*Options calls.
    Nothing is written: the Modify calls name a rule/module that does not
    exist, which a device that implements them refuses as a bad argument
    and a device that does not refuses as an unknown action -- and only the
    second fails here. Create and Delete are left out: a device whose rules
    are all fixed may legitimately decline them.
    """
    from ..runtime.raw_soap import SoapFaultError
    caps = _analytics_caps(dut)
    token = _first_analytics_config_token(dut)
    tok = _token_xml(token)
    ghost = "onvif-tt-no-such-entry"
    probes = {
        "RuleSupport": [
            ("GetSupportedRules", tok),
            ("GetRules", tok),
            ("ModifyRules", tok + f'<tan:Rule Name="{ghost}" Type="tt:CellMotionDetector"/>'),
        ],
        "AnalyticsModuleSupport": [
            ("GetSupportedAnalyticsModules", tok),
            ("GetAnalyticsModules", tok),
            ("ModifyAnalyticsModules",
             tok + f'<tan:AnalyticsModule Name="{ghost}" Type="tt:CellMotionEngine"/>'),
        ],
        "RuleOptionsSupported": [("GetRuleOptions", tok)],
        "AnalyticsModuleOptionsSupported": [("GetAnalyticsModuleOptions", tok)],
    }
    missing = []
    checked = 0
    for flag, ops in probes.items():
        if not caps.get(flag):
            continue
        for op, inner in ops:
            checked += 1
            try:
                _ana(dut, op, inner)
            except SoapFaultError as exc:
                sub = (exc.subcode or "").lower()
                if any(m in sub for m in _NOT_IMPLEMENTED):
                    missing.append(f"{op} ({flag}=true): {exc}")
    if not checked:
        pytest.skip("DUT advertises no Analytics rule or module capability")
    assert not missing, (
        "Analytics capabilities promise operations the device does not "
        "implement:\n  " + "\n  ".join(missing))


@register("LOCAL-ANALYTICS-MODIFY-ROUNDTRIP", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"},
          requires_writes=True, tags={"local"})
def test_analytics_modify_roundtrip(dut: DUT, spec) -> None:
    """A real change, not the identity write 6-1-6 and 4-1-7 make.

    For a tt:CellMotionEngine module, Sensitivity is moved to another value
    inside its options and read back; for a tt:CellMotionDetector rule, the
    ActiveCells are cut to the top half of the layout and read back
    unchanged, through GetRules and the analytics configuration. Both are
    restored afterwards.
    """
    import base64
    from ..runtime.raw_soap import TT_NS
    _require_caps(dut, "RuleSupport", "AnalyticsModuleSupport")
    token = _first_analytics_config_token(dut)
    modules = [m for m in _modules(dut, token) if m.get("Type", "").endswith("CellMotionEngine")]
    rules = [r for r in _rules(dut, token) if r.get("Type", "").endswith("CellMotionDetector")]
    if not modules or not rules:
        pytest.skip("No CellMotionEngine module with a CellMotionDetector rule")
    m0, r0 = modules[0], rules[0]
    simple, _ = _items(m0)
    layout = m0.find(f".//{{{TT_NS}}}CellLayout")
    assert "Sensitivity" in simple and layout is not None, (
        "CellMotionEngine module lacks Sensitivity or a CellLayout")
    cols, rows = int(layout.get("Columns")), int(layout.get("Rows"))

    def set_simple(el, name, value):
        for si in el.iter(f"{{{TT_NS}}}SimpleItem"):
            if si.get("Name") == name:
                si.set("Value", value)
                return
        params = el.find(f"{{{TT_NS}}}Parameters")
        from lxml import etree
        si = etree.SubElement(params, f"{{{TT_NS}}}SimpleItem")
        si.set("Name", name)
        si.set("Value", value)

    import copy
    old_sens = simple["Sensitivity"]
    new_sens = "25" if old_sens != "25" else "75"
    m1 = copy.deepcopy(m0)
    set_simple(m1, "Sensitivity", new_sens)

    bits = [1 if i < (rows // 2) * cols else 0 for i in range(rows * cols)]
    packed = bytearray()
    for i in range(0, len(bits), 8):
        b = 0
        for j, v in enumerate(bits[i:i + 8]):
            b |= v << (7 - j)
        packed.append(b)
    raw = _packbits(bytes(packed))
    want_cells = base64.b64encode(raw).decode()
    r1 = copy.deepcopy(r0)
    set_simple(r1, "ActiveCells", want_cells)
    try:
        _modify(dut, "ModifyAnalyticsModules", token, "AnalyticsModule", [m1])
        _modify(dut, "ModifyRules", token, "Rule", [r1])
        got_m = {m.get("Name"): m for m in _modules(dut, token)}[m0.get("Name")]
        assert _items(got_m)[0].get("Sensitivity") == new_sens, (
            f"Sensitivity set to {new_sens} reads back as "
            f"{_items(got_m)[0].get('Sensitivity')}")
        got_r = {r.get("Name"): r for r in _rules(dut, token)}[r0.get("Name")]
        got_cells = _items(got_r)[0].get("ActiveCells")
        assert got_cells is not None, "Rule lost its ActiveCells"
        assert _unpack_cells(got_cells, rows * cols) == bits, (
            "ActiveCells read back as a different area from the one written")
        _compare_with_configuration(dut, token, "RuleEngineConfiguration", "Rule", got_r)
        _compare_with_configuration(
            dut, token, "AnalyticsEngineConfiguration", "AnalyticsModule", got_m)
    finally:
        _modify(dut, "ModifyAnalyticsModules", token, "AnalyticsModule", [m0])
        _modify(dut, "ModifyRules", token, "Rule", [r0])


def _packbits(data: bytes) -> bytes:
    """PackBits (TIFF 6.0 §9), literal runs only -- always valid input."""
    out = bytearray()
    for i in range(0, len(data), 128):
        chunk = data[i:i + 128]
        out.append(len(chunk) - 1)
        out += chunk
    return bytes(out)


def _unpack_cells(b64: str, n: int) -> list[int]:
    import base64
    src = base64.b64decode(b64)
    out = bytearray()
    i = 0
    while i < len(src):
        h = src[i]
        i += 1
        if h < 128:
            out += src[i:i + h + 1]
            i += h + 1
        elif h > 128:
            out += bytes([src[i]]) * (257 - h)
            i += 1
    bits = []
    for byte in out:
        for j in range(8):
            bits.append((byte >> (7 - j)) & 1)
    return bits[:n]
