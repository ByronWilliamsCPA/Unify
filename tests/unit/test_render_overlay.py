"""The overlay tool draws what the DOM says, and nothing in the DOM can act through it."""

from __future__ import annotations

import base64
import math
import re
import traceback
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from itertools import combinations, pairwise
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from foundry_unify.contracts.output import (
    AudioFields,
    BoundingBox,
    DoclingDOM,
    ElementType,
    LayoutElement,
    PageDOM,
    PageStatus,
    ParasiticType,
    ProcessingMetadata,
    ProcessingStatus,
    ProcessingTier,
    ProcessingWarning,
    SourceInfo,
    TableStructure,
    WarningCode,
)
from foundry_unify.core.exceptions import (
    ConfigurationError,
    ResourceNotFoundError,
    ValidationError,
)
from tools.render_overlay import (
    DocumentFacts,
    load_dom,
    main,
    render_overlay,
    render_page,
)

EXAMPLES = Path(__file__).parents[2] / "docs" / "schemas" / "examples"
SVG = "{http://www.w3.org/2000/svg}"
# The smallest bytes the tool takes for a PNG; the content is never decoded here.
PNG = b"\x89PNG\r\n\x1a\nrest of the image"
ALLOWED_TAGS = {
    "svg",
    "defs",
    "pattern",
    "marker",
    "line",
    "path",
    "rect",
    "g",
    "title",
    "text",
    "image",
    "circle",
}
HOSTILE = (
    '"><script>alert(1)</script><image href="http://evil.example/x" onload="x()"/>'
    "]]> <!-- & <?xml-stylesheet href='http://evil.example/s.css'?>"
    " url(http://evil.example/u) <foreignObject><a xlink:href='javascript:x()'>"
)
CONTROLS = "\x00\x01\x08\x0b\x0c\x0e\x1f\ufffe\uffff\u202e\u2066"


def box(left: float, top: float, right: float, bottom: float) -> BoundingBox:
    return BoundingBox(left=left, top=top, right=right, bottom=bottom)


def element(order: int = 1, /, **fields: object) -> LayoutElement:
    defaults: dict[str, object] = {
        "element_id": f"p1-e{order}",
        "element_type": ElementType.TEXT,
        "text": f"words {order}",
        "bbox": box(72, 72 * order, 300, 72 * order + 20),
        "reading_order": order,
    }
    return LayoutElement.model_validate(defaults | fields)


def page(*elements: LayoutElement, number: int = 1, **fields: object) -> PageDOM:
    defaults: dict[str, object] = {"width": 612.0, "height": 792.0}
    given = {"page_number": number, "elements": list(elements)}
    return PageDOM.model_validate(defaults | given | fields)


def dom(*pages: PageDOM, **fields: object) -> DoclingDOM:
    defaults: dict[str, object] = {
        "document_id": "doc",
        "trace_id": "trace",
        "source_track": "document",
        "processing_status": ProcessingStatus.COMPLETE,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "metadata": ProcessingMetadata(
            processing_tier=ProcessingTier.STANDARD,
            requested_tier=ProcessingTier.STANDARD,
            page_count=len(pages),
            unify_version="0",
        ),
        "pages": list(pages),
    }
    return DoclingDOM.model_validate(defaults | fields)


def save(directory: Path, document: DoclingDOM) -> Path:
    path = directory / "DoclingDOM.json"
    path.write_text(document.model_dump_json(), encoding="utf-8")
    return path


def parse(svg: str) -> ET.Element:
    return ET.fromstring(svg)  # noqa: S314  (the SVG this repository just wrote)


def read(path: Path) -> ET.Element:
    return parse(path.read_text(encoding="utf-8"))


def draw(tmp_path: Path, *pages: PageDOM, **fields: object) -> list[ET.Element]:
    source = save(tmp_path, dom(*pages, **fields))
    return [read(path) for path in render_overlay(source, tmp_path / "out")]


def texts(root: ET.Element) -> list[str]:
    return [node.text or "" for node in root.iter(f"{SVG}text")]


def tips(root: ET.Element) -> list[str]:
    return [node.text or "" for node in root.iter(f"{SVG}title")]


def boxes(root: ET.Element, kind: str) -> list[ET.Element]:
    return [r for r in root.iter(f"{SVG}rect") if r.get("class") == kind]


def lines(root: ET.Element, kind: str) -> list[ET.Element]:
    return [p for p in root.iter(f"{SVG}path") if p.get("class") == kind]


def geometry(area: ET.Element) -> list[str]:
    return [area.get(name, "") for name in ("x", "y", "width", "height")]


def images_in(root: ET.Element) -> list[str]:
    return [node.get("href", "") for node in root.iter(f"{SVG}image")]


def badges(root: ET.Element) -> dict[str, tuple[float, float, float, float]]:
    """Text and rectangle of every tag on the page."""
    found: dict[str, tuple[float, float, float, float]] = {}
    for group in root.iter(f"{SVG}g"):
        if group.get("class") == "badge":
            (area,) = group.findall(f"{SVG}rect")
            left, top, width, height = map(float, geometry(area))
            label = group.findtext(f"{SVG}text", "")
            found[label] = (left, top, left + width, top + height)
    return found


Point = tuple[float, float]
Area = tuple[float, float, float, float]


def heads(root: ET.Element) -> list[ET.Element]:
    """Every line that carries an arrow head."""
    return [node for node in root.iter(f"{SVG}path") if node.get("marker-mid")]


def vertices(path: ET.Element) -> tuple[Point, Point, Point]:
    """Start, middle and end of a line."""
    numbers: list[str] = re.findall(r"[-+\de.]+(?=[ ]|$)", path.get("d", ""))
    x1, y1, x2, y2, x3, y3 = map(float, numbers)
    return (x1, y1), (x2, y2), (x3, y3)


def holds(area: Area, point: Point) -> bool:
    """Whether a point lies in a rectangle or on its edge, as far as rounding goes."""
    left, top, right, bottom = area
    x, y = point
    return left - 0.01 <= x <= right + 0.01 and top - 0.01 <= y <= bottom + 0.01


def shared(first: Area, second: Area) -> float:
    """Area two rectangles have in common."""
    width = min(first[2], second[2]) - max(first[0], second[0])
    height = min(first[3], second[3]) - max(first[1], second[1])
    return max(width, 0.0) * max(height, 0.0)


def area_of(placed: LayoutElement) -> Area:
    assert placed.bbox is not None
    sides = placed.bbox
    return sides.left, sides.top, sides.right, sides.bottom


def drawn_after_the_tags(root: ET.Element, found: list[ET.Element]) -> bool:
    """Whether all of these are painted over every tag."""
    order = {node: index for index, node in enumerate(root.iter())}
    tags = [g for g in root.iter(f"{SVG}g") if g.get("class") == "badge"]
    last = max(order[node] for tag in tags for node in tag.iter())
    return bool(found) and min(order[node] for node in found) > last


def two_columns(
    rows: int, width: float, height: float, gap: float
) -> list[LayoutElement]:
    """Two lists side by side, read down the left one and then down the right one."""
    found: list[LayoutElement] = []
    for order in range(1, 2 * rows + 1):
        column, row = divmod(order - 1, rows)
        left = 72 + column * (width + 18)
        top = 100 + row * (height + gap)
        found.append(
            element(
                order,
                element_type=ElementType.LIST_ITEM,
                bbox=box(left, top, left + width, top + height),
            )
        )
    return found


# A crowded list in narrow columns, and an ordinary one with tight rows.
TWO_COLUMNS = [(4, 60.0, 10.0, 1.0), (14, 228.0, 11.0, 2.0)]


def tiny_grid(columns: int, rows: int) -> list[LayoutElement]:
    """Boxes far smaller than their tags, packed in the middle of the page."""
    found: list[LayoutElement] = []
    for order in range(1, columns * rows + 1):
        row, column = divmod(order - 1, columns)
        left, top = 280 + 22 * column, 300 + 7 * row
        found.append(element(order, bbox=box(left, top, left + 20, top + 5)))
    return found


def assert_inert(root: ET.Element) -> None:
    """No script, no handler and no reference to anything outside the file."""
    for node in root.iter():
        assert node.tag.removeprefix(SVG) in ALLOWED_TAGS
        for name, value in node.attrib.items():
            local = name.split("}")[-1]
            assert not local.lower().startswith("on")
            if local == "href":
                assert node.tag == f"{SVG}image"
                assert value.startswith(("data:image/png;base64,", "data:image/jpeg"))
            targets: list[str] = re.findall(r"url\(([^)]*)\)", value)
            assert all(target.startswith("#") for target in targets)


# Geometry


def test_boxes_are_drawn_as_top_left_origin_points(tmp_path: Path) -> None:
    (svg,) = draw(tmp_path, page(element(bbox=box(72, 30, 200, 45))))

    (area,) = boxes(svg, "body")

    assert geometry(area) == ["72", "30", "128", "15"]


def test_one_svg_per_page_named_by_page_number(tmp_path: Path) -> None:
    document = dom(page(number=7), page(number=2))

    written = render_overlay(save(tmp_path, document), tmp_path / "out")

    assert [path.name for path in written] == ["page_0002.svg", "page_0007.svg"]


def test_boxes_are_kept_on_the_page_with_their_sides_in_order(tmp_path: Path) -> None:
    wild = element(bbox=box(900, 900, -50, -1e300))

    (svg,) = draw(tmp_path, page(wild))

    (area,) = boxes(svg, "body")
    assert geometry(area) == ["0", "0", "612", "792"]
    assert "bbox: 900, 900, -50, -1e+300" in tips(svg)[0]


@pytest.mark.parametrize("width", [None, float("inf"), 1e-300, 1e300])
def test_a_page_without_a_usable_width_takes_it_from_its_boxes(
    tmp_path: Path, width: float | None
) -> None:
    document = dom(page(element(bbox=box(10, 10, 400, 30))))
    document.pages[0].width = width
    path = tmp_path / "DoclingDOM.json"
    # pydantic writes infinity as null, which is not what a hostile file would hold.
    raw = document.model_dump_json().replace(
        '"width":null', '"width":' + ("Infinity" if width else "null")
    )
    path.write_text(raw, encoding="utf-8")

    (written,) = render_overlay(path, tmp_path / "out")

    svg = read(written)
    (area,) = boxes(svg, "body")
    assert area.get("width") == "390"
    assert "inf" not in svg.get("viewBox", "inf")


def test_elements_without_a_box_are_listed(tmp_path: Path) -> None:
    spoken = element(
        bbox=None,
        audio_fields=AudioFields(start_ms=0, end_ms=900, speaker_label="Speaker 1"),
    )

    (svg,) = draw(tmp_path, page(spoken, width=None, height=None))

    assert not boxes(svg, "body")
    assert any("(no box)" in line for line in texts(svg))
    assert "words 1" in texts(svg)
    assert any("speaker: Speaker 1" in tip for tip in tips(svg))
    assert not any("arrows" in line for line in texts(svg))


def test_tags_of_neighbouring_boxes_do_not_cover_each_other(tmp_path: Path) -> None:
    rows = [
        element(n, bbox=box(78, 100 + 12 * n, 120, 110 + 12 * n)) for n in range(1, 9)
    ]

    (svg,) = draw(tmp_path, page(*rows))

    for a, b in combinations(badges(svg).values(), 2):
        apart = a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
        assert apart, (a, b)


def test_a_page_with_very_many_boxes_is_still_drawn(tmp_path: Path) -> None:
    many = [element(n, bbox=box(10, 10, 20, 20)) for n in range(1, 602)]

    (svg,) = draw(tmp_path, page(*many))

    assert len(badges(svg)) == 601


# Lines, heads and ties


@pytest.mark.parametrize("shape", TWO_COLUMNS)
def test_the_reading_order_joins_points_inside_the_boxes(
    tmp_path: Path, shape: tuple[int, float, float, float]
) -> None:
    rows = two_columns(*shape)

    (svg,) = draw(tmp_path, page(*rows))

    segments = lines(svg, "path")
    assert len(segments) == len(rows) - 1
    for segment, pair in zip(segments, pairwise(rows), strict=True):
        start, _, end = vertices(segment)
        assert holds(area_of(pair[0]), start)
        assert holds(area_of(pair[1]), end)


def test_arrow_heads_are_drawn_above_every_tag(tmp_path: Path) -> None:
    table = element(1, element_type=ElementType.TABLE)
    caption = element(2, element_type=ElementType.CAPTION, linked_to="p1-e1")

    (svg,) = draw(tmp_path, page(table, caption, element(3)))

    drawn = heads(svg)
    both = lines(svg, "path") + lines(svg, "link")
    assert [head.get("d") for head in drawn] == [line.get("d") for line in both]
    assert drawn_after_the_tags(svg, drawn)


@pytest.mark.parametrize("shape", TWO_COLUMNS)
def test_tags_leave_the_arrow_heads_of_a_list_uncovered(
    tmp_path: Path, shape: tuple[int, float, float, float]
) -> None:
    (svg,) = draw(tmp_path, page(*two_columns(*shape)))

    tags = badges(svg).values()
    for head in heads(svg):
        _, (x, y), _ = vertices(head)
        for left, top, right, bottom in tags:
            # A head is about 9 units long, so this much round its middle.
            apart = right <= x - 4 or x + 4 <= left or bottom <= y - 4 or y + 4 <= top
            assert apart, (x, y, left, top)


def test_a_tag_that_could_label_another_box_is_tied_to_its_own(tmp_path: Path) -> None:
    rows = tiny_grid(3, 5)

    (svg,) = draw(tmp_path, page(*rows))

    areas = {f"{e.reading_order} Text": area_of(e) for e in rows}
    tags = badges(svg)
    ties = [g for g in svg.iter(f"{SVG}g") if g.get("class") == "tie"]
    tied: set[str] = set()
    for tie in ties:
        (line,) = tie.findall(f"{SVG}line")
        (dot,) = tie.findall(f"{SVG}circle")
        start = float(line.get("x1", "")), float(line.get("y1", ""))
        end = float(line.get("x2", "")), float(line.get("y2", ""))
        # Packed tags may overlap, so the box the tie ends in says whose tie it is.
        (label,) = [name for name, area in areas.items() if holds(area, end)]
        assert holds(tags[label], start), label
        assert (float(dot.get("cx", "")), float(dot.get("cy", ""))) == end
        tied.add(label)
    ambiguous = {
        label
        for label, tag in tags.items()
        if 2 * shared(tag, areas[label]) < shared(tag, tag)
        and any(
            other != label and 10 * shared(tag, area) > shared(tag, tag)
            for other, area in areas.items()
        )
    }
    assert ambiguous
    assert ambiguous <= tied
    assert drawn_after_the_tags(svg, ties)


@pytest.mark.parametrize(
    "bbox",
    [box(100, 100, 400, 120), box(100, 100, 130, 112), box(0, 0, 40, 10)],
    ids=["paragraph", "page number", "corner"],
)
def test_a_tag_resting_on_a_box_that_stands_alone_needs_no_tie(
    tmp_path: Path, bbox: BoundingBox
) -> None:
    (svg,) = draw(tmp_path, page(element(bbox=bbox)))

    assert badges(svg)
    assert not [g for g in svg.iter(f"{SVG}g") if g.get("class") == "tie"]


def test_a_tag_inside_its_box_needs_no_tie(tmp_path: Path) -> None:
    whole = element(bbox=box(0, 0, 612, 792))

    (svg,) = draw(tmp_path, page(whole))

    assert badges(svg)
    assert not [g for g in svg.iter(f"{SVG}g") if g.get("class") == "tie"]


def test_no_tie_dot_covers_the_words_of_a_tag(tmp_path: Path) -> None:
    # Rows across the whole page: every tag but the first has to sit on a box.
    rows = [element(n, bbox=box(2, 13 * n, 610, 13 * n + 12.5)) for n in range(1, 11)]

    (svg,) = draw(tmp_path, page(*rows))

    tags = badges(svg).values()
    dots = [
        (float(dot.get("cx", "")), float(dot.get("cy", "")))
        for dot in svg.iter(f"{SVG}circle")
    ]
    assert not [dot for dot in dots if any(holds(tag, dot) for tag in tags)]


def test_a_link_does_not_hide_the_arrow_of_the_reading_order(tmp_path: Path) -> None:
    table = element(1, element_type=ElementType.TABLE)
    caption = element(2, element_type=ElementType.CAPTION, linked_to="p1-e1")

    (svg,) = draw(tmp_path, page(table, caption))

    order, link = (vertices(head)[1] for head in heads(svg))
    # A head is a little over 5 units wide here.
    assert math.dist(order, link) > 6


def test_no_arrow_head_between_boxes_that_share_a_centre(tmp_path: Path) -> None:
    picture = element(1, bbox=box(100, 100, 300, 300))
    inside = element(2, bbox=box(150, 150, 251, 250))

    (svg,) = draw(tmp_path, page(picture, inside, element(3, bbox=box(72, 400, 9, 9))))

    assert len(lines(svg, "path")) == 2
    assert len(heads(svg)) == 1


def test_arrow_heads_are_narrow_enough_to_show_their_direction(
    tmp_path: Path,
) -> None:
    (svg,) = draw(tmp_path, page(element()))

    markers = list(svg.iter(f"{SVG}marker"))
    assert len(markers) == 2
    for marker in markers:
        (shape,) = marker.findall(f"{SVG}path")
        points: list[tuple[str, str]] = re.findall(r"(\d+) (\d+)", shape.get("d", ""))
        along = [int(x) for x, _ in points]
        across = [int(y) for _, y in points]
        assert max(across) - min(across) <= 0.6 * (max(along) - min(along))


# What is shown


def test_each_box_is_tagged_with_its_position_and_type(tmp_path: Path) -> None:
    second = element(2, element_type=ElementType.SECTION_HEADER)

    (svg,) = draw(tmp_path, page(second, element(1)))

    assert list(badges(svg)) == ["1 Text", "2 SectionHeader"]


@pytest.mark.parametrize(
    ("fields", "tag"),
    [
        (
            {"is_parasitic": True, "parasitic_type": ParasiticType.WATERMARK},
            "1 Text [watermark]",
        ),
        ({"is_parasitic": True}, "1 Text [parasitic]"),
        ({"parasitic_type": ParasiticType.HIDDEN}, "1 Text [hidden]"),
    ],
)
def test_furniture_is_drawn_differently(
    tmp_path: Path, fields: dict[str, object], tag: str
) -> None:
    (svg,) = draw(tmp_path, page(element(**fields), element(2)))

    (furniture,) = boxes(svg, "parasitic")
    (body,) = boxes(svg, "body")
    assert furniture.get("fill") == "url(#hatch)"
    assert furniture.get("stroke-dasharray")
    assert body.get("stroke-dasharray") is None
    assert furniture.get("stroke") != body.get("stroke")
    assert tag in badges(svg)


def test_the_reading_order_line_passes_over_furniture(tmp_path: Path) -> None:
    header = element(2, parasitic_type=ParasiticType.PAGE_HEADER)

    (svg,) = draw(tmp_path, page(element(1), header, element(3)))

    assert len(lines(svg, "path")) == 1


def test_links_are_drawn_on_a_page_and_named_across_pages(tmp_path: Path) -> None:
    table = element(1, element_type=ElementType.TABLE)
    caption = element(2, element_type=ElementType.CAPTION, linked_to="p1-e1")
    ending = element(1, element_id="p2-e1", continues_from="p1-e2")

    first, second = draw(tmp_path, page(table, caption), page(ending, number=2))

    assert len(lines(first, "link")) == 1
    assert "2 Caption | continued by p2-e1, for p1-e1" in badges(first)
    assert "1 Text | continues p1-e2" in badges(second)
    assert not lines(second, "link")


def test_the_header_tells_status_confidence_and_warnings(tmp_path: Path) -> None:
    warnings = [
        ProcessingWarning(code=WarningCode.PAGE_FAILED, message="lost", page_number=1),
        ProcessingWarning(code=WarningCode.TIER_FALLBACK, message="fell back"),
        ProcessingWarning(
            code=WarningCode.CONVERSION_ERROR, message="other page", page_number=2
        ),
        *[
            ProcessingWarning(code=WarningCode.PAGE_FAILED, message=f"more {n}")
            for n in range(12)
        ],
    ]
    failed = page(status=PageStatus.FAILED, reading_order_confidence=0.4)

    (svg,) = draw(tmp_path, failed, warnings=warnings)

    shown = "\n".join(texts(svg))
    assert "Page 1 (1 in the DOM), status failed" in shown
    assert "reading order confidence 0.40" in shown
    assert "! PAGE_FAILED: lost" in shown
    assert "! TIER_FALLBACK: fell back" in shown
    assert "other page" not in shown
    assert "! 2 more warnings" in shown


def test_the_tooltip_carries_what_does_not_fit(tmp_path: Path) -> None:
    cell = element(
        text="long " * 1000,
        element_type=ElementType.TABLE,
        table=TableStructure(num_rows=3, num_cols=2),
        heading_path=["Report", "Depots"],
    )

    (svg,) = draw(tmp_path, page(cell))

    tip = tips(svg)[0]
    assert "heading path: Report > Depots" in tip
    assert "table: 3 x 2" in tip
    assert tip.endswith("...")
    assert len(tip) < 2500


def tip_of(root: ET.Element, element_id: str) -> str:
    return next(tip for tip in tips(root) if f"id: {element_id}\n" in tip)


def test_a_measured_zero_is_shown_and_a_missing_time_is_not(tmp_path: Path) -> None:
    worst = element(1, confidence=0.0)
    untimed = element(2, bbox=None, audio_fields=AudioFields(speaker_label="A"))
    started = element(3, bbox=None, audio_fields=AudioFields(start_ms=0))

    (svg,) = draw(tmp_path, page(worst, untimed, started))

    assert "confidence: 0.0" in tip_of(svg, "p1-e1")
    assert "speaker: A" in tip_of(svg, "p1-e2")
    assert "ms:" not in tip_of(svg, "p1-e2")
    assert "ms: 0 to ?" in tip_of(svg, "p1-e3")


def test_a_long_row_keeps_the_missing_box_and_every_link(tmp_path: Path) -> None:
    lost = element(
        element_id="p100-e12",
        element_type=ElementType.PAGE_FOOTER,
        parasitic_type=ParasiticType.OTHER,
        bbox=None,
        continues_from="p99-e11",
    )
    later = [
        element(n, element_id=f"p101-e{n}", continues_from="p100-e12")
        for n in (1, 2, 3)
    ]

    first, _ = draw(tmp_path, page(lost), page(*later, number=2))

    listed = texts(first)
    assert any("(no box)" in line for line in listed)
    for linked in ("p99-e11", "p101-e1", "p101-e2", "p101-e3"):
        assert any(linked in line for line in listed), linked
    assert max(map(len, listed)) <= 78


@pytest.mark.parametrize("text", ["wide word " * 100, "漢" * 500, "x" + " " * 1000])
def test_a_listed_text_stays_on_one_line_inside_the_list(
    tmp_path: Path, text: str
) -> None:
    (svg,) = draw(tmp_path, page(element(text=text)))

    snippet = texts(svg)[-1]
    columns = sum(2 if char == "漢" else 1 for char in snippet)
    assert columns <= 78
    assert snippet.endswith("...")


@pytest.mark.parametrize("name", ["document.json", "audio.json"])
def test_the_published_examples_render(tmp_path: Path, name: str) -> None:
    written = render_overlay(EXAMPLES / name, tmp_path)

    for path in written:
        assert_inert(read(path))
    assert written


# Page images


def test_page_images_are_embedded_behind_the_boxes(tmp_path: Path) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "page_0000.png").write_bytes(PNG)
    (images / "page_0001.JPG").write_bytes(b"\xff\xd8\xff jpeg")
    (images / "page_0002.webp").write_bytes(b"RIFF0000WEBPdata")
    document = dom(page(element()), page(number=2), page(number=3), page(number=4))

    written = render_overlay(save(tmp_path, document), tmp_path / "out", images)

    found = [images_in(read(path)) for path in written]
    assert found[0] == [f"data:image/png;base64,{base64.b64encode(PNG).decode()}"]
    assert found[1][0].startswith("data:image/jpeg;base64,")
    assert found[2][0].startswith("data:image/webp;base64,")
    assert found[3] == []


def test_images_counted_from_one_are_recognised(tmp_path: Path) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "page_0001.png").write_bytes(PNG + b"one")
    (images / "page_0002.png").write_bytes(PNG + b"two")
    document = dom(page(), page(number=2))

    written = render_overlay(save(tmp_path, document), tmp_path / "out", images)

    for path, ending in zip(written, (b"one", b"two"), strict=True):
        (href,) = images_in(read(path))
        data = base64.b64decode(href.partition(",")[2])
        assert data.endswith(ending)


@pytest.mark.parametrize(
    "content",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>x()</script></svg>',
        b"RIFF0000WAVE",
        b"",
    ],
)
def test_a_file_that_is_no_raster_image_is_not_embedded(
    tmp_path: Path, content: bytes
) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "page_0000.png").write_bytes(content)

    (written,) = render_overlay(save(tmp_path, dom(page())), tmp_path / "out", images)

    assert not images_in(read(written))


@pytest.mark.parametrize("why", ["unreadable", "too large"])
def test_an_image_that_cannot_be_taken_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "page_0000.png").write_bytes(PNG)
    source = save(tmp_path, dom(page()))
    if why == "too large":
        monkeypatch.setattr("tools.render_overlay._MAX_IMAGE_BYTES", 4)
    else:
        read_bytes = Path.read_bytes

        def refuse_images(path: Path) -> bytes:
            if path.suffix == ".png":
                raise PermissionError
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", refuse_images)

    (written,) = render_overlay(source, tmp_path / "out", images)

    assert not images_in(read(written))


def test_a_missing_image_directory_is_an_error(tmp_path: Path) -> None:
    source = save(tmp_path, dom(page()))

    with pytest.raises(ResourceNotFoundError):
        render_overlay(source, tmp_path / "out", tmp_path / "nowhere")


def embedded(root: ET.Element) -> list[bytes]:
    return [base64.b64decode(uri.partition(",")[2]) for uri in images_in(root)]


def test_images_in_the_documents_own_directory_are_found(tmp_path: Path) -> None:
    images = tmp_path / "images"
    (images / "doc").mkdir(parents=True)
    (images / "page_0000.png").write_bytes(PNG + b"shared")
    (images / "doc" / "page_0000.png").write_bytes(PNG + b"own one")
    (images / "doc" / "page_0001.png").write_bytes(PNG + b"own two")
    source = save(tmp_path, dom(page(), page(number=2)))

    written = render_overlay(source, tmp_path / "out", images)

    found = [embedded(read(path)) for path in written]
    assert found == [[PNG + b"own one"], [PNG + b"own two"]]


@pytest.mark.parametrize("document_id", ["..", "../beside", "absolute"])
def test_the_document_id_is_never_joined_into_a_path(
    tmp_path: Path, document_id: str
) -> None:
    images, beside = tmp_path / "images", tmp_path / "beside"
    images.mkdir()
    beside.mkdir()
    for directory in (tmp_path, beside):
        (directory / "page_0000.png").write_bytes(PNG)
    if document_id == "absolute":
        document_id = str(beside)
    source = save(tmp_path, dom(page(), document_id=document_id))

    (written,) = render_overlay(source, tmp_path / "out", images)

    assert not images_in(read(written))


@pytest.mark.parametrize(("present", "missing"), [(["page_0000"], 2), ([], 3)])
def test_pages_without_an_image_are_counted_in_a_warning(
    tmp_path: Path, present: list[str], missing: int
) -> None:
    images = tmp_path / "images"
    images.mkdir()
    for stem in present:
        (images / f"{stem}.png").write_bytes(PNG)
    source = save(tmp_path, dom(page(), page(number=2), page(number=3)))

    with capture_logs() as records:
        render_overlay(source, tmp_path / "out", images)

    (warning,) = [r for r in records if r["event"] == "page_images_missing"]
    assert warning["log_level"] == "warning"
    assert (warning["missing"], warning["pages"]) == (missing, 3)


def test_no_warning_when_every_page_has_its_image(tmp_path: Path) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "page_0000.png").write_bytes(PNG)
    source = save(tmp_path, dom(page()))

    with capture_logs() as records:
        render_overlay(source, tmp_path / "out", images)

    assert not records


def test_a_failed_page_without_a_size_still_shows_its_image(tmp_path: Path) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "page_0000.png").write_bytes(PNG)
    (images / "page_0001.png").write_bytes(PNG)
    failed = page(number=2, status=PageStatus.FAILED, width=None, height=None)
    source = save(tmp_path, dom(page(element()), failed))

    first, second = map(read, render_overlay(source, tmp_path / "out", images))

    (sized,) = first.iter(f"{SVG}image")
    (unsized,) = second.iter(f"{SVG}image")
    assert sized.get("preserveAspectRatio") == "none"
    assert unsized.get("preserveAspectRatio") == "xMidYMid meet"
    assert geometry(unsized) == ["0", "0", "800", "800"]


def test_an_image_is_not_shrunk_to_the_boxes_of_an_unsized_page(
    tmp_path: Path,
) -> None:
    images = tmp_path / "images"
    images.mkdir()
    (images / "page_0000.png").write_bytes(PNG)
    unsized = page(element(bbox=box(10, 10, 900, 30)), width=None, height=None)
    source = save(tmp_path, dom(unsized))

    (written,) = render_overlay(source, tmp_path / "out", images)

    svg = read(written)
    (shown,) = svg.iter(f"{SVG}image")
    assert geometry(shown) == ["0", "0", "900", "800"]
    assert shown.get("preserveAspectRatio") == "xMidYMid meet"


@pytest.mark.parametrize("looked_at", ["is_file", "is_dir"])
def test_an_image_directory_that_cannot_be_searched_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, looked_at: str
) -> None:
    images = tmp_path / "images"
    (images / "doc").mkdir(parents=True)
    (images / "page_0000.png").write_bytes(PNG)
    source = save(tmp_path, dom(page()))
    real = Path.is_file if looked_at == "is_file" else Path.is_dir

    def refuse_entries(path: Path) -> bool:
        if path.parent == images:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(Path, looked_at, refuse_entries)

    with pytest.raises(ResourceNotFoundError):
        render_overlay(source, tmp_path / "out", images)


def test_a_document_without_pages_is_reported(tmp_path: Path) -> None:
    warning = ProcessingWarning(
        code=WarningCode.CONVERSION_ERROR, message="SECRETWORDS"
    )
    halted = dom(processing_status=ProcessingStatus.HALTED, warnings=[warning])
    source = save(tmp_path, halted)

    with capture_logs() as records:
        written = render_overlay(source, tmp_path / "out")

    assert written == []
    (record,) = records
    assert record["event"] == "dom_has_no_pages"
    assert record["log_level"] == "warning"
    assert record["processing_status"] == "halted"
    assert record["warning_codes"] == ["CONVERSION_ERROR"]
    assert "SECRETWORDS" not in repr(records)


# Hostile input


def hostile_dom() -> DoclingDOM:
    nasty = HOSTILE + CONTROLS
    bad = element(
        element_id=nasty,
        text=nasty,
        source_label=nasty,
        heading_path=[nasty, nasty],
        continues_from=nasty,
        linked_to=nasty,
        ocr_engine_provenance=nasty,
        docling_ref=nasty,
        audio_fields=AudioFields(speaker_label=nasty, speaker_id=nasty),
    )
    document = dom(
        page(bad),
        document_id=f"../../{nasty}",
        trace_id=nasty,
        warnings=[
            ProcessingWarning(
                code=WarningCode.PAGE_FAILED, message=nasty, element_id=nasty
            )
        ],
    )
    document.metadata.source = SourceInfo(file_name=nasty, mime_type=nasty, uri=nasty)
    return document


def test_hostile_strings_stay_text(tmp_path: Path) -> None:
    (written,) = render_overlay(save(tmp_path, hostile_dom()), tmp_path / "out")
    svg = read(written)

    assert_inert(svg)
    everything = "".join(texts(svg) + tips(svg))
    assert "<script>alert(1)</script>" in everything  # shown, as characters
    assert not set(CONTROLS) & set(everything)


def test_hostile_strings_never_reach_the_markup(tmp_path: Path) -> None:
    source = save(tmp_path, hostile_dom())

    (written,) = render_overlay(source, tmp_path / "out")

    raw = written.read_text(encoding="utf-8")
    for fragment in ("<script", "<foreignObject", "<!--", "<?", "<!", "<a "):
        assert fragment not in raw
    assert not set(CONTROLS) & set(raw)
    assert sorted(p.name for p in tmp_path.rglob("*")) == [
        "DoclingDOM.json",
        "out",
        "page_0001.svg",
    ]


def test_a_half_surrogate_pair_does_not_stop_the_drawing() -> None:
    # A JSON file cannot hold one, but the models take it from Python.
    odd = page(element(text="a\ud800b", element_id="x\udfffy"))

    svg = render_page(odd, DocumentFacts(1, {}, []))

    svg.encode("utf-8")
    assert "ab" in texts(parse(svg))


@pytest.mark.parametrize(
    "content",
    [
        b"not json: SECRETWORDS",
        b'{"SECRETWORDS": 1}',
        b'{"document_id": ["SECRETWORDS"]}',
        b'{"metadata": {"engine_options": {"SECRETWORDS": 5}}}',
        b'{"pages": [{"page_number": "SECRETWORDS"}]}',
    ],
)
def test_an_invalid_file_is_refused_without_quoting_it(
    tmp_path: Path, content: bytes
) -> None:
    path = tmp_path / "DoclingDOM.json"
    path.write_bytes(content)

    with pytest.raises(ValidationError) as caught:
        load_dom(path)

    report = "".join(traceback.format_exception(caught.value))
    assert "SECRETWORDS" not in report + str(caught.value.to_dict())
    assert "error(s)" in str(caught.value)


@pytest.mark.parametrize(
    "numbers",
    [(1, 1), (10**40,), (1_000_001,)],
)
def test_page_numbers_that_cannot_name_a_file_are_refused(
    tmp_path: Path, numbers: tuple[int, ...]
) -> None:
    source = save(tmp_path, dom(*[page(number=n) for n in numbers]))

    with pytest.raises(ValidationError):
        render_overlay(source, tmp_path / "out")

    assert not (tmp_path / "out").exists()


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ResourceNotFoundError):
        load_dom(tmp_path / "DoclingDOM.json")


def test_an_output_that_cannot_be_written_is_reported(tmp_path: Path) -> None:
    (tmp_path / "out").write_text("a file, not a directory", encoding="utf-8")
    source = save(tmp_path, dom(page()))

    with pytest.raises(ConfigurationError):
        render_overlay(source, tmp_path / "out")


# Command line


def test_the_command_line_writes_the_pages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = save(tmp_path, dom(page(element(text="SECRETWORDS"))))

    status = main([str(source), "--out", str(tmp_path / "out")])

    assert status == 0
    assert (tmp_path / "out" / "page_0001.svg").exists()
    printed = capsys.readouterr()
    assert "overlay_written" in printed.out
    assert "SECRETWORDS" not in printed.out + printed.err


def test_the_command_line_reports_a_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "DoclingDOM.json"
    path.write_bytes(b'{"document_id": "SECRETWORDS"}')

    status = main([str(path), "--out", str(tmp_path / "out")])

    assert status == 1
    printed = capsys.readouterr()
    assert "overlay_failed" in printed.out
    assert "SECRETWORDS" not in printed.out + printed.err
