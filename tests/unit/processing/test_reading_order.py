"""Reading order from element geometry, on a 100 x 100 point page."""

import random

import pytest

from foundry_unify.processing.parsed import Box, ParsedElement
from foundry_unify.processing.reading_order import MAX_GRAPH_ELEMENTS, order_page


def element(name, left, top, right, bottom, label="text"):
    return ParsedElement(
        ref=name, label=label, text=name, box=Box(left, top, right, bottom)
    )


def column(prefix, left, right, spans):
    return [
        element(f"{prefix}{n}", left, top, right, bottom)
        for n, (top, bottom) in enumerate(spans)
    ]


ROWS = [(20, 35), (37, 55), (57, 75)]
LEFT = column("a", 8, 48, ROWS)
RIGHT = column("b", 52, 92, [(20, 30), (32, 60), (62, 75)])

LAYOUTS = {
    "single_column": (column("a", 10, 90, ROWS), "a0 a1 a2"),
    "two_columns": (LEFT + RIGHT, "a0 a1 a2 b0 b1 b2"),
    "wide_title": (
        [element("T", 10, 5, 90, 10), *LEFT, *RIGHT],
        "T a0 a1 a2 b0 b1 b2",
    ),
    "narrow_title": (
        [element("T", 35, 5, 65, 10), *LEFT, *RIGHT],
        "T a0 a1 a2 b0 b1 b2",
    ),
    "three_columns": (
        column("a", 5, 33, ROWS)
        + column("b", 36, 64, ROWS)
        + column("c", 67, 95, ROWS),
        "a0 a1 a2 b0 b1 b2 c0 c1 c2",
    ),
    "figure_across_the_middle": (
        column("a", 8, 48, [(10, 20), (22, 35)])
        + column("b", 52, 92, [(10, 25), (27, 35)])
        + [element("F", 10, 40, 90, 60, "picture")]
        + column("c", 8, 48, [(65, 80), (82, 90)])
        + column("d", 52, 92, [(65, 90)]),
        "a0 a1 b0 b1 F c0 c1 d0",
    ),
    "figure_inside_a_column": (
        [
            *column("a", 8, 48, [(10, 30), (70, 90)]),
            element("F", 9, 32, 47, 60, "picture"),
            element("C", 12, 62, 44, 66, "caption"),
            *column("b", 52, 92, [(10, 90)]),
        ],
        "a0 F C a1 b0",
    ),
    "unequal_columns": (
        column("a", 5, 65, [(10, 30), (32, 60)]) + column("s", 70, 95, [(12, 50)]),
        "a0 a1 s0",
    ),
}


def from_geometry(elements, **options):
    """Order the elements as if docling had misread every one of them."""
    return order_page(elements, misread=[e.ref for e in elements], **options)


def refs(elements, order):
    return " ".join(elements[i].ref for i in order.indexes)


@pytest.mark.parametrize("name", LAYOUTS)
def test_layout_is_ordered_from_geometry_alone(name):
    elements, expected = LAYOUTS[name]
    shuffled = elements[:]
    random.Random(7).shuffle(shuffled)

    order = from_geometry(shuffled)

    assert refs(shuffled, order) == expected


@pytest.mark.parametrize("name", LAYOUTS)
def test_engine_order_that_matches_the_layout_scores_high(name):
    words = LAYOUTS[name][1].split()
    elements = sorted(LAYOUTS[name][0], key=lambda e: words.index(e.ref))

    order = order_page(elements)

    assert refs(elements, order) == LAYOUTS[name][1]
    assert order.confidence is not None
    assert order.confidence >= 0.8


def test_engine_order_is_kept_and_disagreement_lowers_confidence():
    elements = list(reversed(column("a", 10, 90, ROWS)))

    order = order_page(elements)

    assert refs(elements, order) == "a2 a1 a0"
    assert order.confidence == pytest.approx(0.5)


def test_headers_footnotes_and_footers_frame_the_body():
    elements = [
        element("foot", 45, 95, 55, 97, "page_footer"),
        element("a0", 8, 20, 48, 60),
        element("note", 8, 85, 48, 88, "footnote"),
        element("b0", 52, 20, 92, 60),
        element("head", 10, 2, 90, 4, "page_header"),
    ]

    order = order_page(elements)

    assert refs(elements, order) == "head a0 b0 note foot"


def test_element_without_a_box_stays_after_its_neighbour():
    elements = [
        *column("a", 8, 48, [(20, 40)]),
        ParsedElement(ref="x", label="text", text="x"),
        *column("b", 52, 92, [(20, 40)]),
    ]

    order = order_page(elements, right_to_left=True)

    assert refs(elements, order) == "b0 a0 x"
    assert order.confidence is not None
    assert order.confidence < 0.7


def test_leading_element_without_a_box_stays_first():
    elements = [
        ParsedElement(ref="x", label="text", text="x"),
        *column("a", 10, 90, ROWS),
    ]

    order = order_page(elements, right_to_left=True)

    assert refs(elements, order) == "x a0 a1 a2"


@pytest.mark.parametrize("label", ["picture", "chart"])
def test_text_inside_a_picture_follows_the_picture(label):
    elements = [
        element("P", 10, 10, 90, 60, label),
        element("label", 20, 20, 40, 25),
        element("after", 10, 70, 90, 80),
    ]

    order = order_page(elements, right_to_left=True)

    assert refs(elements, order) == "P label after"
    assert order.confidence == pytest.approx(0.9)


def test_right_to_left_page_reads_the_right_column_first():
    elements = LEFT + RIGHT

    order = order_page(elements, right_to_left=True)

    assert refs(elements, order) == "b0 b1 b2 a0 a1 a2"


def test_boxes_on_top_of_each_other_lower_confidence():
    clean = order_page(column("a", 10, 90, [(10, 30), (50, 70)]))
    stacked = order_page(column("a", 10, 90, [(10, 30), (11, 29)]))

    assert stacked.confidence is not None
    assert clean.confidence is not None
    assert stacked.confidence < clean.confidence


def test_boxes_that_contradict_each_other_still_give_every_element_once():
    # On a right-to-left page, these four boxes order each other in a circle.
    elements = [
        element("a", 45, 70, 110, 75),
        element("b", 0, 5, 45, 40),
        element("c", 70, 75, 110, 110),
        element("d", 40, 50, 70, 70),
    ]

    order = order_page(elements, right_to_left=True)

    assert sorted(order.indexes) == [0, 1, 2, 3]
    assert order.confidence is not None
    assert order.confidence < 0.7


@pytest.mark.parametrize("path", ["trusted", "misread", "right_to_left"])
@pytest.mark.parametrize("seed", range(20))
def test_any_page_gives_a_permutation_and_a_score_in_range(seed, path):
    rng = random.Random(seed)
    labels = ["text", "picture", "caption", "footnote", "page_header"]
    elements = []
    for n in range(rng.randint(1, 30)):
        left, top = rng.uniform(0, 90), rng.uniform(0, 90)
        elements.append(
            element(
                str(n),
                left,
                top,
                left + rng.uniform(1, 40),
                top + rng.uniform(1, 30),
                rng.choice(labels),
            )
        )

    order = order_page(
        elements,
        misread=[e.ref for e in elements[::2]] if path == "misread" else (),
        right_to_left=path == "right_to_left",
    )

    assert sorted(order.indexes) == list(range(len(elements)))
    assert order.confidence is None or 0 <= order.confidence <= 1


@pytest.mark.parametrize(
    "elements", [[], [ParsedElement(ref="x", label="text", text="x")]]
)
def test_nothing_to_measure_gives_no_confidence(elements):
    order = order_page(elements)

    assert len(order.indexes) == len(elements)
    assert order.confidence is None


def test_single_element_is_certain():
    assert order_page(column("a", 10, 90, [(10, 20)])).confidence == 1.0


def test_crowded_page_keeps_engine_order_without_a_score():
    elements = column(
        "a", 10, 90, [(n, n + 0.5) for n in range(MAX_GRAPH_ELEMENTS + 1)]
    )

    order = from_geometry(elements)

    assert order.indexes == tuple(range(MAX_GRAPH_ELEMENTS + 1))
    assert order.confidence is None


def test_a_picture_over_the_whole_page_does_not_hide_the_order_of_its_text():
    elements = [
        element("P", 0, 0, 100, 100, "picture"),
        element("a1", 10, 50, 90, 60),
        element("a0", 10, 20, 90, 30),
    ]

    kept = order_page(elements, page_size=(100, 100))
    redone = from_geometry(elements, page_size=(100, 100))

    assert refs(elements, redone) == "P a0 a1"
    assert refs(elements, kept) == "P a1 a0"
    assert kept.confidence == pytest.approx(0.5)


def test_no_confidence_when_most_text_lay_inside_a_picture():
    elements = [
        element("P", 10, 10, 90, 60, "picture"),
        element("a_long_paragraph_in_the_picture", 20, 20, 70, 25),
        element("after", 10, 70, 90, 80),
    ]

    order = order_page(elements, page_size=(100, 100))

    assert refs(elements, order) == "P a_long_paragraph_in_the_picture after"
    assert order.confidence is None


def test_tick_labels_of_a_chart_do_not_outweigh_the_text_of_the_page():
    page = [
        element("the right column of the page " * 4, 55, 10, 95, 45),
        element("the left column of the page " * 4, 5, 10, 45, 45),
        element("C", 5, 50, 95, 95, "chart"),
    ]
    ticks = [element(f"{n}0", 10, 52 + 4 * n, 15, 55 + 4 * n) for n in range(10)]

    order = order_page([*page, *ticks], page_size=(100, 100))

    assert order.confidence is not None
    assert order.confidence == order_page(page, page_size=(100, 100)).confidence


def form(rows):
    """Label and value rows of a right-to-left form, one line each."""
    return [
        element(f"{name}{n}", left, 10 + 10 * n, left + 30, 12 + 10 * n)
        for n in range(rows)
        for name, left in (("label", 60), ("value", 10))
    ]


def test_right_to_left_rows_that_were_read_by_column_get_a_low_confidence():
    elements = form(3)

    order = order_page(elements, right_to_left=True, page_size=(100, 100))

    # Known limitation: the rows are not recognized, only doubted.
    assert refs(elements, order) == "label0 label1 label2 value0 value1 value2"
    assert order.confidence is not None
    assert order.confidence < 0.5


def test_right_to_left_rows_lower_confidence_by_their_share_of_the_page():
    title = element("title", 10, 2, 90, 4)
    elements = [title, *form(1)]

    order = order_page(elements, right_to_left=True, page_size=(100, 100))

    assert order.confidence == pytest.approx(0.3)


@pytest.mark.parametrize(
    ("elements", "right_to_left"),
    [(LEFT + RIGHT, True), (form(3), False)],
    ids=["right_to_left_paragraphs", "left_to_right_rows"],
)
def test_only_single_lines_on_right_to_left_pages_are_doubted(elements, right_to_left):
    order = order_page(
        elements,
        misread=() if right_to_left else [e.ref for e in elements],
        right_to_left=right_to_left,
        page_size=(100, 100),
    )

    assert order.confidence is not None
    assert order.confidence >= 0.9 if not right_to_left else order.confidence == 0.9


def test_level_lines_that_share_a_column_are_not_a_row():
    # The boxes overlap sideways, so the rules treat them as one column.
    elements = [element("a", 10, 10, 50, 12), element("b", 45, 10, 90, 12)]

    measured = order_page(elements, right_to_left=True, page_size=(100, 100))
    unsized = order_page(elements, right_to_left=True)

    assert measured.confidence == unsized.confidence


def test_a_tall_box_is_compared_with_boxes_far_below_its_top():
    tall = element("tall", 0, 0, 200, 700)
    beside = column("beside", 300, 500, [(100, 140), (200, 240), (300, 340)])
    inside = element("inside", 20, 600, 120, 640)
    clear = element("clear", 320, 600, 420, 640)

    overlapping = order_page([tall, *beside, inside]).confidence
    separate = order_page([tall, *beside, clear]).confidence

    assert overlapping < separate


def test_speaker_notes_without_a_position_do_not_lower_confidence():
    slide = column("a", 10, 90, ROWS)
    note = ParsedElement(ref="n", label="text", text="note", layer="notes")

    assert order_page([*slide, note]).confidence == order_page(slide).confidence


def test_only_the_misread_elements_are_reordered():
    # docling read the paragraphs of two columns line by line; the rows of labels and
    # values below them are in the right order.
    columns = [
        element("a0", 8, 10, 48, 20),
        element("b0", 52, 10, 92, 20),
        element("a1", 8, 22, 48, 32),
        element("b1", 52, 22, 92, 32),
    ]
    rows = [
        element("label0", 8, 60, 30, 62),
        element("value0", 52, 60, 80, 62),
        element("label1", 8, 64, 30, 66),
        element("value1", 52, 64, 80, 66),
    ]
    elements = columns + rows

    order = order_page(elements, misread={"a0", "b0", "a1", "b1"})

    assert refs(elements, order) == "a0 a1 b0 b1 label0 value0 label1 value1"
