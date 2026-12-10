from discord.ext import commands

from bot import RSharp

SOURCE_CODE = "https://github.com/0xe7f79c/RoboSharp"
SCOPE_COPY_GUILD = "copy-guild"
SCOPE_COPY_GLOBAL = "copy-global"


class Misc(commands.Cog):
    """Miscellaneous commands/features."""

    def __init__(self, bot: RSharp) -> None:
        self.bot = bot

    def cog_emoji(self) -> str:
        return "\N{WHITE QUESTION MARK ORNAMENT}"


async def setup(bot: RSharp) -> None:
    await bot.add_cog(Misc(bot=bot))
