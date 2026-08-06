from __future__ import annotations


def target_window_height(
    desired_height: int,
    minimum_height: int,
    available_height: int,
) -> int:
    """Fit a preferred client height into the screen's available work area."""
    display_margin = max(32, min(64, round(available_height * 0.05)))
    display_limit = max(minimum_height, available_height - display_margin)
    return min(max(minimum_height, desired_height), display_limit)
