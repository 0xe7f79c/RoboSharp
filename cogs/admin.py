import re

import asyncpg
import discord
from discord.app_commands import AppCommandError
from discord.ext import commands

from ..bot import RSharp


class AdminError(ValueError, AppCommandError):
    pass


EMOJI_PER_PAGE = 4
EMOJI_REGEX = re.compile(r"<a?:\w+:(\d+)>")


class Admin(commands.Cog):
    """Moderation tools for your discord server."""

    def __init__(self, bot: RSharp) -> None:
        self.bot = bot
        self.pool = self.bot.pool

    def cog_emoji(self) -> str:
        return "\N{INPUT SYMBOL FOR NUMBERS}"

    async def cog_command_error(self, ctx, error) -> discord.Message | None:  # type: ignore
        if isinstance(error, Exception):
            error = error.original  # type: ignore
            if isinstance(error, AdminError):
                return await ctx.send(str(error))
            elif isinstance(error, asyncpg.DataError):
                return await ctx.send("The provided value is too big.")


async def setup(bot: RSharp) -> None:
    await bot.add_cog(Admin(bot=bot))
