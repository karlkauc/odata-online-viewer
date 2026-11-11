"""Large documents: lookups that used to be quadratic in the members of a type.

Real-world triggers: Dataverse/Dynamics ``systemuser`` with thousands of
partnered navigations (V4), SAP services where every entity has associations
to a few hub types (V2 association sets), and SAP CDS annotations with one
``<Annotations>`` block per property. The edge-case tests pin the semantics
the indexes must keep (first match wins, property before navigation, no
duplicate bindings); the timing tests use bounds the old scans missed by an
order of magnitude (about 20 s each before, under 1.5 s now on a laptop).
"""

from __future__ import annotations

import time

from app.odata.csdl_parser import parse_metadata

V4_HEAD = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<edmx:Edmx Version="4.0" xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx"><edmx:DataServices>'
    '<Schema Namespace="NS" Alias="self" xmlns="http://docs.oasis-open.org/odata/ns/edm">'
)
V4_TAIL = "</Schema></edmx:DataServices></edmx:Edmx>"
V2_HEAD = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<edmx:Edmx Version="1.0" xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx" '
    'xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata" '
    'xmlns:sap="http://www.sap.com/Protocols/SAPData">'
    '<edmx:DataServices m:DataServiceVersion="2.0">'
    '<Schema Namespace="NS" xmlns="http://schemas.microsoft.com/ado/2008/09/edm">'
)
V2_TAIL = "</Schema></edmx:DataServices></edmx:Edmx>"


def _types(model):
    return {t.qualified_name: t for s in model.schemas for t in s.entity_types}


def _sets(model):
    return {es.name: es for s in model.schemas for c in s.containers for es in c.entity_sets}


# --- Semantics the indexes must keep ------------------------------------------


def test_partner_resolves_to_the_first_navigation_of_that_name() -> None:
    doc = (
        V4_HEAD
        + '<EntityType Name="Hub"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.Int32"/>'
        '<NavigationProperty Name="back" Type="Collection(self.Leaf)" Partner="hub"/>'
        '<NavigationProperty Name="back" Type="self.Leaf" Nullable="false"/></EntityType>'
        '<EntityType Name="Leaf"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.Int32"/>'
        '<NavigationProperty Name="hub" Type="self.Hub" Partner="back"/>'
        '<NavigationProperty Name="nowhere" Type="self.Missing" Partner="x"/></EntityType>' + V4_TAIL
    )
    leaf = _types(parse_metadata(doc.encode()).model)["NS.Leaf"]
    navs = {n.name: n for n in leaf.navigation_properties}
    assert navs["hub"].source_multiplicity == "*"  # the first "back", a collection
    assert navs["nowhere"].source_multiplicity is None


def test_external_annotation_prefers_property_over_navigation_of_same_name() -> None:
    doc = (
        V4_HEAD
        + '<EntityType Name="T"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.Int32"/>'
        '<Property Name="X" Type="Edm.String"/><NavigationProperty Name="X" Type="self.T"/></EntityType>'
        '<EntityContainer Name="C"><EntitySet Name="Ts" EntityType="self.T"/></EntityContainer>'
        '<Annotations Target="self.T/X"><Annotation Term="Core.Description" String="the property"/></Annotations>'
        '<Annotations Target="self.T/X"><Annotation Term="Common.Label" String="X label"/></Annotations>'
        '<Annotations Target="self.C/Ts"><Annotation Term="Common.Label" String="All Ts"/></Annotations>'
        '<Annotations Target="self.T/Nope"><Annotation Term="Common.Label" String="?"/></Annotations>'
        + V4_TAIL
    )
    model = parse_metadata(doc.encode()).model
    t = _types(model)["NS.T"]
    prop = next(p for p in t.properties if p.name == "X")
    assert prop.description == "the property" and prop.label == "X label"
    assert t.navigation_properties[0].annotations == []
    assert _sets(model)["Ts"].label == "All Ts"
    assert any("annotation target NS.T/Nope" in n for n in model.notices)


def test_v2_association_sets_bind_inherited_navigations_once() -> None:
    doc = (
        V2_HEAD
        + '<EntityType Name="Base"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.String"/>'
        '<NavigationProperty Name="to_User" Relationship="NS.A" FromRole="Src" ToRole="Hub"/></EntityType>'
        '<EntityType Name="Derived" BaseType="NS.Base"/>'
        '<EntityType Name="User"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.String"/>'
        '<NavigationProperty Name="to_Items" Relationship="NS.A" FromRole="Hub" ToRole="Src"/></EntityType>'
        '<Association Name="A"><End Type="NS.Base" Multiplicity="*" Role="Src"/>'
        '<End Type="NS.User" Multiplicity="0..1" Role="Hub"/></Association>'
        '<EntityContainer Name="C" m:IsDefaultEntityContainer="true">'
        '<EntitySet Name="Items" EntityType="NS.Derived"/><EntitySet Name="Users" EntityType="NS.User"/>'
        '<AssociationSet Name="A1" Association="NS.A"><End EntitySet="Items" Role="Src"/><End EntitySet="Users" Role="Hub"/></AssociationSet>'
        '<AssociationSet Name="A2" Association="NS.A"><End EntitySet="Items" Role="Src"/><End EntitySet="Users" Role="Hub"/></AssociationSet>'
        "</EntityContainer>" + V2_TAIL
    )
    sets = _sets(parse_metadata(doc.encode()).model)
    assert [(b.path, b.target) for b in sets["Items"].navigation_bindings] == [("to_User", "Users")]
    assert [(b.path, b.target) for b in sets["Users"].navigation_bindings] == [("to_Items", "Items")]


# --- Shapes that used to be quadratic -----------------------------------------


def _v4_hub_document(leaves: int) -> bytes:
    parts = [
        V4_HEAD,
        '<EntityType Name="User"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.Guid"/>',
    ]
    for i in range(leaves):
        for k in range(5):
            parts.append(
                f'<NavigationProperty Name="lk_e{i}_{k}" Type="Collection(self.E{i})" Partner="by{k}"/>'
            )
    parts.append("</EntityType>")
    for i in range(leaves):
        parts.append(
            f'<EntityType Name="E{i}"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.Guid"/>'
        )
        for k in range(5):
            parts.append(
                f'<NavigationProperty Name="by{k}" Type="self.User" Nullable="false" Partner="lk_e{i}_{k}"/>'
            )
        parts.append("</EntityType>")
    parts.append(V4_TAIL)
    return "".join(parts).encode()


def _v2_hub_document(leaves: int) -> bytes:
    parts = [V2_HEAD]
    hub_navs = "".join(
        f'<NavigationProperty Name="to_E{i}_{k}" Relationship="NS.A{i}_{k}" FromRole="H{i}_{k}" ToRole="S{i}_{k}"/>'
        for i in range(leaves)
        for k in range(4)
    )
    parts.append(
        f'<EntityType Name="User"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.String"/>{hub_navs}</EntityType>'
    )
    for i in range(leaves):
        navs = "".join(
            f'<NavigationProperty Name="to_User{k}" Relationship="NS.A{i}_{k}" FromRole="S{i}_{k}" ToRole="H{i}_{k}"/>'
            for k in range(4)
        )
        parts.append(
            f'<EntityType Name="E{i}"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.String"/>{navs}</EntityType>'
        )
        for k in range(4):
            parts.append(
                f'<Association Name="A{i}_{k}"><End Type="NS.E{i}" Multiplicity="*" Role="S{i}_{k}"/>'
                f'<End Type="NS.User" Multiplicity="0..1" Role="H{i}_{k}"/></Association>'
            )
    parts.append(
        '<EntityContainer Name="C" m:IsDefaultEntityContainer="true"><EntitySet Name="Users" EntityType="NS.User"/>'
    )
    for i in range(leaves):
        parts.append(f'<EntitySet Name="E{i}s" EntityType="NS.E{i}"/>')
        for k in range(4):
            parts.append(
                f'<AssociationSet Name="A{i}_{k}s" Association="NS.A{i}_{k}">'
                f'<End EntitySet="E{i}s" Role="S{i}_{k}"/><End EntitySet="Users" Role="H{i}_{k}"/></AssociationSet>'
            )
    parts.append("</EntityContainer>" + V2_TAIL)
    return "".join(parts).encode()


def _wide_type_document(width: int) -> bytes:
    props = "".join(f'<Property Name="F{j}" Type="Edm.String"/>' for j in range(width))
    blocks = "".join(
        f'<Annotations Target="self.Wide/F{j}"><Annotation Term="Common.Label" String="Field {j}"/></Annotations>'
        for j in range(width)
    )
    return (
        V4_HEAD
        + f'<EntityType Name="Wide"><Key><PropertyRef Name="F0"/></Key>{props}</EntityType>'
        + blocks
        + V4_TAIL
    ).encode()


def _timed(data: bytes):
    started = time.perf_counter()
    model = parse_metadata(data).model
    return model, time.perf_counter() - started


def test_v4_hub_type_with_thousands_of_partners_parses_in_linear_time() -> None:
    model, seconds = _timed(_v4_hub_document(4000))  # User has 20,000 partnered navigations
    types = _types(model)
    assert len(types["NS.User"].navigation_properties) == 20_000
    assert types["NS.E3999"].navigation_properties[4].source_multiplicity == "*"
    assert types["NS.User"].navigation_properties[-1].source_multiplicity == "1"
    assert seconds < 8, f"{seconds:.1f}s"


def test_v2_hub_type_in_thousands_of_association_sets_parses_in_linear_time() -> None:
    model, seconds = _timed(_v2_hub_document(3000))  # 12,000 association sets on Users
    users = _sets(model)["Users"]
    assert len(users.navigation_bindings) == 12_000
    assert users.navigation_bindings[-1].path == "to_E2999_3"
    assert _sets(model)["E7s"].navigation_bindings[2].target == "Users"
    assert seconds < 8, f"{seconds:.1f}s"


def test_one_annotations_block_per_property_of_a_wide_type() -> None:
    model, seconds = _timed(_wide_type_document(20_000))
    wide = _types(model)["NS.Wide"]
    assert wide.properties[19_999].label == "Field 19999"
    assert seconds < 5, f"{seconds:.1f}s"
