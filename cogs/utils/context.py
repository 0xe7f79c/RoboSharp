from typing import Any

import asyncpg
from discord import Guild
from discord.ext import commands

from cogs.utils.config import Config

from ...bot import RSharp


class RContext(commands.Context):
    bot: RSharp
    config: Config

    def __init__(self, **kwargs: dict[str, Any]) -> None:
        super().__init__(**kwargs)  # type: ignore


class GuildContext(RContext):
    guild: Guild  # type: ignore
    pool: asyncpg.Pool
