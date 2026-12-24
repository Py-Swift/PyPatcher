"""Lining up the statements of a patch with those of a block."""

import random
from itertools import pairwise, product

from py_patcher._match import in_order


def every_best_way(rows, marks):
    """The same as in_order(), by trying every way there is."""
    ways = []
    for way in product(*[[None, *row] for row in rows]):
        places = [place for place in way if place is not None]
        if all(a < b for a, b in pairwise(places)):
            exact, like = (sum(row[place][at] for row, place in zip(rows, way) if place is not None) for at in (0, 1))
            beside = sum(None not in pair and pair[1] == pair[0] + 1 for pair in pairwise(way))
            marked = sum(is_mark and place is not None for is_mark, place in zip(marks, way))
            ways += [(way, marked, len(places), exact, beside, like)]
    found = [set() for _ in rows]
    for worth in (lambda way: way[1:], lambda way: (way[1], way[3], way[2], *way[4:])):
        best = max(map(worth, ways))
        for way in ways:
            for places, place in zip(found, way[0]):
                if worth(way) == best and place is not None:
                    places.add(place)
    return found


def test_in_order():
    make = random.Random(1)
    for _ in range(500):
        rows = [
            {place: (make.random() < 0.4, make.randint(0, 3)) for place in make.sample(range(6), make.randint(1, 3))}
            for _ in range(make.randint(0, 5))
        ]
        marks = [make.random() < 0.2 for _ in rows]
        assert in_order(rows, marks) == every_best_way(rows, marks)
