"""Deterministic locally rendered agent avatars."""

from __future__ import annotations

from random import Random
from typing import Any, TypeVar, cast
from uuid import UUID

import python_avatars as pa  # type: ignore[import-untyped]

T = TypeVar("T")


def render_agent_avatar(agent_id: UUID) -> bytes:
    """Render the stable SVG avatar assigned to an immutable agent UUID."""
    rng = Random(agent_id.bytes)

    def choice(values: tuple[T, ...]) -> T:
        return rng.choice(values)

    archetype = rng.randrange(3)
    accessories: tuple[Any, ...]
    if archetype == 0:
        top = pa.HatType.HIJAB
        facial_hair = pa.FacialHairType.NONE
        accessories = (pa.AccessoryType.NONE, pa.AccessoryType.KURT, pa.AccessoryType.ROUND)
    elif archetype == 1:
        top = choice((pa.HairType.SHORT_FLAT, pa.HairType.SHORT_WAVED))
        facial_hair = choice((pa.FacialHairType.BEARD_LIGHT, pa.FacialHairType.MOUSTACHE_FANCY))
        accessories = (pa.AccessoryType.NONE, pa.AccessoryType.SUNGLASSES)
    else:
        top = choice(
            (
                pa.HairType.LONG_HAIR_CURLY,
                pa.HairType.BRAIDS,
                pa.HairType.PIXIE,
                pa.HairType.BOB,
                pa.HairType.FRIDA,
            )
        )
        facial_hair = pa.FacialHairType.NONE
        accessories = (
            pa.AccessoryType.NONE,
            pa.AccessoryType.KURT,
            pa.AccessoryType.ROUND,
            pa.AccessoryType.SUNGLASSES,
        )

    avatar = pa.Avatar(
        style=pa.AvatarStyle.CIRCLE,
        background_color=choice(("#65C9FF", "#FFB6B6", "#D6EAF8", "#F4D03F", "#D7BDE2")),
        top=top,
        hair_color=choice(tuple(pa.HairColor)),
        facial_hair=facial_hair,
        facial_hair_color=choice(tuple(pa.HairColor)),
        skin_color=choice(tuple(pa.SkinColor)),
        accessory=choice(accessories),
        clothing=choice(
            (
                pa.ClothingType.SHIRT_CREW_NECK,
                pa.ClothingType.SHIRT_SCOOP_NECK,
                pa.ClothingType.HOODIE,
            )
        ),
        clothing_color=choice(tuple(pa.ClothingColor)),
    )
    return cast(bytes, avatar.render().encode("utf-8"))
