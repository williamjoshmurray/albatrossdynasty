"""Small, assumption-explicit building blocks for fantasy replacement value."""


def weekly_lineup_advantage(player_points, replacement_points):
    """Return weekly points above a position/week replacement baseline."""
    return float(player_points) - float(replacement_points)


def season_surplus(weekly_player_points, weekly_replacement_points):
    """Return season surplus and per-game surplus from paired weekly point lists."""
    if len(weekly_player_points) != len(weekly_replacement_points):
        raise ValueError("Player and replacement point lists must have equal length")
    if not weekly_player_points:
        return {"games": 0, "total_surplus": 0.0, "surplus_per_game": None}

    total = sum(weekly_lineup_advantage(p, r) for p, r in zip(weekly_player_points, weekly_replacement_points))
    return {
        "games": len(weekly_player_points),
        "total_surplus": total,
        "surplus_per_game": total / len(weekly_player_points),
    }


def discounted_dynasty_surplus(projected_annual_surplus, discount_rate=0.12):
    """Return point-year PV by horizon; year 1 is discounted once, year 2 twice, etc."""
    if discount_rate < 0:
        raise ValueError("discount_rate cannot be negative")
    return sum(
        float(surplus) / ((1.0 + discount_rate) ** year)
        for year, surplus in enumerate(projected_annual_surplus, start=1)
    )
