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

import copy

import pytest
from lxml import etree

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
#
# Requests are built as lxml elements, never by pasting strings: a
# configuration token is an opaque xs:string from the device, and a Rule or
# AnalyticsModule sent back carries QName-valued attributes whose prefixes
# must stay bound when it is lifted out of the response.

# Fault subcodes that mean "this operation does not exist here" rather than
# "your arguments were wrong". UnknownAction is not an ONVIF subcode at all,
# but a device answering it is saying the same thing.
_NOT_IMPLEMENTED = ("actionnotsupported", "unknownaction", "methodnotsupported")

_TT = "http://www.onvif.org/ver10/schema"
_NSMAP = {"tan": _ANALYTICS_NS, "tt": _TT}

# Rows x Columns of a cell layout this suite will write. The ONVIF example
# grids are tens of cells a side; a device claiming more than this is not one
# whose motion area we can sensibly rewrite, and the bitmap is allocated
# from those two numbers.
_MAX_CELLS = 64 * 64


def _not_implemented(exc) -> bool:
    return any(any(m in (c or "").lower() for m in _NOT_IMPLEMENTED)
               for c in getattr(exc, "subcodes", ()) or (exc.subcode,))


def _el(local: str, ns: str = _ANALYTICS_NS, text: str | None = None,
        **attrib: str):
    e = etree.Element(f"{{{ns}}}{local}", nsmap=_NSMAP)
    for k, v in attrib.items():
        e.set(k, v)
    if text is not None:
        e.text = text
    return e


def _token_el(token: str):
    return _el("ConfigurationToken", text=token)


def _ana(dut: DUT, op: str, *children):
    """Call ``tan:<op>`` and return its ``tan:<op>Response`` element.

    A reply whose body is not that element is a failure, not a success: an
    empty body or another operation's answer proves nothing about ``op``.
    """
    from ..runtime.raw_soap import raw_soap_call
    req = _el(op)
    for c in children:
        req.append(c)
    body = raw_soap_call(dut, "analytics", etree.tostring(req))
    resp = body.find(f"{{{_ANALYTICS_NS}}}{op}Response")
    assert resp is not None, (
        f"{op} answered without a tan:{op}Response in the SOAP body")
    return resp


def _analytics_caps(dut: DUT) -> dict[str, bool]:
    """tan:Capabilities attributes as booleans; absent means false."""
    resp = _ana(dut, "GetServiceCapabilities")
    caps = resp.find(f"{{{_ANALYTICS_NS}}}Capabilities")
    assert caps is not None, "GetServiceCapabilitiesResponse has no tan:Capabilities"
    return {k: _xml_bool(v) for k, v in caps.attrib.items()}


def _xml_bool(v: str | None) -> bool:
    """xs:boolean: "true" and "1" are true; anything else, and absent, false."""
    return (v or "").strip() in ("true", "1")


def _qname(el, value: str | None) -> str | None:
    """A QName-valued attribute of ``el`` as ``{namespace}local``.

    Resolved against the prefixes in scope at ``el``, so ``tt:X`` and
    ``onvif:X`` bound to the same namespace compare equal, and two prefixes
    bound to different namespaces do not. An unbound prefix is kept visibly
    unresolved rather than guessed.
    """
    if value is None:
        return None
    value = value.strip()
    prefix, _, local = value.rpartition(":")
    ns = el.nsmap.get(prefix or None)
    if ns is None:
        return f"{{?{prefix}}}{local}" if prefix else local
    return f"{{{ns}}}{local}"


def _items(el) -> tuple[list[tuple[str, str]], list[str]]:
    """([(SimpleItem Name, Value)], [ElementItem Name]) under Parameters.

    Lists, not dicts: a repeated item is a difference to report, not
    something to collapse into its last occurrence.
    """
    simple: list[tuple[str, str]] = []
    elements: list[str] = []
    params = el.find(f"{{{_TT}}}Parameters")
    if params is None:
        return simple, elements
    for si in params.findall(f"{{{_TT}}}SimpleItem"):
        simple.append((si.get("Name"), si.get("Value")))
    for ei in params.findall(f"{{{_TT}}}ElementItem"):
        elements.append(ei.get("Name"))
    return simple, elements


def _simple(el, name: str) -> str | None:
    values = [v for n, v in _items(el)[0] if n == name]
    assert len(values) <= 1, f"SimpleItem {name!r} appears {len(values)} times"
    return values[0] if values else None


def _descriptions(container, tag: str) -> dict[str, tuple[set[str], set[str], bool]]:
    """Expanded Name -> (SimpleItemDescription names, ElementItemDescription names, fixed)."""
    out = {}
    for d in container.iter(f"{{{_TT}}}{tag}"):
        params = d.find(f"{{{_TT}}}Parameters")
        simple: set[str] = set()
        elems: set[str] = set()
        if params is not None:
            simple = {x.get("Name") for x in params.findall(f"{{{_TT}}}SimpleItemDescription")}
            elems = {x.get("Name") for x in params.findall(f"{{{_TT}}}ElementItemDescription")}
        out[_qname(d, d.get("Name"))] = (simple, elems, _xml_bool(d.get("fixed")))
    return out


def _identity(el) -> tuple[str | None, str | None]:
    return el.get("Name"), _qname(el, el.get("Type"))


def _find(elements, ident):
    found = [e for e in elements if _identity(e) == ident]
    return found[0] if found else None


def _config_tokens(dut: DUT) -> list[str]:
    try:
        configs = dut.media.GetVideoAnalyticsConfigurations() or []
    except Exception as exc:
        pytest.skip(f"GetVideoAnalyticsConfigurations failed: {exc}")
    tokens = [c.token for c in configs if getattr(c, "token", None)]
    if not tokens:
        pytest.skip("DUT has no VideoAnalyticsConfigurations")
    return tokens


def _rules(dut: DUT, token: str):
    return _ana(dut, "GetRules", _token_el(token)).findall(f"{{{_ANALYTICS_NS}}}Rule")


def _modules(dut: DUT, token: str):
    return _ana(dut, "GetAnalyticsModules", _token_el(token)).findall(
        f"{{{_ANALYTICS_NS}}}AnalyticsModule")


def _supported_rules(dut: DUT, token: str):
    return _descriptions(_ana(dut, "GetSupportedRules", _token_el(token)),
                         "RuleDescription")


def _supported_modules(dut: DUT, token: str):
    return _descriptions(_ana(dut, "GetSupportedAnalyticsModules", _token_el(token)),
                         "AnalyticsModuleDescription")


def _check_against_descriptions(kind: str, el, desc) -> None:
    name, typ = _identity(el)
    assert typ in desc, (
        f"{kind} {name!r} has Type {el.get('Type')!r}, which is not the Name "
        f"of any description the device returned ({sorted(desc)})"
    )
    simple, elements = _items(el)
    d_simple, d_elems, _ = desc[typ]
    extra = sorted({n for n, _ in simple} - d_simple)
    assert not extra, f"{kind} {name!r} carries SimpleItems {extra} its description does not declare"
    extra = sorted(set(elements) - d_elems)
    assert not extra, f"{kind} {name!r} carries ElementItems {extra} its description does not declare"


def _request_copy(el, local: str, empty_parameters: bool = False):
    """``el`` lifted out of a response as ``tan:<local>``.

    Every namespace in scope at ``el`` is declared on the copy, so a prefix
    that appears only inside the Type attribute's value -- declared on some
    ancestor in the response -- is still bound once the copy stands alone.
    """
    nsmap = dict(el.nsmap)
    nsmap.update({k: v for k, v in _NSMAP.items() if k not in nsmap})
    c = etree.Element(f"{{{_ANALYTICS_NS}}}{local}", nsmap=nsmap)
    for k, v in el.attrib.items():
        c.set(k, v)
    if empty_parameters:
        etree.SubElement(c, f"{{{_TT}}}Parameters")
    else:
        for child in el:
            c.append(copy.deepcopy(child))
    return c


def _modify(dut: DUT, op: str, token: str, local: str, elements) -> None:
    _ana(dut, op, _token_el(token), *elements)


def _require_caps(dut: DUT, *flags: str) -> dict[str, bool]:
    caps = _analytics_caps(dut)
    for f in flags:
        if not caps.get(f):
            pytest.skip(f"DUT does not advertise {f}")
    return caps


def _compare_with_configuration(dut: DUT, token: str, section: str,
                                tag: str, expected) -> None:
    """The configuration's copy of a rule/module must match the service's."""
    from ..runtime import services
    from ..runtime.raw_soap import raw_soap_call
    media_ns = services.get("media").namespace
    req = etree.Element(f"{{{media_ns}}}GetVideoAnalyticsConfiguration",
                        nsmap={"trt": media_ns})
    etree.SubElement(req, f"{{{media_ns}}}ConfigurationToken").text = token
    body = raw_soap_call(dut, "media", etree.tostring(req))
    cfg = body.find(f".//{{{media_ns}}}Configuration")
    assert cfg is not None, "GetVideoAnalyticsConfiguration returned no Configuration"
    assert cfg.get("token") == token, "Configuration token differs from the one asked for"
    sec = cfg.find(f"{{{_TT}}}{section}")
    assert sec is not None, f"Configuration has no {section}"
    ident = _identity(expected)
    found = _find(sec.findall(f"{{{_TT}}}{tag}"), ident)
    assert found is not None, (
        f"{section} has no {tag} named {ident[0]!r} of type {expected.get('Type')!r}")
    s_exp, e_exp = _items(expected)
    s_got, e_got = _items(found)
    assert sorted(s_got) == sorted(s_exp), (
        f"{tag} {ident[0]!r}: configuration's SimpleItems {s_got} differ from "
        f"the analytics service's {s_exp}")
    assert sorted(e_got) == sorted(e_exp), (
        f"{tag} {ident[0]!r}: configuration's ElementItems {e_got} differ from "
        f"the analytics service's {e_exp}")


@register("ANALYTICS-6-1-3", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"})
def test_analytics_get_rules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-6-1-3 — GET RULES.

    For every analytics configuration: each rule's Type is a supported rule,
    every fixed rule is present, and a rule carries only the parameters its
    description declares. The spec lists the configurations through Media2
    (Annex A.1); the Media (ver10) list is what every other case here uses.
    """
    _require_caps(dut, "RuleSupport")
    for token in _config_tokens(dut):
        supported = _supported_rules(dut, token)
        rules = _rules(dut, token)
        for r in rules:
            _check_against_descriptions("Rule", r, supported)
        present = {_identity(r)[1] for r in rules}
        for name, (_, _, fixed) in supported.items():
            if fixed:
                assert name in present, (
                    f"{token}: rule type {name} is described as fixed, but "
                    f"GetRules returns no rule of that type")


def _modify_case(dut: DUT, op: str, local: str, list_fn, supported_fn,
                 section: str) -> None:
    """6-1-6 / 4-1-7, existing-object branch: Name and Type with an EMPTY
    Parameters element, as the procedures specify, then read back through
    the analytics service and the configuration. The object is put back as
    it was read whatever happens."""
    for token in _config_tokens(dut):
        objs = list_fn(dut, token)
        if objs:
            break
    else:
        pytest.skip(f"DUT has no existing {local} to modify")
    original = objs[0]
    ident = _identity(original)
    supported = supported_fn(dut, token)
    assert ident[1] in supported, (
        f"{local} {ident[0]!r} has a Type no description names")
    try:
        _modify(dut, op, token, local,
                [_request_copy(original, local, empty_parameters=True)])
        modified = _find(list_fn(dut, token), ident)
        assert modified is not None, (
            f"{local} {ident[0]!r} of its original type is gone after {op}")
        _check_against_descriptions(local, modified, supported)
        _compare_with_configuration(dut, token, section, local, modified)
    finally:
        _modify(dut, op, token, local, [_request_copy(original, local)])


@register("ANALYTICS-6-1-6", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"},
          requires_writes=True)
def test_analytics_modify_rules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-6-1-6 — MODIFY RULES.

    Only the "existing rule" branch: creating a rule to modify is not
    covered.
    """
    _require_caps(dut, "RuleSupport", "RuleOptionsSupported")
    _modify_case(dut, "ModifyRules", "Rule", _rules, _supported_rules,
                 "RuleEngineConfiguration")


@register("ANALYTICS-4-1-7", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"},
          requires_writes=True)
def test_analytics_modify_modules(dut: DUT, spec) -> None:
    """ANALYTICS.html#tc.ANALYTICS-4-1-7 — MODIFY ANALYTICS MODULES.

    As 6-1-6, for an analytics module.
    """
    _require_caps(dut, "AnalyticsModuleSupport", "AnalyticsModuleOptionsSupported")
    _modify_case(dut, "ModifyAnalyticsModules", "AnalyticsModule", _modules,
                 _supported_modules, "AnalyticsEngineConfiguration")


_READ_PROBES = {
    "RuleSupport": ("GetSupportedRules", "GetRules"),
    "AnalyticsModuleSupport": ("GetSupportedAnalyticsModules", "GetAnalyticsModules"),
    "RuleOptionsSupported": ("GetRuleOptions",),
    "AnalyticsModuleOptionsSupported": ("GetAnalyticsModuleOptions",),
}


@register("LOCAL-ANALYTICS-CAPABILITY-OPS", profiles={"T", "M"}, mandatory=True,
          requires_services={"devicemgmt", "media", "analytics"},
          tags={"local"})
def test_analytics_capabilities_have_operations(dut: DUT, spec) -> None:
    """Every read a true Analytics capability promises must answer.

    RuleSupport promises the rule interface, AnalyticsModuleSupport the
    module interface, the two Options flags their Get*Options calls. Each
    is asked with a configuration token the device itself listed, so a fault
    of any kind is a failure; one that says the operation does not exist is
    labelled as such. Nothing is written: the Modify half of the promise is
    LOCAL-ANALYTICS-CAPABILITY-WRITE-OPS, behind --allow-writes.
    """
    from ..runtime.raw_soap import SoapFaultError
    caps = _analytics_caps(dut)
    flags = [f for f in _READ_PROBES if caps.get(f)]
    if not flags:
        pytest.skip("DUT advertises no Analytics rule or module capability")
    token = _config_tokens(dut)[0]
    problems = []
    for flag in flags:
        for op in _READ_PROBES[flag]:
            try:
                _ana(dut, op, _token_el(token))
            except SoapFaultError as exc:
                what = "not implemented" if _not_implemented(exc) else "faults"
                problems.append(f"{op} ({flag}=true) {what}: {exc}")
    assert not problems, (
        "Analytics capabilities promise operations the device does not "
        "answer:\n  " + "\n  ".join(problems))


@register("LOCAL-ANALYTICS-CAPABILITY-WRITE-OPS", profiles={"T", "M"},
          mandatory=True, requires_services={"devicemgmt", "media", "analytics"},
          requires_writes=True, tags={"local"})
def test_analytics_capabilities_have_write_operations(dut: DUT, spec) -> None:
    """ModifyRules / ModifyAnalyticsModules exist where their capability says.

    Each is asked to modify a rule/module that does not exist -- checked
    absent first -- in an otherwise valid request. A device that implements
    the call refuses the name; one that does not refuses the action, which
    is the failure. Accepting it is a failure too: there was nothing to
    modify. Gated on --allow-writes all the same, because a device that gets
    this wrong may write something.
    """
    from ..runtime.raw_soap import SoapFaultError
    caps = _analytics_caps(dut)
    token = _config_tokens(dut)[0]
    probes = []
    if caps.get("RuleSupport"):
        probes.append(("ModifyRules", "Rule", _rules, _supported_rules))
    if caps.get("AnalyticsModuleSupport"):
        probes.append(("ModifyAnalyticsModules", "AnalyticsModule", _modules,
                       _supported_modules))
    if not probes:
        pytest.skip("DUT advertises neither RuleSupport nor AnalyticsModuleSupport")
    problems = []
    for op, local, list_fn, supported_fn in probes:
        names = {e.get("Name") for e in list_fn(dut, token)}
        ghost = "onvif-tt-no-such-entry"
        while ghost in names:
            ghost += "-x"
        types = sorted(supported_fn(dut, token))
        if not types:
            continue
        ns, _, typ = types[0][1:].partition("}")
        el = etree.Element(f"{{{_ANALYTICS_NS}}}{local}",
                           nsmap={**_NSMAP, "x": ns})
        el.set("Name", ghost)
        el.set("Type", f"x:{typ}")
        etree.SubElement(el, f"{{{_TT}}}Parameters")
        try:
            _modify(dut, op, token, local, [el])
            problems.append(f"{op} accepted a {local} named {ghost!r}, "
                            f"which does not exist")
        except SoapFaultError as exc:
            if _not_implemented(exc):
                problems.append(f"{op} not implemented: {exc}")
    assert not problems, "\n".join(problems)


@register("LOCAL-ANALYTICS-MODIFY-ROUNDTRIP", profiles={"T", "M"}, mandatory=False,
          requires_services={"devicemgmt", "media", "analytics"},
          requires_writes=True, tags={"local"})
def test_analytics_modify_roundtrip(dut: DUT, spec) -> None:
    """A real change, not the empty write 6-1-6 and 4-1-7 make.

    For a tt:CellMotionEngine module, Sensitivity moves to another value its
    options allow; for a tt:CellMotionDetector rule, ActiveCells moves to a
    half of the layout it is not already. Both must read back exactly,
    through the analytics service and the configuration. Each object is put
    back on its own, and a failed restore is reported without hiding the
    failure that came first.
    """
    import base64
    _require_caps(dut, "RuleSupport", "AnalyticsModuleSupport")
    engine = f"{{{_TT}}}CellMotionEngine"
    detector = f"{{{_TT}}}CellMotionDetector"
    token = m0 = r0 = None
    for t in _config_tokens(dut):
        ms = [m for m in _modules(dut, t) if _identity(m)[1] == engine]
        rs = [r for r in _rules(dut, t) if _identity(r)[1] == detector]
        if ms and rs:
            token, m0, r0 = t, ms[0], rs[0]
            break
    if token is None:
        pytest.skip("No CellMotionEngine module with a CellMotionDetector rule")
    layout = m0.find(f".//{{{_TT}}}CellLayout")
    assert layout is not None, "CellMotionEngine module has no CellLayout"
    try:
        cols, rows = int(layout.get("Columns")), int(layout.get("Rows"))
    except (TypeError, ValueError):
        raise AssertionError("CellLayout Columns/Rows are not integers")
    assert cols > 0 and rows > 0, f"CellLayout is {cols}x{rows}"
    if cols * rows > _MAX_CELLS:
        pytest.skip(f"CellLayout {cols}x{rows} is larger than this test writes")

    old_sens = _simple(m0, "Sensitivity")
    assert old_sens is not None, "CellMotionEngine module has no Sensitivity"
    new_sens = _pick_sensitivity(dut, token, int(old_sens))
    old_cells_b64 = _simple(r0, "ActiveCells")
    old_bits = _unpack_cells(old_cells_b64, cols * rows) if old_cells_b64 else None
    half = (rows // 2) * cols
    bits = [1 if i < half else 0 for i in range(cols * rows)]
    if bits == old_bits:
        bits = [1 - b for b in bits]
    assert bits != old_bits and any(bits)
    want_cells = base64.b64encode(_packbits(_pack_bits(bits))).decode()

    m1 = _request_copy(m0, "AnalyticsModule")
    if new_sens is not None:
        _set_simple(m1, "Sensitivity", str(new_sens))
    r1 = _request_copy(r0, "Rule")
    _set_simple(r1, "ActiveCells", want_cells)

    failure: Exception | None = None
    try:
        _modify(dut, "ModifyAnalyticsModules", token, "AnalyticsModule", [m1])
        _modify(dut, "ModifyRules", token, "Rule", [r1])
        got_m = _find(_modules(dut, token), _identity(m0))
        assert got_m is not None, "Module gone after ModifyAnalyticsModules"
        if new_sens is not None:
            assert _simple(got_m, "Sensitivity") == str(new_sens), (
                f"Sensitivity set to {new_sens} reads back as "
                f"{_simple(got_m, 'Sensitivity')}")
        got_r = _find(_rules(dut, token), _identity(r0))
        assert got_r is not None, "Rule gone after ModifyRules"
        got_cells = _simple(got_r, "ActiveCells")
        assert got_cells is not None, "Rule lost its ActiveCells"
        assert _unpack_cells(got_cells, cols * rows) == bits, (
            "ActiveCells read back as a different area from the one written")
        _compare_with_configuration(dut, token, "RuleEngineConfiguration", "Rule", got_r)
        _compare_with_configuration(
            dut, token, "AnalyticsEngineConfiguration", "AnalyticsModule", got_m)
    except Exception as exc:  # noqa: BLE001 -- re-raised below
        failure = exc
    cleanup = []
    for op, local, el in (("ModifyAnalyticsModules", "AnalyticsModule", m0),
                          ("ModifyRules", "Rule", r0)):
        try:
            _modify(dut, op, token, local, [_request_copy(el, local)])
        except Exception as exc:  # noqa: BLE001 -- each restore on its own
            cleanup.append(f"restoring {local} {el.get('Name')!r}: {exc}")
    if failure is not None:
        if cleanup and isinstance(failure, Exception):
            raise AssertionError(
                f"{failure}\nCleanup also failed:\n  " + "\n  ".join(cleanup)
            ) from failure
        raise failure
    assert not cleanup, ("The test passed but the DUT was not restored:\n  "
                         + "\n  ".join(cleanup))


def _pick_sensitivity(dut: DUT, token: str, current: int) -> int | None:
    """A Sensitivity the module's options allow, other than ``current``.

    0-100 is the range the Analytics spec gives CellMotionEngine; options,
    where the device offers them, narrow it. None when no other value is
    allowed, and then Sensitivity is left alone.
    """
    from ..runtime.raw_soap import SoapFaultError
    lo, hi = 0, 100
    if _analytics_caps(dut).get("AnalyticsModuleOptionsSupported"):
        try:
            resp = _ana(dut, "GetAnalyticsModuleOptions",
                        _el("Type", text="tt:CellMotionEngine"), _token_el(token))
        except SoapFaultError:
            resp = None
        for o in (resp.findall(f"{{{_ANALYTICS_NS}}}Options") if resp is not None else []):
            r = o.find(f"{{{_TT}}}IntRange")
            if o.get("Name") == "Sensitivity" and r is not None:
                lo = int(r.findtext(f"{{{_TT}}}Min"))
                hi = int(r.findtext(f"{{{_TT}}}Max"))
    for v in (lo + (hi - lo) // 4, lo + 3 * (hi - lo) // 4, lo, hi):
        if lo <= v <= hi and v != current:
            return v
    return None


def _set_simple(el, name: str, value: str) -> None:
    params = el.find(f"{{{_TT}}}Parameters")
    if params is None:
        params = etree.SubElement(el, f"{{{_TT}}}Parameters")
    for si in params.findall(f"{{{_TT}}}SimpleItem"):
        if si.get("Name") == name:
            si.set("Value", value)
            return
    si = etree.SubElement(params, f"{{{_TT}}}SimpleItem")
    si.set("Name", name)
    si.set("Value", value)


def _pack_bits(bits: list[int]) -> bytes:
    """Cells to bytes, first cell in the top bit (Analytics spec Annex B)."""
    out = bytearray((len(bits) + 7) // 8)
    for i, b in enumerate(bits):
        if b:
            out[i // 8] |= 0x80 >> (i % 8)
    return bytes(out)


def _packbits(data: bytes) -> bytes:
    """PackBits (TIFF 6.0 §9), literal runs only -- always valid input."""
    out = bytearray()
    for i in range(0, len(data), 128):
        chunk = data[i:i + 128]
        out.append(len(chunk) - 1)
        out += chunk
    return bytes(out)


def _unpack_cells(b64: str, n: int) -> list[int]:
    """ActiveCells back to ``n`` cells, strictly.

    The decoded bitmap must be exactly ceil(n/8) bytes; a truncated run, a
    missing repeat byte or bytes past the grid are errors, and nothing is
    expanded past the grid's size.
    """
    import base64
    import binascii
    want = (n + 7) // 8
    try:
        src = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AssertionError(f"ActiveCells is not base64: {exc}") from None
    out = bytearray()
    i = 0
    while i < len(src):
        h = src[i]
        i += 1
        if h < 128:
            run = src[i:i + h + 1]
            assert len(run) == h + 1, "ActiveCells ends inside a literal run"
            i += h + 1
        elif h > 128:
            assert i < len(src), "ActiveCells ends before a repeat run's byte"
            run = bytes([src[i]]) * (257 - h)
            i += 1
        else:
            continue
        assert len(out) + len(run) <= want, (
            f"ActiveCells decodes past the {n}-cell grid ({want} bytes)")
        out += run
    assert len(out) == want, (
        f"ActiveCells decodes to {len(out)} bytes; a {n}-cell grid is {want}")
    return [(out[k // 8] >> (7 - k % 8)) & 1 for k in range(n)]
