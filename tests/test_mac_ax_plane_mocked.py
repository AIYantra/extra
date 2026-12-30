"""macOS AX plane: AXValueRef unpacking and traversal bounds (mocked, runs on any OS)."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from extra.core.platform.macos import ax_plane as ax


class OpaqueValue:
    """Stands in for AXValueRef: has no x/y/width/height attributes."""

    def __init__(self, a, b):
        self.pair = (a, b)


def fake_get_value(value, ax_type, _out):
    names = ("x", "y") if ax_type == ax.kAXValueCGPointType else ("width", "height")
    return True, NS(**dict(zip(names, value.pair, strict=False)))


class Unpack(unittest.TestCase):
    def test_opaque_point_and_size_are_unpacked(self):
        with patch.object(ax, "AXValueGetValue", fake_get_value):
            self.assertEqual(
                ax._ax_unpack(OpaqueValue(8.0, 35.0), ax.kAXValueCGPointType, ("x", "y")), (8.0, 35.0)
            )
            self.assertEqual(
                ax._ax_unpack(OpaqueValue(1424.0, 777.0), ax.kAXValueCGSizeType, ("width", "height")),
                (1424.0, 777.0),
            )

    def test_none_returns_none(self):
        self.assertIsNone(ax._ax_unpack(None, ax.kAXValueCGPointType, ("x", "y")))

    def test_plain_struct_fallback(self):
        with patch.object(ax, "AXValueGetValue", None):
            self.assertEqual(ax._ax_unpack(NS(x=1, y=2), 1, ("x", "y")), (1.0, 2.0))


class Traverse(unittest.TestCase):
    def _plane(self):
        plane = ax.MacAccessibilityPlane.__new__(ax.MacAccessibilityPlane)
        plane._cached_elements = {}
        return plane

    def test_opaque_geometry_found_menubar_items_kept_but_menus_not_walked(self):
        button = {
            "AXRole": "AXButton",
            "AXTitle": "OK",
            "AXPosition": OpaqueValue(10, 20),
            "AXSize": OpaqueValue(80, 30),
            "AXChildren": [],
        }
        file_item = dict(
            button, AXRole="AXMenuBarItem", AXTitle="File", AXChildren=[dict(button, AXTitle="Hidden")]
        )
        menubar = {"AXRole": "AXMenuBar", "AXChildren": [file_item]}
        root = {"AXRole": "AXWindow", "AXChildren": [menubar, button]}

        def copy_attr(elem, name, _none):
            if name in elem:
                return 0, elem[name]
            return -25205, None

        results = []
        with (
            patch.object(ax, "AXValueGetValue", fake_get_value),
            patch.object(ax, "AXUIElementCopyAttributeValue", copy_attr),
            patch.object(ax, "points_to_pixels", lambda a, b: (int(a), int(b))),
        ):
            self._plane()._traverse(root, results, 20, True)
        self.assertEqual([r.name for r in results], ["File", "OK"])
        self.assertEqual(results[-1].bounding_box, (10, 20, 90, 50))

    def test_depth_is_bounded(self):
        node = {"AXRole": "AXGroup", "AXChildren": []}
        root = node
        for _ in range(ax.MAX_TRAVERSAL_DEPTH + 10):
            child = {"AXRole": "AXGroup", "AXChildren": []}
            node["AXChildren"].append(child)
            node = child
        node.update(
            AXRole="AXButton", AXTitle="deep", AXPosition=OpaqueValue(0, 0), AXSize=OpaqueValue(50, 50)
        )

        def copy_attr(elem, name, _none):
            return (0, elem[name]) if name in elem else (-25205, None)

        results = []
        with (
            patch.object(ax, "AXValueGetValue", fake_get_value),
            patch.object(ax, "AXUIElementCopyAttributeValue", copy_attr),
            patch.object(ax, "points_to_pixels", lambda a, b: (int(a), int(b))),
        ):
            self._plane()._traverse(root, results, 20, True)
        self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
