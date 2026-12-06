import math

# Anchor centers for the 5 background jungle soundscape profiles in [-1.0, 1.0].
PROFILE_ANCHORS: list[tuple[str, float]] = [
    ("monsoon_storm", -0.75),
    ("gathering_storm", -0.325),
    ("ambient_jungle", 0.0),
    ("calm_forest", 0.325),
    ("sunny_canopy", 0.75),
]

PROFILE_BANDS: list[dict[str, object]] = [
    {
        "id": "sunny_canopy",
        "label": "Sunny Canopy",
        "min": 0.50,
        "max": 1.0,
        "color": "rgba(16, 185, 129, 0.16)",
    },
    {
        "id": "calm_forest",
        "label": "Calm Forest",
        "min": 0.15,
        "max": 0.50,
        "color": "rgba(34, 197, 94, 0.12)",
    },
    {
        "id": "ambient_jungle",
        "label": "Ambient Jungle",
        "min": -0.15,
        "max": 0.15,
        "color": "rgba(148, 163, 184, 0.10)",
    },
    {
        "id": "gathering_storm",
        "label": "Gathering Storm",
        "min": -0.50,
        "max": -0.15,
        "color": "rgba(234, 88, 12, 0.12)",
    },
    {
        "id": "monsoon_storm",
        "label": "Monsoon Storm",
        "min": -1.0,
        "max": -0.50,
        "color": "rgba(220, 38, 38, 0.14)",
    },
]


def compute_blend_weights(signal: float | None) -> dict[str, float]:
    """Compute equal-power crossfade gains across the 5 background jungle tracks.

    For a signal between two adjacent anchors a_i <= s <= a_{i+1}, uses
    cos(pi/2 * t) and sin(pi/2 * t) so g_i^2 + g_{i+1}^2 == 1.0.
    """
    weights: dict[str, float] = {profile_id: 0.0 for profile_id, _ in PROFILE_ANCHORS}

    if signal is None:
        weights["ambient_jungle"] = 1.0
        return weights

    clamped = max(-1.0, min(1.0, float(signal)))

    if clamped <= PROFILE_ANCHORS[0][1]:
        weights[PROFILE_ANCHORS[0][0]] = 1.0
        return weights

    if clamped >= PROFILE_ANCHORS[-1][1]:
        weights[PROFILE_ANCHORS[-1][0]] = 1.0
        return weights

    for idx in range(len(PROFILE_ANCHORS) - 1):
        left_id, left_pos = PROFILE_ANCHORS[idx]
        right_id, right_pos = PROFILE_ANCHORS[idx + 1]
        if left_pos <= clamped <= right_pos:
            t = (clamped - left_pos) / (right_pos - left_pos)
            angle = (math.pi / 2.0) * t
            weights[left_id] = round(math.cos(angle), 4)
            weights[right_id] = round(math.sin(angle), 4)
            return weights

    weights["ambient_jungle"] = 1.0
    return weights
