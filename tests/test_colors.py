"""
Tests for colors.py — golden angle color assignment.
"""
from docker_orb.colors import assign_colors, get_color


class TestAssignColors:
    def test_returns_dict_keyed_by_container_name(self):
        containers = ["api-gateway-abc", "auth-service-xyz"]
        result = assign_colors(containers)
        assert set(result.keys()) == set(containers)

    def test_hex_format(self):
        result = assign_colors(["container-a"])
        color = result["container-a"]
        assert color.startswith("#")
        assert len(color) == 7
        assert all(c in "0123456789abcdef" for c in color[1:])

    def test_deterministic(self):
        containers = ["a", "b", "c", "d", "e"]
        assert assign_colors(containers) == assign_colors(containers)

    def test_empty_list(self):
        assert assign_colors([]) == {}

    def test_single_pod(self):
        result = assign_colors(["only-container"])
        assert len(result) == 1

    def test_colors_are_distinct(self):
        """With 5+ containers, no two should have the same color."""
        containers = [f"container-{i}" for i in range(10)]
        colors = list(assign_colors(containers).values())
        assert len(set(colors)) == len(colors), "Duplicate colors detected"

    def test_two_pods_not_identical(self):
        containers = ["container-1", "container-2"]
        colors = assign_colors(containers)
        assert colors["container-1"] != colors["container-2"]


class TestGetColor:
    def test_returns_mapped_color(self):
        color_map = {"my-container": "#aabbcc"}
        assert get_color("my-container", color_map) == "#aabbcc"

    def test_fallback_for_unknown_pod(self):
        result = get_color("unknown-container", {})
        assert result == "#ffffff"
